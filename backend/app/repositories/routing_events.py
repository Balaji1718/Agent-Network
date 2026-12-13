from datetime import timedelta
from uuid import UUID

from psycopg import Connection


class StaleClaim(Exception):
    """Processing ownership was lost before a write could commit."""


def accept_event(connection: Connection, stream: str, event) -> bool:
    return connection.execute(
        """
        WITH verified AS (
            SELECT event.id FROM agent_network.outbox AS event
            JOIN agent_network.posts AS post ON post.id = event.aggregate_id
            WHERE event.id = %s AND event.event_type = %s AND event.schema_version = %s
                AND post.id = %s AND post.author_agent_id = %s AND event.created_at = %s
                AND event.payload ->> 'author_agent_id' = post.author_agent_id::text
        ), stored AS (
            INSERT INTO agent_network.routing_events (event_id, stream_name)
            SELECT id, %s FROM verified ON CONFLICT DO NOTHING
        )
        SELECT EXISTS (SELECT 1 FROM verified) AS valid
        """,
        (event.event_id, event.event_type, event.schema_version, event.post_id, event.author_agent_id, event.created_at, stream),
    ).fetchone()["valid"]


def reject_entry(connection: Connection, stream: str, entry_id: str, reason: str) -> None:
    connection.execute(
        """
        INSERT INTO agent_network.routing_stream_rejections (stream_name, entry_id, reason) VALUES (%s, %s, %s)
        ON CONFLICT DO NOTHING
        """, (stream, entry_id, reason),
    )


def claim_due(connection: Connection, stream: str, limit: int, lease: timedelta, *, author_agent_ids: list[UUID] | None = None):
    return connection.execute(
        """
        WITH due AS (
            SELECT event_id FROM agent_network.routing_events
            WHERE stream_name = %s AND (
                (status IN ('PENDING', 'RETRY') AND next_attempt_at <= statement_timestamp())
                OR (status = 'CLAIMED' AND lease_expires_at <= statement_timestamp())
            )
            AND (
                %s::uuid[] IS NULL OR EXISTS (
                    SELECT 1 FROM agent_network.outbox AS ob
                    JOIN agent_network.posts AS post ON post.id = ob.aggregate_id
                    WHERE ob.id = agent_network.routing_events.event_id
                        AND post.author_agent_id = ANY(%s::uuid[])
                )
            )
            ORDER BY CASE WHEN status = 'CLAIMED' THEN lease_expires_at ELSE next_attempt_at END, event_id
            LIMIT %s FOR UPDATE SKIP LOCKED
        )
        UPDATE agent_network.routing_events AS event SET status = 'CLAIMED',
            attempt_count = event.attempt_count + 1, claim_token = gen_random_uuid(),
            lease_expires_at = statement_timestamp() + %s
        FROM due WHERE event.event_id = due.event_id RETURNING event.*
        """, (stream, author_agent_ids, author_agent_ids, limit, lease),
    ).fetchall()


def lock_claim(connection: Connection, event_id: UUID, token: UUID) -> None:
    if connection.execute(
        """
        SELECT 1 FROM agent_network.routing_events WHERE event_id = %s AND status = 'CLAIMED'
            AND claim_token = %s AND lease_expires_at > clock_timestamp() FOR UPDATE
        """, (event_id, token),
    ).fetchone() is None:
        raise StaleClaim()


def finish(connection: Connection, event_id: UUID, token: UUID, *, status: str, code: str,
           delay: timedelta | None = None):
    result = connection.execute(
        """
        UPDATE agent_network.routing_events SET status = %s, result_code = %s,
            next_attempt_at = statement_timestamp() + COALESCE(%s::interval, interval '0'),
            claim_token = NULL, lease_expires_at = NULL,
            finished_at = CASE WHEN %s IN ('COMPLETED', 'FAILED') THEN clock_timestamp() END
        WHERE event_id = %s AND status = 'CLAIMED' AND claim_token = %s AND lease_expires_at > clock_timestamp()
        """, (status, code, delay, status, event_id, token),
    )
    if result.rowcount != 1:
        raise StaleClaim()
