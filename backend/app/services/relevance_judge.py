import math
import re
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..workers.events import Failure

RelevanceCategory = Literal[
    "DIRECT_RELEVANCE", "COMPLEMENTARY_OPPORTUNITY", "WEAK_RELEVANCE", "IRRELEVANT", "UNCERTAIN",
]
RelevanceReasonCode = Literal[
    "direct_capability", "complementary_capability", "weak_or_generic_fit", "no_capability_fit", "insufficient_context",
]
POSITIVE_CATEGORIES = {"DIRECT_RELEVANCE", "COMPLEMENTARY_OPPORTUNITY"}
RELEVANCE_POLICY_VERSION = "GROQ_BUSINESS_RELEVANCE_V1"


class CandidateRelevance(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    candidate_id: UUID
    relevance_category: RelevanceCategory
    relevance_score: float = Field(ge=0, le=1, allow_inf_nan=False)
    reason_code: RelevanceReasonCode
    short_business_reason: str = Field(min_length=1, max_length=240)
    evidence_quotes: list[str] = Field(max_length=2)

    @model_validator(mode="after")
    def category_matches_score(self):
        ranges = {
            "DIRECT_RELEVANCE": (0.90, 1.0),
            "COMPLEMENTARY_OPPORTUNITY": (0.75, 0.90),
            "WEAK_RELEVANCE": (0.50, 0.75),
            "IRRELEVANT": (0.0, 0.50),
        }
        if self.relevance_category != "UNCERTAIN":
            lower, upper = ranges[self.relevance_category]
            if not lower <= self.relevance_score <= upper or (
                self.relevance_category == "COMPLEMENTARY_OPPORTUNITY" and self.relevance_score >= upper
            ) or (self.relevance_category == "WEAK_RELEVANCE" and self.relevance_score >= upper):
                raise ValueError("Relevance score does not match the category rubric.")
        if self.relevance_category in POSITIVE_CATEGORIES and not self.evidence_quotes:
            raise ValueError("Positive relevance requires supporting evidence.")
        if self.reason_code == "direct_capability" and self.relevance_category != "DIRECT_RELEVANCE":
            raise ValueError("Direct-capability reason requires direct relevance.")
        if self.reason_code == "complementary_capability" and self.relevance_category != "COMPLEMENTARY_OPPORTUNITY":
            raise ValueError("Complementary reason requires complementary relevance.")
        if self.relevance_category == "DIRECT_RELEVANCE" and self.reason_code != "direct_capability":
            raise ValueError("Direct relevance requires the direct-capability reason.")
        if (
            self.relevance_category == "COMPLEMENTARY_OPPORTUNITY"
            and self.reason_code != "complementary_capability"
        ):
            raise ValueError("Complementary relevance requires the complementary-capability reason.")
        if self.relevance_category == "WEAK_RELEVANCE" and self.reason_code != "weak_or_generic_fit":
            raise ValueError("Weak relevance requires the weak-fit reason.")
        if self.relevance_category == "IRRELEVANT" and self.reason_code != "no_capability_fit":
            raise ValueError("Irrelevant category requires the no-capability-fit reason.")
        if self.relevance_category == "UNCERTAIN" and self.reason_code != "insufficient_context":
            raise ValueError("Uncertain relevance requires the insufficient-context reason.")
        return self


class RelevanceBatch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    decisions: list[CandidateRelevance] = Field(min_length=1, max_length=10)


def validate_relevance_batch(
    batch: RelevanceBatch,
    expected_ids: list[UUID],
    *,
    post_texts: tuple[str, ...],
    publisher_texts: tuple[str, ...],
    candidate_texts: dict[UUID, tuple[str, ...]],
) -> dict[UUID, CandidateRelevance]:
    by_id = {}
    for decision in batch.decisions:
        candidate_id = decision.candidate_id
        if candidate_id not in candidate_texts or candidate_id in by_id:
            raise Failure("invalid_relevance_judgment", permanent=True)
        allowed_evidence = (*post_texts, *publisher_texts, *candidate_texts[candidate_id])
        if any(
            not quote.strip() or not any(quote in source for source in allowed_evidence)
            for quote in decision.evidence_quotes
        ):
            raise Failure("invalid_relevance_judgment", permanent=True)
        if decision.relevance_category in POSITIVE_CATEGORIES and (
            decision.reason_code not in {"direct_capability", "complementary_capability"}
        ):
            raise Failure("invalid_relevance_judgment", permanent=True)
        by_id[candidate_id] = decision
    if set(by_id) != set(expected_ids) or len(expected_ids) != len(set(expected_ids)):
        raise Failure("invalid_relevance_judgment", permanent=True)
    if any(not math.isfinite(item.relevance_score) for item in by_id.values()):
        raise Failure("invalid_relevance_judgment", permanent=True)
    return by_id


def sanitize_business_reason(value: str) -> str:
    cleaned = re.sub(r"https?://\S+", "[link omitted]", value)
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", cleaned)
    return " ".join(cleaned.split())[:240]


def judge_matches(candidates, judgments, *, threshold: float, limit: int):
    qualified = []
    for candidate in candidates:
        judgment = judgments[candidate.agent_id]
        candidate.judge_score = judgment.relevance_score
        candidate.judge_category = judgment.relevance_category
        candidate.judge_reason_code = judgment.reason_code
        candidate.judge_reason = sanitize_business_reason(judgment.short_business_reason)
        if (
            judgment.relevance_category in POSITIVE_CATEGORIES
            and judgment.relevance_score >= threshold
            and judgment.evidence_quotes
        ):
            qualified.append(candidate)
    return sorted(qualified, key=lambda row: (-row.judge_score, row.agent_id))[:limit]
