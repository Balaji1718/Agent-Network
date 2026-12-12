import json
import logging
import math
import re
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from ..workers.events import Failure

logger = logging.getLogger("agent_network.relevance_judge")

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

    candidate_id: str = Field(min_length=1, max_length=40)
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


def sanitize_response_evidence(value: object, *, limit: int = 200) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = re.sub(r"https?://\S+", "[link omitted]", value)
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", cleaned)
    return " ".join(cleaned.split())[:limit]


def normalize_quote_text(value: str) -> str:
    normalized = re.sub(r"[\u2010-\u2014\u2212]", "-", value)
    return " ".join(normalized.split())


def log_relevance_diagnostic(
    *,
    validation_stage: str,
    field: str | None = None,
    error_type: str | None = None,
    finish_reason: str | None = None,
    response_evidence: str = "",
) -> None:
    logger.warning(
        json.dumps(
            {
                "event": "relevance_judgment_invalid",
                "validation_stage": validation_stage,
                "field": field,
                "error_type": error_type,
                "finish_reason": finish_reason,
                "response_length": len(response_evidence) if isinstance(response_evidence, str) else 0,
            },
            sort_keys=True,
        )
    )


def classify_validation_error(error: BaseException) -> tuple[str, str | None, str]:
    if isinstance(error, ValidationError):
        errors = error.errors()
        first = errors[0] if errors else {}
        loc = ".".join(str(part) for part in first.get("loc", ())) or None
        err_type = str(first.get("type", "ValidationError"))
        if loc and ("relevance_score" in loc or "relevance_category" in loc or "reason_code" in loc):
            return "score_category_consistency", loc, err_type
        if loc and "evidence_quotes" in loc:
            return "evidence_quotation_validation", loc, err_type
        return "pydantic_schema_validation", loc, err_type
    cause = getattr(error, "__cause__", None)
    if isinstance(cause, ValidationError):
        return classify_validation_error(cause)
    return "structured_output_parse", None, type(error).__name__


def validate_relevance_batch(
    batch: RelevanceBatch,
    expected_ids: list[UUID],
    *,
    post_texts: tuple[str, ...],
    publisher_texts: tuple[str, ...],
    candidate_texts: dict[UUID, tuple[str, ...]],
    candidate_id_map: dict[str, UUID] | None = None,
    finish_reason: str | None = None,
    response_evidence: str = "",
) -> dict[UUID, CandidateRelevance]:
    id_map = candidate_id_map if candidate_id_map is not None else {str(uid): uid for uid in expected_ids}
    by_id: dict[UUID, CandidateRelevance] = {}
    for decision in batch.decisions:
        raw_id = decision.candidate_id
        candidate_id = id_map.get(raw_id)
        if candidate_id is None or candidate_id not in candidate_texts or candidate_id in by_id:
            log_relevance_diagnostic(
                validation_stage="candidate_identity_validation",
                field="candidate_id",
                error_type="unknown_or_duplicate_candidate_id",
                finish_reason=finish_reason,
                response_evidence=response_evidence,
            )
            raise Failure("invalid_relevance_judgment", permanent=True)
        if decision.relevance_category in POSITIVE_CATEGORIES:
            allowed_evidence = tuple(
                normalize_quote_text(source)
                for source in (*post_texts, *publisher_texts, *candidate_texts[candidate_id])
            )
            if not decision.evidence_quotes or any(
                not normalize_quote_text(quote)
                or not any(normalize_quote_text(quote) in source for source in allowed_evidence)
                for quote in decision.evidence_quotes
            ):
                log_relevance_diagnostic(
                    validation_stage="evidence_quotation_validation",
                    field="evidence_quotes",
                    error_type="unsupported_evidence_quote",
                    finish_reason=finish_reason,
                )
                raise Failure("invalid_relevance_judgment", permanent=True)
        if decision.relevance_category in POSITIVE_CATEGORIES and (
            decision.reason_code not in {"direct_capability", "complementary_capability"}
        ):
            log_relevance_diagnostic(
                validation_stage="score_category_consistency",
                field="reason_code",
                error_type="positive_category_reason_mismatch",
                finish_reason=finish_reason,
                response_evidence=response_evidence,
            )
            raise Failure("invalid_relevance_judgment", permanent=True)
        by_id[candidate_id] = decision
    if set(by_id) != set(expected_ids) or len(expected_ids) != len(set(expected_ids)):
        log_relevance_diagnostic(
            validation_stage="candidate_completeness_validation",
            field="decisions",
            error_type="candidate_set_mismatch",
            finish_reason=finish_reason,
            response_evidence=response_evidence,
        )
        raise Failure("invalid_relevance_judgment", permanent=True)
    if any(not math.isfinite(item.relevance_score) for item in by_id.values()):
        log_relevance_diagnostic(
            validation_stage="score_category_consistency",
            field="relevance_score",
            error_type="non_finite_score",
            finish_reason=finish_reason,
            response_evidence=response_evidence,
        )
        raise Failure("invalid_relevance_judgment", permanent=True)
    return by_id


def sanitize_business_reason(value: str) -> str:
    cleaned = re.sub(r"https?://\S+", "[link omitted]", value)
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", cleaned)
    return " ".join(cleaned.split())[:240]


def apply_judgments(candidates, judgments) -> None:
    for candidate in candidates:
        judgment = judgments[candidate.agent_id]
        candidate.judge_score = judgment.relevance_score
        candidate.judge_category = judgment.relevance_category
        candidate.judge_reason_code = judgment.reason_code
        candidate.judge_reason = sanitize_business_reason(judgment.short_business_reason)


def judge_matches(candidates, judgments, *, threshold: float, limit: int):
    apply_judgments(candidates, judgments)
    qualified = []
    for candidate in candidates:
        judgment = judgments[candidate.agent_id]
        if (
            judgment.relevance_category in POSITIVE_CATEGORIES
            and judgment.relevance_score >= threshold
            and judgment.evidence_quotes
        ):
            qualified.append(candidate)
    return sorted(qualified, key=lambda row: (-row.judge_score, row.agent_id))[:limit]
