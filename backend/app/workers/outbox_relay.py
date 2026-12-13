from dataclasses import dataclass
from datetime import timedelta
from time import perf_counter
from uuid import UUID

from pydantic import ValidationError
from redis.exceptions import RedisError

from ..repositories import outbox
from .events import PostPublished, retry_delay


@dataclass(frozen=True)
class RelayResult:
    event_id: UUID
    outcome: str
    seconds: float


def run_relay_once(pool, redis, settings, *, event_ids=None, author_agent_ids=None) -> list[RelayResult]:
    started = perf_counter()
    with pool.connection() as connection:
        rows = outbox.claim(
            connection, event_type="post.published", limit=settings.worker_batch_size,
            lease=timedelta(seconds=settings.outbox_lease_seconds), event_ids=event_ids,
            author_agent_ids=author_agent_ids,
        )
    results = []
    for row in rows:
        reason = None
        if row["attempt_count"] > settings.worker_max_attempts:
            reason = "relay_attempt_limit"
        else:
            try:
                envelope = PostPublished.from_outbox(row)
                entry_id = redis.xadd(settings.routing_stream, {"event": envelope.model_dump_json()})
                if not entry_id:
                    reason = "stream_unconfirmed"
            except (ValidationError, KeyError, TypeError):
                reason = "invalid_outbox_event"
            except RedisError:
                reason = "stream_unavailable"
        # PostgreSQL failures here leave the claim recoverable, including after a successful XADD.
        with pool.connection() as connection:
            if reason is None:
                changed = outbox.mark_published(connection, event_id=row["id"], claim_token=row["claim_token"])
                outcome = "published"
            else:
                retry = reason != "invalid_outbox_event" and row["attempt_count"] < settings.worker_max_attempts
                changed = outbox.mark_failure(
                    connection, event_id=row["id"], claim_token=row["claim_token"], error_code=reason,
                    retry_after=retry_delay(settings, row["attempt_count"]) if retry else None,
                )
                outcome = "retry" if retry else "failed"
        results.append(RelayResult(row["id"], outcome if changed else "stale", perf_counter() - started))
    return results
