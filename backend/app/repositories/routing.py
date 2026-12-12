import json
from uuid import UUID

from pgvector import Vector
from psycopg import Connection


def source_post(connection: Connection, event_id: UUID, *, lock: bool = False):
    locking = "FOR UPDATE OF post" if lock else ""
    return connection.execute(
        f"""
        SELECT post.id, post.author_agent_id, post.title, post.content, post.topic,
               post.post_embedding, post.embedding_model, post.processing_status, post.moderation_status,
               post.expires_at <= clock_timestamp() AS expired,
               publisher.is_active AND publisher.verification_status <> 'REJECTED' AS publisher_eligible
        FROM agent_network.outbox AS event
        JOIN agent_network.posts AS post ON post.id = event.aggregate_id
        JOIN agent_network.agents AS publisher ON publisher.id = post.author_agent_id
        WHERE event.id = %s AND event.event_type = 'post.published' AND event.schema_version = 1
            AND event.payload ->> 'author_agent_id' = post.author_agent_id::text
        {locking}
        """, (event_id,),
    ).fetchone()


def set_processing(connection: Connection, post_id: UUID, status: str) -> bool:
    return connection.execute(
        """
        UPDATE agent_network.posts SET processing_status = %s WHERE id = %s AND processing_status <> 'PROCESSED'
        AND (%s <> 'PROCESSED' OR expires_at IS NULL OR expires_at > clock_timestamp())
        """, (status, post_id, status),
    ).rowcount == 1


def set_moderation(connection: Connection, post_id: UUID, status: str) -> None:
    connection.execute(
        "UPDATE agent_network.posts SET moderation_status = %s WHERE id = %s AND moderation_status = 'PENDING'",
        (status, post_id),
    )


def store_embedding(connection: Connection, post_id: UUID, vector: list[float], model: str) -> None:
    connection.execute(
        """
        UPDATE agent_network.posts SET post_embedding = %s, embedding_model = %s
        WHERE id = %s AND moderation_status = 'APPROVED' AND post_embedding IS NULL
        """, (Vector(vector), model, post_id),
    )


def queue_recipients(connection: Connection, post_id: UUID, event_id: UUID, ranked, limit: int) -> list[UUID]:
    if not ranked:
        return []
    payload = json.dumps([
        {
            "target_agent_id": str(candidate.agent_id), "dense_rank": candidate.dense_rank,
            "vector_similarity": candidate.vector_similarity, "adaptive_rank": candidate.adaptive_rank,
            "adaptive_similarity": candidate.adaptive_similarity, "lexical_rank": candidate.lexical_rank,
            "lexical_score": candidate.lexical_score, "hybrid_rrf_score": candidate.rrf_score,
            "rerank_score": candidate.rerank_score,
        }
        for candidate in ranked
    ], allow_nan=False)
    rows = connection.execute(
        """
        WITH eligible AS (
            SELECT candidate.* FROM jsonb_to_recordset(%(payload)s::jsonb) AS candidate(
                target_agent_id uuid, dense_rank integer, vector_similarity double precision,
                adaptive_rank integer, adaptive_similarity double precision, lexical_rank integer,
                lexical_score real, hybrid_rrf_score double precision, rerank_score double precision
            )
            WHERE candidate.target_agent_id IN (
                SELECT agent_id FROM agent_network.eligible_agents_for_post(%(post)s)
            )
            ORDER BY rerank_score DESC, target_agent_id
            LIMIT %(limit)s
        ), selected AS (
            INSERT INTO agent_network.routing_logs (
                post_id, target_agent_id, dense_rank, vector_similarity, adaptive_rank,
                adaptive_similarity, lexical_rank,
                lexical_score, hybrid_rrf_score, rerank_score, processed_at
            )
            SELECT %(post)s, target_agent_id, dense_rank, vector_similarity, adaptive_rank,
                adaptive_similarity, lexical_rank,
                lexical_score, hybrid_rrf_score, rerank_score, statement_timestamp()
            FROM eligible ON CONFLICT (post_id, target_agent_id) DO NOTHING
            RETURNING id, target_agent_id
        ), jobs AS (
            INSERT INTO agent_network.webhook_deliveries (routing_log_id, target_agent_id, event_id)
            SELECT id, target_agent_id, %(event)s FROM selected
        )
        SELECT selected.target_agent_id FROM selected JOIN eligible USING (target_agent_id)
        ORDER BY eligible.rerank_score DESC, selected.target_agent_id
        """,
        {"payload": payload, "post": post_id, "event": event_id, "limit": limit},
    ).fetchall()
    return [row["target_agent_id"] for row in rows]
