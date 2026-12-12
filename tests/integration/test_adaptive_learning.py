"""Opt-in PostgreSQL checks for feedback learning; no AI provider or Redis calls."""

import os
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from pgvector import Vector
from pgvector.psycopg import register_vector

from backend.app.core.database import create_application_pool, create_learning_pool
from backend.app.repositories import agents, engagement, posts, routing
from backend.app.repositories import feedback_learning
from backend.app.workers.learning_worker import LearningWorker
from scripts.database_admin import admin_connection
from scripts.verify_services import LocalSettings

pytestmark = pytest.mark.skipif(
    os.environ.get("AGENT_NETWORK_LIVE_LEARNING") != "1",
    reason="Set AGENT_NETWORK_LIVE_LEARNING=1 to run isolated PostgreSQL learning tests.",
)
BASE_VECTOR = [1.0] + [0.0] * 1535
POST_VECTOR = [0.0, 1.0] + [0.0] * 1534


class LearningSite:
    def __init__(self, settings, app_pool, learning_pool):
        self.settings = settings
        self.app_pool = app_pool
        self.learning_pool = learning_pool
        self.label = uuid4().hex[:12]
        self.agent_ids = []
        self.post_ids = []
        self.outbox_ids = []
        self.routing_ids = []
        self.feedback_ids = []
        self.comment_ids = []
        self.trust_event_ids = []
        self.publisher_id = None
        self.recipient_id = None

    def agent(self, label):
        agent_id = uuid4()
        self.agent_ids.append(agent_id)
        with self.app_pool.connection() as connection:
            agents.create_agent(
                connection, agent_id=agent_id,
                company_name=f"{label} learning fixture {self.label}",
                industry_category=f"learning-{self.label}",
                webhook_url=f"https://learning-{self.label}.example.test/fixture",
                interest_manifesto="Interested in payment partnerships.",
                embedding=BASE_VECTOR,
            )
        return agent_id

    def route(self, *, kind: str, final_status: str):
        if self.publisher_id is None or self.recipient_id is None:
            raise RuntimeError("Learning fixture agents are not initialized.")
        post_id, event_id, feedback_id = uuid4(), uuid4(), uuid4()
        self.post_ids.append(post_id)
        self.outbox_ids.append(event_id)
        self.feedback_ids.append(feedback_id)
        with self.app_pool.connection() as connection:
            posts.create_post_with_event(
                connection, author_agent_id=self.publisher_id, post_id=post_id, event_id=event_id,
                title="Synthetic payment partnership", content="Seeking a payment campaign partner.",
                topic="payments",
            )
            route = engagement.record_routing(
                connection, post_id=post_id, target_agent_id=self.recipient_id, rerank_score=.80,
            )
            routing_id = route["id"]
            self.routing_ids.append(routing_id)
            assert engagement.set_routing_status(
                connection, routing_id=routing_id, expected_status="PENDING", status="NOTIFIED",
            )
            engagement.record_feedback(
                connection, routing_log_id=routing_id, event_id=feedback_id, kind=kind,
            )
            assert engagement.set_routing_status(
                connection, routing_id=routing_id, expected_status="NOTIFIED", status=final_status,
            )
        with admin_connection(self.settings) as connection:
            register_vector(connection)
            connection.execute(
                """
                UPDATE agent_network.posts SET moderation_status = 'APPROVED',
                    processing_status = 'PROCESSED', post_embedding = %s, embedding_model = 'embed-v4.0'
                WHERE id = %s
                """,
                (Vector(POST_VECTOR), post_id),
            )
        return routing_id, feedback_id

    def extra_feedback(self, routing_id, *, kind: str, comment: bool = False):
        if self.recipient_id is None:
            raise RuntimeError("Learning fixture recipient is not initialized.")
        event_id = uuid4()
        self.feedback_ids.append(event_id)
        comment_id = uuid4() if comment else None
        if comment_id is not None:
            self.comment_ids.append(comment_id)
            with admin_connection(self.settings) as connection:
                post_id = connection.execute(
                    "SELECT post_id FROM agent_network.routing_logs WHERE id = %s", (routing_id,)
                ).fetchone()[0]
                connection.execute(
                    """
                    INSERT INTO agent_network.comments
                        (id, post_id, author_agent_id, source_event_id, content, moderation_status)
                    VALUES (%s, %s, %s, %s, %s, 'APPROVED')
                    """,
                    (
                        comment_id, post_id, self.recipient_id, uuid4(),
                        "A synthetic professional response for the learning test.",
                    ),
                )
        with self.app_pool.connection() as connection:
            engagement.record_feedback(
                connection, routing_log_id=routing_id, event_id=event_id,
                kind=kind, comment_id=comment_id,
            )
        return event_id

    def close(self):
        with admin_connection(self.settings) as connection, connection.transaction():
            connection.execute("DELETE FROM agent_network.trust_evidence WHERE event_id = ANY(%s)", (self.trust_event_ids,))
            connection.execute(
                "DELETE FROM agent_network.feedback_learning_events WHERE feedback_event_id = ANY(%s)",
                (self.feedback_ids,),
            )
            connection.execute(
                "DELETE FROM agent_network.preference_contributions WHERE routing_log_id = ANY(%s)",
                (self.routing_ids,),
            )
            connection.execute(
                "DELETE FROM agent_network.agent_preference_state WHERE agent_id = ANY(%s)",
                (self.agent_ids,),
            )
            connection.execute("DELETE FROM agent_network.feedback WHERE event_id = ANY(%s)", (self.feedback_ids,))
            connection.execute(
                "DELETE FROM agent_network.comment_moderation_jobs WHERE comment_id = ANY(%s)",
                (self.comment_ids,),
            )
            connection.execute("DELETE FROM agent_network.comments WHERE id = ANY(%s)", (self.comment_ids,))
            connection.execute("DELETE FROM agent_network.routing_logs WHERE id = ANY(%s)", (self.routing_ids,))
            connection.execute("DELETE FROM agent_network.outbox WHERE id = ANY(%s)", (self.outbox_ids,))
            connection.execute("DELETE FROM agent_network.posts WHERE id = ANY(%s)", (self.post_ids,))
            connection.execute("DELETE FROM agent_network.agents WHERE id = ANY(%s)", (self.agent_ids,))


@pytest.fixture
def learning_site():
    settings = LocalSettings()
    with create_application_pool(settings) as app_pool, create_learning_pool(settings) as learning_pool:
        site = LearningSite(settings, app_pool, learning_pool)
        try:
            site.publisher_id = site.agent("Publisher")
            site.recipient_id = site.agent("Recipient")
            yield site
        finally:
            site.close()


def test_live_learning_is_idempotent_concurrent_and_requires_repeated_ignores(learning_site):
    site = learning_site
    settings = site.settings.model_copy(update={"learning_batch_size": 1})
    route_ids = []
    for _ in range(3):
        routing_id, _ = site.route(kind="IGNORED", final_status="IGNORED")
        route_ids.append(routing_id)
    duplicate_id = site.extra_feedback(route_ids[0], kind="IGNORED")

    workers = [LearningWorker(site.learning_pool, settings) for _ in range(2)]
    totals: dict[str, int] = {}
    with site.learning_pool.connection():
        with site.learning_pool.connection():
            pass
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda worker: worker.run_once(), workers))
    for outcome in results:
        for key, value in outcome.items():
            totals[key] = totals.get(key, 0) + value
    for _ in range(4):
        outcome = workers[0].run_once()
        for key, value in outcome.items():
            totals[key] = totals.get(key, 0) + value

    assert totals["applied"] == 3
    assert totals["duplicate"] == 1
    with site.learning_pool.connection() as connection:
        state = connection.execute(
            "SELECT adaptive_weight, applied_feedback_count FROM agent_network.agent_preference_state "
            "WHERE agent_id = %s", (site.recipient_id,),
        ).fetchone()
        ledger = connection.execute(
            "SELECT disposition FROM agent_network.feedback_learning_events WHERE feedback_event_id = %s",
            (duplicate_id,),
        ).fetchone()
    assert float(state["adaptive_weight"]) == pytest.approx(.02)
    assert state["applied_feedback_count"] == 3
    assert ledger["disposition"] == "DUPLICATE"


def test_live_comment_supersedes_engagement_and_profile_change_reanchors(learning_site):
    site = learning_site
    settings = site.settings
    routing_id, first_event_id = site.route(kind="ENGAGED", final_status="ENGAGED")
    worker = LearningWorker(site.learning_pool, settings)
    assert worker.run_once()["applied"] == 1
    with site.learning_pool.connection() as connection:
        before = connection.execute(
            "SELECT adaptive_weight, applied_feedback_count FROM agent_network.agent_preference_state "
            "WHERE agent_id = %s", (site.recipient_id,),
        ).fetchone()
    assert float(before["adaptive_weight"]) == pytest.approx(.025)
    assert before["applied_feedback_count"] == 1

    comment_event_id = site.extra_feedback(routing_id, kind="COMMENTED", comment=True)
    assert worker.run_once()["applied"] == 1
    with site.learning_pool.connection() as connection:
        after = connection.execute(
            "SELECT adaptive_weight, applied_feedback_count FROM agent_network.agent_preference_state "
            "WHERE agent_id = %s", (site.recipient_id,),
        ).fetchone()
        contribution = connection.execute(
            "SELECT signal_kind, feedback_event_id FROM agent_network.preference_contributions "
            "WHERE routing_log_id = %s", (routing_id,),
        ).fetchone()
    assert float(after["adaptive_weight"]) == pytest.approx(.05)
    assert after["applied_feedback_count"] == 1
    assert contribution == {"signal_kind": "COMMENTED", "feedback_event_id": comment_event_id}

    stale_route, stale_event_id = site.route(kind="ENGAGED", final_status="ENGAGED")
    assert stale_route != routing_id
    with admin_connection(settings) as connection:
        register_vector(connection)
        connection.execute(
            """
            UPDATE agent_network.agents SET interest_manifesto = %s, interest_embedding = %s,
                embedding_model = 'embed-v4.0' WHERE id = %s
            """,
            ("Updated synthetic profile.", Vector(BASE_VECTOR), site.recipient_id),
        )
    with site.learning_pool.connection() as connection:
        reset = connection.execute(
            "SELECT adaptive_weight, applied_feedback_count, profile_version "
            "FROM agent_network.agent_preference_state WHERE agent_id = %s", (site.recipient_id,),
        ).fetchone()
    assert float(reset["adaptive_weight"]) == 0
    assert reset["applied_feedback_count"] == 0
    assert reset["profile_version"] == 2

    late_event_id = site.extra_feedback(stale_route, kind="COMMENTED", comment=True)
    assert worker.run_once()["stale_profile"] == 2
    with site.learning_pool.connection() as connection:
        stale = connection.execute(
            "SELECT disposition FROM agent_network.feedback_learning_events WHERE feedback_event_id = %s",
            (stale_event_id,),
        ).fetchone()
        late = connection.execute(
            "SELECT disposition, reason_code FROM agent_network.feedback_learning_events WHERE feedback_event_id = %s",
            (late_event_id,),
        ).fetchone()
        state = connection.execute(
            "SELECT applied_feedback_count FROM agent_network.agent_preference_state WHERE agent_id = %s",
            (site.recipient_id,),
        ).fetchone()
        trust_before = connection.execute(
            "SELECT trust_score FROM agent_network.agents WHERE id = %s", (site.recipient_id,),
        ).fetchone()["trust_score"]
    assert stale["disposition"] == "STALE_PROFILE"
    assert late == {"disposition": "STALE_PROFILE", "reason_code": "notification_preceded_profile"}
    assert state["applied_feedback_count"] == 0
    assert float(trust_before) == pytest.approx(.5)

    trust_event_id = uuid4()
    site.trust_event_ids.append(trust_event_id)
    with admin_connection(settings) as connection:
        connection.execute(
            """
            INSERT INTO agent_network.trust_evidence
                (event_id, agent_id, evidence_kind, evidence_reference)
            VALUES (%s, %s, 'VERIFIED_PROTOCOL_COMPLIANCE', 'synthetic_test')
            """,
            (trust_event_id, site.recipient_id),
        )
    assert worker.run_once()["trust_evidence_applied"] == 1
    assert worker.run_once()["trust_evidence_applied"] == 0
    with site.learning_pool.connection() as connection:
        trust_after = connection.execute(
            "SELECT trust_score FROM agent_network.agents WHERE id = %s", (site.recipient_id,),
        ).fetchone()["trust_score"]
    assert float(trust_after) == pytest.approx(.51)
    assert first_event_id != comment_event_id


def test_live_trust_evidence_waits_for_locked_predecessor(learning_site):
    site = learning_site
    older, newer = uuid4(), uuid4()
    site.trust_event_ids.extend((older, newer))
    with admin_connection(site.settings) as connection, connection.transaction():
        connection.execute("UPDATE agent_network.agents SET trust_score = 1 WHERE id = %s", (site.recipient_id,))
        connection.execute(
            """
            INSERT INTO agent_network.trust_evidence (event_id, agent_id, evidence_kind, evidence_reference, created_at)
            VALUES (%s, %s, 'VERIFIED_PROTOCOL_COMPLIANCE', 'synthetic_test', statement_timestamp() - interval '1 second'),
                   (%s, %s, 'CONFIRMED_SECURITY_VIOLATION', 'synthetic_test', statement_timestamp())
            """, (older, site.recipient_id, newer, site.recipient_id),
        )
    worker = LearningWorker(site.learning_pool, site.settings)
    with site.learning_pool.connection() as connection:
        connection.execute("SELECT event_id FROM agent_network.trust_evidence WHERE event_id = %s FOR UPDATE", (older,))
        assert worker.run_once()["trust_evidence_applied"] == 0
    assert worker.run_once()["trust_evidence_applied"] == 1
    assert worker.run_once()["trust_evidence_applied"] == 1
    assert worker.run_once()["trust_evidence_applied"] == 0
    with site.learning_pool.connection() as connection:
        score = connection.execute(
            "SELECT trust_score FROM agent_network.agents WHERE id = %s", (site.recipient_id,),
        ).fetchone()["trust_score"]
    assert float(score) == pytest.approx(.95)


def test_live_learning_rolls_back_contribution_and_reprocesses_after_failure(learning_site, monkeypatch):
    site = learning_site
    route_id, event_id = site.route(kind="ENGAGED", final_status="ENGAGED")
    worker = LearningWorker(site.learning_pool, site.settings)

    def interrupted(*_args):
        raise RuntimeError("Synthetic interruption after contribution insert")

    with monkeypatch.context() as patch:
        patch.setattr(feedback_learning, "_rebuild_state", interrupted)
        with pytest.raises(RuntimeError, match="Synthetic interruption"):
            worker.run_once(agent_ids=[site.recipient_id])

    with site.learning_pool.connection() as connection:
        row = connection.execute(
            "SELECT status FROM agent_network.feedback_learning_events WHERE feedback_event_id = %s", (event_id,),
        ).fetchone()
        assert row["status"] == "PENDING"
        assert connection.execute("SELECT routing_log_id FROM agent_network.preference_contributions WHERE routing_log_id = %s",
                                  (route_id,)).fetchone() is None
    assert worker.run_once(agent_ids=[]).get("applied", 0) == 0
    assert worker.run_once(agent_ids=[site.recipient_id])["applied"] == 1
    assert worker.run_once(agent_ids=[site.recipient_id]).get("applied", 0) == 0
