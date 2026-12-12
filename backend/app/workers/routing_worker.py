from dataclasses import dataclass, field
from datetime import timedelta
from uuid import UUID

from pgvector import Vector

from ..repositories import retrieval, routing, routing_events
from ..services.ranking import fuse, ranked_matches
from .events import Failure, measure, retry_delay


@dataclass
class RoutingResult:
    event_id: UUID
    outcome: str = "started"
    eligible_count: int = 0
    dense: list[UUID] = field(default_factory=list)
    adaptive: list[UUID] = field(default_factory=list)
    lexical: list[UUID] = field(default_factory=list)
    hybrid: list[UUID] = field(default_factory=list)
    scores: dict[UUID, float] = field(default_factory=dict)
    selected: list[UUID] = field(default_factory=list)
    timings: dict[str, float] = field(default_factory=dict)


class RoutingWorker:
    def __init__(self, pool, providers, settings):
        self.pool = pool
        self.providers = providers
        self.settings = settings

    def run_once(self) -> list[RoutingResult]:
        with self.pool.connection() as connection:
            claims = routing_events.claim_due(
                connection, self.settings.routing_stream, self.settings.worker_batch_size,
                timedelta(seconds=self.settings.processing_lease_seconds),
            )
        return [self.process(claim) for claim in claims]

    def process(self, claim) -> RoutingResult:
        result = RoutingResult(claim["event_id"])
        with measure(result.timings, "processing_end_to_end"):
            try:
                result.outcome = self.route(claim, result)
            except routing_events.StaleClaim:
                result.outcome = "stale_claim"
                result.selected.clear()
            except Failure as error:
                result.selected.clear()
                try:
                    result.outcome = self.fail(claim, error)
                except routing_events.StaleClaim:
                    result.outcome = "stale_claim"
        return result

    def start(self, event_id, token):
        with self.pool.connection() as connection:
            routing_events.lock_claim(connection, event_id, token)
            post = routing.source_post(connection, event_id, lock=True)
            if post is None:
                raise Failure("invalid_post", permanent=True)
            if post["processing_status"] == "PROCESSED":
                routing_events.finish(connection, event_id, token, status="COMPLETED", code="already_processed")
                return None, "already_processed"
            if post["expired"] or not post["publisher_eligible"] or post["moderation_status"] == "REJECTED":
                reason = "expired" if post["expired"] else (
                    "publisher_ineligible" if not post["publisher_eligible"] else "moderation_rejected"
                )
                routing.set_processing(connection, post["id"], "FAILED")
                routing_events.finish(connection, event_id, token, status="COMPLETED", code=reason)
                return None, reason
            routing.set_processing(connection, post["id"], "PROCESSING")
            return post, None

    def route(self, claim, result: RoutingResult) -> str:
        settings = self.settings
        event_id, token = claim["event_id"], claim["claim_token"]
        if claim["attempt_count"] > settings.worker_max_attempts:
            raise Failure("processing_attempt_limit", permanent=True)
        with measure(result.timings, "post_load"):
            post, done = self.start(event_id, token)
        if done is not None:
            return done

        post_id = post["id"]
        if post["moderation_status"] == "PENDING":
            with measure(result.timings, "moderation"):
                verdict = self.providers.moderate(post)
            if verdict.verdict == "UNCERTAIN":
                raise Failure("uncertain_moderation")
            with self.pool.connection() as connection:
                routing_events.lock_claim(connection, event_id, token)
                if verdict.verdict == "REJECT":
                    routing.set_moderation(connection, post_id, "REJECTED")
                    routing.set_processing(connection, post_id, "FAILED")
                    reason = f"rejected_{verdict.reason.lower()}"
                    routing_events.finish(connection, event_id, token, status="COMPLETED", code=reason)
                    return reason
                routing.set_moderation(connection, post_id, "APPROVED")
                routing_events.lock_claim(connection, event_id, token)

        query = f"{post['title']}\nTopic: {post['topic']}\n{post['content']}"
        embedding = post["post_embedding"]
        if embedding is None:
            with measure(result.timings, "embedding"):
                embedding = self.providers.embed(query)
            with self.pool.connection() as connection:
                routing_events.lock_claim(connection, event_id, token)
                routing.store_embedding(connection, post_id, embedding, settings.embedding_model)
                routing_events.lock_claim(connection, event_id, token)
        else:
            if post["embedding_model"] != settings.embedding_model:
                raise Failure("embedding_model_mismatch", permanent=True)
            if isinstance(embedding, Vector):
                embedding = embedding.to_list()

        with self.pool.connection() as connection:
            with measure(result.timings, "sql_filter"):
                eligibility = retrieval.eligibility_summary(connection, post_id, settings.exact_search_limit)
            result.eligible_count = eligibility["count"]
            dense, adaptive, lexical = [], [], []
            if result.eligible_count:
                with measure(result.timings, "dense"):
                    dense = retrieval.dense_candidates(connection, post_id, embedding, limit=settings.dense_candidate_limit)
                    if (
                        result.eligible_count <= settings.exact_search_limit
                        and len(dense) < min(result.eligible_count, settings.dense_candidate_limit)
                    ):
                        dense = retrieval.dense_exact_bounded(
                            connection, eligibility["bounded_ids"], embedding, settings.dense_candidate_limit,
                        )
                    dense.sort(key=lambda row: (row["cosine_distance"], row["id"]))
                with measure(result.timings, "lexical"):
                    lexical = retrieval.lexical_routing_candidates(
                        connection, post_id, f"{post['title']} {post['topic']}", post["content"], settings.lexical_candidate_limit,
                    )
                if settings.adaptive_routing_enabled and settings.learning_max_adaptive_contribution > 0:
                    with measure(result.timings, "adaptive"):
                        adaptive = retrieval.adaptive_candidates(
                            connection, post_id, embedding, limit=settings.adaptive_candidate_limit,
                        )
                        if (
                            result.eligible_count <= settings.exact_search_limit
                            and len(adaptive) < min(result.eligible_count, settings.adaptive_candidate_limit)
                        ):
                            adaptive = retrieval.adaptive_exact_bounded(
                                connection, eligibility["bounded_ids"], embedding, settings.adaptive_candidate_limit,
                            )
                    adaptive.sort(key=lambda row: (row["cosine_distance"], row["id"]))
            result.dense = [row["id"] for row in dense]
            result.adaptive = [row["id"] for row in adaptive]
            result.lexical = [row["id"] for row in lexical]
            with measure(result.timings, "rrf"):
                candidates = fuse(
                    dense, lexical, adaptive=adaptive,
                    adaptive_weight=settings.learning_max_adaptive_contribution,
                    k=settings.rrf_k, limit=settings.hybrid_candidate_budget,
                )
                result.hybrid = [candidate.agent_id for candidate in candidates]
            profiles = {}
            if candidates:
                profiles = {row["id"]: row for row in retrieval.interest_profiles(connection, result.hybrid)}

        matches = []
        candidates = [candidate for candidate in candidates if candidate.agent_id in profiles]
        if candidates:
            documents = [
                "{company_name}\nIndustry: {industry_category}\n{interest_manifesto}".format(**profiles[candidate.agent_id])
                for candidate in candidates
            ]
            with measure(result.timings, "rerank"):
                scores = self.providers.rerank(query, documents)
                result.scores = {candidate.agent_id: scores[index] for index, candidate in enumerate(candidates)}
                matches = ranked_matches(candidates, scores, settings.rerank_threshold)
        with measure(result.timings, "persistence"):
            with self.pool.connection() as connection:
                routing_events.lock_claim(connection, event_id, token)
                current = routing.source_post(connection, event_id, lock=True)
                if current is None or current["moderation_status"] != "APPROVED":
                    raise Failure("post_no_longer_approved", permanent=True)
                if current["expired"] or not current["publisher_eligible"]:
                    reason = "expired" if current["expired"] else "publisher_ineligible"
                    routing.set_processing(connection, post_id, "FAILED")
                    routing_events.finish(connection, event_id, token, status="COMPLETED", code=reason)
                    return reason
                result.selected = routing.queue_recipients(
                    connection, post_id, event_id, matches, settings.max_routing_recipients,
                )
                if not routing.set_processing(connection, post_id, "PROCESSED"):
                    raise Failure("post_changed_before_completion", permanent=True)
                routing_events.finish(connection, event_id, token, status="COMPLETED", code="processed")
        return "processed"

    def fail(self, claim, failure: Failure) -> str:
        event_id, token = claim["event_id"], claim["claim_token"]
        settings = self.settings
        terminal = failure.permanent or claim["attempt_count"] >= settings.worker_max_attempts
        with self.pool.connection() as connection:
            routing_events.lock_claim(connection, event_id, token)
            if terminal:
                post = routing.source_post(connection, event_id, lock=True)
                if post is not None:
                    routing.set_processing(connection, post["id"], "FAILED")
            routing_events.finish(
                connection, event_id, token, status="FAILED" if terminal else "RETRY", code=failure.code,
                delay=None if terminal else retry_delay(settings, claim["attempt_count"], failure.retry_after),
            )
        return "failed" if terminal else "retry"
