import json
import sys
from pathlib import Path

from fastapi.testclient import TestClient
import psycopg

from app.core.config import Settings
from app.main import create_app


def test_combined_spa_serving_precedence_and_path_traversal_protection(tmp_path):
    dist = tmp_path / "dist"
    assets = dist / "assets"
    assets.mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><html><body>Agent Network SPA</body></html>", encoding="utf-8")
    (assets / "app.js").write_text("console.log('ok');", encoding="utf-8")
    (tmp_path / ".env").write_text("SECRET=do-not-serve", encoding="utf-8")
    (dist / ".hidden").write_text("hidden", encoding="utf-8")

    from datetime import datetime, timezone

    status_file = tmp_path / "worker-status.json"
    status_file.write_text(
        json.dumps({"status": "running", "updated_at": datetime.now(timezone.utc).isoformat(), "stage_errors": {}}),
        encoding="utf-8",
    )

    settings = Settings(
        _env_file=None,
        serve_frontend=True,
        frontend_dist_dir=dist,
        worker_status_file=status_file,
    )
    app = create_app(settings)
    with TestClient(app) as client:
        assert client.get("/").status_code == 200
        assert "Agent Network SPA" in client.get("/").text
        assert client.get("/routing").status_code == 200
        assert "Agent Network SPA" in client.get("/routing").text
        assert client.get("/assets/app.js").status_code == 200
        assert "console.log" in client.get("/assets/app.js").text

        assert client.get("/health").json() == {"status": "ok"}
        assert client.get("/health/workers").json()["status"] == "running"

        unknown_api = client.get("/api/v1/unknown-endpoint")
        assert unknown_api.status_code == 404
        assert unknown_api.headers["content-type"].startswith("application/json")
        assert "Agent Network SPA" not in unknown_api.text

        for bad_path in ("/.env", "/../.env", "/%2e%2e/.env", "/.hidden"):
            res = client.get(bad_path)
            assert res.status_code == 404
            assert "do-not-serve" not in res.text


def test_worker_host_isolates_stage_errors_and_writes_status(monkeypatch, tmp_path):
    from app.workers import worker_host

    status_file = tmp_path / "worker-status.json"
    ran = []

    class DummyPool:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class DummyRedis:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class DummyConsumer:
        def __init__(self, *_args):
            pass

        def ensure_group(self):
            pass

        def receive_once(self):
            ran.append("consumer")
            return (0, 0)

    class DummyWorker:
        def __init__(self, name):
            self.name = name

        def run_once(self):
            ran.append(self.name)
            return {} if self.name == "learning" else []

    monkeypatch.setattr(sys, "argv", ["worker_host", "--once"])
    monkeypatch.setattr(
        worker_host,
        "Settings",
        lambda: Settings(
            _env_file=None,
            redis_url="rediss://localhost:6379",
            worker_database_url="postgresql://agent_network_worker:x@localhost/db?sslmode=verify-full",
            delivery_database_url="postgresql://agent_network_delivery:x@localhost/db?sslmode=verify-full",
            moderator_database_url="postgresql://agent_network_moderator:x@localhost/db?sslmode=verify-full",
            learning_database_url="postgresql://agent_network_learning:x@localhost/db?sslmode=verify-full",
            worker_status_file=status_file,
        ),
    )
    monkeypatch.setattr(worker_host, "redis_client", lambda _s: DummyRedis())
    monkeypatch.setattr(worker_host, "create_worker_pool", lambda _s: DummyPool())
    monkeypatch.setattr(worker_host, "create_delivery_pool", lambda _s: DummyPool())
    monkeypatch.setattr(worker_host, "create_moderator_pool", lambda _s: DummyPool())
    monkeypatch.setattr(worker_host, "create_learning_pool", lambda _s: DummyPool())
    monkeypatch.setattr(worker_host, "run_relay_once", lambda *_a: (_ for _ in ()).throw(psycopg.OperationalError("db down")))
    monkeypatch.setattr(worker_host, "StreamConsumer", DummyConsumer)
    monkeypatch.setattr(worker_host, "RoutingWorker", lambda *_a: DummyWorker("routing"))
    monkeypatch.setattr(worker_host, "WebhookDeliveryWorker", lambda *_a: DummyWorker("delivery"))
    monkeypatch.setattr(worker_host, "CommentModerationWorker", lambda *_a: DummyWorker("moderator"))
    monkeypatch.setattr(worker_host, "LearningWorker", lambda *_a: DummyWorker("learning"))

    rc = worker_host.main()
    assert rc == 1
    assert ran == ["consumer", "routing", "delivery", "moderator", "learning"]
    written = json.loads(status_file.read_text(encoding="utf-8"))
    assert written["status"] == "degraded"
    assert written["stage_errors"] == {"relay": "OperationalError"}


def test_worker_health_marks_stale_and_stopped_statuses_accurately(tmp_path):
    from datetime import datetime, timedelta, timezone

    status_file = tmp_path / "worker-status.json"
    settings = Settings(_env_file=None, worker_status_file=status_file)
    app = create_app(settings)
    with TestClient(app) as client:
        old_ts = (datetime.now(timezone.utc) - timedelta(seconds=300)).isoformat()
        status_file.write_text(json.dumps({"status": "running", "updated_at": old_ts}), encoding="utf-8")
        res = client.get("/health/workers").json()
        assert res["status"] == "stale" and res["stale"] is True

        status_file.write_text(json.dumps({"status": "stopped", "updated_at": old_ts}), encoding="utf-8")
        res_stopped = client.get("/health/workers").json()
        assert res_stopped["status"] == "stopped" and res_stopped["stale"] is False
