"""Cross-platform process supervisor for combined FastAPI + consolidated worker_host deployment."""

from collections.abc import Mapping
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time


def build_child_env(base_env: Mapping[str, str], port: int) -> dict[str, str]:
    env = dict(base_env)
    env["TRUSTED_PLATFORM_API_URL"] = f"http://127.0.0.1:{port}"
    env.setdefault(
        "WORKER_STATUS_FILE",
        str(Path(tempfile.gettempdir()) / "agent-network-worker-status.json"),
    )
    return env


def write_supervisor_status(status_file: str, payload: dict[str, object]) -> None:
    try:
        path = Path(status_file)
        path.parent.mkdir(parents=True, exist_ok=True)
        body = {
            **payload,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(body, sort_keys=True), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def is_worker_stalled(
    status_file: str,
    *,
    worker_pid: int,
    stall_seconds: float,
    now: float | None = None,
) -> bool:
    try:
        data = json.loads(Path(status_file).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict):
        return False
    pid = data.get("pid")
    if pid is not None and pid != worker_pid:
        return False
    if data.get("status") not in {"starting", "running", "degraded"}:
        return False
    raw_updated = data.get("updated_at")
    if not isinstance(raw_updated, str):
        return False
    try:
        updated_at = datetime.fromisoformat(raw_updated)
        if updated_at.tzinfo is None:
            updated_at = updated_at.replace(tzinfo=timezone.utc)
    except ValueError:
        return False
    current = now if now is not None else time.time()
    return (current - updated_at.timestamp()) > stall_seconds


def terminate_children(
    children: list[tuple[str, subprocess.Popen]],
    timeout: float = 10.0,
) -> None:
    alive = [(name, proc) for name, proc in children if proc.poll() is None]
    for _name, proc in alive:
        try:
            proc.terminate()
        except OSError:
            pass
    deadline = time.monotonic() + timeout
    for name, proc in alive:
        if proc.poll() is not None:
            continue
        remaining = max(0.05, deadline - time.monotonic())
        try:
            proc.wait(timeout=remaining)
        except subprocess.TimeoutExpired:
            print(json.dumps({"event": "supervisor_force_kill", "process": name, "pid": proc.pid}), flush=True)
            try:
                proc.kill()
                proc.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                pass


def main() -> int:
    raw_port = os.environ.get("PORT", "8000")
    try:
        port = int(raw_port)
        if not 1 <= port <= 65535:
            raise ValueError
    except ValueError:
        print(json.dumps({"event": "invalid_port"}), flush=True)
        return 1

    repo_root = Path(__file__).resolve().parents[1]
    backend_dir = repo_root / "backend"
    env = build_child_env(os.environ, port)
    status_file = env["WORKER_STATUS_FILE"]
    try:
        idle_max = float(env.get("WORKER_IDLE_MAX_SECONDS", "60"))
    except ValueError:
        idle_max = 60.0
    stall_seconds = max(180.0, idle_max * 2.0 + 60.0)

    stopping = False

    def handle_signal(_signum, _frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    write_supervisor_status(status_file, {"status": "starting", "pid": os.getpid(), "stage_errors": {}})

    api_cmd = [
        sys.executable, "-m", "uvicorn", "app.main:app",
        "--host", "0.0.0.0", "--port", str(port), "--workers", "1",
        "--no-access-log", "--no-proxy-headers",
    ]
    worker_cmd = [sys.executable, "-m", "app.workers.worker_host"]

    api_proc = subprocess.Popen(api_cmd, cwd=backend_dir, env=env)
    worker_proc = subprocess.Popen(worker_cmd, cwd=backend_dir, env=env)
    print(json.dumps({
        "event": "supervisor_started",
        "port": port,
        "api_pid": api_proc.pid,
        "worker_pid": worker_proc.pid,
    }), flush=True)

    worker_restarts = 0
    max_worker_restarts = 5
    exit_code = 0

    try:
        while not stopping:
            api_rc = api_proc.poll()
            if api_rc is not None:
                print(json.dumps({"event": "api_exited", "code": api_rc}), flush=True)
                exit_code = api_rc if api_rc != 0 else 1
                break

            worker_rc = worker_proc.poll()
            stalled = (
                worker_rc is None
                and is_worker_stalled(status_file, worker_pid=worker_proc.pid, stall_seconds=stall_seconds)
            )
            if stalled:
                print(json.dumps({"event": "worker_stalled", "pid": worker_proc.pid}), flush=True)
                terminate_children([("worker_host", worker_proc)], timeout=5.0)
                worker_rc = worker_proc.poll() if worker_proc.poll() is not None else -1

            if worker_rc is not None:
                if worker_restarts >= max_worker_restarts:
                    print(json.dumps({"event": "worker_restart_limit_reached", "code": worker_rc}), flush=True)
                    write_supervisor_status(
                        status_file,
                        {"status": "exhausted", "last_exit_code": worker_rc},
                    )
                    exit_code = 1
                    break
                delay = min(32, 2 ** (worker_restarts + 1))
                worker_restarts += 1
                write_supervisor_status(
                    status_file,
                    {"status": "restarting", "attempt": worker_restarts, "last_exit_code": worker_rc},
                )
                print(json.dumps({
                    "event": "worker_restarting",
                    "attempt": worker_restarts,
                    "delay_seconds": delay,
                    "last_code": worker_rc,
                }), flush=True)
                for _ in range(delay * 2):
                    if stopping:
                        break
                    time.sleep(0.5)
                if not stopping:
                    worker_proc = subprocess.Popen(worker_cmd, cwd=backend_dir, env=env)
                    write_supervisor_status(
                        status_file,
                        {"status": "starting", "pid": worker_proc.pid, "stage_errors": {}},
                    )
            time.sleep(1)
    finally:
        terminate_children([("worker_host", worker_proc), ("uvicorn", api_proc)], timeout=10.0)
        if stopping:
            write_supervisor_status(status_file, {"status": "stopped", "stage_errors": {}})

    return 0 if stopping else exit_code


if __name__ == "__main__":
    raise SystemExit(main())
