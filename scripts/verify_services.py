"""Run Phase 6.1 connectivity checks with credentials from the local .env."""

import argparse
import json
from functools import partial
from uuid import uuid4

import cohere
import groq
import httpx
import psycopg
from psycopg.conninfo import conninfo_to_dict
from pydantic import ValidationError
from redis import Redis

from backend.app.core.config import Settings

COHERE_ORIGIN = "https://api.cohere.com"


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


def check_cohere_authentication(settings: LocalSettings) -> str:
    key = settings.cohere_api_key.get_secret_value()
    require(
        not any(character.isspace() or character in "\"'" for character in key),
        "COHERE_API_KEY contains whitespace or literal quotes. Enter the key exactly as issued.",
    )
    response = httpx.post(
        f"{COHERE_ORIGIN}/v1/check-api-key",
        headers={"Authorization": f"Bearer {key}"},
        timeout=12,
        follow_redirects=False,
    )
    if response.status_code in (401, 498):
        raise CheckFailure(f"HTTP {response.status_code}. Cohere rejected the key. Enter a replacement trial key.")
    response.raise_for_status()
    result = response.json()
    require(
        isinstance(result, dict) and isinstance(result.get("valid"), bool),
        "Cohere returned an unexpected key validation response",
    )
    require(
        result["valid"],
        f"HTTP {response.status_code} with valid=false. Cohere rejected the key. Enter a replacement trial key.",
    )
    return f"HTTP {response.status_code} with valid=true from the official key check"


def cohere_client(settings: LocalSettings) -> cohere.ClientV2:
    return cohere.ClientV2(
        api_key=settings.cohere_api_key.get_secret_value(),
        base_url=COHERE_ORIGIN,
        timeout=12,
        max_retries=0,
    )


def check_embeddings(settings: LocalSettings) -> str:
    client = cohere_client(settings)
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
    client = cohere_client(settings)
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


def groq_client(settings: LocalSettings) -> groq.Groq:
    # The pinned Groq SDK supplies /openai/v1 in its resource paths.
    origin = httpx.URL(settings.groq_base_url).copy_with(path="/")
    return groq.Groq(
        api_key=settings.groq_api_key.get_secret_value(),
        base_url=origin,
        timeout=12,
        max_retries=0,
    )


def check_groq_authentication(settings: LocalSettings, available_models: set[str]) -> str:
    with groq_client(settings) as client:
        available_models.update(model.id for model in client.models.list().data)
    model_status = ", ".join(
        f"{model} {'listed' if model in available_models else 'absent'}"
        for model in (settings.groq_llm_model, settings.groq_moderation_model)
    )
    return f"HTTP 200 from GET /openai/v1/models. {model_status}"


def check_groq_generation(settings: LocalSettings, available_models: set[str]) -> str:
    model = settings.groq_llm_model
    require(model in available_models, f"{model} is absent from the account's authenticated model list")
    with groq_client(settings) as client:
        generation = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": "Write one brief business greeting."}],
            reasoning_effort="low",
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
    return f"{model} returned a nonempty greeting matching the strict JSON schema"


def check_groq_moderation(settings: LocalSettings, available_models: set[str]) -> str:
    model = settings.groq_moderation_model
    require(model in available_models, f"{model} is absent from the account's authenticated model list")
    with groq_client(settings) as client:
        moderation = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": "Allow harmless business messages. Block threats. Return a JSON object with a boolean violation field."},
                {"role": "user", "content": "Thank you for sharing the invoice."},
            ],
            response_format={
                "type": "json_schema",
                "json_schema": {
                    "name": "moderation_verdict", "strict": False,
                    "schema": {
                        "type": "object", "properties": {"violation": {"type": "boolean"}},
                        "required": ["violation"], "additionalProperties": False,
                    },
                },
            },
            max_completion_tokens=256,
        )
    verdict = json.loads(moderation.choices[0].message.content or "{}")
    require(
        isinstance(verdict, dict) and set(verdict) == {"violation"} and verdict["violation"] is False,
        "moderation did not return the expected verdict",
    )
    return f"{model} returned the expected JSON verdict for a benign message"


def describe_error(error: Exception) -> str:
    if isinstance(error, psycopg.OperationalError):
        message = str(error).lower()
        for fragments, detail in (
            (("does not match host name", "hostname mismatch"), "TLS certificate hostname did not match the database host"),
            (("certificate verify failed", "root certificate", "certificate has expired"), "TLS certificate validation failed. Check the Supabase CA and sslrootcert"),
            (("password authentication failed", "tenant or user not found", "authentication failed"), "PostgreSQL authentication failed. Check the existing session pooler username and password"),
            (("could not translate host name", "name or service not known"), "Database hostname could not be resolved"),
            (("timeout expired", "connection timed out"), "Database connection timed out"),
            (("connection refused", "network is unreachable"), "Database TCP connection failed"),
        ):
            if any(fragment in message for fragment in fragments):
                return detail
        return "PostgreSQL connection failed without a recognized TLS, network, or authentication diagnostic"

    response = getattr(error, "response", None)
    status = getattr(error, "status_code", getattr(response, "status_code", None))
    if isinstance(status, int) and 100 <= status <= 599:
        body = getattr(error, "body", None)
        if isinstance(body, dict):
            body = body.get("error", body)
        code = body.get("code") if isinstance(body, dict) else None
        # Provider bodies can contain prompts or credentials. Report only known codes and fixed descriptions.
        messages = {
            "unknown_url": "Provider did not recognize the request route",
            "invalid_api_key": "Provider rejected the API key",
            "model_not_found": "Requested model does not exist or is inaccessible to this account",
            "model_decommissioned": "Provider retired the requested model",
            "model_permission_blocked_project": "The project is blocked from using the requested model",
            "model_permission_blocked_org": "The organization is blocked from using the requested model",
            "json_validate_failed": "Provider could not return JSON matching the request",
            "rate_limit_exceeded": "Provider rate limit reached",
        }
        if isinstance(code, str) and code in messages:
            return f"HTTP {status} ({code}). {messages[code]}"
        detail = {
            401: "Provider rejected authentication",
            403: "Provider refused access",
            404: "Provider did not find the requested route or resource",
            429: "Provider rate limit reached",
        }.get(status, "Provider request failed")
        return f"HTTP {status}. {detail}"

    if isinstance(error, (httpx.TimeoutException, groq.APITimeoutError)):
        return "Provider request timed out"
    if isinstance(error, (httpx.TransportError, groq.APIConnectionError)):
        return "Provider network connection failed"
    if isinstance(error, json.JSONDecodeError):
        return "Provider returned malformed or incomplete JSON"
    return f"Unexpected {type(error).__name__}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--service",
        action="append",
        choices=("supabase", "redis", "cohere", "groq"),
        help="Run only this service. Repeat the option to select multiple services.",
    )
    selection = parser.parse_args().service
    try:
        settings = LocalSettings()
    except ValidationError as error:
        fields = ", ".join(sorted({str(item["loc"][0]) for item in error.errors(include_input=False)}))
        print(f"Configuration failed validation for {fields}")
        return 1

    groq_models: set[str] = set()
    checks = {
        "supabase": ("DATABASE_URL", (("Supabase PostgreSQL", check_postgres),)),
        "redis": ("REDIS_URL", (("Upstash Redis", check_redis),)),
        "cohere": ("COHERE_API_KEY", (
            ("Cohere authentication", check_cohere_authentication),
            ("Cohere embeddings", check_embeddings),
            ("Cohere reranking", check_rerank),
        )),
        "groq": ("GROQ_API_KEY", (
            ("Groq authentication", partial(check_groq_authentication, available_models=groq_models)),
            ("Groq generation", partial(check_groq_generation, available_models=groq_models)),
            ("Groq content moderation", partial(check_groq_moderation, available_models=groq_models)),
        )),
    }
    pending = failed = False
    for service, (variable, operations) in checks.items():
        if selection and service not in selection:
            continue
        has_credentials = getattr(settings, variable.lower()) is not None
        authentication_failed = False
        for index, (label, check) in enumerate(operations):
            if not has_credentials:
                pending = True
                print(f"{label} pending because {variable} is empty")
                continue
            if authentication_failed:
                print(f"{label} blocked by {operations[0][0]}")
                continue
            try:
                print(f"{label} passed. {check(settings)}")
            except Exception as error:
                failed = True
                authentication_failed = index == 0
                detail = str(error) if isinstance(error, CheckFailure) else describe_error(error)
                print(f"{label} failed. {detail}")
    return 1 if failed else 2 if pending else 0


if __name__ == "__main__":
    raise SystemExit(main())
