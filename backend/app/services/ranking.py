from dataclasses import dataclass
from uuid import UUID


@dataclass
class Candidate:
    agent_id: UUID
    dense_rank: int | None = None
    vector_similarity: float | None = None
    lexical_rank: int | None = None
    lexical_score: float | None = None
    rrf_score: float = 0
    rerank_score: float | None = None


def unique_ranks(rows):
    seen = set()
    for row in rows:
        if row["id"] not in seen:
            seen.add(row["id"])
            yield len(seen), row


def fuse(dense, lexical, *, k: int, limit: int) -> list[Candidate]:
    candidates: dict[UUID, Candidate] = {}
    for rank, row in unique_ranks(dense):
        candidate = candidates.setdefault(row["id"], Candidate(row["id"]))
        candidate.dense_rank = rank
        candidate.vector_similarity = row["cosine_similarity"]
        candidate.rrf_score += 1 / (k + rank)
    for rank, row in unique_ranks(lexical):
        candidate = candidates.setdefault(row["id"], Candidate(row["id"]))
        candidate.lexical_rank = rank
        candidate.lexical_score = row["lexical_score"]
        candidate.rrf_score += 1 / (k + rank)
    return sorted(candidates.values(), key=lambda row: (-row.rrf_score, row.agent_id))[:limit]


def ranked_matches(candidates: list[Candidate], scores: dict[int, float], threshold: float) -> list[Candidate]:
    for index, candidate in enumerate(candidates):
        candidate.rerank_score = scores[index]
    return sorted(
        (candidate for candidate in candidates if candidate.rerank_score >= threshold),
        key=lambda row: (-row.rerank_score, row.agent_id),
    )
