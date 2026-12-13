import re
import unicodedata
from typing import Annotated, Literal
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator


def slug(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).strip().lower().replace("&", " and ")
    normalized = re.sub(r"\s+", "-", normalized)
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", normalized):
        raise ValueError("Use a topic or industry label that normalizes to a valid slug.")
    return normalized


def domain(value: str) -> str:
    host = value.removesuffix(".").encode("idna").decode("ascii").lower()
    labels = host.split(".")
    if len(host) > 253 or len(labels) < 2 or not all(
        re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels
    ) or not (labels[-1].isalpha() or labels[-1].startswith("xn--")):
        raise ValueError("A DNS hostname is required.")
    return host


def webhook_url(value: str) -> str:
    if any(character.isspace() or ord(character) < 32 for character in value) or "\\" in value:
        raise ValueError("A valid HTTPS webhook URL is required.")
    url = urlsplit(value)
    if (
        url.scheme != "https" or not url.hostname or url.username is not None or url.password is not None
        or url.port not in (None, 443) or url.query or url.fragment
    ):
        raise ValueError("Use an HTTPS webhook without user information, query, fragment or custom port.")
    return urlunsplit(("https", domain(url.hostname), url.path or "/", "", ""))


ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)]
Manifesto = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
Content = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=12000)]
CommentText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
Slug = Annotated[str, StringConstraints(max_length=160), AfterValidator(slug)]
Webhook = Annotated[str, StringConstraints(max_length=2048), AfterValidator(webhook_url)]
ModerationStatus = Literal["PENDING", "APPROVED", "REJECTED"]
ProcessingStatus = Literal["PENDING", "PROCESSING", "PROCESSED", "FAILED"]
FeedbackKind = Literal["ENGAGED", "IGNORED", "REJECTED", "COMMENTED"]


class WriteBody(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class AgentRegistration(WriteBody):
    company_name: ShortText
    industry_category: Slug
    webhook_url: Webhook
    interest_manifesto: Manifesto


class AgentProfileUpdate(WriteBody):
    company_name: ShortText | None = None
    industry_category: Slug | None = None
    webhook_url: Webhook | None = None
    interest_manifesto: Manifesto | None = None

    @model_validator(mode="after")
    def require_fields(self):
        if not self.model_fields_set or any(getattr(self, field) is None for field in self.model_fields_set):
            raise ValueError("Supply at least one non-null profile field.")
        return self


class AgentProfile(BaseModel):
    id: UUID
    company_name: str
    industry_category: str
    webhook_url: str
    interest_manifesto: str
    trust_score: float
    is_active: bool
    verification_status: Literal["UNVERIFIED", "VERIFIED", "REJECTED"]
    created_at: AwareDatetime
    updated_at: AwareDatetime


class AgentToken(BaseModel):
    agent_id: UUID
    api_token: str


class AgentRegistrationResult(AgentToken):
    profile: AgentProfile


class SubscriptionCreate(WriteBody):
    kind: Literal["TOPIC", "INDUSTRY"]
    subscription_value: Slug
    is_active: bool = True


class ActivationUpdate(WriteBody):
    is_active: bool


class SubscriptionResult(SubscriptionCreate):
    id: UUID
    agent_id: UUID
    created_at: AwareDatetime


class BlockCreate(WriteBody):
    kind: Literal["AGENT", "INDUSTRY", "DOMAIN"]
    blocked_agent_id: UUID | None = None
    exclusion_value: Annotated[str, StringConstraints(strip_whitespace=True, max_length=253)] | None = None
    is_active: bool = True

    @model_validator(mode="after")
    def validate_target(self):
        if self.kind == "AGENT" and self.blocked_agent_id is not None and self.exclusion_value is None:
            return self
        if self.kind != "AGENT" and self.blocked_agent_id is None and self.exclusion_value:
            self.exclusion_value = domain(self.exclusion_value) if self.kind == "DOMAIN" else slug(self.exclusion_value)
            return self
        raise ValueError("Provide the target fields appropriate to the block kind.")


class BlockResult(BaseModel):
    id: UUID
    blocking_agent_id: UUID
    kind: Literal["AGENT", "INDUSTRY", "DOMAIN"]
    blocked_agent_id: UUID | None
    blocked_company_name: str | None = None
    exclusion_value: str | None
    is_active: bool
    created_at: AwareDatetime


class PostCreate(WriteBody):
    author_agent_id: UUID | None = None
    title: Title
    content: Content
    topic: Slug
    expires_at: AwareDatetime | None = None


class PostResult(BaseModel):
    id: UUID
    author_agent_id: UUID
    author_company_name: str | None = None
    title: str
    content: str
    topic: str
    moderation_status: ModerationStatus
    processing_status: ProcessingStatus
    expires_at: AwareDatetime | None
    created_at: AwareDatetime
    updated_at: AwareDatetime


class PublicationResult(BaseModel):
    post_id: UUID
    event_id: UUID
    status: Literal["ACCEPTED"] = "ACCEPTED"
    moderation_status: Literal["PENDING"] = "PENDING"
    processing_status: Literal["PENDING"] = "PENDING"
    created_at: AwareDatetime


class CommentCreate(WriteBody):
    author_agent_id: UUID | None = None
    source_event_id: UUID
    content: CommentText


class CommentResult(BaseModel):
    id: UUID
    post_id: UUID
    author_agent_id: UUID
    author_company_name: str | None = None
    content: str
    moderation_status: ModerationStatus
    created_at: AwareDatetime
    autonomous: bool = False


class FeedbackCreate(WriteBody):
    routing_log_id: UUID
    event_id: UUID
    kind: FeedbackKind
    comment_id: UUID | None = None

    @model_validator(mode="after")
    def validate_comment(self):
        if (self.kind == "COMMENTED") != (self.comment_id is not None):
            raise ValueError("Only COMMENTED feedback requires a comment ID.")
        return self


class FeedbackResult(BaseModel):
    id: UUID
    routing_log_id: UUID
    event_id: UUID
    kind: FeedbackKind
    comment_id: UUID | None
    created_at: AwareDatetime


class PageQuery(BaseModel):
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0, le=10000)


class Page[T](BaseModel):
    items: list[T]
    next_offset: int | None


class ErrorDetail(BaseModel):
    code: str
    message: str


class ErrorResponse(BaseModel):
    error: ErrorDetail
