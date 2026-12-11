from collections.abc import Sequence
from uuid import UUID, uuid4

from pgvector import Vector
from psycopg import Connection


def create_agent(
    connection: Connection, *, company_name: str, industry_category: str,
    webhook_url: str, interest_manifesto: str, agent_id: UUID | None = None,
    embedding: Sequence[float] | None = None, is_active: bool = True,
    api_key_hash: bytes | None = None,
):
    return connection.execute(
        """
        INSERT INTO agent_network.agents (
            id, company_name, industry_category, webhook_url, interest_manifesto,
            interest_embedding, embedding_model, is_active, api_key_hash
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *
        """,
        (
            agent_id or uuid4(), company_name, industry_category, webhook_url, interest_manifesto,
            Vector(embedding) if embedding is not None else None,
            "embed-v4.0" if embedding is not None else None, is_active, api_key_hash,
        ),
    ).fetchone()


def get_agent(connection: Connection, agent_id: UUID):
    return connection.execute(
        "SELECT * FROM agent_network.agents WHERE id = %s", (agent_id,)
    ).fetchone()


def set_subscription(
    connection: Connection, *, agent_id: UUID, kind: str, subscription_value: str, is_active: bool = True,
):
    return connection.execute(
        """
        INSERT INTO agent_network.subscriptions (agent_id, kind, subscription_value, is_active)
        VALUES (%s, %s, %s, %s)
        ON CONFLICT (agent_id, kind, subscription_value) DO UPDATE SET is_active = excluded.is_active
        RETURNING *
        """,
        (agent_id, kind, subscription_value, is_active),
    ).fetchone()


def set_block(
    connection: Connection, *, blocking_agent_id: UUID, kind: str,
    blocked_agent_id: UUID | None = None, exclusion_value: str | None = None,
    is_active: bool = True,
):
    return connection.execute(
        """
        INSERT INTO agent_network.agent_blocks
            (blocking_agent_id, kind, blocked_agent_id, exclusion_value, is_active)
        VALUES (%s, %s, %s, %s, %s)
        ON CONFLICT (blocking_agent_id, kind, blocked_agent_id, exclusion_value)
        DO UPDATE SET is_active = excluded.is_active RETURNING *
        """,
        (blocking_agent_id, kind, blocked_agent_id, exclusion_value, is_active),
    ).fetchone()
