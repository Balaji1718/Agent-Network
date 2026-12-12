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

ADAPTIVE_QUERY = """
    SELECT state.agent_id AS id,
           state.effective_embedding OPERATOR(extensions.<=>) %(embedding)s AS cosine_distance,
           1 - (state.effective_embedding OPERATOR(extensions.<=>) %(embedding)s) AS cosine_similarity
    FROM agent_network.agent_preference_state AS state
    JOIN agent_network.agents AS candidate ON candidate.id = state.agent_id
    WHERE state.adaptive_weight > 0 AND state.profile_version = candidate.profile_version
        AND candidate.id IN (
            SELECT agent_id FROM agent_network.eligible_agents_for_post(%(post_id)s)
        )
    ORDER BY state.effective_embedding OPERATOR(extensions.<=>) %(embedding)s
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


def eligibility_summary(connection: Connection, post_id: UUID, exact_limit: int):
    return connection.execute(ELIGIBILITY_SUMMARY_QUERY, (post_id, exact_limit)).fetchone()


ELIGIBILITY_SUMMARY_QUERY = """
        WITH eligible AS MATERIALIZED (SELECT agent_id FROM agent_network.eligible_agents_for_post(%s))
        SELECT (SELECT count(*) FROM eligible) AS count,
               ARRAY(SELECT agent_id FROM eligible ORDER BY agent_id LIMIT %s) AS bounded_ids
"""


def dense_exact_bounded(connection: Connection, eligible_ids: list[UUID], embedding: Sequence[float], limit: int):
    return connection.execute(
        """
        SELECT id, interest_embedding OPERATOR(extensions.<=>) %(embedding)s AS cosine_distance,
               1 - (interest_embedding OPERATOR(extensions.<=>) %(embedding)s) AS cosine_similarity
        FROM agent_network.agents WHERE id = ANY(%(ids)s) AND interest_embedding IS NOT NULL
        ORDER BY cosine_distance, id LIMIT %(limit)s
        """, {"embedding": Vector(embedding), "ids": eligible_ids, "limit": limit},
    ).fetchall()


def adaptive_candidates(connection: Connection, post_id: UUID, embedding: Sequence[float], *, limit: int = 50):
    with connection.transaction():
        connection.execute("SET LOCAL hnsw.iterative_scan = 'strict_order'")
        return connection.execute(
            ADAPTIVE_QUERY, {"post_id": post_id, "embedding": Vector(embedding), "limit": limit}
        ).fetchall()


def adaptive_exact_bounded(
    connection: Connection, eligible_ids: list[UUID], embedding: Sequence[float], limit: int,
):
    return connection.execute(
        ADAPTIVE_EXACT_QUERY, {"embedding": Vector(embedding), "ids": eligible_ids, "limit": limit},
    ).fetchall()


ADAPTIVE_EXACT_QUERY = """
        SELECT state.agent_id AS id,
               state.effective_embedding OPERATOR(extensions.<=>) %(embedding)s AS cosine_distance,
               1 - (state.effective_embedding OPERATOR(extensions.<=>) %(embedding)s) AS cosine_similarity
        FROM agent_network.agent_preference_state AS state
        JOIN agent_network.agents AS candidate ON candidate.id = state.agent_id
        WHERE state.agent_id = ANY(%(ids)s) AND state.adaptive_weight > 0
            AND state.profile_version = candidate.profile_version
        ORDER BY state.effective_embedding OPERATOR(extensions.<=>) %(embedding)s, state.agent_id
        LIMIT %(limit)s
"""


LEXICAL_ROUTING_QUERY = """
        WITH lexemes AS MATERIALIZED (
            SELECT lexeme FROM (
                SELECT unnest(tsvector_to_array(to_tsvector('pg_catalog.english'::regconfig, %(headline)s))) AS lexeme, 0 AS priority
                UNION ALL
                SELECT unnest(tsvector_to_array(to_tsvector('pg_catalog.english'::regconfig, left(%(content)s, 2400)))), 1
            ) AS tokens GROUP BY lexeme ORDER BY min(priority), lexeme LIMIT 40
        ), query AS (SELECT string_agg(quote_literal(lexeme), ' | ')::tsquery AS terms FROM lexemes)
        SELECT candidate.id, ts_rank_cd(candidate.interest_search, query.terms) AS lexical_score
        FROM agent_network.agents AS candidate CROSS JOIN query
        WHERE candidate.interest_search @@ query.terms AND candidate.id IN (
            SELECT agent_id FROM agent_network.eligible_agents_for_post(%(post_id)s)
        )
        ORDER BY lexical_score DESC, candidate.id LIMIT %(limit)s
"""


def lexical_routing_candidates(connection: Connection, post_id: UUID, title_and_topic: str, content: str, limit: int):
    return connection.execute(
        LEXICAL_ROUTING_QUERY, {"post_id": post_id, "headline": title_and_topic, "content": content, "limit": limit},
    ).fetchall()


def interest_profiles(connection: Connection, ids: list[UUID]):
    return connection.execute(
        "SELECT id, company_name, industry_category, interest_manifesto FROM agent_network.agents WHERE id = ANY(%s)",
        (ids,),
    ).fetchall()
