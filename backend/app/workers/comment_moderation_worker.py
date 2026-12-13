from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from ..repositories import comment_moderation
from ..repositories.routing_events import StaleClaim
from ..services.routing_providers import RoutingProviders
from .events import Failure, retry_delay


@dataclass(frozen=True)
class CommentModerationResult:
    comment_id: UUID
    outcome: str
    code: str | None = None


class CommentModerationWorker:
    def __init__(self, pool, providers: RoutingProviders, settings):
        self.pool = pool
        self.providers = providers
        self.settings = settings

    def run_once(self, *, author_agent_ids: list[UUID] | None = None) -> list[CommentModerationResult]:
        with self.pool.connection() as connection:
            claims = comment_moderation.claim_due(
                connection,
                self.settings.moderation_batch_size,
                timedelta(seconds=self.settings.processing_lease_seconds),
                author_agent_ids=author_agent_ids,
            )
        return [self.process(claim) for claim in claims]

    def process(self, claim) -> CommentModerationResult:
        comment_id, token = claim["comment_id"], claim["claim_token"]
        try:
            with self.pool.connection() as connection:
                active = comment_moderation.lock_claim(connection, comment_id, token)
                context = comment_moderation.comment_context(connection, comment_id, token)
            if context is not None and context["moderation_status"] != "PENDING":
                return self._finish(claim, "COMPLETED", "already_moderated")
            if context is None or (
                context["post_moderation_status"] != "APPROVED"
                or context["expired"]
                or not context["route_visible"]
            ):
                return self._finish(
                    claim, status="FAILED", code="comment_context_unavailable",
                    moderation_status="REJECTED",
                )
            if active["attempt_count"] > self.settings.worker_max_attempts:
                return self._finish(
                    claim, status="FAILED", code="moderation_attempt_limit",
                    moderation_status="REJECTED",
                )
            verdict = self.providers.moderate_comment(context)
            if verdict.verdict == "UNCERTAIN":
                raise Failure("uncertain_moderation")
            moderation_status = "APPROVED" if verdict.verdict == "APPROVE" else "REJECTED"
            code = "approved" if moderation_status == "APPROVED" else f"rejected_{verdict.reason.lower()}"
            return self._finish(
                claim, status="COMPLETED", code=code, moderation_status=moderation_status,
            )
        except StaleClaim:
            return CommentModerationResult(comment_id, "stale_claim")
        except Failure as error:
            terminal = error.permanent or claim["attempt_count"] >= self.settings.worker_max_attempts
            return self._finish(
                claim,
                status="FAILED" if terminal else "RETRY",
                code=error.code,
                delay=None if terminal else retry_delay(
                    self.settings, claim["attempt_count"], error.retry_after,
                ),
                moderation_status="REJECTED" if terminal else None,
            )

    def _finish(
        self,
        claim,
        *,
        status: str,
        code: str,
        delay: timedelta | None = None,
        moderation_status: str | None = None,
    ) -> CommentModerationResult:
        try:
            with self.pool.connection() as connection:
                comment_moderation.lock_claim(
                    connection, claim["comment_id"], claim["claim_token"],
                )
                comment_moderation.finish(
                    connection,
                    claim["comment_id"],
                    claim["claim_token"],
                    status=status,
                    code=code,
                    delay=delay,
                    moderation_status=moderation_status,
                )
        except StaleClaim:
            return CommentModerationResult(claim["comment_id"], "stale_claim")
        return CommentModerationResult(claim["comment_id"], status.lower(), code)
