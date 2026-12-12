from datetime import datetime, timezone
from time import perf_counter
from typing import Annotated
from uuid import UUID, uuid5

from fastapi import APIRouter, Header, Request
from psycopg.errors import UniqueViolation
from psycopg_pool import PoolTimeout

from ..repositories import posts
from ..schemas.api import Page, PostCreate, PostResult, PublicationResult
from .dependencies import Agent, Pagination, Pool, check_author, page_result
from .errors import APIError, conflict, missing_resource

router = APIRouter(prefix="/posts", tags=["posts"])
PUBLICATION_NAMESPACE = UUID("94ac37fe-da6a-4847-ae08-b228b366c715")
IdempotencyKey = Annotated[
    str | None, Header(alias="Idempotency-Key", min_length=1, max_length=128, pattern=r"^[!-~]+$"),
]


def publication_replay(row, body: PostCreate) -> PublicationResult:
    if any(row[field] != getattr(body, field) for field in ("title", "content", "topic", "expires_at")):
        raise conflict("This idempotency key is already bound to a different post.")
    return PublicationResult(post_id=row["id"], event_id=row["event_id"], created_at=row["created_at"])


@router.post("", status_code=202)
def publish_post(
    body: PostCreate,
    agent: Agent,
    pool: Pool,
    request: Request,
    idempotency_key: IdempotencyKey = None,
) -> PublicationResult:
    check_author(agent, body.author_agent_id)
    post_id = uuid5(PUBLICATION_NAMESPACE, f"{agent.id}:{idempotency_key}") if idempotency_key is not None else None
    waiting_started = perf_counter()
    try:
        connection = pool.getconn(timeout=getattr(pool, "timeout", 20))
    except PoolTimeout:
        telemetry = getattr(request.state, "db_telemetry", None)
        if telemetry is not None:
            telemetry["publication_pool_wait_seconds"] = perf_counter() - waiting_started
            telemetry["pool_timeout_stage"] = "publication_acquire"
        raise
    acquired = perf_counter()
    telemetry = getattr(request.state, "db_telemetry", None)
    if telemetry is not None:
        telemetry["publication_pool_wait_seconds"] = acquired - waiting_started
    transaction_finished = acquired
    try:
        sql_started = perf_counter()
        with connection.transaction():
            if post_id is not None:
                existing = posts.get_publication(connection, post_id, agent.id)
                if existing is not None:
                    result = publication_replay(existing, body)
                    post = event = None
                else:
                    result = None
            else:
                result = None
            if result is None:
                if body.expires_at is not None and body.expires_at <= datetime.now(timezone.utc):
                    raise APIError(422, "invalid_expiration", "A new post must expire in the future.")
                try:
                    post, event = posts.create_post_with_event(
                        connection, post_id=post_id, author_agent_id=agent.id, title=body.title,
                        content=body.content, topic=body.topic, expires_at=body.expires_at,
                    )
                except UniqueViolation as error:
                    if post_id is None or error.diag.constraint_name != "posts_pkey":
                        raise
                    # The repository rolled back its savepoint. Read the winning committed transaction.
                    existing = posts.get_publication(connection, post_id, agent.id)
                    if existing is None:
                        raise conflict("The publication identifier is already in use.") from None
                    result = publication_replay(existing, body)
                else:
                    result = PublicationResult(
                        post_id=post["id"], event_id=event["id"], created_at=post["created_at"],
                    )
            sql_finished = perf_counter()
        transaction_finished = perf_counter()
        if telemetry is not None:
            telemetry["publication_sql_seconds"] = sql_finished - sql_started
            telemetry["publication_commit_seconds"] = transaction_finished - sql_finished
    finally:
        pool.putconn(connection)
        released = perf_counter()
        if telemetry is not None:
            telemetry["publication_connection_release_seconds"] = max(0, released - transaction_finished)
    return result


@router.get("")
def list_posts(agent: Agent, pool: Pool, page: Pagination) -> Page[PostResult]:
    with pool.connection() as connection:
        rows = posts.list_visible_posts(connection, agent.id, limit=page.limit + 1, offset=page.offset)
    return page_result(rows, page, PostResult)


@router.get("/{post_id}")
def get_post(post_id: UUID, agent: Agent, pool: Pool) -> PostResult:
    with pool.connection() as connection:
        row = posts.get_visible_post(connection, post_id, agent.id)
    if row is None:
        raise missing_resource()
    return PostResult.model_validate(row)
