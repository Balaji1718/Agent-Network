from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import parse_qs, urlsplit

from pydantic import Field, SecretStr, ValidationInfo, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ENV_FILE = Path(__file__).resolve().parents[3] / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=PROJECT_ENV_FILE,
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        hide_input_in_errors=True,
    )

    app_name: Annotated[str, Field(min_length=1)] = "Agent-Network"
    app_env: Literal["development", "test", "production"] = "development"
    database_url: SecretStr | None = None
    app_database_url: SecretStr | None = None
    worker_database_url: SecretStr | None = None
    agent_registration_secret: SecretStr | None = None
    cors_allowed_origins: list[str] = Field(default_factory=list)
    rate_window_seconds: int = Field(default=60, ge=1, le=3600)
    registration_rate_limit: int = Field(default=5, ge=1, le=10000)
    read_rate_limit: int = Field(default=120, ge=1, le=10000)
    write_rate_limit: int = Field(default=40, ge=1, le=10000)
    publication_rate_limit: int = Field(default=10, ge=1, le=10000)
    embedding_rate_limit: int = Field(default=5, ge=1, le=10000)
    rerank_rate_limit: int = Field(default=4, ge=1, le=10000)
    moderation_rate_limit: int = Field(default=3, ge=1, le=10000)
    cohere_account_rate_limit: int = Field(default=900, ge=1, le=100000)
    cohere_account_window_seconds: int = Field(default=2592000, ge=1, le=2678400)
    routing_stream: str = Field(default="agent-network:routing:v1", pattern=r"^[a-zA-Z0-9:_-]{1,120}$")
    routing_group: str = Field(default="agent-network-routing", pattern=r"^[a-zA-Z0-9:_-]{1,80}$")
    worker_batch_size: int = Field(default=2, ge=1, le=10)
    worker_poll_seconds: float = Field(default=5, ge=0.5, le=60)
    worker_idle_max_seconds: float = Field(default=60, ge=5, le=300)
    outbox_lease_seconds: int = Field(default=60, ge=2, le=600)
    processing_lease_seconds: int = Field(default=120, ge=2, le=900)
    stream_recovery_idle_ms: int = Field(default=30000, ge=1000, le=600000)
    worker_max_attempts: int = Field(default=5, ge=1, le=20)
    worker_retry_base_seconds: float = Field(default=2, gt=0, le=300)
    worker_retry_max_seconds: float = Field(default=120, ge=1, le=3600)
    provider_timeout_seconds: float = Field(default=12, ge=1, le=30)
    dense_candidate_limit: int = Field(default=50, ge=1, le=200)
    lexical_candidate_limit: int = Field(default=50, ge=1, le=200)
    hybrid_candidate_budget: int = Field(default=50, ge=1, le=100)
    exact_search_limit: int = Field(default=100, ge=0, le=500)
    rrf_k: int = Field(default=60, ge=1, le=1000)
    rerank_threshold: float = Field(default=0.75, ge=0, le=1)
    max_routing_recipients: int = Field(default=5, ge=1, le=20)
    redis_url: SecretStr | None = None
    cohere_api_key: SecretStr | None = None
    groq_api_key: SecretStr | None = None
    webhook_signing_secret: SecretStr | None = None

    embedding_model: Literal["embed-v4.0"] = "embed-v4.0"
    embedding_dimensions: Annotated[int, Field(ge=1536, le=1536)] = 1536
    rerank_model: Literal["rerank-v5.0-fast"] = "rerank-v5.0-fast"
    groq_base_url: Literal["https://api.groq.com/openai/v1"] = (
        "https://api.groq.com/openai/v1"
    )
    groq_llm_model: Literal["openai/gpt-oss-20b"] = "openai/gpt-oss-20b"
    groq_moderation_model: Literal["openai/gpt-oss-safeguard-20b"] = (
        "openai/gpt-oss-safeguard-20b"
    )

    @field_validator("database_url")
    @classmethod
    def validate_database_url(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        url = urlsplit(value.get_secret_value())
        query = parse_qs(url.query, keep_blank_values=True)
        if url.scheme not in {"postgres", "postgresql"} or not url.hostname:
            raise ValueError("DATABASE_URL must be a PostgreSQL connection URL")
        if "sslmode" in query and query["sslmode"] != ["verify-full"]:
            raise ValueError("DATABASE_URL sslmode must be verify-full when specified")
        return value

    @field_validator("app_database_url", "worker_database_url")
    @classmethod
    def validate_restricted_database_url(cls, value: SecretStr | None, info: ValidationInfo) -> SecretStr | None:
        if value is None:
            return None
        url = urlsplit(value.get_secret_value())
        options = parse_qs(url.query, keep_blank_values=True)
        if (
            url.scheme not in {"postgres", "postgresql"}
            or not url.hostname
            or not url.username
            or url.username.split(".", 1)[0] != ("agent_network_app" if info.field_name == "app_database_url" else "agent_network_worker")
            or options.get("sslmode") != ["verify-full"]
        ):
            raise ValueError("Use the matching restricted role and sslmode=verify-full")
        return value

    @model_validator(mode="after")
    def validate_worker_intervals(self):
        if self.worker_idle_max_seconds < self.worker_poll_seconds or self.worker_retry_max_seconds < self.worker_retry_base_seconds:
            raise ValueError("Worker polling and retry caps must be at least their base intervals")
        return self

    @field_validator("redis_url")
    @classmethod
    def validate_redis_url(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        url = urlsplit(value.get_secret_value())
        if url.scheme != "rediss" or not url.hostname:
            raise ValueError("REDIS_URL must use the rediss TLS scheme")
        if any(key.startswith("ssl_") for key in parse_qs(url.query, keep_blank_values=True)):
            raise ValueError("REDIS_URL must leave TLS verification settings to the client")
        return value

    @field_validator("webhook_signing_secret")
    @classmethod
    def validate_signing_secret(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and len(value.get_secret_value()) < 32:
            raise ValueError("WEBHOOK_SIGNING_SECRET must have at least 32 characters")
        return value

    @field_validator("agent_registration_secret")
    @classmethod
    def validate_registration_secret(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and len(value.get_secret_value()) < 43:
            raise ValueError("AGENT_REGISTRATION_SECRET must have at least 43 characters")
        return value

    @field_validator("cors_allowed_origins")
    @classmethod
    def validate_cors_origins(cls, origins: list[str]) -> list[str]:
        for origin in origins:
            url = urlsplit(origin)
            supported_scheme = url.scheme == "https" or (
                url.scheme == "http" and url.hostname in {"localhost", "127.0.0.1", "::1"}
            )
            if (
                not supported_scheme or not url.hostname or url.username is not None or url.path
                or url.query or url.fragment or "*" in origin or origin != f"{url.scheme}://{url.netloc}"
            ):
                raise ValueError("CORS_ALLOWED_ORIGINS must contain explicit HTTPS or local HTTP origins")
        return origins
