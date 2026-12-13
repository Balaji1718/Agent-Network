from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from .api import Page


class DashboardRoute(BaseModel):
    id: UUID
    post_id: UUID
    title: str
    author_id: UUID
    publisher: str
    recipient_id: UUID
    recipient: str
    industry: str
    created_at: datetime
    status: Literal['PENDING', 'NOTIFIED', 'ENGAGED', 'IGNORED', 'FAILED']
    notified_at: datetime | None
    dense_rank: int | None
    vector_similarity: float | None
    lexical_rank: int | None
    lexical_score: float | None
    hybrid_rrf_score: float | None
    adaptive_rank: int | None
    adaptive_similarity: float | None
    rerank_score: float | None
    delivery_id: UUID | None
    delivery_status: Literal['PENDING', 'RETRY', 'DELIVERED', 'FAILED'] | None
    attempt_count: int | None
    next_retry_at: datetime | None
    http_status: int | None
    execution_status: Literal['PENDING', 'CLAIMED', 'RETRY', 'WAITING_MODERATION', 'COMPLETED', 'FAILED'] | None
    cohere_score: float | None = None
    judge_score: float | None = None
    judge_category: Literal[
        'DIRECT_RELEVANCE', 'COMPLEMENTARY_OPPORTUNITY', 'WEAK_RELEVANCE', 'IRRELEVANT', 'UNCERTAIN',
    ] | None = None
    selection_policy: Literal['COHERE_THRESHOLD_V1', 'GROQ_SHADOW_V1', 'GROQ_JUDGE_V1'] | None = None
    applied_threshold: float | None = None
    relevance_reason: str | None = None


class DashboardAssessment(BaseModel):
    target_agent_id: UUID
    recipient: str
    industry: str
    candidate_rank: int
    cohere_score: float
    judge_score: float | None = None
    judge_category: Literal[
        'DIRECT_RELEVANCE', 'COMPLEMENTARY_OPPORTUNITY', 'WEAK_RELEVANCE', 'IRRELEVANT', 'UNCERTAIN',
    ] | None = None
    selection_policy: Literal['COHERE_THRESHOLD_V1', 'GROQ_SHADOW_V1', 'GROQ_JUDGE_V1']
    applied_threshold: float
    sanitized_reason: str | None = None
    final_selected: bool


class DashboardRouting(Page[DashboardRoute]):
    scope: Literal['author', 'recipient']
    embedded: bool
    selected: int
    notified: int
    engaged: int
    threshold: float
    dense_limit: int
    lexical_limit: int
    adaptive_limit: int
    hybrid_budget: int
    recipient_limit: int
    rrf_k: int
    adaptive_enabled: bool
    adaptive_cap: float
    relevance_judge_mode: Literal['cohere', 'shadow', 'judge'] = 'cohere'
    relevance_judge_threshold: float = 0.75
    assessments: list[DashboardAssessment] = []


class DashboardOverview(BaseModel):
    publications: int
    pending: int
    notified: int
    failed: int
    approved_comments: int
    engaged: int
    ignored: int


class TopicEvidence(BaseModel):
    topic: str
    positive: int
    negative: int
    ignored: int


class TrustEvent(BaseModel):
    kind: Literal['VERIFIED_PROTOCOL_COMPLIANCE', 'CONFIRMED_SECURITY_VIOLATION']
    applied_at: datetime


class DashboardLearning(BaseModel):
    profile_version: int
    last_update: datetime | None
    adaptive_enabled: bool
    feedback_applied: int
    excluded: int
    pending: int
    positive: int
    negative: int
    ignored: int
    topics: list[TopicEvidence] = Field(max_length=12)
    trust_events: list[TrustEvent] = Field(max_length=12)
