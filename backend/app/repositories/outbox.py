from datetime import timedelta
from collections.abc import Sequence
from uuid import UUID

from psycopg import Connection
from psycopg.types.json import Jsonb


def enqueue(
    connection: Connection, *, event_id: UUID, event_type: str, aggregate_id: UUID,
    payload: dict, schema_version: int = 1,
):
    return connection.execute(
        """
        INSERT INTO agent_network.outbox (id, event_type, aggregate_id, payload, schema_version)
        VALUES (%s, %s, %s, %s, %s) RETURNING *
        """,
        (event_id, event_type, aggregate_id, Jsonb(payload), schema_version),
    ).fetchone()


def claim(
    connection: Connection, *, event_type: str, limit: int, lease: timedelta,
    event_ids: Sequence[UUID] | None = None,
    author_agent_ids: Sequence[UUID] | None = None,
):
    if limit < 1 or lease <= timedelta(0):
        raise ValueError("Outbox batch size and lease must be positive.")
    ids = list(event_ids) if event_ids is not None else None
    authors = [str(agent_id) for agent_id in author_agent_ids] if author_agent_ids is not None else None
    return connection.execute(
        """
        WITH available AS (
            SELECT id FROM agent_network.outbox
            WHERE event_type = %s AND (%s::uuid[] IS NULL OR id = ANY(%s::uuid[]))
                AND (%s::text[] IS NULL OR payload ->> 'author_agent_id' = ANY(%s::text[]))
                AND (
                (status = 'PENDING' AND next_attempt_at <= statement_timestamp())
                OR (status = 'CLAIMED' AND lease_expires_at <= statement_timestamp())
            )
            ORDER BY CASE WHEN status = 'PENDING' THEN next_attempt_at ELSE lease_expires_at END, id
            LIMIT %s FOR UPDATE SKIP LOCKED
        )
        UPDATE agent_network.outbox AS event
        SET status = 'CLAIMED', attempt_count = event.attempt_count + 1,
            claim_token = gen_random_uuid(), lease_expires_at = statement_timestamp() + %s
        FROM available WHERE event.id = available.id RETURNING event.*
        """,
        (event_type, ids, ids, authors, authors, limit, lease),
    ).fetchall()


def mark_published(connection: Connection, *, event_id: UUID, claim_token: UUID) -> bool:
    result = connection.execute(
        """
        UPDATE agent_network.outbox
        SET status = 'PUBLISHED', published_at = statement_timestamp(),
            claim_token = NULL, lease_expires_at = NULL, last_error_code = NULL
        WHERE id = %s AND status = 'CLAIMED' AND claim_token = %s
            AND lease_expires_at > statement_timestamp()
        """,
        (event_id, claim_token),
    )
    return result.rowcount == 1


def mark_failure(
    connection: Connection, *, event_id: UUID, claim_token: UUID, error_code: str,
    retry_after: timedelta | None,
) -> bool:
    if retry_after is not None and retry_after <= timedelta(0):
        raise ValueError("Outbox retry delay must be positive.")
    result = connection.execute(
        """
        UPDATE agent_network.outbox
        SET status = %s, next_attempt_at = COALESCE(statement_timestamp() + %s::interval, next_attempt_at),
            claim_token = NULL, lease_expires_at = NULL, last_error_code = %s
        WHERE id = %s AND status = 'CLAIMED' AND claim_token = %s
            AND lease_expires_at > statement_timestamp()
        """,
        ("FAILED" if retry_after is None else "PENDING", retry_after, error_code, event_id, claim_token),
    )
    return result.rowcount == 1
