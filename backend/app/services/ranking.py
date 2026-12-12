from dataclasses import dataclass
from uuid import UUID


@dataclass
class Candidate:
    agent_id: UUID
    cohere_rank: int | None = None
    dense_rank: int | None = None
    vector_similarity: float | None = None
    adaptive_rank: int | None = None
    adaptive_similarity: float | None = None
    lexical_rank: int | None = None
    lexical_score: float | None = None
    rrf_score: float = 0
    rerank_score: float | None = None
    judge_score: float | None = None
    judge_category: str | None = None
    judge_reason_code: str | None = None
    judge_reason: str | None = None


def unique_ranks(rows):
    seen = set()
    for row in rows:
        if row["id"] not in seen:
            seen.add(row["id"])
            yield len(seen), row


def fuse(dense, lexical, *, k: int, limit: int, adaptive=None, adaptive_weight: float = 0.20) -> list[Candidate]:
    if not 0 <= adaptive_weight <= 0.20:
        raise ValueError("Adaptive RRF contribution must be between zero and 0.20.")
    candidates: dict[UUID, Candidate] = {}
    for rank, row in unique_ranks(dense):
        candidate = candidates[row["id"]] = Candidate(row["id"])
        candidate.dense_rank = rank
        candidate.vector_similarity = row["cosine_similarity"]
        candidate.rrf_score += 1 / (k + rank)
    for rank, row in unique_ranks(lexical):
        candidate = candidates.get(row["id"])
        if candidate is None:
            candidate = candidates[row["id"]] = Candidate(row["id"])
        candidate.lexical_rank = rank
        candidate.lexical_score = row["lexical_score"]
        candidate.rrf_score += 1 / (k + rank)
    for rank, row in unique_ranks(adaptive or []):
        candidate = candidates.get(row["id"])
        if candidate is None:
            candidate = candidates[row["id"]] = Candidate(row["id"])
        candidate.adaptive_rank = rank
        candidate.adaptive_similarity = row["cosine_similarity"]
        candidate.rrf_score += adaptive_weight / (k + rank)
    return sorted(candidates.values(), key=lambda row: (-row.rrf_score, row.agent_id))[:limit]


def ranked_matches(candidates: list[Candidate], scores: dict[int, float], threshold: float) -> list[Candidate]:
    for index, candidate in enumerate(candidates):
        candidate.rerank_score = scores[index]
    return sorted(
        (candidate for candidate in candidates if candidate.rerank_score >= threshold),
        key=lambda row: (-row.rerank_score, row.agent_id),
    )
