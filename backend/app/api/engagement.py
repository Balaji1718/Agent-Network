from uuid import UUID

from fastapi import APIRouter
from psycopg.errors import UniqueViolation

from ..repositories import dashboard, engagement, posts
from ..schemas.api import CommentCreate, CommentResult, FeedbackCreate, FeedbackResult, Page
from .dependencies import Agent, Pagination, Pool, check_author, page_result
from .errors import APIError, conflict, missing_resource

router = APIRouter(tags=["engagement"])


@router.post("/posts/{post_id}/comments", status_code=201)
def create_comment(post_id: UUID, body: CommentCreate, agent: Agent, pool: Pool) -> CommentResult:
    check_author(agent, body.author_agent_id)
    with pool.connection() as connection:
        if engagement.lock_comment_route(connection, post_id, agent.id) is None:
            raise missing_resource()
        try:
            row = engagement.persist_comment(
                connection, post_id=post_id, author_agent_id=agent.id,
                source_event_id=body.source_event_id, content=body.content,
            )
        except ValueError:
            raise conflict("This comment event is already bound to a different request.") from None
    return CommentResult.model_validate(row)


@router.get("/posts/{post_id}/comments")
def list_comments(post_id: UUID, agent: Agent, pool: Pool, page: Pagination) -> Page[CommentResult]:
    with pool.connection() as connection:
        if posts.get_visible_post(connection, post_id, agent.id) is None:
            raise missing_resource()
        rows = engagement.list_visible_comments(connection, post_id, agent.id, limit=page.limit + 1, offset=page.offset)
        generated = dashboard.comment_sources(connection, agent.digest, post_id, [row['id'] for row in rows[:page.limit]])
    for row in rows:
        row['autonomous'] = row['id'] in generated
    return page_result(rows, page, CommentResult)


@router.post("/feedback", status_code=201)
def submit_feedback(body: FeedbackCreate, agent: Agent, pool: Pool) -> FeedbackResult:
    with pool.connection() as connection:
        route = engagement.lock_feedback_route(connection, body.routing_log_id, agent.id)
        if route is None:
            raise missing_resource()
        existing = engagement.find_feedback(connection, body.event_id)
        if existing is not None:
            if any(existing[field] != getattr(body, field) for field in ("routing_log_id", "kind", "comment_id")):
                raise conflict("This feedback event is already bound to a different request.")
            return FeedbackResult.model_validate(existing)
        status = route["status"]
        if status != "NOTIFIED" and not (status == "ENGAGED" and body.kind == "COMMENTED"):
            raise conflict("The notification already has an incompatible or final feedback outcome.")
        if body.kind == "COMMENTED" and not engagement.approved_comment(
            connection, comment_id=body.comment_id, post_id=route["post_id"], author=agent.id,
        ):
            raise APIError(422, "invalid_comment", "Feedback requires an approved comment by you on the routed post.")
        next_status = "IGNORED" if body.kind in ("REJECTED", "IGNORED") else "ENGAGED"
        try:
            row = engagement.record_feedback(connection, **body.model_dump())
        except (ValueError, UniqueViolation):
            raise conflict("This feedback event or linked comment is already in use.") from None
        if status != next_status and not engagement.set_routing_status(
            connection, routing_id=route["id"], expected_status=status, status=next_status,
        ):
            raise conflict("The notification changed while the feedback was prepared.")
    return FeedbackResult.model_validate(row)
