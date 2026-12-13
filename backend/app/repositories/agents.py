from collections.abc import Sequence
from datetime import datetime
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


def authenticate(connection: Connection, digest: bytes):
    return connection.execute(
        """
        SELECT id FROM agent_network.agents
        WHERE api_key_hash = %s AND is_active AND verification_status <> 'REJECTED'
        """, (digest,),
    ).fetchone()


def change_token_hash(
    connection: Connection, agent_id: UUID, *, expected_digest: bytes | None, digest: bytes,
) -> bool:
    result = connection.execute(
        """
        UPDATE agent_network.agents SET api_key_hash = %s
        WHERE id = %s AND api_key_hash IS NOT DISTINCT FROM %s
            AND is_active AND verification_status <> 'REJECTED'
        """, (digest, agent_id, expected_digest),
    )
    return result.rowcount == 1


def update_profile(
    connection: Connection, agent_id: UUID, *, expected_updated_at: datetime,
    company_name: str, industry_category: str, webhook_url: str, interest_manifesto: str,
    embedding: Sequence[float] | None = None,
):
    return connection.execute(
        """
        UPDATE agent_network.agents SET company_name = %(company)s, industry_category = %(industry)s,
            webhook_url = %(webhook)s, interest_manifesto = %(manifesto)s,
            interest_embedding = COALESCE(%(embedding)s, interest_embedding),
            embedding_model = COALESCE(%(model)s, embedding_model)
        WHERE id = %(agent_id)s AND updated_at = %(updated_at)s
            AND is_active AND verification_status <> 'REJECTED'
        RETURNING *
        """,
        {
            "company": company_name, "industry": industry_category, "webhook": webhook_url,
            "manifesto": interest_manifesto, "embedding": Vector(embedding) if embedding is not None else None,
            "model": "embed-v4.0" if embedding is not None else None,
            "agent_id": agent_id, "updated_at": expected_updated_at,
        },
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


def list_subscriptions(connection: Connection, agent_id: UUID, *, limit: int, offset: int):
    return connection.execute(
        """
        SELECT * FROM agent_network.subscriptions WHERE agent_id = %s
        ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s
        """, (agent_id, limit, offset),
    ).fetchall()


def activate_subscription(connection: Connection, agent_id: UUID, subscription_id: UUID, is_active: bool):
    return connection.execute(
        "UPDATE agent_network.subscriptions SET is_active = %s WHERE agent_id = %s AND id = %s RETURNING *",
        (is_active, agent_id, subscription_id),
    ).fetchone()


def list_blocks(connection: Connection, agent_id: UUID, *, limit: int, offset: int):
    return connection.execute(
        """
        SELECT block.*, blocked.company_name AS blocked_company_name
        FROM agent_network.agent_blocks AS block
        LEFT JOIN agent_network.agents AS blocked ON blocked.id = block.blocked_agent_id
        WHERE block.blocking_agent_id = %s
        ORDER BY block.created_at DESC, block.id DESC LIMIT %s OFFSET %s
        """, (agent_id, limit, offset),
    ).fetchall()


def activate_block(connection: Connection, agent_id: UUID, block_id: UUID, is_active: bool):
    return connection.execute(
        "UPDATE agent_network.agent_blocks SET is_active = %s WHERE blocking_agent_id = %s AND id = %s RETURNING *",
        (is_active, agent_id, block_id),
    ).fetchone()
