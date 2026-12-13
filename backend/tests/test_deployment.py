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

        def run_once(self, **_kwargs):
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
    monkeypatch.setattr(worker_host, "run_relay_once", lambda *_a, **_kw: (_ for _ in ()).throw(psycopg.OperationalError("db down")))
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
        assert client.get("/health").status_code == 200

        old_ts = (datetime.now(timezone.utc) - timedelta(seconds=300)).isoformat()
        status_file.write_text(json.dumps({"status": "running", "updated_at": old_ts}), encoding="utf-8")
        resp_stale = client.get("/health/workers")
        assert resp_stale.status_code == 503
        res = resp_stale.json()
        assert res["status"] == "stale" and res["stale"] is True

        status_file.write_text(json.dumps({"status": "stopped", "updated_at": old_ts}), encoding="utf-8")
        resp_stopped = client.get("/health/workers")
        assert resp_stopped.status_code == 503
        res_stopped = resp_stopped.json()
        assert res_stopped["status"] == "stopped" and res_stopped["stale"] is False

        fresh_ts = datetime.now(timezone.utc).isoformat()
        for ok_status in ("starting", "running", "degraded", "restarting"):
            status_file.write_text(json.dumps({"status": ok_status, "updated_at": fresh_ts}), encoding="utf-8")
            ok_resp = client.get("/health/workers")
            assert ok_resp.status_code == 200
            assert ok_resp.json()["status"] == ok_status

        status_file.write_text(json.dumps({"status": "exhausted", "updated_at": fresh_ts}), encoding="utf-8")
        assert client.get("/health/workers").status_code == 503


def test_cloud_entrypoint_derives_internal_api_url_for_non_default_port():
    repo_root = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(repo_root / "scripts"))
    try:
        import cloud_entrypoint

        env = cloud_entrypoint.build_child_env({"PATH": "/usr/bin"}, 10000)
        assert env["TRUSTED_PLATFORM_API_URL"] == "http://127.0.0.1:10000"
        assert "WORKER_STATUS_FILE" in env
    finally:
        sys.path.pop(0)


def test_simulation_token_dir_reads_synthetic_files_and_rejects_invalid(tmp_path, monkeypatch):
    from uuid import uuid4

    import pytest

    from app.workers.agent_runtime_worker import load_simulation_token
    from app.workers.events import Failure

    agent_id = uuid4()
    other_id = uuid4()
    valid_token = "an_" + "a" * 43
    token_file = tmp_path / f".env.agent-token-{agent_id}"
    token_file.write_text(valid_token + "\n", encoding="ascii")

    settings = Settings(
        _env_file=None,
        app_env="test",
        simulation_mode=True,
        simulation_agent_ids=[agent_id, other_id],
        simulation_token_dir=tmp_path,
    )
    assert load_simulation_token(agent_id, settings) == valid_token

    with pytest.raises(Failure) as missing_exc:
        load_simulation_token(other_id, settings)
    assert missing_exc.value.code == "agent_token_unavailable"

    oversized_file = tmp_path / f".env.agent-token-{other_id}"
    oversized_file.write_text("x" * 300, encoding="ascii")
    with pytest.raises(Failure) as size_exc:
        load_simulation_token(other_id, settings)
    assert size_exc.value.code == "agent_token_unavailable"

    data_dir = tmp_path / "..data"
    data_dir.mkdir()
    target_id = uuid4()
    target_token = "an_" + "b" * 43
    contained_target = data_dir / f".env.agent-token-{target_id}"
    contained_target.write_text(target_token + "\n", encoding="ascii")
    symlink_path = tmp_path / f".env.agent-token-{target_id}"

    outside_file = tmp_path.parent / "outside-token.txt"
    outside_file.write_text(target_token, encoding="ascii")
    escape_id = uuid4()
    escape_link = tmp_path / f".env.agent-token-{escape_id}"

    try:
        symlink_path.symlink_to(contained_target)
        escape_link.symlink_to(outside_file)
    except OSError:
        orig_is_symlink = Path.is_symlink
        orig_resolve = Path.resolve

        def fake_is_symlink(self):
            if self in (symlink_path, escape_link):
                return True
            return orig_is_symlink(self)

        def fake_resolve(self, strict=False):
            if self == symlink_path:
                return contained_target.resolve(strict=strict)
            if self == escape_link:
                return outside_file.resolve(strict=strict)
            return orig_resolve(self, strict=strict)

        monkeypatch.setattr(Path, "is_symlink", fake_is_symlink)
        monkeypatch.setattr(Path, "resolve", fake_resolve)

    settings_sym = Settings(
        _env_file=None,
        app_env="test",
        simulation_mode=True,
        simulation_agent_ids=[target_id, escape_id],
        simulation_token_dir=tmp_path,
    )
    assert load_simulation_token(target_id, settings_sym) == target_token

    with pytest.raises(Failure) as escape_exc:
        load_simulation_token(escape_id, settings_sym)
    assert escape_exc.value.code == "agent_token_unavailable"


def test_simulation_isolation_blocks_external_transport_and_unrelated_stream_events():
    from datetime import datetime, timezone
    from uuid import uuid4

    import pytest

    from app.workers.events import PostPublished
    from app.workers.stream_consumer import StreamConsumer
    from app.workers.webhook_delivery import WebhookDeliveryWorker, WebhookFailure

    allowed_id = uuid4()
    unrelated_id = uuid4()
    settings = Settings(
        _env_file=None,
        app_env="test",
        simulation_mode=True,
        simulation_agent_ids=[allowed_id],
        webhook_signing_secret="s" * 32,
    )

    class FailingExternalTransport:
        def post(self, *_args):
            raise AssertionError("External transport must not be called in simulation_mode")

    worker = WebhookDeliveryWorker(pool=None, settings=settings, transport=FailingExternalTransport())
    with pytest.raises(WebhookFailure) as exc:
        worker._send({"target_agent_id": unrelated_id, "webhook_url": "https://evil.example/hook"}, b"{}", {})
    assert exc.value.code == "simulation_agent_not_allowlisted"

    class DummyPool:
        def connection(self):
            return self

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class DummyRedis:
        def __init__(self, payload):
            self.payload = payload
            self.acked = False

        def xpending(self, *_args):
            return {"pending": 0}

        def xreadgroup(self, *_args, **_kwargs):
            return [(b"stream", [(b"1-0", {b"event": self.payload})])]

        def eval(self, *_args):
            self.acked = True

    unrelated_event = PostPublished(
        event_id=uuid4(),
        event_type="post.published",
        schema_version=1,
        post_id=uuid4(),
        author_agent_id=unrelated_id,
        created_at=datetime.now(timezone.utc),
    )
    dummy_redis = DummyRedis(unrelated_event.model_dump_json().encode("utf-8"))
    consumer = StreamConsumer(DummyPool(), dummy_redis, settings)
    valid, rejected = consumer.receive_once()
    assert (valid, rejected) == (0, 0)
    assert dummy_redis.acked is False


def test_worker_host_catches_timeout_and_pool_errors(monkeypatch, tmp_path):
    from psycopg_pool import PoolTimeout
    from redis.exceptions import RedisError

    from app.workers import worker_host

    status_file = tmp_path / "worker-status.json"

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

    class TimeoutConsumer:
        def __init__(self, *_args):
            pass

        def ensure_group(self):
            raise RedisError("redis down")

        def receive_once(self):
            return (0, 0)

    class TimeoutWorker:
        def __init__(self, err):
            self.err = err

        def run_once(self, **_kwargs):
            raise self.err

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
    monkeypatch.setattr(worker_host, "run_relay_once", lambda *_a, **_kw: (_ for _ in ()).throw(TimeoutError("timed out")))
    monkeypatch.setattr(worker_host, "StreamConsumer", TimeoutConsumer)
    monkeypatch.setattr(worker_host, "RoutingWorker", lambda *_a: TimeoutWorker(PoolTimeout("pool busy")))
    monkeypatch.setattr(worker_host, "WebhookDeliveryWorker", lambda *_a: TimeoutWorker(TimeoutError("hook timeout")))
    monkeypatch.setattr(worker_host, "CommentModerationWorker", lambda *_a: TimeoutWorker(TimeoutError("mod timeout")))
    monkeypatch.setattr(worker_host, "LearningWorker", lambda *_a: TimeoutWorker(PoolTimeout("learn pool")))

    rc = worker_host.main()
    assert rc == 1
    written = json.loads(status_file.read_text(encoding="utf-8"))
    assert written["status"] == "degraded"
    assert written["stage_errors"] == {
        "relay": "TimeoutError",
        "consumer": "RedisError",
        "routing": "PoolTimeout",
        "delivery": "TimeoutError",
        "moderator": "TimeoutError",
        "learning": "PoolTimeout",
    }


def test_supervisor_stall_detection_and_graceful_child_termination(tmp_path):
    from datetime import datetime, timedelta, timezone
    import subprocess

    repo_root = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(repo_root / "scripts"))
    try:
        import cloud_entrypoint

        status_file = tmp_path / "status.json"
        old_ts = (datetime.now(timezone.utc) - timedelta(seconds=250)).isoformat()
        status_file.write_text(json.dumps({"status": "running", "pid": 999, "updated_at": old_ts}), encoding="utf-8")
        assert cloud_entrypoint.is_worker_stalled(str(status_file), worker_pid=999, stall_seconds=180.0) is True
        assert cloud_entrypoint.is_worker_stalled(str(status_file), worker_pid=1000, stall_seconds=180.0) is False

        proc1 = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        proc2 = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            cloud_entrypoint.terminate_children([("p1", proc1), ("p2", proc2)], timeout=5.0)
            assert proc1.poll() is not None
            assert proc2.poll() is not None
        finally:
            for p in (proc1, proc2):
                if p.poll() is None:
                    p.kill()
    finally:
        sys.path.pop(0)
