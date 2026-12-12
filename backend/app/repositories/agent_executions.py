from datetime import timedelta
from uuid import UUID

from psycopg import Connection
from psycopg.types.json import Jsonb

from .routing_events import StaleClaim


def claim_due(connection: Connection, limit: int, lease: timedelta, agent_ids: list[UUID]):
    return connection.execute(
        """
        WITH due AS (
            SELECT execution.id, execution.status AS previous_status
            FROM agent_network.agent_executions AS execution
            JOIN agent_network.webhook_deliveries AS delivery ON delivery.id = execution.delivery_id
            JOIN agent_network.routing_logs AS route ON route.id = delivery.routing_log_id
            JOIN agent_network.posts AS post ON post.id = route.post_id
            WHERE execution.recipient_agent_id = ANY(%s)
                AND delivery.status = 'DELIVERED'
                AND route.notified_at IS NOT NULL
                AND route.status IN ('NOTIFIED', 'ENGAGED', 'IGNORED')
                AND post.moderation_status = 'APPROVED'
                AND (post.expires_at IS NULL OR post.expires_at > statement_timestamp())
                AND (
                    (execution.status IN ('PENDING', 'RETRY', 'WAITING_MODERATION')
                        AND execution.next_attempt_at <= statement_timestamp())
                    OR (execution.status = 'CLAIMED'
                        AND execution.lease_expires_at <= statement_timestamp())
                )
            ORDER BY CASE WHEN execution.status = 'CLAIMED'
                THEN execution.lease_expires_at ELSE execution.next_attempt_at END,
                execution.id
            LIMIT %s FOR UPDATE OF execution SKIP LOCKED
        )
        UPDATE agent_network.agent_executions AS execution
        SET status = 'CLAIMED',
            attempt_count = execution.attempt_count
                + CASE WHEN execution.status IN ('PENDING', 'RETRY') THEN 1 ELSE 0 END,
            claim_token = gen_random_uuid(),
            lease_expires_at = statement_timestamp() + %s,
            finished_at = NULL
        FROM due WHERE execution.id = due.id
        RETURNING execution.*, due.previous_status AS claimed_from_status
        """,
        (agent_ids, limit, lease),
    ).fetchall()


def lock_claim(connection: Connection, execution_id: UUID, token: UUID):
    row = connection.execute(
        """
        SELECT id, event_id, delivery_id, recipient_agent_id, payload, status, attempt_count,
            decision_payload, comment_id
        FROM agent_network.agent_executions
        WHERE id = %s AND status = 'CLAIMED' AND claim_token = %s
            AND lease_expires_at > clock_timestamp()
        FOR UPDATE
        """,
        (execution_id, token),
    ).fetchone()
    if row is None:
        raise StaleClaim()
    return row


def execution_profile(connection: Connection, agent_id: UUID):
    return connection.execute(
        """
        SELECT id, company_name, industry_category, interest_manifesto, is_active, verification_status
        FROM agent_network.agents WHERE id = %s
        """,
        (agent_id,),
    ).fetchone()


def save_decision(connection: Connection, execution_id: UUID, token: UUID, decision: dict):
    row = connection.execute(
        """
        UPDATE agent_network.agent_executions
        SET decision_payload = COALESCE(decision_payload, %s)
        WHERE id = %s AND status = 'CLAIMED' AND claim_token = %s
            AND lease_expires_at > clock_timestamp()
        RETURNING decision_payload
        """,
        (Jsonb(decision), execution_id, token),
    ).fetchone()
    if row is None:
        raise StaleClaim()
    return row["decision_payload"]


def finish(
    connection: Connection,
    execution_id: UUID,
    token: UUID,
    *,
    status: str,
    code: str | None,
    delay: timedelta | None = None,
    comment_id: UUID | None = None,
):
    if status not in {"RETRY", "WAITING_MODERATION", "COMPLETED", "FAILED"}:
        raise ValueError("Invalid agent execution result.")
    row = connection.execute(
        """
        UPDATE agent_network.agent_executions
        SET status = %s,
            next_attempt_at = CASE WHEN %s IN ('RETRY', 'WAITING_MODERATION')
                THEN statement_timestamp() + %s::interval ELSE statement_timestamp() END,
            claim_token = NULL,
            lease_expires_at = NULL,
            comment_id = COALESCE(%s, comment_id),
            result_code = %s,
            finished_at = CASE WHEN %s IN ('COMPLETED', 'FAILED') THEN statement_timestamp() END
        WHERE id = %s AND status = 'CLAIMED' AND claim_token = %s
            AND lease_expires_at > clock_timestamp()
        RETURNING id
        """,
        (status, status, delay, comment_id, code, status, execution_id, token),
    ).fetchone()
    if row is None:
        raise StaleClaim()
