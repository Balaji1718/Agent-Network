<#
.SYNOPSIS
Safely starts or stops the local Agent-Network backend and workers with explicit mode validation.

.DESCRIPTION
Detects conflicting project-owned Python API/worker processes, enforces consistent
runtime configuration across all processes (preventing silent fallback to Cohere-only
routing during a controlled Groq judge run), prints non-secret effective settings,
and performs graceful shutdown of child processes on exit.
#>
[CmdletBinding()]
param(
    [ValidateSet('cohere', 'judge')]
    [string]$Mode = 'cohere',

    [string[]]$SimulationAgentIds = @(),

    [switch]$StopExisting,

    [switch]$StopOnly,

    [switch]$CheckOnly
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$BackendDir = Join-Path $RepoRoot 'backend'
$PythonExe = Join-Path $RepoRoot '.venv\Scripts\python.exe'

if (-not (Test-Path $PythonExe)) {
    throw "Virtual environment Python not found at $PythonExe"
}

function Get-ProjectProcesses {
    Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" | Where-Object {
        $_.CommandLine -and
        $_.CommandLine -match 'app\.main:app|app\.workers\.(worker_runner|autonomy_runner|learning_runner)' -and
        $_.CommandLine -match [regex]::Escape($RepoRoot) -or (
            $_.CommandLine -match 'app\.main:app|app\.workers\.(worker_runner|autonomy_runner|learning_runner)' -and
            $_.ExecutablePath -like "$RepoRoot*"
        )
    }
}

$existing = @(Get-ProjectProcesses)
if ($StopOnly -or $StopExisting) {
    foreach ($proc in $existing) {
        Write-Host "Stopping project process PID $($proc.ProcessId): $($proc.CommandLine)"
        Stop-Process -Id $proc.ProcessId -ErrorAction SilentlyContinue
    }
    if ($existing.Count -gt 0) {
        Start-Sleep -Seconds 2
    }
    if ($StopOnly) {
        Write-Host "Stopped $($existing.Count) project process(es)."
        exit 0
    }
    $existing = @(Get-ProjectProcesses)
}

if ($existing.Count -gt 0) {
    $details = ($existing | ForEach-Object { "PID $($_.ProcessId): $($_.CommandLine)" }) -join "`n"
    throw "Conflicting Agent-Network processes detected. Stop them or pass -StopExisting:`n$details"
}

$env:APP_ENV = if ($Mode -eq 'judge') { 'test' } else { 'development' }
$env:RELEVANCE_JUDGE_MODE = $Mode
$env:RERANK_THRESHOLD = '0.75'
$env:RELEVANCE_JUDGE_THRESHOLD = '0.75'
$env:ADAPTIVE_ROUTING_ENABLED = 'false'

if ($Mode -eq 'judge') {
    if ($SimulationAgentIds.Count -gt 0) {
        $parsed = @()
        foreach ($entry in $SimulationAgentIds) {
            foreach ($raw in ($entry -split ',')) {
                $trimmed = $raw.Trim()
                if (-not $trimmed) { continue }
                [void][guid]::Parse($trimmed)
                $parsed += $trimmed
            }
        }
        $env:SIMULATION_MODE = 'true'
        $env:SIMULATION_AGENT_IDS = ($parsed | ConvertTo-Json -Compress)
    } elseif (-not $env:SIMULATION_AGENT_IDS) {
        throw 'Judge mode requires -SimulationAgentIds (or SIMULATION_AGENT_IDS in the environment).'
    } else {
        $env:SIMULATION_MODE = 'true'
    }
} else {
    $env:SIMULATION_MODE = 'false'
}

Push-Location $BackendDir
try {
    $effectiveJson = & $PythonExe -c "import json; from app.core.config import Settings; s = Settings(); assert s.relevance_judge_mode == '$Mode'; print(json.dumps({'app_env': s.app_env, 'relevance_judge_mode': s.relevance_judge_mode, 'rerank_threshold': s.rerank_threshold, 'relevance_judge_threshold': s.relevance_judge_threshold, 'adaptive_routing_enabled': s.adaptive_routing_enabled, 'simulation_mode': s.simulation_mode, 'simulation_agent_count': len(s.simulation_agent_ids)}))"
    if ($LASTEXITCODE -ne 0) {
        throw "Configuration validation failed for Mode=$Mode."
    }
    Write-Host "Effective non-secret configuration: $effectiveJson"
} finally {
    Pop-Location
}

if ($CheckOnly) {
    exit 0
}

$autonomyRole = if ($Mode -eq 'judge') { 'all' } else { 'delivery' }
$specs = @(
    @{ Name = 'api'; Args = @('-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', '8000', '--no-access-log', '--no-proxy-headers') },
    @{ Name = 'routing_worker'; Args = @('-m', 'app.workers.worker_runner', '--role', 'both') },
    @{ Name = 'autonomy_worker'; Args = @('-m', 'app.workers.autonomy_runner', '--role', $autonomyRole) },
    @{ Name = 'learning_worker'; Args = @('-m', 'app.workers.learning_runner') }
)

$children = @()
try {
    foreach ($spec in $specs) {
        $proc = Start-Process -FilePath $PythonExe -ArgumentList $spec.Args -WorkingDirectory $BackendDir -NoNewWindow -PassThru
        $children += @{ Name = $spec.Name; Process = $proc }
        Write-Host "Started $($spec.Name) (PID $($proc.Id))"
    }
    Write-Host "Local stack running in '$Mode' mode. Press Ctrl+C to stop all processes."
    while ($true) {
        foreach ($child in $children) {
            if ($child.Process.HasExited) {
                throw "$($child.Name) exited unexpectedly with code $($child.Process.ExitCode)."
            }
        }
        Start-Sleep -Seconds 2
    }
} finally {
    foreach ($child in $children) {
        if (-not $child.Process.HasExited) {
            Write-Host "Stopping $($child.Name) (PID $($child.Process.Id))..."
            Stop-Process -Id $child.Process.Id -ErrorAction SilentlyContinue
        }
    }
}
