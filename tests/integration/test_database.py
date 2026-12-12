"""Live Phase 6.2 integration checks, enabled with AGENT_NETWORK_LIVE_DB=1."""

import os
from datetime import timedelta
from time import sleep
from uuid import uuid4

import psycopg
import pytest
from pgvector import Vector
from psycopg import sql

from backend.app.core.database import create_application_pool
from backend.app.repositories import agents, engagement, outbox, posts, retrieval
from scripts.database_admin import admin_connection, migration_lock
from scripts.migrate import load_migrations, migrate, verify_history
from scripts.seed_demo import POSTS, PROFILES, seed_id
from scripts.verify_services import LocalSettings

pytestmark = pytest.mark.skipif(
    os.environ.get("AGENT_NETWORK_LIVE_DB") != "1",
    reason="Set AGENT_NETWORK_LIVE_DB=1 to run live checks against the verified project.",
)


@pytest.fixture(scope="module")
def settings():
    return LocalSettings()


@pytest.fixture(scope="module")
def pool(settings):
    with create_application_pool(settings) as database_pool:
        yield database_pool


@pytest.fixture
def connection(pool):
    with pool.connection() as database, database.transaction(force_rollback=True):
        yield database


def make_agent(connection, label, *, agent_id=None, **options):
    return agents.create_agent(
        connection, agent_id=agent_id, company_name=f"Test simulation {label}",
        industry_category="verification", webhook_url=f"https://{label}.example.test/webhook",
        interest_manifesto="Temporary business test profile for invoice reconciliation", **options,
    )


def make_post(connection, author, **options):
    return posts.create_post(
        connection, author_agent_id=author, title="Synthetic verification post",
        content="Temporary invoice reconciliation integration fixture", topic="verification", **options,
    )


def test_restricted_login_tls_and_default_deny(connection):
    c = connection
    assert c.pgconn.ssl_in_use
    role = c.execute(
        """
        SELECT rolname, rolcanlogin, rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication
            OR rolbypassrls OR rolinherit AS elevated,
            EXISTS (SELECT FROM pg_auth_members WHERE member = pg_roles.oid) AS member
        FROM pg_roles WHERE rolname = current_user
        """
    ).fetchone()
    assert role == {"rolname": "agent_network_app", "rolcanlogin": True, "elevated": False, "member": False}
    schemas = c.execute(
        """
        SELECT nspname, has_schema_privilege(current_user, oid, 'USAGE') AS usage
        FROM pg_namespace WHERE nspname IN ('auth','storage','realtime','vault','graphql','graphql_public')
        """
    ).fetchall()
    assert len(schemas) == 6 and all(not schema["usage"] for schema in schemas)
    assert c.execute(
        """
        SELECT NOT bool_or(relowner = (SELECT oid FROM pg_roles WHERE rolname=current_user)) AS owns_none,
               NOT bool_or(has_table_privilege('anon', oid,'SELECT')
                    OR has_table_privilege('authenticated', oid,'SELECT')) AS data_api_roles_denied
        FROM pg_class WHERE relnamespace='agent_network'::regnamespace AND relkind='r'
        """
    ).fetchone() == {"owns_none": True, "data_api_roles_denied": True}
    assert not c.execute(
        """
        SELECT has_schema_privilege(current_user,'extensions','CREATE')
               OR has_database_privilege(current_user,current_database(),'CREATE') AS can_create
        """
    ).fetchone()["can_create"]
    assert c.execute("SELECT count(*) AS readable FROM agent_network.agents").fetchone()["readable"] > 0
    with pytest.raises(psycopg.errors.InsufficientPrivilege), c.transaction():
        c.execute(sql.SQL("CREATE TABLE agent_network.{} (id integer)").format(sql.Identifier(f"probe_{uuid4().hex}")))
    with pytest.raises(psycopg.errors.InsufficientPrivilege), c.transaction():
        c.execute("SELECT * FROM agent_network.schema_migrations")
    with pytest.raises(psycopg.errors.InsufficientPrivilege), c.transaction():
        c.execute("SELECT * FROM agent_network.webhook_deliveries")
    with pytest.raises(psycopg.errors.InsufficientPrivilege), c.transaction():
        c.execute("SET LOCAL row_security = off")
        c.execute("SELECT id FROM agent_network.agents LIMIT 1")


def test_constraints_and_idempotent_engagement(connection):
    c = connection
    owner = make_agent(c, "owner")
    recipient = make_agent(c, "recipient")
    assert owner["created_at"].tzinfo is not None
    assert owner["updated_at"] == owner["created_at"]
    assert owner["api_key_hash"] is None
    with pytest.raises(psycopg.errors.UniqueViolation), c.transaction():
        make_agent(c, "owner-duplicate", agent_id=owner["id"])
    with pytest.raises(psycopg.errors.DataException), c.transaction():
        make_agent(c, "wrong-dimension", embedding=[1, 2, 3])
    with pytest.raises(psycopg.errors.ForeignKeyViolation), c.transaction():
        make_post(c, uuid4())
    with pytest.raises(psycopg.errors.NotNullViolation), c.transaction():
        c.execute("INSERT INTO agent_network.agents DEFAULT VALUES")
    with pytest.raises(psycopg.errors.CheckViolation), c.transaction():
        agents.set_block(c, blocking_agent_id=owner["id"], kind="AGENT", blocked_agent_id=owner["id"])
    with pytest.raises(psycopg.errors.CheckViolation), c.transaction():
        c.execute(
            """
            INSERT INTO agent_network.posts (author_agent_id,title,content,topic,processing_status)
            VALUES (%s,'test','test','test','PROCESSED')
            """, (owner["id"],),
        )
    first_sub = agents.set_subscription(c, agent_id=recipient["id"], kind="TOPIC", subscription_value="verification")
    assert agents.set_subscription(c, agent_id=recipient["id"], kind="TOPIC",
                                   subscription_value="verification")["id"] == first_sub["id"]
    post = make_post(c, owner["id"])
    assert post["post_embedding"] is None and post["processing_status"] == "PENDING"
    route = engagement.record_routing(c, post_id=post["id"], target_agent_id=recipient["id"], vector_similarity=-0.5)
    assert route["vector_similarity"] == -0.5
    assert engagement.record_routing(c, post_id=post["id"], target_agent_id=recipient["id"])["id"] == route["id"]
    with pytest.raises(psycopg.errors.CheckViolation), c.transaction():
        c.execute("UPDATE agent_network.routing_logs SET vector_similarity=1.01 WHERE id=%s", (route["id"],))
    with pytest.raises(ValueError):
        engagement.set_routing_status(c, routing_id=route["id"], expected_status="PENDING", status="ENGAGED")
    assert engagement.set_routing_status(c, routing_id=route["id"], expected_status="PENDING", status="NOTIFIED")
    assert engagement.set_routing_status(c, routing_id=route["id"], expected_status="NOTIFIED", status="ENGAGED")
    assert not engagement.set_routing_status(c, routing_id=route["id"], expected_status="NOTIFIED", status="IGNORED")
    source_event = uuid4()
    body = {"post_id": post["id"], "author_agent_id": recipient["id"], "source_event_id": source_event}
    note = engagement.persist_comment(c, **body, content="Interested in this test offer")
    assert engagement.persist_comment(c, **body, content="Interested in this test offer")["id"] == note["id"]
    with pytest.raises(ValueError):
        engagement.persist_comment(c, **body, content="A different operation")
    feedback_event = uuid4()
    data = {"routing_log_id": route["id"], "event_id": feedback_event, "kind": "COMMENTED", "comment_id": note["id"]}
    assert engagement.record_feedback(c, **data)["id"] == engagement.record_feedback(c, **data)["id"]
    wrong_note = engagement.persist_comment(
        c, post_id=post["id"], author_agent_id=owner["id"], source_event_id=uuid4(), content="Wrong sender",
    )
    with pytest.raises(psycopg.errors.CheckViolation), c.transaction():
        engagement.record_feedback(
            c, routing_log_id=route["id"], event_id=uuid4(), kind="COMMENTED", comment_id=wrong_note["id"],
        )


def test_real_seed_hybrid_retrieval_and_index_plans(connection):
    c = connection
    profile_ids = {key: seed_id("agent", key) for key in PROFILES}
    post_ids = {key: seed_id("post", key) for key in POSTS}
    profiles = c.execute(
        """
        SELECT id, extensions.vector_dims(interest_embedding) AS dims, embedding_model
        FROM agent_network.agents WHERE id = ANY(%s)
        """, (list(profile_ids.values()),),
    ).fetchall()
    queries = c.execute(
        """
        SELECT id, extensions.vector_dims(post_embedding) AS dims, embedding_model
        FROM agent_network.posts WHERE id = ANY(%s)
        """, (list(post_ids.values()),),
    ).fetchall()
    assert len(profiles) == 8 and len(queries) == 3
    assert all(row["dims"] == 1536 and row["embedding_model"] == "embed-v4.0" for row in profiles + queries)
    key = post_ids["diwali"]
    expected = {profile_ids["flipkart"], profile_ids["phonepe"]}
    found = {row["agent_id"] for row in retrieval.eligible_agents(c, key)}
    assert found.intersection(profile_ids.values()) == expected
    embedding = posts.get_post(c, key)["post_embedding"]
    if isinstance(embedding, Vector):
        embedding = embedding.to_list()
    dense = retrieval.dense_candidates(c, key, embedding)
    lexical = retrieval.lexical_candidates(c, key, "Diwali food delivery")
    assert {row["id"] for row in dense} & set(profile_ids.values()) == expected
    assert {row["id"] for row in lexical} & set(profile_ids.values()) == expected
    assert all(row["lexical_score"] > 0 for row in lexical)
    assert [candidate["cosine_distance"] for candidate in dense] == sorted(
        candidate["cosine_distance"] for candidate in dense
    )
    assert all(candidate["cosine_similarity"] == pytest.approx(1 - candidate["cosine_distance"]) for candidate in dense)
    distances = c.execute(
        """
        SELECT id, interest_embedding OPERATOR(extensions.<=>) %s AS distance
        FROM agent_network.agents WHERE id = ANY(%s)
        """, (Vector(embedding), [*expected, profile_ids["bajaj"]]),
    ).fetchall()
    by_id = {row["id"]: row["distance"] for row in distances}
    assert max(by_id[agent_id] for agent_id in expected) < by_id[profile_ids["bajaj"]]
    indexes = c.execute(
        """
        SELECT indexrelid::regclass::text AS name FROM pg_index
        WHERE indisvalid AND indisready AND indexrelid IN (
            'agent_network.agents_interest_hnsw'::regclass, 'agent_network.agents_interest_gin'::regclass,
            'agent_network.posts_search_gin'::regclass
        )
        """
    ).fetchall()
    assert len(indexes) == 3
    c.execute("SET LOCAL enable_seqscan = off")
    c.execute("SET LOCAL enable_sort = off")
    ann_plan = c.execute(
        "EXPLAIN " + retrieval.DENSE_QUERY, {"post_id": key, "embedding": Vector(embedding), "limit": 50}
    ).fetchall()
    lexical_plan = c.execute(
        """
        EXPLAIN SELECT id FROM agent_network.agents WHERE interest_search @@
            websearch_to_tsquery('pg_catalog.english'::regconfig, 'Diwali food delivery')
        """
    ).fetchall()
    assert any("agents_interest_hnsw" in row["QUERY PLAN"] for row in ann_plan)
    assert any("agents_interest_gin" in row["QUERY PLAN"] for row in lexical_plan)


def clean_outbox_fixture(settings, agent_id, post_ids, event_ids):
    with admin_connection(settings) as administrator, administrator.transaction():
        administrator.execute(
            "DELETE FROM agent_network.outbox WHERE id = ANY(%s) AND aggregate_id = ANY(%s)",
            (event_ids, post_ids),
        )
        administrator.execute(
            "DELETE FROM agent_network.posts WHERE id = ANY(%s) AND author_agent_id = %s", (post_ids, agent_id)
        )
        administrator.execute(
            "DELETE FROM agent_network.agents WHERE id = %s AND company_name LIKE 'Test simulation %%'",
            (agent_id,),
        )


def test_atomic_commit_and_both_rollback_directions(pool, settings):
    agent_id, committed, rejected, event_id, unused_event = (uuid4() for _ in range(5))
    try:
        with pool.connection() as c:
            make_agent(c, "atomic", agent_id=agent_id)
            post, event = posts.create_post_with_event(
                c, author_agent_id=agent_id, title="Atomic publication test", content="Temporary",
                topic="test", post_id=committed, event_id=event_id,
            )
            assert post["id"] == event["aggregate_id"] == committed
        with pool.connection() as c:
            assert posts.get_post(c, committed)["id"] == committed
            assert c.execute("SELECT id FROM agent_network.outbox WHERE id=%s", (event_id,)).fetchone()["id"] == event_id
            with pytest.raises(psycopg.errors.UniqueViolation):
                posts.create_post_with_event(
                    c, author_agent_id=agent_id, title="Duplicate event test", content="Temporary",
                    topic="test", post_id=rejected, event_id=event_id,
                )
            assert posts.get_post(c, rejected) is None
            with pytest.raises(psycopg.errors.ForeignKeyViolation):
                posts.create_post_with_event(
                    c, author_agent_id=uuid4(), title="Missing agent test", content="Temporary",
                    topic="test", post_id=rejected, event_id=unused_event,
                )
            assert c.execute("SELECT id FROM agent_network.outbox WHERE id=%s", (unused_event,)).fetchone() is None
    finally:
        clean_outbox_fixture(settings, agent_id, [committed, rejected], [event_id, unused_event])


def test_concurrent_claims_expiry_and_retry_schedule(pool, settings):
    agent_id = uuid4()
    post_ids = [uuid4(), uuid4()]
    event_ids = [uuid4(), uuid4()]
    event_type = f"test.outbox.{uuid4().hex}"
    try:
        with pool.connection() as c:
            make_agent(c, "claim", agent_id=agent_id)
            for post_id, event_id in zip(post_ids, event_ids, strict=True):
                make_post(c, agent_id, post_id=post_id)
                outbox.enqueue(c, event_id=event_id, event_type=event_type, aggregate_id=post_id, payload={})
            with pytest.raises(psycopg.errors.CheckViolation), c.transaction():
                c.execute("UPDATE agent_network.outbox SET status='FAILED' WHERE id=%s", (event_ids[0],))
        with pool.connection() as first, pool.connection() as second:
            one = outbox.claim(first, event_type=event_type, limit=1, lease=timedelta(seconds=2))[0]
            two = outbox.claim(second, event_type=event_type, limit=1, lease=timedelta(seconds=30))[0]
            assert one["id"] != two["id"] and one["attempt_count"] == two["attempt_count"] == 1
            first.commit()
            second.commit()
            sleep(2.05)
            reclaimed = outbox.claim(first, event_type=event_type, limit=1, lease=timedelta(seconds=20))[0]
            assert reclaimed["id"] == one["id"] and reclaimed["attempt_count"] == 2
            assert not outbox.mark_published(first, event_id=one["id"], claim_token=one["claim_token"])
            assert outbox.mark_failure(first, event_id=one["id"], claim_token=reclaimed["claim_token"],
                                       error_code="synthetic_retry", retry_after=timedelta(minutes=1))
            assert not outbox.claim(first, event_type=event_type, limit=1, lease=timedelta(seconds=20))
            assert outbox.mark_published(second, event_id=two["id"], claim_token=two["claim_token"])
        with pool.connection() as c:
            by_id = {row["id"]: row for row in c.execute(
                "SELECT id,status,next_attempt_at,published_at FROM agent_network.outbox WHERE id=ANY(%s)", (event_ids,)
            ).fetchall()}
            now = c.execute("SELECT statement_timestamp() AS now").fetchone()["now"]
            assert by_id[one["id"]]["status"] == "PENDING" and by_id[one["id"]]["next_attempt_at"] > now
            assert by_id[two["id"]]["status"] == "PUBLISHED" and by_id[two["id"]]["published_at"] is not None
    finally:
        clean_outbox_fixture(settings, agent_id, post_ids, event_ids)


def test_migration_history_is_repeatable(settings):
    files = load_migrations()
    with admin_connection(settings) as administrator, migration_lock(administrator):
        rows = administrator.execute(
            "SELECT version,filename,checksum FROM agent_network.schema_migrations ORDER BY version"
        ).fetchall()
        verify_history(rows, files)
        assert len(rows) == len(files)
        assert migrate(administrator, files) == (len(files), 0)
