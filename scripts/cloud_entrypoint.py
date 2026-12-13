"""Cross-platform process supervisor for combined FastAPI + consolidated worker_host deployment."""

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time


def terminate_child(proc: subprocess.Popen, name: str, timeout: float = 10.0) -> None:
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        print(json.dumps({"event": "supervisor_force_kill", "process": name, "pid": proc.pid}), flush=True)
        proc.kill()
        proc.wait(timeout=5)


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
    env = os.environ.copy()
    status_file = env.setdefault(
        "WORKER_STATUS_FILE",
        str(Path(tempfile.gettempdir()) / "agent-network-worker-status.json"),
    )

    stopping = False

    def handle_signal(_signum, _frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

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
            if worker_rc is not None:
                if worker_restarts >= max_worker_restarts:
                    print(json.dumps({"event": "worker_restart_limit_reached", "code": worker_rc}), flush=True)
                    try:
                        Path(status_file).write_text(
                            json.dumps({"status": "exhausted", "last_exit_code": worker_rc}),
                            encoding="utf-8",
                        )
                    except OSError:
                        pass
                    exit_code = 1
                    break
                delay = min(32, 2 ** (worker_restarts + 1))
                worker_restarts += 1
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
            time.sleep(1)
    finally:
        terminate_child(worker_proc, "worker_host")
        terminate_child(api_proc, "uvicorn")

    return 0 if stopping else exit_code


if __name__ == "__main__":
    raise SystemExit(main())
