from uuid import UUID

from fastapi import APIRouter, Request

from ..repositories import dashboard, posts
from ..schemas.api import Page
from ..schemas.dashboard import DashboardLearning, DashboardOverview, DashboardRoute, DashboardRouting
from .dependencies import Agent, Pagination, Pool, page_result
from .errors import missing_resource

router = APIRouter(tags=['dashboard'])


@router.get('/posts/{post_id}/routing')
def routing_diagnostics(post_id: UUID, agent: Agent, pool: Pool, page: Pagination, request: Request) -> DashboardRouting:
    with pool.connection() as connection:
        post = posts.get_visible_post(connection, post_id, agent.id)
        if post is None:
            raise missing_resource()
        author = post['author_agent_id'] == agent.id
        rows = dashboard.routes(connection, agent.digest, post_id, page.limit + 1, page.offset)
        assessments = dashboard.routing_assessments(connection, agent.digest, [row['id'] for row in rows])
        all_assessments = dashboard.post_assessments(connection, agent.digest, post_id) if author else []
        summary = dashboard.routing_summary(connection, post_id, agent.id, author)
    if summary is None:
        raise missing_resource()
    settings = request.app.state.settings
    for row in rows:
        row.update(assessments.get(row['id'], {}))
    result = page_result(rows, page, DashboardRoute)
    return DashboardRouting(
        items=result.items, next_offset=result.next_offset, scope='author' if author else 'recipient', **summary,
        threshold=settings.rerank_threshold, dense_limit=settings.dense_candidate_limit,
        lexical_limit=settings.lexical_candidate_limit, adaptive_limit=settings.adaptive_candidate_limit,
        hybrid_budget=settings.hybrid_candidate_budget, recipient_limit=settings.max_routing_recipients,
        rrf_k=settings.rrf_k, adaptive_enabled=settings.adaptive_routing_enabled,
        adaptive_cap=settings.learning_max_adaptive_contribution,
        relevance_judge_mode=settings.relevance_judge_mode,
        relevance_judge_threshold=settings.relevance_judge_threshold,
        assessments=all_assessments,
    )


@router.get('/notifications')
def notifications(agent: Agent, pool: Pool, page: Pagination) -> Page[DashboardRoute]:
    with pool.connection() as connection:
        rows = dashboard.routes(connection, agent.digest, None, page.limit + 1, page.offset)
        assessments = dashboard.routing_assessments(connection, agent.digest, [row['id'] for row in rows])
    for row in rows:
        row.update(assessments.get(row['id'], {}))
    return page_result(rows, page, DashboardRoute)


@router.get('/dashboard/overview')
def overview(agent: Agent, pool: Pool) -> DashboardOverview:
    with pool.connection() as connection:
        summary = dashboard.overview(connection, agent.digest)
    if summary is None:
        raise missing_resource()
    return DashboardOverview.model_validate(summary)


@router.get('/dashboard/learning')
def learning(agent: Agent, pool: Pool, request: Request) -> DashboardLearning:
    with pool.connection() as connection:
        summary = dashboard.learning(connection, agent.digest)
    if summary is None:
        raise missing_resource()
    return DashboardLearning(adaptive_enabled=request.app.state.settings.adaptive_routing_enabled, **summary)
