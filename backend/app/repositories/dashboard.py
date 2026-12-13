from uuid import UUID

from psycopg import Connection
from psycopg.errors import UndefinedFunction


def routes(connection: Connection, digest: bytes, post_id: UUID | None, limit: int, offset: int):
    return connection.execute(
        'SELECT * FROM agent_network.dashboard_routes(%s, %s, %s, %s)', (digest, post_id, limit, offset),
    ).fetchall()


def routing_assessments(connection: Connection, digest: bytes, route_ids: list[UUID]) -> dict[UUID, dict]:
    if not route_ids:
        return {}
    rows = connection.execute(
        "SELECT * FROM agent_network.dashboard_routing_assessments(%s, %s)",
        (digest, route_ids),
    ).fetchall()
    return {
        row["route_id"]: {
            "cohere_score": row["cohere_score"],
            "judge_score": row["judge_score"],
            "judge_category": row["judge_category"],
            "selection_policy": row["selection_policy"],
            "applied_threshold": row["applied_threshold"],
            "relevance_reason": row["sanitized_reason"],
        }
        for row in rows
    }


def post_assessments(connection: Connection, digest: bytes, post_id: UUID) -> list[dict]:
    try:
        with connection.transaction():
            return connection.execute(
                "SELECT * FROM agent_network.dashboard_post_assessments(%s, %s)",
                (digest, post_id),
            ).fetchall()
    except UndefinedFunction:
        return []


def routing_summary(connection: Connection, post_id: UUID, viewer_id: UUID, author: bool):
    return connection.execute(
        """
        SELECT post.post_embedding IS NOT NULL AS embedded,
            count(route.id) AS selected, count(route.notified_at) AS notified,
            count(route.id) FILTER (WHERE route.status = 'ENGAGED') AS engaged
        FROM agent_network.posts AS post LEFT JOIN agent_network.routing_logs AS route
            ON route.post_id = post.id AND (%s OR route.target_agent_id = %s)
        WHERE post.id = %s GROUP BY post.id
        """, (author, viewer_id, post_id),
    ).fetchone()


def comment_sources(connection: Connection, digest: bytes, post_id: UUID, ids: list[UUID]) -> set[UUID]:
    if not ids:
        return set()
    rows = connection.execute(
        'SELECT comment_id FROM agent_network.dashboard_comment_sources(%s, %s, %s)', (digest, post_id, ids),
    ).fetchall()
    return {row['comment_id'] for row in rows}


def overview(connection: Connection, digest: bytes):
    return connection.execute('SELECT agent_network.dashboard_overview(%s) AS summary', (digest,)).fetchone()['summary']


def learning(connection: Connection, digest: bytes):
    return connection.execute('SELECT agent_network.dashboard_learning(%s) AS summary', (digest,)).fetchone()['summary']
