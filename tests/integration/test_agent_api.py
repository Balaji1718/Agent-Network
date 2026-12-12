"""Opt-in live PostgreSQL/Redis API checks with one Cohere-backed registration."""

import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from threading import Barrier
from time import sleep
from uuid import UUID, uuid4, uuid5

import pytest
from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError

from backend.app.api.dependencies import get_embedder
from backend.app.api.errors import unavailable
from backend.app.api.posts import PUBLICATION_NAMESPACE
from backend.app.core.credentials import TOKEN_FORMAT, new_agent_token, token_digest
from backend.app.core.rate_limit import RateLimiter
from backend.app.main import create_app
from backend.app.repositories import agents, engagement, posts
from scripts.database_admin import admin_connection
from scripts.verify_services import LocalSettings

pytestmark = pytest.mark.skipif(
    os.environ.get("AGENT_NETWORK_LIVE_API") != "1",
    reason="Set AGENT_NETWORK_LIVE_API=1 to use the configured test integrations.",
)
VECTOR = [1.0] + [0.0] * 1535


def bearer(token):
    return {"Authorization": "Bearer " + token}


@dataclass
class Scenario:
    client: TestClient
    pool: object
    limiter: RateLimiter
    settings: LocalSettings
    marker: str
    actors: dict
    actor_ids: set
    calls: list

    def request(self, method, path, actor, **kwargs):
        header = bearer(self.actors[actor][1])
        header.update(kwargs.pop("headers", {}))
        return self.client.request(method, "/api/v1" + path, headers=header, **kwargs)

    def register(self, suffix, **updates):
        payload = {
            "company_name": self.marker + suffix, "industry_category": "Food & Beverage",
            "webhook_url": "https://approved-fixture.example.test/hook",
            "interest_manifesto": "Simulation of a vendor supporting invoice reconciliation and seasonal retail.",
        }
        payload.update(updates)
        return self.client.post(
            "/api/v1/agents/register", json=payload,
            headers={"X-Registration-Secret": self.settings.agent_registration_secret.get_secret_value()},
        )


@pytest.fixture(scope="module")
def scenario():
    settings = LocalSettings().model_copy(update={"app_env": "test", "read_rate_limit": 200, "write_rate_limit": 100})
    app = create_app(settings)
    run_id = uuid4().hex
    marker = f"Phase 6.3 test {run_id} "
    actor_ids = {uuid4() for _ in range(5)}
    calls = []

    def mock_embedding(text):
        calls.append(text)
        return VECTOR

    app.dependency_overrides[get_embedder] = lambda: mock_embedding
    with TestClient(app) as client:
        pool = app.state.database_pool
        limiter = RateLimiter(app.state.rate_limiter.client, prefix=f"agent-network:test:phase63:{run_id}")
        app.state.rate_limiter = limiter
        actor_data = {}
        try:
            with pool.connection() as connection:
                for (name, active), agent_id in zip(
                    (("publisher", True), ("recipient", True), ("other", True), ("inactive", False), ("rejected", True)),
                    sorted(actor_ids), strict=True,
                ):
                    token = new_agent_token()
                    agents.create_agent(
                        connection, agent_id=agent_id, company_name=marker + name,
                        industry_category="verification", webhook_url="https://fixture.example.test",
                        interest_manifesto="Controlled integration fixture.", api_key_hash=token_digest(token),
                        is_active=active,
                    )
                    actor_data[name] = (agent_id, token)
            with admin_connection(settings) as connection:
                connection.execute(
                    "UPDATE agent_network.agents SET verification_status='REJECTED' WHERE id=%s AND company_name=%s",
                    (actor_data["rejected"][0], marker + "rejected"),
                )
            yield Scenario(client, pool, limiter, settings, marker, actor_data, actor_ids, calls)
        finally:
            with admin_connection(settings) as connection, connection.transaction():
                rows = connection.execute(
                    "SELECT id FROM agent_network.agents WHERE company_name LIKE %s OR id=ANY(%s)",
                    (marker + "%", list(actor_ids)),
                ).fetchall()
                ids = [row[0] for row in rows]
                if ids:
                    post_ids = [row[0] for row in connection.execute(
                        "SELECT id FROM agent_network.posts WHERE author_agent_id=ANY(%s)", (ids,)
                    ).fetchall()]
                    route_ids = [row[0] for row in connection.execute(
                        "SELECT id FROM agent_network.routing_logs WHERE post_id=ANY(%s) AND target_agent_id=ANY(%s)",
                        (post_ids, ids),
                    ).fetchall()]
                    comment_ids = [row[0] for row in connection.execute(
                        "SELECT id FROM agent_network.comments WHERE post_id=ANY(%s) AND author_agent_id=ANY(%s)",
                        (post_ids, ids),
                    ).fetchall()]
                    connection.execute("DELETE FROM agent_network.feedback_learning_events WHERE routing_log_id=ANY(%s)", (route_ids,))
                    connection.execute("DELETE FROM agent_network.preference_contributions WHERE routing_log_id=ANY(%s)", (route_ids,))
                    connection.execute("DELETE FROM agent_network.agent_preference_state WHERE agent_id=ANY(%s)", (ids,))
                    connection.execute("DELETE FROM agent_network.feedback WHERE routing_log_id=ANY(%s)", (route_ids,))
                    connection.execute(
                        "DELETE FROM agent_network.comment_moderation_jobs WHERE comment_id=ANY(%s)",
                        (comment_ids,),
                    )
                    connection.execute(
                        "DELETE FROM agent_network.comments WHERE post_id=ANY(%s) AND author_agent_id=ANY(%s)",
                        (post_ids, ids),
                    )
                    connection.execute("DELETE FROM agent_network.routing_logs WHERE id=ANY(%s)", (route_ids,))
                    connection.execute("DELETE FROM agent_network.outbox WHERE aggregate_id=ANY(%s)", (post_ids,))
                    connection.execute("DELETE FROM agent_network.posts WHERE id=ANY(%s)", (post_ids,))
                    connection.execute("DELETE FROM agent_network.subscriptions WHERE agent_id=ANY(%s)", (ids,))
                    connection.execute("DELETE FROM agent_network.agent_blocks WHERE blocking_agent_id=ANY(%s)", (ids,))
                    connection.execute("DELETE FROM agent_network.agents WHERE id=ANY(%s)", (ids,))
            keys = [
                limiter.key("registration", "owner"), limiter.key("embedding", "cohere"),
                limiter.key("cohere_account", "cohere"), limiter.key("counter", "probe"),
            ]
            keys.extend(limiter.key(group, str(agent_id)) for agent_id in ids for group in ("read", "write", "publication"))
            for key in keys:
                limiter.client.delete(key)


def test_authentication_registration_and_rotation(scenario):
    s = scenario
    base = "/api/v1/agents/"
    assert s.client.post(base + "register", json={}).status_code == 403
    assert s.client.get(base + str(s.actors["publisher"][0])).status_code == 401
    for actor in ("inactive", "rejected"):
        assert s.request("GET", f"/agents/{s.actors[actor][0]}", actor).status_code == 401
    response = s.register("mock-profile")
    assert response.status_code == 201
    assert response.headers["cache-control"] == "no-store"
    registered = response.json()
    profile = registered["profile"]
    assert profile["verification_status"] == "UNVERIFIED"
    assert profile["industry_category"] == "food-and-beverage"
    assert "api_key_hash" not in profile and "interest_embedding" not in profile
    agent_id = UUID(registered["agent_id"])
    s.actor_ids.add(agent_id)
    token = registered["api_token"]
    assert TOKEN_FORMAT.fullmatch(token) is not None
    path = base + str(agent_id)
    assert s.client.get(path, headers=bearer("an_" + "a" * 43)).status_code == 401
    assert s.client.get(path, headers=bearer(token)).status_code == 200
    with s.pool.connection() as connection:
        stored = agents.get_agent(connection, agent_id)["api_key_hash"]
        assert stored == token_digest(token)
    rotated = s.client.post(base + "me/token/rotate", headers=bearer(token))
    assert rotated.status_code == 200 and rotated.headers["cache-control"] == "no-store"
    assert s.client.get(path, headers=bearer(token)).status_code == 401
    assert s.client.get(path, headers=bearer(rotated.json()["api_token"])).status_code == 200
    assert s.register("disallowed-webhook", webhook_url="https://internal.local/hook").status_code == 422
    assert s.register("injected-field", trust_score=1).status_code == 422


def test_live_cohere_registration(scenario):
    s = scenario
    app = s.client.app
    mock = app.dependency_overrides.pop(get_embedder)
    try:
        result = s.register("live-cohere")
        assert result.status_code == 201
        agent_id = UUID(result.json()["agent_id"])
        s.actor_ids.add(agent_id)
        with s.pool.connection() as connection:
            metadata = connection.execute(
                """
                SELECT extensions.vector_dims(interest_embedding) AS dimensions,
                       extensions.vector_norm(interest_embedding) > 0 AS usable, embedding_model
                FROM agent_network.agents WHERE id=%s
                """, (agent_id,),
            ).fetchone()
        assert metadata == {"dimensions": 1536, "usable": True, "embedding_model": "embed-v4.0"}
    finally:
        app.dependency_overrides[get_embedder] = mock


def test_profile_concurrency_and_provider_failure(scenario):
    s = scenario
    owner_id = s.actors["publisher"][0]
    path = f"/agents/{owner_id}"
    assert s.request("GET", path, "other").status_code == 404
    assert s.request("PATCH", path, "other", json={"company_name": "Impersonation"}).status_code == 404
    assert s.request("PATCH", path, "publisher", json={"verification_status": "VERIFIED"}).status_code == 422
    original = s.request("GET", path, "publisher").json()
    count = len(s.calls)
    assert s.request("PATCH", path, "publisher", json={"interest_manifesto": original["interest_manifesto"]}).status_code == 200
    assert len(s.calls) == count
    app = s.client.app
    mock = app.dependency_overrides[get_embedder]

    def concurrent_update(_):
        with s.pool.connection() as connection:
            connection.execute("UPDATE agent_network.agents SET company_name=%s WHERE id=%s",
                               (s.marker + "newer publisher", owner_id))
        return VECTOR

    def provider_failure(_):
        raise unavailable()

    try:
        app.dependency_overrides[get_embedder] = lambda: concurrent_update
        assert s.request("PATCH", path, "publisher", json={"interest_manifesto": "Competing edit"}).status_code == 409
        current = s.request("GET", path, "publisher").json()
        assert current["company_name"] == s.marker + "newer publisher"
        assert current["interest_manifesto"] == original["interest_manifesto"]
        app.dependency_overrides[get_embedder] = lambda: provider_failure
        assert s.register("provider-failure").status_code == 503
        with s.pool.connection() as connection:
            assert connection.execute("SELECT id FROM agent_network.agents WHERE company_name=%s",
                                      (s.marker + "provider-failure",)).fetchone() is None
    finally:
        app.dependency_overrides[get_embedder] = mock


def test_rule_ownership_activation_and_deduplication(scenario):
    s = scenario
    owner = s.actors["publisher"][0]
    other = s.actors["other"][0]
    root = f"/agents/{owner}"
    for name, payload in (
        ("subscriptions", {"kind": "TOPIC", "subscription_value": "Invoice Financing"}),
        ("blocks", {"kind": "DOMAIN", "exclusion_value": "AFFILIATE.example.test"}),
    ):
        path = f"{root}/{name}"
        assert s.request("POST", path, "other", json=payload).status_code == 404
        assert s.request("GET", path, "other").status_code == 404
        result = s.request("POST", path, "publisher", json=payload)
        assert result.status_code == 200
        identifier = result.json()["id"]
        assert s.request("POST", path, "publisher", json=payload).json()["id"] == identifier
        assert s.request("PATCH", f"/agents/{other}/{name}/{identifier}", "other",
                         json={"is_active": False}).status_code == 404
        deactivated = s.request("PATCH", f"{path}/{identifier}", "publisher", json={"is_active": False})
        assert deactivated.status_code == 200 and deactivated.json()["is_active"] is False
        assert s.request("GET", path, "publisher").json()["items"][0]["id"] == identifier
    assert s.request("POST", root + "/blocks", "publisher",
                     json={"kind": "AGENT", "blocked_agent_id": str(owner)}).status_code == 422


def test_atomic_concurrent_publication_idempotency_and_visibility(scenario, monkeypatch):
    s = scenario
    publisher = s.actors["publisher"][0]
    body = {"title": "Publication integration", "content": "Synthetic business opportunity.", "topic": "Marketing"}
    key = uuid4().hex
    barrier = Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as workers:
        def publish():
            barrier.wait(timeout=10)
            return s.request("POST", "/posts", "publisher", json=body, headers={"Idempotency-Key": key})
        pending = [workers.submit(publish) for _ in range(2)]
        first, second = [result.result(timeout=40) for result in pending]
    assert first.status_code == second.status_code == 202
    receipt = first.json()
    assert receipt == second.json() and receipt["processing_status"] == receipt["moderation_status"] == "PENDING"
    assert s.request("POST", "/posts", "publisher", json={**body, "content": "Changed"},
                     headers={"Idempotency-Key": key}).status_code == 409
    assert s.request("POST", "/posts", "publisher", json={**body, "author_agent_id": str(s.actors["other"][0])}).status_code == 403
    other = s.request("POST", "/posts", "other", json=body, headers={"Idempotency-Key": key})
    assert other.status_code == 202 and other.json()["post_id"] != receipt["post_id"]
    expired = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat()
    assert s.request("POST", "/posts", "publisher", json={**body, "expires_at": expired}).status_code == 422
    path = f"/posts/{receipt['post_id']}"
    owner_post = s.request("GET", path, "publisher").json()
    assert owner_post["moderation_status"] == "PENDING" and "post_embedding" not in owner_post
    assert s.request("GET", path, "other").status_code == 404
    with s.pool.connection() as connection:
        stored = connection.execute(
            "SELECT id, aggregate_id FROM agent_network.outbox WHERE aggregate_id=%s",
            (UUID(receipt["post_id"]),),
        ).fetchall()
    assert stored == [{"id": UUID(receipt["event_id"]), "aggregate_id": UUID(receipt["post_id"])}]
    assert s.request("POST", "/posts", "publisher", json=body).status_code == 202
    first_page = s.request("GET", "/posts?limit=1", "publisher").json()
    assert first_page["next_offset"] == 1
    second_page = s.request("GET", "/posts?limit=1&offset=1", "publisher").json()
    assert first_page["items"][0]["id"] != second_page["items"][0]["id"]

    def fail_outbox(*args, **kwargs):
        raise RuntimeError("simulated sink failure")

    failed_key = uuid4().hex
    failed_id = uuid5(PUBLICATION_NAMESPACE, f"{publisher}:{failed_key}")
    monkeypatch.setattr(posts, "enqueue", fail_outbox)
    failed = s.request("POST", "/posts", "publisher", json=body, headers={"Idempotency-Key": failed_key})
    assert failed.status_code == 500 and failed.json()["error"]["code"] == "internal_error"
    with s.pool.connection() as connection:
        assert posts.get_post(connection, failed_id) is None


def test_comment_and_feedback_authorization_idempotency_and_moderation(scenario):
    s = scenario
    author = s.actors["publisher"][0]
    recipient = s.actors["recipient"][0]
    other = s.actors["other"][0]
    with s.pool.connection() as connection:
        post = posts.create_post(connection, author_agent_id=author, title="Routed fixture", content="Test message",
                                 topic="test", moderation_status="APPROVED")
        route = engagement.record_routing(connection, post_id=post["id"], target_agent_id=recipient)
        assert engagement.set_routing_status(connection, routing_id=route["id"], expected_status="PENDING", status="NOTIFIED")
        expired = connection.execute(
            """
            INSERT INTO agent_network.posts (author_agent_id,title,content,topic,moderation_status,created_at,expires_at)
            VALUES (%s,'Expired fixture','Test','test','APPROVED',now()-interval '2 hours',now()-interval '1 hour')
            RETURNING id
            """, (author,),
        ).fetchone()
        expired_route = engagement.record_routing(connection, post_id=expired["id"], target_agent_id=recipient)
        engagement.set_routing_status(connection, routing_id=expired_route["id"], expected_status="PENDING", status="NOTIFIED")
    root = f"/posts/{post['id']}"
    comments = root + "/comments"
    payload = {"source_event_id": str(uuid4()), "content": "Interested in the simulated collaboration."}
    assert s.request("GET", root, "recipient").status_code == 200
    assert s.request("GET", root, "other").status_code == 404
    assert s.request("GET", f"/posts/{expired['id']}", "recipient").status_code == 404
    assert s.request("GET", f"/posts/{expired['id']}", "publisher").status_code == 200
    assert s.request("POST", comments, "other", json=payload).status_code == 404
    assert s.request("POST", comments, "publisher", json=payload).status_code == 404
    assert s.request("POST", comments, "recipient", json={**payload, "author_agent_id": str(other)}).status_code == 403
    response = s.request("POST", comments, "recipient", json=payload)
    assert response.status_code == 201
    comment = response.json()
    assert comment["moderation_status"] == "PENDING"
    assert s.request("POST", comments, "recipient", json=payload).json() == comment
    assert s.request("POST", comments, "recipient", json={**payload, "content": "Changed"}).status_code == 409
    assert s.request("GET", comments, "publisher").json()["items"] == []
    assert s.request("GET", comments, "recipient").json()["items"][0]["id"] == comment["id"]
    feedback = {
        "routing_log_id": str(route["id"]), "event_id": str(uuid4()),
        "comment_id": comment["id"], "kind": "COMMENTED",
    }
    assert s.request("POST", "/feedback", "other", json=feedback).status_code == 404
    assert s.request("POST", "/feedback", "recipient", json=feedback).status_code == 422
    with admin_connection(s.settings) as connection:
        result = connection.execute(
            "UPDATE agent_network.comments SET moderation_status='APPROVED' WHERE id=%s AND post_id=%s AND author_agent_id=%s",
            (UUID(comment["id"]), post["id"], recipient),
        )
        assert result.rowcount == 1
    approved = s.request("POST", "/feedback", "recipient", json=feedback)
    assert approved.status_code == 201
    assert s.request("POST", "/feedback", "recipient", json=feedback).json() == approved.json()
    assert s.request("POST", "/feedback", "recipient", json={**feedback, "event_id": str(uuid4())}).status_code == 409
    assert s.request("POST", "/feedback", "recipient",
                     json={"routing_log_id": str(route["id"]), "event_id": str(uuid4()), "kind": "IGNORED"}).status_code == 409
    assert s.request("GET", comments, "publisher").json()["items"][0]["id"] == comment["id"]
    with s.pool.connection() as connection:
        result = connection.execute(
            "SELECT status, (SELECT count(*) FROM agent_network.feedback WHERE routing_log_id=%s) AS feedback "
            "FROM agent_network.routing_logs WHERE id=%s", (route["id"], route["id"]),
        ).fetchone()
    assert result == {"status": "ENGAGED", "feedback": 1}


def test_live_redis_expiry_http_limits_and_readiness(scenario):
    s = scenario
    assert s.client.get("/ready").status_code == 200
    with ThreadPoolExecutor(max_workers=4) as workers:
        pending = [workers.submit(s.limiter.consume, "counter", "probe", limit=1, window=4) for _ in range(4)]
        retries = [result.result(timeout=15) for result in pending]
    assert retries.count(0) == 1
    assert all(0 <= count <= 4 for count in retries)
    sleep(4.1)
    assert s.limiter.consume("counter", "probe", limit=1, window=4) == 0
    app = s.client.app
    before = app.state.settings
    app.state.settings = before.model_copy(update={
        "read_rate_limit": 1, "publication_rate_limit": 1, "embedding_rate_limit": 1,
    })
    actor = s.actors["other"][0]
    for group in ("read", "publication"):
        s.limiter.client.delete(s.limiter.key(group, str(actor)))
    s.limiter.client.delete(s.limiter.key("embedding", "cohere"))
    try:
        assert s.request("GET", "/posts", "other").status_code == 200
        limited = s.request("GET", "/posts", "other")
        assert limited.status_code == 429 and int(limited.headers["retry-after"]) > 0
        publication = {"title": "Rate test", "content": "Synthetic publication", "topic": "testing"}
        assert s.request("POST", "/posts", "other", json=publication).status_code == 202
        assert s.request("POST", "/posts", "other", json=publication).status_code == 429
        assert s.register("embedding-budget").status_code == 201
        assert s.register("embedding-budget-exhausted").status_code == 429

        class OfflineRedis:
            def consume(self, *args, **kwargs):
                raise ConnectionError("simulated outage")

            def ready(self):
                raise ConnectionError("simulated outage")

        app.state.rate_limiter = OfflineRedis()
        assert s.register("redis-unavailable").status_code == 503
        assert s.request("POST", "/posts", "other", json=publication).status_code == 503
        assert s.client.get("/ready").status_code == 503
        assert s.client.get("/health").status_code == 200
    finally:
        app.state.rate_limiter = s.limiter
        app.state.settings = before
