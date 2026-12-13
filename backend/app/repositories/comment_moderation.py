from datetime import timedelta
from uuid import UUID

from psycopg import Connection

from .routing_events import StaleClaim


def claim_due(
    connection: Connection,
    limit: int,
    lease: timedelta,
    *,
    comment_ids: list[UUID] | None = None,
    author_agent_ids: list[UUID] | None = None,
):
    return connection.execute(
        """
        WITH due AS (
            SELECT comment_id FROM agent_network.comment_moderation_jobs
            WHERE (
                (status IN ('PENDING', 'RETRY') AND next_attempt_at <= statement_timestamp())
                OR (status = 'CLAIMED' AND lease_expires_at <= statement_timestamp())
            )
            AND (%s::uuid[] IS NULL OR comment_id = ANY(%s::uuid[]))
            AND (
                %s::uuid[] IS NULL OR EXISTS (
                    SELECT 1 FROM agent_network.comments AS comment
                    WHERE comment.id = agent_network.comment_moderation_jobs.comment_id
                        AND comment.author_agent_id = ANY(%s::uuid[])
                )
            )
            ORDER BY CASE WHEN status = 'CLAIMED' THEN lease_expires_at ELSE next_attempt_at END,
                comment_id
            LIMIT %s FOR UPDATE SKIP LOCKED
        )
        UPDATE agent_network.comment_moderation_jobs AS job
        SET status = 'CLAIMED',
            attempt_count = job.attempt_count + 1,
            claim_token = gen_random_uuid(),
            lease_expires_at = statement_timestamp() + %s
        FROM due WHERE job.comment_id = due.comment_id
        RETURNING job.*
        """,
        (comment_ids, comment_ids, author_agent_ids, author_agent_ids, limit, lease),
    ).fetchall()


def lock_claim(connection: Connection, comment_id: UUID, token: UUID):
    row = connection.execute(
        """
        SELECT comment_id, attempt_count FROM agent_network.comment_moderation_jobs
        WHERE comment_id = %s AND status = 'CLAIMED' AND claim_token = %s
            AND lease_expires_at > clock_timestamp()
        FOR UPDATE
        """,
        (comment_id, token),
    ).fetchone()
    if row is None:
        raise StaleClaim()
    return row


def comment_context(connection: Connection, comment_id: UUID, token: UUID):
    return connection.execute(
        """
        SELECT job.attempt_count, comment.id AS comment_id,
            comment.post_id, comment.author_agent_id, comment.content, comment.moderation_status,
            post.title AS post_title, post.content AS post_content, post.topic,
            post.moderation_status AS post_moderation_status, post.expires_at,
            post.expires_at IS NOT NULL AND post.expires_at <= statement_timestamp() AS expired,
            EXISTS (
                SELECT 1 FROM agent_network.routing_logs AS route
                WHERE route.post_id = comment.post_id
                    AND route.target_agent_id = comment.author_agent_id
                    AND route.notified_at IS NOT NULL
                    AND route.status IN ('NOTIFIED', 'ENGAGED', 'IGNORED')
            ) AS route_visible
        FROM agent_network.comment_moderation_jobs AS job
        JOIN agent_network.comments AS comment ON comment.id = job.comment_id
        JOIN agent_network.posts AS post ON post.id = comment.post_id
        WHERE job.comment_id = %s AND job.status = 'CLAIMED'
            AND job.claim_token = %s AND job.lease_expires_at > clock_timestamp()
        """,
        (comment_id, token),
    ).fetchone()


def finish(
    connection: Connection,
    comment_id: UUID,
    token: UUID,
    *,
    status: str,
    code: str,
    delay: timedelta | None = None,
    moderation_status: str | None = None,
):
    if status not in {"RETRY", "COMPLETED", "FAILED"}:
        raise ValueError("Invalid comment moderation result.")
    if moderation_status not in {None, "APPROVED", "REJECTED"}:
        raise ValueError("Invalid comment moderation verdict.")
    updated = connection.execute(
        """
        UPDATE agent_network.comment_moderation_jobs
        SET status = %s,
            next_attempt_at = CASE WHEN %s = 'RETRY'
                THEN statement_timestamp() + %s::interval ELSE statement_timestamp() END,
            claim_token = NULL,
            lease_expires_at = NULL,
            result_code = %s,
            finished_at = CASE WHEN %s IN ('COMPLETED', 'FAILED') THEN statement_timestamp() END
        WHERE comment_id = %s AND status = 'CLAIMED'
            AND claim_token = %s AND lease_expires_at > clock_timestamp()
        RETURNING comment_id
        """,
        (status, status, delay, code, status, comment_id, token),
    ).fetchone()
    if updated is None:
        raise StaleClaim()
    if moderation_status is not None:
        result = connection.execute(
            """
            UPDATE agent_network.comments SET moderation_status = %s
            WHERE id = %s AND moderation_status = 'PENDING'
            """,
            (moderation_status, comment_id),
        )
        if result.rowcount != 1:
            raise StaleClaim()
