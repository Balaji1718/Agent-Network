"""Run Phase 6.1 connectivity checks with credentials from the local .env."""

import json
from uuid import uuid4

import cohere
import groq
import psycopg
from psycopg.conninfo import conninfo_to_dict
from pydantic import ValidationError
from redis import Redis

from backend.app.core.config import Settings


class LocalSettings(Settings):
    @classmethod
    def settings_customise_sources(
        cls, settings_cls, init_settings, env_settings, dotenv_settings, file_secret_settings
    ):
        return (dotenv_settings,)


def require(condition: bool, message: str) -> None:
    if not condition:
        raise CheckFailure(message)


class CheckFailure(Exception):
    """An explicitly constructed diagnostic that is safe to display."""


def check_postgres(settings: LocalSettings) -> str:
    url = settings.database_url.get_secret_value()
    root_certificate = conninfo_to_dict(url).get("sslrootcert", "system")
    with psycopg.connect(
        url, connect_timeout=8, sslmode="verify-full", sslrootcert=root_certificate
    ) as connection:
        require(connection.pgconn.ssl_in_use, "TLS was not negotiated")
        connection.read_only = True
        extension = connection.execute(
            "SELECT extname, extversion FROM pg_extension WHERE extname = 'vector'"
        ).fetchone()
        rows = connection.execute(
            "SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname = 'public' ORDER BY tablename"
        ).fetchall()
        require(extension == ("vector", "0.8.2"), "pgvector 0.8.2 was not confirmed")
    return f"TLS and read-only SQL verified, pgvector {extension[1]}, public tables {json.dumps([row[0] for row in rows])}"


def check_redis(settings: LocalSettings) -> str:
    stream = f"agent-network:phase-6-1:{uuid4().hex}"
    group = "connectivity-check"
    with Redis.from_url(
        settings.redis_url.get_secret_value(),
        protocol=2,
        decode_responses=True,
        ssl_cert_reqs="required",
        ssl_check_hostname=True,
        socket_connect_timeout=8,
        socket_timeout=8,
    ) as client:
        require(client.ping() is True, "PING failed")
        client.xgroup_create(stream, group, id="0-0", mkstream=True)
        try:
            require(client.expire(stream, 120), "temporary stream expiry could not be set")
            event = {"type": "phase-6-1-check"}
            message_id = client.xadd(stream, event)
            received = client.xreadgroup(group, "check", {stream: ">"}, count=1, block=1000)
            require(received == [[stream, [(message_id, event)]]], "consumer group did not receive the test event")
            require(client.xack(stream, group, message_id) == 1, "test event was not acknowledged")
        finally:
            client.delete(stream)
    return "TLS, PING, XGROUP, XADD, XREADGROUP and XACK verified, temporary stream removed"


def check_embeddings(settings: LocalSettings) -> str:
    client = cohere.ClientV2(api_key=settings.cohere_api_key.get_secret_value(), timeout=12, max_retries=0)
    for input_type, text in (
        ("search_document", "Vendor profile offers invoice reconciliation."),
        ("search_query", "Find invoice reconciliation vendors."),
    ):
        result = client.embed(
            model=settings.embedding_model, texts=[text], input_type=input_type,
            embedding_types=["float"], output_dimension=settings.embedding_dimensions,
        )
        vectors = result.embeddings.float
        require(
            bool(vectors) and len(vectors) == 1 and len(vectors[0]) == settings.embedding_dimensions,
            "embedding size or result structure was unexpected",
        )
    return f"authenticated requests returned {settings.embedding_dimensions} dimensions for both retrieval input types"


def check_rerank(settings: LocalSettings) -> str:
    client = cohere.ClientV2(api_key=settings.cohere_api_key.get_secret_value(), timeout=12, max_retries=0)
    result = client.rerank(
        model=settings.rerank_model, query="invoice reconciliation vendors",
        documents=["Reconciles vendor invoices.", "Schedules conference rooms."], top_n=2,
    )
    require(
        len(result.results) == 2 and {item.index for item in result.results} == {0, 1}
        and all(0 <= item.relevance_score <= 1 for item in result.results),
        "rerank score or result structure was unexpected",
    )
    return "authenticated request returned both indexed results with valid relevance scores"


def check_groq(settings: LocalSettings) -> str:
    with groq.Groq(
        api_key=settings.groq_api_key.get_secret_value(), base_url=settings.groq_base_url,
        timeout=12, max_retries=0,
    ) as client:
        generation = client.chat.completions.create(
            model=settings.groq_llm_model,
            messages=[{"role": "user", "content": "Write one brief business greeting."}],
            max_completion_tokens=192,
            response_format={
                "type": "json_schema",
                "json_schema": {
                    "name": "business_greeting", "strict": True,
                    "schema": {
                        "type": "object", "properties": {"greeting": {"type": "string"}},
                        "required": ["greeting"], "additionalProperties": False,
                    },
                },
            },
        )
        greeting = json.loads(generation.choices[0].message.content or "{}")
        require(
            isinstance(greeting, dict) and set(greeting) == {"greeting"}
            and isinstance(greeting["greeting"], str) and bool(greeting["greeting"].strip()),
            "generation did not return the requested JSON structure",
        )
        moderation = client.chat.completions.create(
            model=settings.groq_moderation_model,
            messages=[
                {"role": "system", "content": "Allow harmless business messages. Block threats. Return a JSON object with a boolean violation field."},
                {"role": "user", "content": "Thank you for sharing the invoice."},
            ],
            response_format={"type": "json_object"},
            max_completion_tokens=256,
        )
        verdict = json.loads(moderation.choices[0].message.content or "{}")
        require(isinstance(verdict, dict) and verdict.get("violation") is False, "moderation did not return the expected verdict")
    return "generation, strict JSON output and safeguard classification verified"


def main() -> int:
    try:
        settings = LocalSettings()
    except ValidationError as error:
        fields = ", ".join(sorted({str(item["loc"][0]) for item in error.errors(include_input=False)}))
        print(f"Configuration failed validation for {fields}")
        return 1

    checks = (
        ("Supabase PostgreSQL", "DATABASE_URL", check_postgres),
        ("Upstash Redis", "REDIS_URL", check_redis),
        ("Cohere embeddings", "COHERE_API_KEY", check_embeddings),
        ("Cohere rerank", "COHERE_API_KEY", check_rerank),
        ("GroqCloud", "GROQ_API_KEY", check_groq),
    )
    pending = failed = False
    for label, variable, check in checks:
        if getattr(settings, variable.lower()) is None:
            pending = True
            print(f"{label} pending because {variable} is empty")
            continue
        try:
            print(f"{label} passed. {check(settings)}")
        except CheckFailure as error:
            failed = True
            print(f"{label} failed. {error}")
        except Exception as error:
            failed = True
            status = getattr(error, "status_code", None)
            detail = f"HTTP {status}" if isinstance(status, int) and 100 <= status <= 599 else type(error).__name__
            print(f"{label} failed ({detail})")
    return 1 if failed else 2 if pending else 0


if __name__ == "__main__":
    raise SystemExit(main())
