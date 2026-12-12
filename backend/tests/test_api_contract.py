from contextlib import contextmanager
from threading import Lock
from time import sleep
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from psycopg_pool import PoolTimeout

from app.core.config import Settings
from app.main import create_app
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
