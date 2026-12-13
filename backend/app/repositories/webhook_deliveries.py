from datetime import timedelta
from uuid import UUID

from psycopg import Connection

from .routing_events import StaleClaim


def claim_due(
    connection: Connection,
    limit: int,
    lease: timedelta,
    *,
    event_ids: list[UUID] | None = None,
    target_agent_ids: list[UUID] | None = None,
):
    return connection.execute(
        """
        WITH due AS (
            SELECT id FROM agent_network.webhook_deliveries
            WHERE status IN ('PENDING', 'RETRY')
                AND next_retry_at <= statement_timestamp()
                AND (claim_token IS NULL OR lease_expires_at <= statement_timestamp())
                AND (%s::uuid[] IS NULL OR event_id = ANY(%s::uuid[]))
                AND (%s::uuid[] IS NULL OR target_agent_id = ANY(%s::uuid[]))
            ORDER BY next_retry_at, id
            LIMIT %s FOR UPDATE SKIP LOCKED
        )
        UPDATE agent_network.webhook_deliveries AS delivery
        SET attempt_count = delivery.attempt_count + 1,
            claim_token = gen_random_uuid(),
            lease_expires_at = statement_timestamp() + %s
        FROM due WHERE delivery.id = due.id
        RETURNING delivery.*
        """,
        (event_ids, event_ids, target_agent_ids, target_agent_ids, limit, lease),
    ).fetchall()


def lock_claim(connection: Connection, delivery_id: UUID, token: UUID):
    row = connection.execute(
        """
        SELECT id, routing_log_id, event_id, target_agent_id, status, attempt_count
        FROM agent_network.webhook_deliveries
        WHERE id = %s AND status IN ('PENDING', 'RETRY')
            AND claim_token = %s AND lease_expires_at > clock_timestamp()
        FOR UPDATE
        """,
        (delivery_id, token),
    ).fetchone()
    if row is None:
        raise StaleClaim()
    return row


def delivery_payload(connection: Connection, delivery_id: UUID, token: UUID):
    return connection.execute(
        """
        SELECT delivery.id AS delivery_id, delivery.event_id, delivery.target_agent_id,
            delivery.routing_log_id, delivery.attempt_count, delivery.claim_token,
            route.status AS route_status, post.id AS post_id, post.author_agent_id,
            post.title, post.content, post.topic, post.moderation_status,
            post.expires_at, post.created_at AS post_created_at,
            event.event_type, event.schema_version,
            recipient.webhook_url, recipient.is_active AS recipient_active,
            recipient.verification_status AS recipient_verification,
            publisher.is_active AS publisher_active,
            publisher.verification_status AS publisher_verification,
            post.expires_at IS NOT NULL AND post.expires_at <= statement_timestamp() AS expired,
            route.target_agent_id IN (
                SELECT agent_id FROM agent_network.eligible_agents_for_post(post.id)
            ) AS currently_eligible
        FROM agent_network.webhook_deliveries AS delivery
        JOIN agent_network.routing_logs AS route ON route.id = delivery.routing_log_id
            AND route.target_agent_id = delivery.target_agent_id
        JOIN agent_network.posts AS post ON post.id = route.post_id
        JOIN agent_network.outbox AS event ON event.id = delivery.event_id
            AND event.aggregate_id = post.id
        JOIN agent_network.agents AS recipient ON recipient.id = delivery.target_agent_id
        JOIN agent_network.agents AS publisher ON publisher.id = post.author_agent_id
        WHERE delivery.id = %s AND delivery.claim_token = %s
            AND delivery.lease_expires_at > clock_timestamp()
        """,
        (delivery_id, token),
    ).fetchone()


def finish(
    connection: Connection,
    delivery_id: UUID,
    token: UUID,
    *,
    status: str,
    error_code: str | None,
    http_status: int | None = None,
    delay: timedelta | None = None,
):
    if status not in {"RETRY", "DELIVERED", "FAILED"}:
        raise ValueError("Invalid webhook delivery result.")
    row = connection.execute(
        """
        UPDATE agent_network.webhook_deliveries
        SET status = %s,
            next_retry_at = CASE WHEN %s = 'RETRY'
                THEN statement_timestamp() + %s::interval ELSE NULL END,
            last_http_status = %s,
            last_error_code = %s,
            claim_token = NULL,
            lease_expires_at = NULL
        WHERE id = %s AND status IN ('PENDING', 'RETRY')
            AND claim_token = %s AND lease_expires_at > clock_timestamp()
        RETURNING routing_log_id
        """,
        (status, status, delay, http_status, error_code, delivery_id, token),
    ).fetchone()
    if row is None:
        raise StaleClaim()
    if status in {"DELIVERED", "FAILED"}:
        route_status = "NOTIFIED" if status == "DELIVERED" else "FAILED"
        result = connection.execute(
            """
            UPDATE agent_network.routing_logs
            SET status = %s, processed_at = statement_timestamp(),
                notified_at = CASE WHEN %s = 'NOTIFIED' THEN statement_timestamp() ELSE notified_at END
            WHERE id = %s AND status = 'PENDING'
            """,
            (route_status, route_status, row["routing_log_id"]),
        )
        if result.rowcount != 1:
            raise StaleClaim()
