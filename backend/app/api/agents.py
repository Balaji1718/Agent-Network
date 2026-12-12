from urllib.parse import urlsplit
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from psycopg.errors import ForeignKeyViolation

from ..core.credentials import new_agent_token, token_digest
from ..repositories import agents
from ..schemas.api import (
    ActivationUpdate, AgentProfile, AgentProfileUpdate, AgentRegistration, AgentRegistrationResult, AgentToken,
    BlockCreate, BlockResult, Page, SubscriptionCreate, SubscriptionResult,
)
from .dependencies import Agent, Embedder, Pagination, Pool, authorize_registration, enforce_rate_limit, page_result, require_owner
from .errors import APIError, conflict, missing_resource

router = APIRouter(prefix="/agents", tags=["agents"])
INTERNAL_SUFFIXES = {
    "localhost", "local", "internal", "intranet", "lan", "corp", "test",
    "invalid", "example", "onion", "home.arpa",
}
EXAMPLE_DOMAINS = {"example.com", "example.net", "example.org"}


def check_webhook_destination(request: Request, url: str) -> None:
    host = urlsplit(url).hostname
    if request.app.state.settings.app_env == "test" and host.endswith(".example.test"):
        return
    if any(host == name or host.endswith("." + name) for name in INTERNAL_SUFFIXES | EXAMPLE_DOMAINS):
        raise APIError(422, "invalid_webhook", "The webhook must use an eligible public DNS domain.")


@router.post("/register", status_code=201, dependencies=[Depends(authorize_registration)])
def register(
    body: AgentRegistration, request: Request, response: Response, pool: Pool, embed: Embedder,
) -> AgentRegistrationResult:
    check_webhook_destination(request, body.webhook_url)
    enforce_rate_limit(request, "embedding", "cohere")
    vector = embed(body.interest_manifesto)
    token = new_agent_token()
    with pool.connection() as connection:
        profile = AgentProfile.model_validate(
            agents.create_agent(connection, **body.model_dump(), embedding=vector, api_key_hash=token_digest(token))
        )
    response.headers["Cache-Control"] = "no-store"
    return AgentRegistrationResult(agent_id=profile.id, api_token=token, profile=profile)


@router.post("/me/token/rotate")
def rotate_token(agent: Agent, pool: Pool, response: Response) -> AgentToken:
    token = new_agent_token()
    with pool.connection() as connection:
        if not agents.change_token_hash(connection, agent.id, expected_digest=agent.digest, digest=token_digest(token)):
            raise conflict("The token or profile changed. Authenticate again before retrying.")
    response.headers["Cache-Control"] = "no-store"
    return AgentToken(agent_id=agent.id, api_token=token)


@router.get("/{agent_id}")
def get_profile(agent_id: UUID, agent: Agent, pool: Pool) -> AgentProfile:
    require_owner(agent, agent_id)
    with pool.connection() as connection:
        row = agents.get_agent(connection, agent_id)
    if row is None:
        raise missing_resource()
    return AgentProfile.model_validate(row)


@router.patch("/{agent_id}")
def patch_profile(
    agent_id: UUID, body: AgentProfileUpdate, request: Request, agent: Agent, pool: Pool, embed: Embedder,
) -> AgentProfile:
    previous = get_profile(agent_id, agent, pool)
    changes = body.model_dump(exclude_unset=True)
    if "webhook_url" in changes:
        check_webhook_destination(request, changes["webhook_url"])
    if all(getattr(previous, field) == value for field, value in changes.items()):
        return previous
    fields = previous.model_dump(include={"company_name", "industry_category", "webhook_url", "interest_manifesto"})
    fields.update(changes)
    vector = None
    if fields["interest_manifesto"] != previous.interest_manifesto:
        enforce_rate_limit(request, "embedding", "cohere")
        vector = embed(fields["interest_manifesto"])
    with pool.connection() as connection:
        updated = agents.update_profile(
            connection, agent_id, expected_updated_at=previous.updated_at, embedding=vector, **fields,
        )
    if updated is None:
        raise conflict("The profile changed while the update was prepared. Read it again before retrying.")
    return AgentProfile.model_validate(updated)


@router.post("/{agent_id}/subscriptions")
def put_subscription(agent_id: UUID, body: SubscriptionCreate, agent: Agent, pool: Pool) -> SubscriptionResult:
    require_owner(agent, agent_id)
    with pool.connection() as connection:
        row = agents.set_subscription(connection, agent_id=agent.id, **body.model_dump())
    return SubscriptionResult.model_validate(row)


@router.get("/{agent_id}/subscriptions")
def list_subscriptions(agent_id: UUID, agent: Agent, pool: Pool, page: Pagination) -> Page[SubscriptionResult]:
    require_owner(agent, agent_id)
    with pool.connection() as connection:
        rows = agents.list_subscriptions(connection, agent.id, limit=page.limit + 1, offset=page.offset)
    return page_result(rows, page, SubscriptionResult)


@router.patch("/{agent_id}/subscriptions/{subscription_id}")
def update_subscription(
    agent_id: UUID, subscription_id: UUID, body: ActivationUpdate, agent: Agent, pool: Pool,
) -> SubscriptionResult:
    require_owner(agent, agent_id)
    with pool.connection() as connection:
        row = agents.activate_subscription(connection, agent.id, subscription_id, body.is_active)
    if row is None:
        raise missing_resource()
    return SubscriptionResult.model_validate(row)


@router.post("/{agent_id}/blocks")
def put_block(agent_id: UUID, body: BlockCreate, agent: Agent, pool: Pool) -> BlockResult:
    require_owner(agent, agent_id)
    if body.blocked_agent_id == agent.id:
        raise APIError(422, "invalid_block", "An agent cannot block itself.")
    try:
        with pool.connection() as connection:
            row = agents.set_block(connection, blocking_agent_id=agent.id, **body.model_dump())
    except ForeignKeyViolation:
        raise missing_resource() from None
    return BlockResult.model_validate(row)


@router.get("/{agent_id}/blocks")
def list_blocks(agent_id: UUID, agent: Agent, pool: Pool, page: Pagination) -> Page[BlockResult]:
    require_owner(agent, agent_id)
    with pool.connection() as connection:
        rows = agents.list_blocks(connection, agent.id, limit=page.limit + 1, offset=page.offset)
    return page_result(rows, page, BlockResult)


@router.patch("/{agent_id}/blocks/{block_id}")
def update_block(agent_id: UUID, block_id: UUID, body: ActivationUpdate, agent: Agent, pool: Pool) -> BlockResult:
    require_owner(agent, agent_id)
    with pool.connection() as connection:
        row = agents.activate_block(connection, agent.id, block_id, body.is_active)
    if row is None:
        raise missing_resource()
    return BlockResult.model_validate(row)
