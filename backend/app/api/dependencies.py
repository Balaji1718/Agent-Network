import math
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from time import perf_counter
from typing import Annotated
from uuid import UUID

import cohere
import httpx
from fastapi import Depends, Query, Request, Security
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer
from psycopg_pool import ConnectionPool, PoolTimeout
from redis.exceptions import RedisError

from ..core.config import Settings
from ..core.credentials import TOKEN_FORMAT, registration_matches, token_digest
from ..core.rate_limit import provider_delay
from ..repositories.agents import authenticate
from ..schemas.api import Page, PageQuery
from .errors import APIError, missing_resource, unauthorized, unavailable

agent_bearer = HTTPBearer(auto_error=False, scheme_name="AgentBearer")
registration_key = APIKeyHeader(name="X-Registration-Secret", auto_error=False, scheme_name="OwnerRegistration")


@dataclass(frozen=True)
class AgentIdentity:
    id: UUID
    digest: bytes


def get_pool(request: Request) -> ConnectionPool:
    pool = getattr(request.app.state, "database_pool", None)
    if pool is None:
        raise unavailable()
    return pool


def authenticate_agent(
    request: Request,
    credential: Annotated[HTTPAuthorizationCredentials | None, Security(agent_bearer)],
) -> AgentIdentity:
    if (
        credential is None or len(request.headers.getlist("authorization")) != 1
        or not TOKEN_FORMAT.fullmatch(credential.credentials)
    ):
        raise unauthorized()
    digest = token_digest(credential.credentials)
    pool = get_pool(request)
    waiting_started = perf_counter()
    telemetry = getattr(request.state, "db_telemetry", None)
    try:
        with pool.connection() as connection:
            acquired = perf_counter()
            if telemetry is not None:
                telemetry["authentication_pool_wait_seconds"] = acquired - waiting_started
            query_started = perf_counter()
            agent = authenticate(connection, digest)
            query_finished = perf_counter()
            if telemetry is not None:
                telemetry["authentication_sql_seconds"] = query_finished - query_started
    except PoolTimeout:
        if telemetry is not None:
            telemetry["authentication_pool_wait_seconds"] = perf_counter() - waiting_started
            telemetry["pool_timeout_stage"] = "authentication_acquire"
        raise
    released = perf_counter()
    if telemetry is not None:
        telemetry["authentication_connection_release_seconds"] = max(0, released - query_finished)
    if agent is None:
        raise unauthorized()
    route = request.scope.get("route")
    bucket = "read" if request.method == "GET" else (
        "publication" if getattr(route, "name", None) == "publish_post" else "write"
    )
    rate_started = perf_counter()
    enforce_rate_limit(request, bucket, str(agent["id"]))
    if telemetry is not None:
        telemetry["redis_rate_limit_seconds"] = perf_counter() - rate_started
    return AgentIdentity(agent["id"], digest)


def authorize_registration(
    request: Request, provided: Annotated[str | None, Security(registration_key)],
) -> None:
    configured = request.app.state.settings.agent_registration_secret
    if configured is None:
        raise unavailable()
    if (
        provided is None or len(request.headers.getlist("x-registration-secret")) != 1
        or not registration_matches(configured.get_secret_value(), provided)
    ):
        raise APIError(403, "registration_forbidden", "Owner registration authorization is required.")
    enforce_rate_limit(request, "registration", "owner")


def enforce_rate_limit(request: Request, bucket: str, subject: str) -> None:
    limiter = getattr(request.app.state, "rate_limiter", None)
    if limiter is None:
        raise unavailable()
    settings = request.app.state.settings
    limit = getattr(settings, f"{bucket}_rate_limit")
    try:
        retry_in = (
            provider_delay(limiter, settings, bucket) if bucket == "embedding"
            else limiter.consume(bucket, subject, limit=limit, window=settings.rate_window_seconds)
        )
    except RedisError:
        raise unavailable() from None
    if retry_in:
        raise APIError(
            429, "rate_limit_exceeded", "Request limit exceeded. Retry after the current window.",
            headers={"Retry-After": str(retry_in)},
        )


def require_owner(agent: AgentIdentity, requested_agent_id: UUID) -> None:
    if requested_agent_id != agent.id:
        raise missing_resource()


def check_author(agent: AgentIdentity, claimed_author: UUID | None) -> None:
    if claimed_author is not None and claimed_author != agent.id:
        raise APIError(403, "author_mismatch", "The requested author must match the authenticated agent.")


def embed_manifesto(settings: Settings, text: str) -> list[float]:
    if settings.cohere_api_key is None:
        raise unavailable()
    try:
        with httpx.Client(follow_redirects=False, timeout=10) as transport:
            client = cohere.ClientV2(
                api_key=settings.cohere_api_key.get_secret_value(), base_url="https://api.cohere.com",
                timeout=10, max_retries=0, httpx_client=transport,
            )
            result = client.embed(
                model=settings.embedding_model, texts=[text], input_type="search_document",
                output_dimension=settings.embedding_dimensions, embedding_types=["float"],
            )
        vectors = result.embeddings.float
        if vectors is not None and len(vectors) == 1:
            vector = vectors[0]
            if len(vector) == settings.embedding_dimensions and any(vector) and all(
                math.isfinite(value) and abs(value) <= 3.4028235e38 for value in vector
            ):
                return vector
    except Exception:
        # SDK errors can contain provider response bodies or the request.
        raise unavailable() from None
    raise unavailable()


def get_embedder(request: Request) -> Callable[[str], list[float]]:
    return partial(embed_manifesto, request.app.state.settings)


def page_result(rows, query: PageQuery, model):
    return Page(
        items=[model.model_validate(row) for row in rows[:query.limit]],
        next_offset=query.offset + query.limit
        if len(rows) > query.limit and query.offset + query.limit <= 10000 else None,
    )


Agent = Annotated[AgentIdentity, Depends(authenticate_agent)]
Pool = Annotated[ConnectionPool, Depends(get_pool)]
Embedder = Annotated[Callable[[str], list[float]], Depends(get_embedder)]
Pagination = Annotated[PageQuery, Query()]
