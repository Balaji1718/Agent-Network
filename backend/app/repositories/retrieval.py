from collections.abc import Sequence
from uuid import UUID

from pgvector import Vector
from psycopg import Connection

DENSE_QUERY = """
    SELECT candidate.id,
           candidate.interest_embedding OPERATOR(extensions.<=>) %(embedding)s AS cosine_distance,
           1 - (candidate.interest_embedding OPERATOR(extensions.<=>) %(embedding)s) AS cosine_similarity
    FROM agent_network.agents AS candidate
    WHERE candidate.interest_embedding IS NOT NULL AND candidate.id IN (
        SELECT agent_id FROM agent_network.eligible_agents_for_post(%(post_id)s)
    )
    ORDER BY candidate.interest_embedding OPERATOR(extensions.<=>) %(embedding)s
    LIMIT %(limit)s
"""

LEXICAL_QUERY = """
    SELECT candidate.id, ts_rank_cd(candidate.interest_search, query.terms) AS lexical_score
    FROM agent_network.agents AS candidate
    CROSS JOIN websearch_to_tsquery('pg_catalog.english'::regconfig, %(text)s) AS query(terms)
    WHERE candidate.interest_search @@ query.terms AND candidate.id IN (
        SELECT agent_id FROM agent_network.eligible_agents_for_post(%(post_id)s)
    )
    ORDER BY lexical_score DESC, candidate.id
    LIMIT %(limit)s
"""


def eligible_agents(connection: Connection, post_id: UUID):
    return connection.execute(
        "SELECT agent_id FROM agent_network.eligible_agents_for_post(%s)", (post_id,)
    ).fetchall()


def dense_candidates(connection: Connection, post_id: UUID, embedding: Sequence[float], *, limit: int = 50):
    with connection.transaction():
        connection.execute("SET LOCAL hnsw.iterative_scan = 'strict_order'")
        return connection.execute(
            DENSE_QUERY, {"post_id": post_id, "embedding": Vector(embedding), "limit": limit}
        ).fetchall()


def lexical_candidates(connection: Connection, post_id: UUID, text: str, *, limit: int = 50):
    return connection.execute(
        LEXICAL_QUERY, {"post_id": post_id, "text": text, "limit": limit}
    ).fetchall()
