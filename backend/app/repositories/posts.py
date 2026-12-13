from collections.abc import Sequence
from datetime import datetime
from uuid import UUID, uuid4

from pgvector import Vector
from psycopg import Connection

from .outbox import enqueue

POST_FIELDS = """
    post.id, post.author_agent_id, author.company_name AS author_company_name,
    post.title, post.content, post.topic, post.moderation_status,
    post.processing_status, post.expires_at, post.created_at, post.updated_at
"""
RECIPIENT_VISIBILITY = """
    post.moderation_status = 'APPROVED'
    AND (post.expires_at IS NULL OR post.expires_at > statement_timestamp())
    AND EXISTS (
        SELECT 1 FROM agent_network.routing_logs AS route
        WHERE route.post_id = post.id AND route.target_agent_id = %(viewer)s
            AND route.notified_at IS NOT NULL AND route.status IN ('NOTIFIED', 'ENGAGED', 'IGNORED')
    )
"""


def create_post(
    connection: Connection, *, author_agent_id: UUID, title: str, content: str, topic: str,
    post_id: UUID | None = None, expires_at: datetime | None = None,
    embedding: Sequence[float] | None = None, moderation_status: str = "PENDING",
):
    return connection.execute(
        """
        INSERT INTO agent_network.posts (
            id, author_agent_id, title, content, topic, expires_at, post_embedding,
            embedding_model, moderation_status
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *
        """,
        (
            post_id or uuid4(), author_agent_id, title, content, topic, expires_at,
            Vector(embedding) if embedding is not None else None,
            "embed-v4.0" if embedding is not None else None, moderation_status,
        ),
    ).fetchone()


def get_post(connection: Connection, post_id: UUID):
    return connection.execute(
        "SELECT * FROM agent_network.posts WHERE id = %s", (post_id,)
    ).fetchone()


def create_post_with_event(
    connection: Connection, *, author_agent_id: UUID, title: str, content: str, topic: str,
    post_id: UUID | None = None, event_id: UUID | None = None, expires_at: datetime | None = None,
):
    post_id = post_id or uuid4()
    event_id = event_id or uuid4()
    with connection.transaction():
        post = create_post(
            connection, author_agent_id=author_agent_id, title=title, content=content, topic=topic,
            post_id=post_id, expires_at=expires_at,
        )
        event = enqueue(
            connection, event_id=event_id, event_type="post.published", aggregate_id=post_id,
            payload={"post_id": str(post_id), "author_agent_id": str(author_agent_id)},
        )
    return post, event


def get_publication(connection: Connection, post_id: UUID, agent_id: UUID):
    return connection.execute(
        f"""
        SELECT {POST_FIELDS}, event.id AS event_id FROM agent_network.posts AS post
        JOIN agent_network.agents AS author ON author.id = post.author_agent_id
        JOIN agent_network.outbox AS event ON event.aggregate_id = post.id AND event.event_type = 'post.published'
        WHERE post.id = %s AND post.author_agent_id = %s
        """, (post_id, agent_id),
    ).fetchone()


def get_visible_post(connection: Connection, post_id: UUID, viewer: UUID):
    return connection.execute(
        f"""
        SELECT {POST_FIELDS} FROM agent_network.posts AS post
        JOIN agent_network.agents AS author ON author.id = post.author_agent_id
        WHERE post.id = %(post_id)s AND (post.author_agent_id = %(viewer)s OR ({RECIPIENT_VISIBILITY}))
        """, {"post_id": post_id, "viewer": viewer},
    ).fetchone()


def list_visible_posts(connection: Connection, viewer: UUID, *, limit: int, offset: int):
    return connection.execute(
        f"""
        SELECT {POST_FIELDS} FROM agent_network.posts AS post
        JOIN agent_network.agents AS author ON author.id = post.author_agent_id
        WHERE post.author_agent_id = %(viewer)s OR ({RECIPIENT_VISIBILITY})
        ORDER BY post.created_at DESC, post.id DESC LIMIT %(limit)s OFFSET %(offset)s
        """, {"viewer": viewer, "limit": limit, "offset": offset},
    ).fetchall()
