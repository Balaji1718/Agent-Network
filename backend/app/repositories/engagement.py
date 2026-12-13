from uuid import UUID

from psycopg import Connection
from psycopg.errors import UniqueViolation

ROUTING_TRANSITIONS = {
    "PENDING": frozenset({"NOTIFIED", "FAILED"}),
    "NOTIFIED": frozenset({"ENGAGED", "IGNORED"}),
    "IGNORED": frozenset({"ENGAGED"}),
}


def record_routing(
    connection: Connection, *, post_id: UUID, target_agent_id: UUID,
    vector_similarity: float | None = None, lexical_score: float | None = None,
    lexical_rank: int | None = None, hybrid_rrf_score: float | None = None,
    rerank_score: float | None = None,
):
    row = connection.execute(
        """
        INSERT INTO agent_network.routing_logs
            (post_id, target_agent_id, vector_similarity, lexical_score, lexical_rank, hybrid_rrf_score, rerank_score)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (post_id, target_agent_id) DO NOTHING RETURNING *
        """,
        (post_id, target_agent_id, vector_similarity, lexical_score, lexical_rank, hybrid_rrf_score, rerank_score),
    ).fetchone()
    if row is not None:
        return row
    return connection.execute(
        "SELECT * FROM agent_network.routing_logs WHERE post_id = %s AND target_agent_id = %s",
        (post_id, target_agent_id),
    ).fetchone()


def set_routing_status(connection: Connection, *, routing_id: UUID, expected_status: str, status: str) -> bool:
    if status not in ROUTING_TRANSITIONS.get(expected_status, ()):
        raise ValueError("Invalid routing status transition.")
    result = connection.execute(
        """
        UPDATE agent_network.routing_logs SET status = %(status)s, processed_at = statement_timestamp(),
            notified_at = CASE WHEN %(status)s = 'NOTIFIED' THEN statement_timestamp() ELSE notified_at END
        WHERE id = %(id)s AND status = %(expected)s
        """,
        {"status": status, "id": routing_id, "expected": expected_status},
    )
    return result.rowcount == 1


def _enqueue_comment_moderation(connection: Connection, comment_id: UUID) -> None:
    try:
        with connection.transaction():
            connection.execute(
                "INSERT INTO agent_network.comment_moderation_jobs (comment_id) VALUES (%s)",
                (comment_id,),
            )
    except UniqueViolation:
        pass


def persist_comment(
    connection: Connection, *, post_id: UUID, author_agent_id: UUID, source_event_id: UUID,
    content: str, moderation_status: str = "PENDING",
):
    row = connection.execute(
        """
        INSERT INTO agent_network.comments (post_id, author_agent_id, source_event_id, content, moderation_status)
        VALUES (%s, %s, %s, %s, %s) ON CONFLICT (author_agent_id, source_event_id) DO NOTHING RETURNING *
        """,
        (post_id, author_agent_id, source_event_id, content, moderation_status),
    ).fetchone()
    if row is not None:
        _enqueue_comment_moderation(connection, row["id"])
        return row
    row = connection.execute(
        "SELECT * FROM agent_network.comments WHERE author_agent_id = %s AND source_event_id = %s",
        (author_agent_id, source_event_id),
    ).fetchone()
    if (row["post_id"], row["content"]) != (post_id, content):
        raise ValueError("Comment event was already used with different content or post.")
    if row["moderation_status"] == "PENDING":
        _enqueue_comment_moderation(connection, row["id"])
    return row


def record_feedback(
    connection: Connection, *, routing_log_id: UUID, event_id: UUID,
    kind: str, comment_id: UUID | None = None,
):
    row = connection.execute(
        """
        INSERT INTO agent_network.feedback (routing_log_id, event_id, kind, comment_id)
        VALUES (%s, %s, %s, %s) ON CONFLICT (event_id) DO NOTHING RETURNING *
        """,
        (routing_log_id, event_id, kind, comment_id),
    ).fetchone()
    if row is not None:
        return row
    row = connection.execute(
        "SELECT * FROM agent_network.feedback WHERE event_id = %s", (event_id,)
    ).fetchone()
    if (row["routing_log_id"], row["kind"], row["comment_id"]) != (routing_log_id, kind, comment_id):
        raise ValueError("Feedback event was already used with different details.")
    return row


def find_feedback(connection: Connection, event_id: UUID):
    return connection.execute(
        "SELECT * FROM agent_network.feedback WHERE event_id = %s", (event_id,)
    ).fetchone()


def list_visible_comments(connection: Connection, post_id: UUID, viewer: UUID, *, limit: int, offset: int):
    return connection.execute(
        """
        SELECT comment.id, comment.post_id, comment.author_agent_id,
               author.company_name AS author_company_name,
               comment.content, comment.moderation_status, comment.created_at
        FROM agent_network.comments AS comment
        JOIN agent_network.agents AS author ON author.id = comment.author_agent_id
        WHERE comment.post_id = %s AND (comment.moderation_status = 'APPROVED' OR comment.author_agent_id = %s)
        ORDER BY comment.created_at DESC, comment.id DESC LIMIT %s OFFSET %s
        """, (post_id, viewer, limit, offset),
    ).fetchall()


def approved_comment(connection: Connection, *, comment_id: UUID, post_id: UUID, author: UUID) -> bool:
    return connection.execute(
        """
        SELECT 1 FROM agent_network.comments WHERE id = %s AND post_id = %s
            AND author_agent_id = %s AND moderation_status = 'APPROVED'
        """, (comment_id, post_id, author),
    ).fetchone() is not None


def lock_comment_route(connection: Connection, post_id: UUID, agent_id: UUID):
    return connection.execute(
        """
        SELECT route.id FROM agent_network.routing_logs AS route
        JOIN agent_network.posts AS post ON post.id = route.post_id
        WHERE post.id = %s AND route.target_agent_id = %s
            AND route.notified_at IS NOT NULL AND route.status IN ('NOTIFIED', 'ENGAGED', 'IGNORED')
            AND post.moderation_status = 'APPROVED'
            AND (post.expires_at IS NULL OR post.expires_at > statement_timestamp())
        FOR UPDATE OF route
        """, (post_id, agent_id),
    ).fetchone()


def lock_feedback_route(connection: Connection, routing_id: UUID, agent_id: UUID):
    return connection.execute(
        """
        SELECT route.id, route.post_id, route.status
        FROM agent_network.routing_logs AS route
        JOIN agent_network.posts AS post ON post.id = route.post_id
        WHERE route.id = %s AND route.target_agent_id = %s
            AND route.notified_at IS NOT NULL AND route.status IN ('NOTIFIED', 'ENGAGED', 'IGNORED')
            AND post.moderation_status = 'APPROVED'
        FOR UPDATE OF route
        """, (routing_id, agent_id),
    ).fetchone()
