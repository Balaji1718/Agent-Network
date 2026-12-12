from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.config import Settings
from app.core.rate_limit import provider_delay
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
        ("delivery_database_url", "postgresql://agent_network_worker.project@db.example.invalid/db?sslmode=verify-full"),
        ("agent_runtime_database_url", "postgresql://agent_network_agent.project@db.example.invalid/db?sslmode=require"),
        ("learning_database_url", "postgresql://agent_network_worker.project@db.example.invalid/db?sslmode=verify-full"),
        ("trusted_platform_api_url", "http://api.example.invalid"),
        ("trusted_platform_api_url", "https://user@api.example.invalid"),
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


def test_simulation_mode_requires_a_nonproduction_environment_and_explicit_allowlist():
    with pytest.raises(ValidationError, match="explicit agent allowlist"):
        Settings(_env_file=None, simulation_mode=True)
    with pytest.raises(ValidationError, match="explicit agent allowlist"):
        Settings(_env_file=None, app_env="production", simulation_mode=True, simulation_agent_ids=[uuid4()])

    settings = Settings(
        _env_file=None, app_env="test", simulation_mode=True, simulation_agent_ids=[uuid4()],
    )
    assert settings.simulation_mode


def test_simulation_agent_allowlist_rejects_duplicate_ids():
    agent_id = uuid4()
    with pytest.raises(ValidationError, match="must not contain duplicates"):
        Settings(_env_file=None, simulation_agent_ids=[agent_id, agent_id])


def test_groq_generation_and_moderation_share_the_account_budget():
    settings = Settings(_env_file=None, generation_rate_limit=2, groq_account_rate_limit=7)
    calls = []

    class Limiter:
        def consume(self, bucket, subject, *, limit, window):
            calls.append((bucket, subject, limit, window))
            return 0

    assert provider_delay(Limiter(), settings, "generation") == 0
    assert calls == [
        ("generation", "groq", 2, settings.rate_window_seconds),
        ("groq_account", "groq", 7, settings.groq_account_window_seconds),
    ]


def test_settings_accept_tls_urls_and_approved_dimensions():
    settings = Settings(
        _env_file=None,
        database_url="postgresql://db.example.invalid/db",
        worker_database_url="postgresql://agent_network_worker.project@db.example.invalid/db?sslmode=verify-full",
        learning_database_url="postgresql://agent_network_learning.project@db.example.invalid/db?sslmode=verify-full",
        redis_url="rediss://redis.example.invalid",
        embedding_dimensions=1536,
    )

    assert settings.embedding_dimensions == 1536
    assert settings.database_url is not None
    assert settings.worker_database_url is not None
    assert settings.learning_database_url is not None
    assert settings.redis_url is not None
