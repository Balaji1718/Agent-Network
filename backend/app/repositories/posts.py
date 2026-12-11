from collections.abc import Sequence
from datetime import datetime
from uuid import UUID, uuid4

from pgvector import Vector
from psycopg import Connection

from .outbox import enqueue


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
