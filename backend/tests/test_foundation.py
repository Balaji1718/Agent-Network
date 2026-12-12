import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.config import Settings
from app.main import app


def test_health_endpoint():
    with TestClient(app) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("database_url", "postgresql://db.example.invalid/db?sslmode=require"),
        ("redis_url", "redis://redis.example.invalid"),
        ("redis_url", "rediss://redis.example.invalid?ssl_check_hostname=false"),
        ("embedding_dimensions", 1024),
        ("worker_database_url", "postgresql://agent_network_app.project@db.example.invalid/db?sslmode=verify-full"),
        ("worker_database_url", "postgresql://agent_network_worker.project@db.example.invalid/db?sslmode=require"),
    ],
)
def test_settings_reject_invalid_values_without_rendering_input(field, value):
    with pytest.raises(ValidationError) as error:
        Settings(_env_file=None, **{field: value})

    assert field in str(error.value)
    assert str(value) not in str(error.value)


def test_worker_poll_caps_must_cover_the_base_interval():
    with pytest.raises(ValidationError, match="Worker polling and retry caps"):
        Settings(_env_file=None, worker_poll_seconds=20, worker_idle_max_seconds=10)


def test_settings_accept_tls_urls_and_approved_dimensions():
    settings = Settings(
        _env_file=None,
        database_url="postgresql://db.example.invalid/db",
        worker_database_url="postgresql://agent_network_worker.project@db.example.invalid/db?sslmode=verify-full",
        redis_url="rediss://redis.example.invalid",
        embedding_dimensions=1536,
    )

    assert settings.embedding_dimensions == 1536
    assert settings.database_url is not None
    assert settings.worker_database_url is not None
    assert settings.redis_url is not None
