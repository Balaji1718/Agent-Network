"""Measure deployed retrieval SQL in rolled-back temporary PostgreSQL relations."""

import argparse
import json
import math
from statistics import median
from time import perf_counter
from uuid import UUID

from pgvector import Vector
from psycopg import Error, sql

from backend.app.core.database import ApplicationDatabaseError, create_worker_pool
from backend.app.repositories import retrieval
from backend.app.services.ranking import fuse
from scripts.verify_services import LocalSettings


POST_ID = UUID(int=1)
TABLES = ("agents", "posts", "subscriptions", "agent_blocks", "agent_preference_state")
TEMP_TABLES = (
    """CREATE TEMP TABLE agents (
        id uuid, company_name text, industry_category text, webhook_url text, interest_manifesto text,
        interest_embedding extensions.vector(1536), embedding_model text, is_active boolean,
        verification_status text, profile_version bigint DEFAULT 1,
        webhook_host text GENERATED ALWAYS AS (
            lower(substring(webhook_url FROM '^https://([a-zA-Z0-9][a-zA-Z0-9.-]*)'))
        ) STORED,
        interest_search tsvector GENERATED ALWAYS AS (
            setweight(to_tsvector('pg_catalog.english'::regconfig, interest_manifesto), 'A') ||
            setweight(to_tsvector('pg_catalog.english'::regconfig, company_name || ' ' || industry_category), 'B')
        ) STORED
    ) ON COMMIT DROP""",
    """CREATE TEMP TABLE posts (
        id uuid, author_agent_id uuid, title text, content text, topic text,
        moderation_status text, expires_at timestamptz
    ) ON COMMIT DROP""",
    """CREATE TEMP TABLE subscriptions (
        agent_id uuid, kind text, subscription_value text, is_active boolean DEFAULT true
    ) ON COMMIT DROP""",
    """CREATE TEMP TABLE agent_blocks (
        blocking_agent_id uuid, blocked_agent_id uuid, kind text, exclusion_value text, is_active boolean DEFAULT true
    ) ON COMMIT DROP""",
    """CREATE TEMP TABLE agent_preference_state (
        agent_id uuid, profile_version bigint, learned_embedding extensions.vector(1536),
        effective_embedding extensions.vector(1536), adaptive_weight numeric(5,4), applied_feedback_count integer
    ) ON COMMIT DROP""",
)
INDEXES = (
    "ALTER TABLE pg_temp.agents ADD PRIMARY KEY (id)",
    "ALTER TABLE pg_temp.posts ADD PRIMARY KEY (id)",
    "ALTER TABLE pg_temp.agent_preference_state ADD PRIMARY KEY (agent_id)",
    "CREATE INDEX bench_dense_hnsw ON pg_temp.agents USING hnsw (interest_embedding extensions.vector_cosine_ops)",
    "CREATE INDEX bench_effective_hnsw ON pg_temp.agent_preference_state USING hnsw "
    "(effective_embedding extensions.vector_cosine_ops)",
    "CREATE INDEX bench_interest_gin ON pg_temp.agents USING gin (interest_search)",
    "CREATE INDEX bench_industry ON pg_temp.agents (industry_category, id) WHERE is_active",
    "CREATE INDEX bench_subscription ON pg_temp.subscriptions (kind, subscription_value, agent_id) WHERE is_active",
    "CREATE INDEX bench_blocks ON pg_temp.agent_blocks (blocked_agent_id, blocking_agent_id) "
    "WHERE is_active AND blocked_agent_id IS NOT NULL",
)


def isolated(query: str) -> str:
    return query.replace("agent_network.", "pg_temp.")


def populate(connection, size):
    function = connection.execute(
        "SELECT pg_get_functiondef('agent_network.eligible_agents_for_post(uuid)'::regprocedure) AS ddl"
    ).fetchone()["ddl"]
    for ddl in TEMP_TABLES:
        connection.execute(ddl)
    connection.execute(isolated(function))
    connection.execute(
        """
        INSERT INTO pg_temp.agents (id, company_name, industry_category, webhook_url, interest_manifesto,
                                    interest_embedding, embedding_model, is_active, verification_status)
        SELECT md5(i::text)::uuid, 'Synthetic company ' || i, 'payments', 'https://fixture.example.test/' || i,
               CASE WHEN mod(i, 3) = 0 THEN 'payments fraud detection and merchant authorizations'
                    ELSE 'independent warehouse fulfillment and freight operations' END,
               ARRAY(SELECT sin(i * d * 0.013 + d * 0.034)::real FROM generate_series(1, 1536) AS d)
                   ::extensions.vector,
               'embed-v4.0', mod(i, 10) <> 0, CASE WHEN mod(i, 31) = 0 THEN 'REJECTED' ELSE 'UNVERIFIED' END
        FROM generate_series(1, %s) AS i
        """, (size,),
    )
    connection.execute(
        """
        INSERT INTO pg_temp.posts (id, author_agent_id, title, content, topic, moderation_status)
        VALUES (%s, md5('1')::uuid, 'Payment fraud detection', 'Merchant card authorizations', 'payments', 'APPROVED')
        """, (POST_ID,),
    )
    connection.execute(
        """
        INSERT INTO pg_temp.subscriptions (agent_id, kind, subscription_value)
        SELECT md5(i::text)::uuid, CASE WHEN mod(i, 4) = 0 THEN 'TOPIC' ELSE 'INDUSTRY' END, 'payments'
        FROM generate_series(2, %s, 2) AS i
        """, (size,),
    )
    connection.execute(
        """
        INSERT INTO pg_temp.agent_blocks (blocking_agent_id, blocked_agent_id, kind)
        SELECT md5(i::text)::uuid, md5('1')::uuid, 'AGENT' FROM generate_series(14, %s, 14) AS i
        """, (size,),
    )
    connection.execute(
        """
        INSERT INTO pg_temp.agent_preference_state (agent_id, profile_version, learned_embedding,
                                                   effective_embedding, adaptive_weight, applied_feedback_count)
        SELECT base.id, CASE WHEN mod(i, 19) = 0 THEN 2 ELSE 1 END,
               shifted.interest_embedding, shifted.interest_embedding, 0.10, 4
        FROM generate_series(3, %s, 3) AS i
        JOIN pg_temp.agents AS base ON base.id = md5(i::text)::uuid
        JOIN pg_temp.agents AS shifted ON shifted.id = md5((i - 1)::text)::uuid
        """, (size,),
    )
    start = perf_counter()
    for ddl in INDEXES:
        connection.execute(ddl)
    index_seconds = perf_counter() - start
    for table in TABLES:
        connection.execute(sql.SQL("ANALYZE pg_temp.{}").format(sql.Identifier(table)))
    footprint = connection.execute(
        "SELECT sum(pg_total_relation_size(oid)) AS bytes FROM pg_class WHERE relnamespace = pg_my_temp_schema() "
        "AND relname = ANY(%s)", (list(TABLES),),
    ).fetchone()["bytes"]
    return index_seconds, int(footprint)


def latency(operation):
    start = perf_counter()
    rows = operation()
    return rows, (perf_counter() - start) * 1000


def plan_nodes(node):
    yield node
    for child in node.get("Plans", ()):
        yield from plan_nodes(child)


def explain(connection, statement, parameters):
    plan = connection.execute(
        "EXPLAIN (ANALYZE, BUFFERS, TIMING OFF, FORMAT JSON) " + isolated(statement), parameters,
    ).fetchone()["QUERY PLAN"][0]
    return {
        "server_ms": plan["Execution Time"],
        "nodes": list(dict.fromkeys(node["Node Type"] for node in plan_nodes(plan["Plan"]))),
        "indexes": sorted({node["Index Name"] for node in plan_nodes(plan["Plan"]) if "Index Name" in node}),
        "local_hits": plan["Plan"].get("Local Hit Blocks", 0),
        "local_reads": plan["Plan"].get("Local Read Blocks", 0),
    }


def measure(connection, settings, size, reps):
    index_seconds, footprint = populate(connection, size)
    query_vector = Vector([math.sin(4 * d * .013 + d * .034) for d in range(1, 1537)])
    eligibility_args = (POST_ID, settings.exact_search_limit)
    dense_args = {"post_id": POST_ID, "embedding": query_vector, "limit": settings.dense_candidate_limit}
    adaptive_args = {**dense_args, "limit": settings.adaptive_candidate_limit}
    lexical_args = {"post_id": POST_ID, "headline": "Payment fraud detection", "content": "Merchant card authorizations",
                    "limit": settings.lexical_candidate_limit}
    def query(statement, parameters):
        return connection.execute(isolated(statement), parameters).fetchall()

    def ann(statement, parameters):
        with connection.transaction():
            connection.execute("SET LOCAL hnsw.iterative_scan = 'strict_order'")
            return query(statement, parameters)

    eligibility, = query(retrieval.ELIGIBILITY_SUMMARY_QUERY, eligibility_args)
    eligible_count = eligibility["count"]
    all_ids = {row["agent_id"] for row in query(
        "SELECT agent_id FROM agent_network.eligible_agents_for_post(%s)", (POST_ID,),
    )}
    assert len(all_ids) == eligible_count > 0
    exact_args = {**adaptive_args, "ids": eligibility["bounded_ids"]}
    bounded = eligible_count <= settings.exact_search_limit

    def exact():
        return query(retrieval.ADAPTIVE_EXACT_QUERY, exact_args)

    def old_adaptive():
        rows = ann(retrieval.ADAPTIVE_QUERY, adaptive_args)
        if bounded and len(rows) < min(eligible_count, settings.adaptive_candidate_limit):
            return exact()
        return rows

    operations = {
        "eligibility": lambda: query(retrieval.ELIGIBILITY_SUMMARY_QUERY, eligibility_args),
        "dense": lambda: ann(retrieval.DENSE_QUERY, dense_args),
        "lexical": lambda: query(retrieval.LEXICAL_ROUTING_QUERY, lexical_args),
        "adaptive_before": old_adaptive,
        "adaptive_after": exact if bounded else lambda: ann(retrieval.ADAPTIVE_QUERY, adaptive_args),
    }
    samples = {name: [] for name in operations}
    results = {name: operation() for name, operation in operations.items()}
    for i in range(reps):
        order = list(operations) if i % 2 == 0 else list(reversed(operations))
        for name in order:
            results[name], elapsed = latency(operations[name])
            samples[name].append(elapsed)
    for name, cap in (("dense", settings.dense_candidate_limit), ("lexical", settings.lexical_candidate_limit),
                      ("adaptive_before", settings.adaptive_candidate_limit), ("adaptive_after", settings.adaptive_candidate_limit)):
        ids = [row["id"] for row in results[name]]
        assert len(ids) <= cap and len(ids) == len(set(ids)) and set(ids) <= all_ids
    assert results["adaptive_before"] == results["adaptive_after"]
    baseline = fuse(results["dense"], results["lexical"], k=settings.rrf_k, limit=settings.hybrid_candidate_budget)
    adaptive = fuse(results["dense"], results["lexical"], adaptive=results["adaptive_after"],
                    k=settings.rrf_k, limit=settings.hybrid_candidate_budget)
    assert len(baseline) <= settings.hybrid_candidate_budget and len(adaptive) <= settings.hybrid_candidate_budget

    connection.execute("SET LOCAL hnsw.iterative_scan = 'strict_order'")
    plans = {
        "eligibility": explain(connection, retrieval.ELIGIBILITY_SUMMARY_QUERY, eligibility_args),
        "dense": explain(connection, retrieval.DENSE_QUERY, dense_args),
        "lexical": explain(connection, retrieval.LEXICAL_ROUTING_QUERY, lexical_args),
        "adaptive_ann": explain(connection, retrieval.ADAPTIVE_QUERY, adaptive_args),
    }
    if bounded:
        plans["adaptive_exact"] = explain(connection, retrieval.ADAPTIVE_EXACT_QUERY, exact_args)
    connection.execute("SET LOCAL enable_seqscan = off")
    connection.execute("SET LOCAL enable_sort = off")
    plans["dense_hnsw_diagnostic"] = explain(connection, retrieval.DENSE_QUERY, dense_args)
    plans["adaptive_hnsw_diagnostic"] = explain(connection, retrieval.ADAPTIVE_QUERY, adaptive_args)
    return {
        "agents": size, "eligible": eligible_count, "trial_count": reps, "indexes_seconds": round(index_seconds, 3),
        "temporary_relation_bytes": footprint, "adaptive_path": "bounded exact" if bounded else "ANN",
        "client_median_ms": {name: round(median(values), 3) for name, values in samples.items()},
        "counts": {**{name: len(results[name]) for name in operations if name != "eligibility"},
                   "fused_baseline": len(baseline), "fused_adaptive": len(adaptive)},
        "plans": plans,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sizes", nargs="+", type=int, choices=(100, 1000, 10000), default=(100, 1000))
    args = parser.parse_args()
    settings = LocalSettings()
    try:
        with create_worker_pool(settings) as pool, pool.connection() as connection:
            info = connection.execute(
                "SELECT current_setting('server_version') AS postgres, pg_database_size(current_database()) AS database_bytes, "
                "(SELECT extversion FROM pg_extension WHERE extname = 'vector') AS pgvector"
            ).fetchone()
            print(json.dumps(info), flush=True)
            connection.commit()
            for size in args.sizes:
                with connection.transaction(force_rollback=True):
                    connection.execute("SET LOCAL statement_timeout = '40s'")
                    connection.execute("SET LOCAL lock_timeout = '4s'")
                    connection.execute("SET LOCAL maintenance_work_mem = '32MB'")
                    connection.execute("SET LOCAL max_parallel_maintenance_workers = 0")
                    result = measure(connection, settings, size, reps=5)
                assert not connection.execute(
                    "SELECT EXISTS (SELECT FROM pg_class WHERE relnamespace = pg_my_temp_schema() AND relname = ANY(%s)) "
                    "AS remains", (list(TABLES),),
                ).fetchone()["remains"]
                connection.commit()
                print(json.dumps({**result, "temporary_tables_removed": True}), flush=True)
    except Error as error:
        print(f"Benchmark stopped (SQLSTATE {error.sqlstate or 'unavailable'}).")
        return 1
    except ApplicationDatabaseError:
        print("Benchmark stopped because the restricted PostgreSQL connection was unavailable.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
