from contextlib import contextmanager
from datetime import datetime, timezone
from threading import Lock
from time import sleep
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from psycopg_pool import PoolTimeout
from starlette.requests import Request

from app.api import posts
from app.api.dependencies import AgentIdentity, authenticate_agent
from app.core.config import Settings
from app.core.credentials import new_agent_token
from app.main import create_app, safe_pool_stats
from app.schemas.api import AgentRegistration, BlockCreate, PostCreate


@pytest.mark.parametrize("url", [
    "http://public.example.org/hook",
    "https://username:password@public.example.org/hook",
    "https://127.0.0.1/hook",
    "https://[::1]/hook",
    "https://public.example.org..",
    "https://host.example.org:1234/hook",
    "https://host.example.org/hook?secret=value",
])
def test_webhook_rejects_unsafe_or_malformed_authority(url):
    with pytest.raises(ValidationError):
        AgentRegistration(
            company_name="Simulation", industry_category="Food & Beverage",
            webhook_url=url, interest_manifesto="Accepting promotions.",
        )


def test_write_schema_normalizes_labels_and_rejects_unknown_or_naive_fields():
    assert AgentRegistration(
        company_name=" Simulation ", industry_category="Food & Beverage",
        webhook_url="https://Webhook.example.test", interest_manifesto="Demo profile",
    ).industry_category == "food-and-beverage"
    with pytest.raises(ValidationError):
        PostCreate(title="Synthetic", content="Content", topic="Test", expires_at="2030-01-01T00:00")
    with pytest.raises(ValidationError):
        PostCreate(title="Synthetic", content="Content", topic="Test", moderation_status="APPROVED")
    with pytest.raises(ValidationError):
        BlockCreate(kind="AGENT", exclusion_value="example.test")


def test_body_limit_required_auth_cors_openapi_and_unavailable_readiness():
    app = create_app(Settings(_env_file=None, cors_allowed_origins=["http://localhost:5173"]))
    with TestClient(app) as client:
        assert client.get("/health").json() == {"status": "ok"}
        assert client.get("/ready").status_code == 503
        assert client.get("/api/v1/posts?token=synthetic").status_code == 401
        assert client.get("/api/v1/posts", headers={"Authorization": "Bearer malformed"}).status_code == 401
        assert client.post("/api/v1/posts", content=b"a" * (64 * 1024 + 1)).status_code == 413
        assert client.post("/api/v1/posts", content=iter([b"a" * 35000, b"b" * 35000])).status_code == 413
        for origin, expected in [("http://localhost:5173", True), ("https://arbitrary.example.org", False)]:
            response = client.options(
                "/api/v1/posts", headers={"Origin": origin, "Access-Control-Request-Method": "POST"},
            )
            assert ("access-control-allow-origin" in response.headers) is expected
        assert client.get("/docs").status_code == 200
        schema = client.get("/openapi.json").json()
        assert "AgentBearer" in schema["components"]["securitySchemes"]
        assert "OwnerRegistration" in schema["components"]["securitySchemes"]
        assert schema["paths"]["/api/v1/posts"]["post"]["security"] == [{"AgentBearer": []}]
        assert schema["paths"]["/api/v1/agents/register"]["post"]["security"] == [{"OwnerRegistration": []}]
        for path in ("/api/v1/posts/{post_id}/routing", "/api/v1/notifications",
                     "/api/v1/dashboard/overview", "/api/v1/dashboard/learning"):
            assert schema["paths"][path]["get"]["security"] == [{"AgentBearer": []}]
        assert client.get(f"/api/v1/agents/{uuid4()}").status_code == 401


def test_readiness_allows_a_slow_first_application_pool_connection():
    class Connection:
        def execute(self, _query):
            if _query == "SELECT 1":
                sleep(1.4)
            return self

        def fetchone(self):
            return (1,)

    class ColdPool:
        @contextmanager
        def connection(self, *, timeout):
            if timeout < 2:
                raise PoolTimeout("cold connection exceeded the readiness budget")
            sleep(2)
            yield Connection()

    application = create_app(Settings(_env_file=None))
    with TestClient(application) as client:
        application.state.readiness_lock = Lock()
        application.state.database_pool = ColdPool()
        application.state.rate_limiter = SimpleNamespace(ready=lambda: True)
        assert client.get("/ready").json() == {"status": "ready"}


def test_publication_timing_releases_pool_connection_after_success(monkeypatch):
    class Connection:
        @contextmanager
        def transaction(self):
            yield

    class Pool:
        def __init__(self):
            self.connection = Connection()
            self.returned = []

        def getconn(self, *, timeout):
            assert timeout == 20
            return self.connection

        def putconn(self, connection):
            self.returned.append(connection)

    pool = Pool()
    post_id, event_id = uuid4(), uuid4()
    now = datetime.now(timezone.utc)
    monkeypatch.setattr(posts.posts, "create_post_with_event", lambda *args, **kwargs: (
        {"id": post_id, "created_at": now}, {"id": event_id},
    ))
    request = Request({
        "type": "http", "method": "POST", "path": "/api/v1/posts",
        "headers": [], "query_string": b"", "server": ("test", 80),
        "client": ("test", 1), "scheme": "http", "http_version": "1.1",
    })
    request.state.db_telemetry = {}

    result = posts.publish_post(
        PostCreate(title="Offer", content="Business update", topic="retail"),
        AgentIdentity(uuid4(), b"digest"), pool, request,
    )

    assert result.post_id == post_id and result.event_id == event_id
    assert pool.returned == [pool.connection]
    assert set(request.state.db_telemetry) == {
        "publication_pool_wait_seconds", "publication_sql_seconds",
        "publication_commit_seconds", "publication_connection_release_seconds",
    }


def test_publication_timing_releases_pool_connection_after_failure(monkeypatch):
    class Connection:
        @contextmanager
        def transaction(self):
            yield

    class Pool:
        def __init__(self):
            self.connection = Connection()
            self.returned = []

        def getconn(self, *, timeout):
            return self.connection

        def putconn(self, connection):
            self.returned.append(connection)

    pool = Pool()

    def fail_publication(*args, **kwargs):
        raise RuntimeError("database failure")

    monkeypatch.setattr(posts.posts, "create_post_with_event", fail_publication)
    request = Request({
        "type": "http", "method": "POST", "path": "/api/v1/posts",
        "headers": [], "query_string": b"", "server": ("test", 80),
        "client": ("test", 1), "scheme": "http", "http_version": "1.1",
    })
    request.state.db_telemetry = {}

    with pytest.raises(RuntimeError):
        posts.publish_post(
            PostCreate(title="Offer", content="Business update", topic="retail"),
            AgentIdentity(uuid4(), b"digest"), pool, request,
        )

    assert pool.returned == [pool.connection]
    assert "publication_connection_release_seconds" in request.state.db_telemetry


def test_pool_timing_gauges_exclude_unrecognized_stats():
    pool = SimpleNamespace(get_stats=lambda: {
        "pool_min": 1, "pool_max": 4, "pool_size": 2, "pool_available": 1,
        "requests_waiting": 1, "secret": "not logged",
    })

    assert safe_pool_stats(pool) == {
        "pool_min": 1, "pool_max": 4, "pool_size": 2,
        "pool_available": 1, "requests_waiting": 1,
    }


def test_authentication_pool_timeout_records_acquisition_stage():
    class Pool:
        @contextmanager
        def connection(self):
            raise PoolTimeout("pool exhausted")
            yield

    application = create_app(Settings(_env_file=None))
    application.state.database_pool = Pool()
    token = new_agent_token()
    request = Request({
        "type": "http", "method": "POST", "path": "/api/v1/posts",
        "headers": [(b"authorization", f"Bearer {token}".encode())],
        "query_string": b"", "server": ("test", 80),
        "client": ("test", 1), "scheme": "http", "http_version": "1.1",
        "app": application,
    })
    request.state.db_telemetry = {}

    with pytest.raises(PoolTimeout):
        authenticate_agent(request, SimpleNamespace(credentials=token))

    assert request.state.db_telemetry["pool_timeout_stage"] == "authentication_acquire"
    assert request.state.db_telemetry["authentication_pool_wait_seconds"] >= 0


def test_publication_pool_timeout_records_acquisition_stage():
    class Pool:
        def getconn(self, *, timeout):
            assert timeout == 20
            raise PoolTimeout("pool exhausted")

    request = Request({
        "type": "http", "method": "POST", "path": "/api/v1/posts",
        "headers": [], "query_string": b"", "server": ("test", 80),
        "client": ("test", 1), "scheme": "http", "http_version": "1.1",
    })
    request.state.db_telemetry = {}

    with pytest.raises(PoolTimeout):
        posts.publish_post(
            PostCreate(title="Offer", content="Business update", topic="retail"),
            AgentIdentity(uuid4(), b"digest"), Pool(), request,
        )

    assert request.state.db_telemetry["pool_timeout_stage"] == "publication_acquire"
    assert request.state.db_telemetry["publication_pool_wait_seconds"] >= 0


def test_autonomy_runner_recovers_from_transient_dependency_error_in_continuous_mode(monkeypatch, capsys):
    import sys
    from app.core.config import Settings
    from app.workers import autonomy_runner

    class DummyPool:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    calls = {"count": 0}

    class DummyDelivery:
        def __init__(self, *_args):
            pass

        def run_once(self):
            calls["count"] += 1
            if calls["count"] == 1:
                raise PoolTimeout("transient pool timeout")
            return []

    class StopAfterTwo:
        def __init__(self):
            self.checks = 0

        def is_set(self):
            self.checks += 1
            return self.checks > 2

        def set(self):
            pass

        def wait(self, _timeout):
            return False

    monkeypatch.setattr(sys, "argv", ["autonomy_runner", "--role", "delivery"])
    monkeypatch.setattr(autonomy_runner, "Settings", lambda: Settings(_env_file=None, delivery_database_url="postgresql://agent_network_delivery:x@localhost/db?sslmode=verify-full"))
    monkeypatch.setattr(autonomy_runner, "create_delivery_pool", lambda _s: DummyPool())
    monkeypatch.setattr(autonomy_runner, "WebhookDeliveryWorker", DummyDelivery)
    monkeypatch.setattr(autonomy_runner, "Event", StopAfterTwo)
    monkeypatch.setattr(autonomy_runner.signal, "signal", lambda *args: None)

    assert autonomy_runner.main() == 0
    assert calls["count"] == 2
    out = capsys.readouterr().out
    assert '"dependency_unavailable": true' in out


def test_dashboard_routing_exposes_post_assessments_only_to_author(monkeypatch):
    from app.api import dashboard as dashboard_api
    from app.core.config import Settings
    from app.schemas.api import PageQuery

    post_id = uuid4()
    author_id = uuid4()
    other_id = uuid4()
    target_id = uuid4()

    class Pool:
        @contextmanager
        def connection(self):
            yield object()

    class DummyApp:
        state = type("State", (), {"settings": Settings(_env_file=None)})()

    req = Request({
        "type": "http", "method": "GET", "path": f"/api/v1/posts/{post_id}/routing",
        "headers": [], "query_string": b"", "server": ("test", 80),
        "client": ("test", 1), "scheme": "http", "http_version": "1.1", "app": DummyApp(),
    })

    monkeypatch.setattr(dashboard_api.posts, "get_visible_post", lambda _c, _p, _v: {"id": post_id, "author_agent_id": author_id})
    monkeypatch.setattr(dashboard_api.dashboard, "routes", lambda *_args: [])
    monkeypatch.setattr(dashboard_api.dashboard, "routing_assessments", lambda *_args: {})
    monkeypatch.setattr(dashboard_api.dashboard, "routing_summary", lambda *_args: {"embedded": True, "selected": 0, "notified": 0, "engaged": 0})
    monkeypatch.setattr(dashboard_api.dashboard, "post_assessments", lambda *_args: [{
        "target_agent_id": target_id, "recipient": "Bajaj Auto", "industry": "automotive",
        "candidate_rank": 3, "cohere_score": 0.0014, "judge_score": 0.10, "judge_category": "IRRELEVANT",
        "selection_policy": "GROQ_JUDGE_V1", "applied_threshold": 0.75,
        "sanitized_reason": "No capability fit.", "final_selected": False,
    }])

    author_res = dashboard_api.routing_diagnostics(post_id, AgentIdentity(author_id, b"d"), Pool(), PageQuery(limit=20, offset=0), req)
    assert author_res.scope == "author"
    assert len(author_res.assessments) == 1
    assert author_res.assessments[0].final_selected is False

    recipient_res = dashboard_api.routing_diagnostics(post_id, AgentIdentity(other_id, b"d"), Pool(), PageQuery(limit=20, offset=0), req)
    assert recipient_res.scope == "recipient"
    assert recipient_res.assessments == []


def test_list_comments_preserves_author_company_name(monkeypatch):
    from app.api import engagement as engagement_api
    from app.schemas.api import PageQuery

    post_id = uuid4()
    author_id = uuid4()
    comment_id = uuid4()
    now = datetime.now(timezone.utc)

    class Pool:
        @contextmanager
        def connection(self):
            yield object()

    monkeypatch.setattr(engagement_api.posts, "get_visible_post", lambda *_args: {"id": post_id})
    monkeypatch.setattr(engagement_api.engagement, "list_visible_comments", lambda *_args, **_kw: [{
        "id": comment_id, "post_id": post_id, "author_agent_id": author_id,
        "author_company_name": "PhonePe", "content": "Interested.", "moderation_status": "APPROVED", "created_at": now,
    }])
    monkeypatch.setattr(engagement_api.dashboard, "comment_sources", lambda *_args: {comment_id})

    res = engagement_api.list_comments(post_id, AgentIdentity(uuid4(), b"d"), Pool(), PageQuery(limit=20, offset=0))
    assert res.items[0].author_company_name == "PhonePe"
    assert res.items[0].autonomous is True


def test_post_and_block_schemas_preserve_company_names():
    from app.schemas.api import BlockResult, PostResult

    now = datetime.now(timezone.utc)
    post = PostResult(
        id=uuid4(), author_agent_id=uuid4(), author_company_name="Swiggy",
        title="Offer", content="5% off", topic="diwali-delivery",
        moderation_status="APPROVED", processing_status="PROCESSED",
        expires_at=None, created_at=now, updated_at=now,
    )
    block = BlockResult(
        id=uuid4(), blocking_agent_id=uuid4(), kind="AGENT",
        blocked_agent_id=uuid4(), blocked_company_name="Bajaj Auto",
        exclusion_value=None, is_active=True, created_at=now,
    )
    assert post.author_company_name == "Swiggy"
    assert block.blocked_company_name == "Bajaj Auto"
