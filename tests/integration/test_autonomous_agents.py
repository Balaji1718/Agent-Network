"""Opt-in live Phase 6.5 signed delivery and agent interaction."""

import json
import os
from contextlib import asynccontextmanager
from datetime import timedelta
from time import sleep
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from backend.app.agents.platform_api import PlatformAgentAPI
from backend.app.core.credentials import new_agent_token, token_digest
from backend.app.core.database import (
    create_agent_runtime_pool,
    create_application_pool,
    create_delivery_pool,
    create_moderator_pool,
    create_worker_pool,
)
from backend.app.core.rate_limit import RateLimiter, redis_client
from backend.app.main import create_app
from backend.app.repositories import agent_executions, agents, engagement, posts, routing, webhook_deliveries
from backend.app.services.routing_providers import RoutingProviders
from backend.app.services.webhook_receiver import NotificationReceiver
from backend.app.workers.agent_runtime_worker import AgentRuntimeWorker
from backend.app.workers.comment_moderation_worker import CommentModerationWorker
from backend.app.workers.outbox_relay import run_relay_once
from backend.app.workers.routing_worker import RoutingWorker
from backend.app.workers.stream_consumer import StreamConsumer
from backend.app.workers.webhook_delivery import WebhookDeliveryWorker
from scripts.database_admin import admin_connection
from scripts.verify_services import LocalSettings

pytestmark = pytest.mark.skipif(
    os.environ.get("AGENT_NETWORK_LIVE_AUTONOMY") != "1",
    reason="Set AGENT_NETWORK_LIVE_AUTONOMY=1 to run the isolated live Phase 6.5 scenario.",
)


def test_live_signed_delivery_autonomous_decision_and_moderated_api_action(monkeypatch):
    base = LocalSettings()
    run_id = uuid4().hex[:12]
    publisher_id, recipient_id = uuid4(), uuid4()
    publisher_token, recipient_token = new_agent_token(), new_agent_token()
    settings = base.model_copy(update={
        "app_env": "test",
        "simulation_mode": True,
        "simulation_agent_ids": [recipient_id],
        "trusted_platform_api_url": "http://127.0.0.1:8000",
        "routing_stream": f"agent-network:test:phase65:{run_id}",
        "routing_group": f"phase65-{run_id}",
        "rerank_threshold": 0.75,
        "delivery_retry_base_seconds": 0.05,
        "delivery_retry_max_seconds": 1,
        "agent_comment_poll_seconds": 1,
        "agent_execution_lease_seconds": 30,
        "processing_lease_seconds": 30,
        "worker_retry_base_seconds": 0.05,
        "worker_retry_max_seconds": 1,
        "agent_execution_max_attempts": 3,
        "worker_max_attempts": 3,
    })
    label = f"Phase 6.5 completion {run_id}"
    limiter_prefix = f"agent-network:test:phase65:{run_id}:quota"
    post_id = event_id = route_id = delivery_id = None
    with (
        create_application_pool(settings) as app_pool,
        create_worker_pool(settings) as worker_pool,
        create_delivery_pool(settings) as delivery_pool,
        create_agent_runtime_pool(settings) as agent_pool,
        create_moderator_pool(settings) as moderator_pool,
        redis_client(settings) as redis,
    ):
        try:
            with app_pool.connection() as connection:
                agents.create_agent(
                    connection,
                    agent_id=publisher_id,
                    company_name=label + " publisher",
                    industry_category="retail-distribution",
                    webhook_url=f"https://publisher-{run_id}.example.test/hook",
                    interest_manifesto="A synthetic independent retail publisher.",
                    is_active=True,
                    api_key_hash=token_digest(publisher_token),
                )
                agents.create_agent(
                    connection,
                    agent_id=recipient_id,
                    company_name="Digital Payments for Harvest Festival Food Delivery",
                    industry_category="digital-payments",
                    webhook_url=f"https://recipient-{run_id}.example.test/hook",
                    interest_manifesto=(
                        "We provide digital payments for harvest festival food delivery. We can co-fund 5% off "
                        "all food deliveries at checkout, provide payment cashback, and support festival merchant promotions."
                    ),
                    is_active=True,
                    api_key_hash=token_digest(recipient_token),
                )
                agents.set_subscription(
                    connection, agent_id=recipient_id, kind="TOPIC", subscription_value="harvest-delivery",
                )

            api_app = create_app(settings)
            limiter = RateLimiter(redis, prefix=limiter_prefix)

            @asynccontextmanager
            async def test_lifespan(application):
                application.state.database_pool = app_pool
                application.state.rate_limiter = limiter
                yield

            api_app.router.lifespan_context = test_lifespan
            with TestClient(api_app) as api_client:

                def api_transport(request):
                    response = api_client.request(
                        request.method,
                        request.url.path + (f"?{request.url.query}" if request.url.query else ""),
                        headers=dict(request.headers),
                        content=request.content,
                    )
                    if response.status_code >= 500:
                        body = response.json()
                        error_code = body.get("error", {}).get("code", "unknown")
                        raise AssertionError(
                            f"Local platform API returned HTTP {response.status_code} ({error_code})."
                        )
                    return httpx.Response(
                        response.status_code,
                        headers=dict(response.headers),
                        content=response.content,
                        request=request,
                    )

                api_factory = lambda api_token, agent_id: PlatformAgentAPI(
                    settings, api_token, agent_id, transport=httpx.MockTransport(api_transport),
                )
                publication = api_client.post(
                    "/api/v1/posts",
                    headers={
                        "Authorization": f"Bearer {publisher_token}",
                        "Idempotency-Key": f"phase65-{run_id}",
                    },
                    json={
                        "title": "Digital payments partner for harvest festival food delivery",
                        "content": (
                            "Seeking a digital payments provider for harvest festival food delivery. We want to "
                            "co-fund 5% off all food deliveries at checkout, provide payment cashback, and "
                            "support festival merchant promotions."
                        ),
                        "topic": "harvest-delivery",
                    },
                )
                assert publication.status_code == 202, publication.text
                receipt = publication.json()
                post_id, event_id = UUID(receipt["post_id"]), UUID(receipt["event_id"])
                with worker_pool.connection() as connection:
                    routing.set_moderation(connection, post_id, "APPROVED")

                providers = RoutingProviders(settings, limiter)
                routing_worker = RoutingWorker(worker_pool, providers, settings)
                relay_results = run_relay_once(
                    worker_pool, redis, settings, event_ids=[event_id],
                )
                assert [result.outcome for result in relay_results] == ["published"]
                consumer = StreamConsumer(worker_pool, redis, settings)
                consumer.ensure_group()
                assert consumer.receive_once() == (1, 0)
                routing_results = routing_worker.run_once()
                assert len(routing_results) == 1
                assert routing_results[0].outcome == "processed"
                assert routing_results[0].selected == [recipient_id], (
                    routing_results[0].scores, routing_results[0].selected,
                )
                assert routing_results[0].scores[recipient_id] >= settings.rerank_threshold == 0.75

                with admin_connection(settings) as connection:
                    connection.row_factory = dict_row
                    with connection.transaction():
                        route = connection.execute(
                            """
                            SELECT id, status, rerank_score FROM agent_network.routing_logs
                            WHERE post_id=%s AND target_agent_id=%s
                            """,
                            (post_id, recipient_id),
                        ).fetchone()
                        delivery_id = connection.execute(
                            """
                            SELECT id FROM agent_network.webhook_deliveries
                            WHERE routing_log_id=%s AND event_id=%s
                            """,
                            (route["id"], event_id),
                        ).fetchone()["id"]
                route_id = route["id"]
                assert route["status"] == "PENDING" and route["rerank_score"] >= 0.75

                with delivery_pool.connection() as connection:
                    initial_delivery_claim = webhook_deliveries.claim_due(
                        connection, 1, timedelta(seconds=30),
                    )
                assert len(initial_delivery_claim) == 1
                assert initial_delivery_claim[0]["id"] == delivery_id
                with admin_connection(settings) as connection:
                    updated = connection.execute(
                        """
                        UPDATE agent_network.webhook_deliveries
                        SET lease_expires_at=clock_timestamp()-interval '1 second'
                        WHERE id=%s AND claim_token=%s
                        """,
                        (delivery_id, initial_delivery_claim[0]["claim_token"]),
                    )
                    assert updated.rowcount == 1
                with delivery_pool.connection() as connection:
                    recovered_delivery_claim = webhook_deliveries.claim_due(
                        connection, 1, timedelta(seconds=30),
                    )
                assert len(recovered_delivery_claim) == 1
                assert recovered_delivery_claim[0]["id"] == delivery_id
                assert recovered_delivery_claim[0]["attempt_count"] == 2
                assert recovered_delivery_claim[0]["claim_token"] != initial_delivery_claim[0]["claim_token"]

                delivery_worker = WebhookDeliveryWorker(delivery_pool, settings)
                signed_requests = []
                original_post = delivery_worker.simulation_transport.post

                def capture_signed_request(url, agent_id, body, headers):
                    signed_requests.append((body, headers))
                    return original_post(url, agent_id, body, headers)

                delivery_worker.simulation_transport.post = capture_signed_request
                delivery_result = delivery_worker.process(recovered_delivery_claim[0])
                assert delivery_result.outcome == "delivered" and delivery_result.http_status == 202
                assert len(signed_requests) == 1
                assert NotificationReceiver(delivery_pool, settings).accept(
                    *signed_requests[0],
                ).duplicate

                with agent_pool.connection() as connection:
                    initial_execution_claim = agent_executions.claim_due(
                        connection, 1, timedelta(seconds=30), [recipient_id],
                    )
                assert len(initial_execution_claim) == 1
                initial_execution = initial_execution_claim[0]
                assert initial_execution["attempt_count"] == 1
                with admin_connection(settings) as connection:
                    updated = connection.execute(
                        """
                        UPDATE agent_network.agent_executions
                        SET lease_expires_at=clock_timestamp()-interval '1 second'
                        WHERE id=%s AND claim_token=%s
                        """,
                        (initial_execution["id"], initial_execution["claim_token"]),
                    )
                    assert updated.rowcount == 1
                with agent_pool.connection() as connection:
                    recovered_execution_claim = agent_executions.claim_due(
                        connection, 1, timedelta(seconds=30), [recipient_id],
                    )
                assert len(recovered_execution_claim) == 1
                recovered_execution = recovered_execution_claim[0]
                assert recovered_execution["id"] == initial_execution["id"]
                assert recovered_execution["claimed_from_status"] == "CLAIMED"
                assert recovered_execution["attempt_count"] == 1
                assert recovered_execution["claim_token"] != initial_execution["claim_token"]

                moderation_verdicts = []
                moderate_comment = providers.moderate_comment

                def capture_moderation(context):
                    verdict = moderate_comment(context)
                    moderation_verdicts.append(verdict.model_dump(mode="json"))
                    return verdict

                monkeypatch.setattr(providers, "moderate_comment", capture_moderation)
                runtime = AgentRuntimeWorker(
                    agent_pool,
                    providers,
                    settings,
                    api_factory=api_factory,
                    token_loader=lambda _agent_id, _settings: recipient_token,
                )
                moderation = CommentModerationWorker(moderator_pool, providers, settings)
                execution_result = runtime.process(recovered_execution)
                assert execution_result["outcome"] == "waiting_moderation"
                with agent_pool.connection() as connection:
                    execution = connection.execute(
                        """
                        SELECT status, decision_payload, comment_id, result_code
                        FROM agent_network.agent_executions WHERE delivery_id=%s
                        """,
                        (delivery_id,),
                    ).fetchone()
                assert execution["decision_payload"]["action"] == "ENGAGED"
                generated_comment = execution["decision_payload"]["comment"]
                assert generated_comment and len(generated_comment) <= settings.comment_max_length
                assert any(
                    term in generated_comment.casefold()
                    for term in ("delivery", "cashback", "festival", "promotion", "payment")
                )
                assert execution["comment_id"] is not None

                moderation_results = moderation.run_once()
                assert len(moderation_results) == 1 and moderation_results[0].outcome == "completed"
                assert moderation_verdicts == [{"verdict": "APPROVE", "reason": "OK"}]
                sleep(settings.agent_comment_poll_seconds + 0.1)
                completion = runtime.run_once()
                assert len(completion) == 1
                assert completion[0]["outcome"] == "completed" and completion[0]["code"] == "commented"

                with api_factory(recipient_token, recipient_id) as authorized_api:
                    visible_comment = authorized_api.comment_status(post_id, execution["comment_id"])
                assert visible_comment.id == execution["comment_id"]
                assert visible_comment.author_agent_id == recipient_id
                assert visible_comment.content == generated_comment
                assert visible_comment.moderation_status == "APPROVED"

                with admin_connection(settings) as connection:
                    connection.row_factory = dict_row
                    with connection.transaction():
                        delivery = connection.execute(
                            """
                            SELECT status, attempt_count, last_http_status
                            FROM agent_network.webhook_deliveries WHERE id=%s
                            """,
                            (delivery_id,),
                        ).fetchone()
                        route_state = connection.execute(
                            "SELECT status, notified_at, rerank_score FROM agent_network.routing_logs WHERE id=%s",
                            (route_id,),
                        ).fetchone()
                        feedback = connection.execute(
                            "SELECT kind, comment_id FROM agent_network.feedback WHERE routing_log_id=%s",
                            (route_id,),
                        ).fetchall()
                        comment = connection.execute(
                            """
                            SELECT content, moderation_status FROM agent_network.comments
                            WHERE id=%s AND author_agent_id=%s
                            """,
                            (execution["comment_id"], recipient_id),
                        ).fetchone()
                        moderation_job = connection.execute(
                            """
                            SELECT status, result_code FROM agent_network.comment_moderation_jobs
                            WHERE comment_id=%s
                            """,
                            (execution["comment_id"],),
                        ).fetchone()
                        assert delivery == {
                            "status": "DELIVERED", "attempt_count": 2, "last_http_status": 202,
                        }
                        assert route_state["status"] == "ENGAGED" and route_state["notified_at"] is not None
                        assert route_state["rerank_score"] >= 0.75
                        assert feedback == [{"kind": "COMMENTED", "comment_id": execution["comment_id"]}]
                        assert comment == {
                            "content": generated_comment,
                            "moderation_status": "APPROVED",
                        }
                        assert moderation_job == {"status": "COMPLETED", "result_code": "approved"}
                        print("PHASE65_LIVE_RESULT " + json.dumps({
                            "publication": "POSTED",
                            "provider_calls": providers.calls,
                            "relevance_score": route_state["rerank_score"],
                            "routing_threshold": settings.rerank_threshold,
                            "delivery_status": delivery["status"],
                            "delivery_attempt_count": delivery["attempt_count"],
                            "delivery_http_status": delivery["last_http_status"],
                            "delivery_lease_recovered": True,
                            "agent_lease_recovered": True,
                            "decision": execution["decision_payload"]["action"],
                            "generated_comment": generated_comment,
                            "authorized_api_comment_status": visible_comment.moderation_status,
                            "moderation_verdict": moderation_verdicts[0],
                            "moderation_job_status": moderation_job["status"],
                            "moderation_result_code": moderation_job["result_code"],
                            "feedback": feedback,
                            "execution_status": execution["status"],
                            "execution_result": completion[0]["code"],
                            "routing_status": route_state["status"],
                        }, default=str, sort_keys=True))
        finally:
            with admin_connection(settings) as connection:
                connection.row_factory = dict_row
                with connection.transaction():
                    if post_id is not None:
                        comment_ids = connection.execute(
                            "SELECT id FROM agent_network.comments WHERE post_id=%s AND author_agent_id=%s",
                            (post_id, recipient_id),
                        ).fetchall()
                        ids = [row["id"] for row in comment_ids]
                        connection.execute(
                            "DELETE FROM agent_network.feedback WHERE routing_log_id IN "
                            "(SELECT id FROM agent_network.routing_logs WHERE post_id=%s)",
                            (post_id,),
                        )
                        if event_id is not None:
                            connection.execute(
                                "DELETE FROM agent_network.agent_executions WHERE event_id=%s",
                                (event_id,),
                            )
                        if ids:
                            connection.execute(
                                "DELETE FROM agent_network.comment_moderation_jobs WHERE comment_id=ANY(%s)",
                                (ids,),
                            )
                            connection.execute("DELETE FROM agent_network.comments WHERE id=ANY(%s)", (ids,))
                        if event_id is not None:
                            connection.execute(
                                "DELETE FROM agent_network.webhook_deliveries WHERE event_id=%s",
                                (event_id,),
                            )
                            connection.execute(
                                "DELETE FROM agent_network.routing_events WHERE event_id=%s",
                                (event_id,),
                            )
                        connection.execute(
                            "DELETE FROM agent_network.routing_logs WHERE post_id=%s",
                            (post_id,),
                        )
                        if event_id is not None:
                            connection.execute("DELETE FROM agent_network.outbox WHERE id=%s", (event_id,))
                        connection.execute("DELETE FROM agent_network.posts WHERE id=%s", (post_id,))
                    connection.execute(
                        "DELETE FROM agent_network.subscriptions WHERE agent_id=%s",
                        (recipient_id,),
                    )
                    connection.execute(
                        "DELETE FROM agent_network.agents WHERE id=ANY(%s)",
                        ([publisher_id, recipient_id],),
                    )
            redis.delete(settings.routing_stream)
            for key in redis.scan_iter(match=f"{limiter_prefix}:*"):
                redis.delete(key)


def test_live_postgres_reclaims_expired_delivery_and_agent_leases():
    base = LocalSettings()
    run_id = uuid4().hex[:12]
    publisher_id, recipient_id, post_id, event_id = uuid4(), uuid4(), uuid4(), uuid4()
    settings = base.model_copy(update={
        "app_env": "test",
        "simulation_mode": True,
        "simulation_agent_ids": [recipient_id],
        "delivery_batch_size": 1,
        "delivery_lease_seconds": 30,
        "agent_execution_batch_size": 1,
        "agent_execution_lease_seconds": 30,
    })
    label = f"Phase 6.5 lease recovery {run_id}"
    with (
        create_application_pool(settings) as app_pool,
        create_worker_pool(settings) as worker_pool,
        create_delivery_pool(settings) as delivery_pool,
        create_agent_runtime_pool(settings) as agent_pool,
    ):
        try:
            with app_pool.connection() as connection:
                agents.create_agent(
                    connection,
                    agent_id=publisher_id,
                    company_name=label + " publisher",
                    industry_category="retail",
                    webhook_url=f"https://publisher-{run_id}.example.test/hook",
                    interest_manifesto="Synthetic recovery-test publisher.",
                )
                agents.create_agent(
                    connection,
                    agent_id=recipient_id,
                    company_name=label + " recipient",
                    industry_category="retail",
                    webhook_url=f"https://recipient-{run_id}.example.test/hook",
                    interest_manifesto="Synthetic recovery-test recipient.",
                )
                agents.set_subscription(
                    connection, agent_id=recipient_id, kind="TOPIC", subscription_value="lease-recovery",
                )
                posts.create_post_with_event(
                    connection,
                    post_id=post_id,
                    event_id=event_id,
                    author_agent_id=publisher_id,
                    title="Temporary delivery lease recovery fixture",
                    content="Synthetic database-only fixture; no business or provider result is asserted.",
                    topic="lease-recovery",
                )
                route = engagement.record_routing(
                    connection, post_id=post_id, target_agent_id=recipient_id,
                )
            with worker_pool.connection() as connection:
                routing.set_moderation(connection, post_id, "APPROVED")
            with admin_connection(settings) as connection:
                delivery_id = connection.execute(
                    """
                    INSERT INTO agent_network.webhook_deliveries (routing_log_id, target_agent_id, event_id)
                    VALUES (%s, %s, %s) RETURNING id
                    """,
                    (route["id"], recipient_id, event_id),
                ).fetchone()[0]

            with delivery_pool.connection() as connection:
                initial_delivery = webhook_deliveries.claim_due(
                    connection, 1, timedelta(seconds=30),
                )
            assert len(initial_delivery) == 1
            with admin_connection(settings) as connection:
                updated = connection.execute(
                    """
                    UPDATE agent_network.webhook_deliveries
                    SET lease_expires_at=clock_timestamp()-interval '1 second'
                    WHERE id=%s AND claim_token=%s
                    """,
                    (delivery_id, initial_delivery[0]["claim_token"]),
                )
                assert updated.rowcount == 1
            with delivery_pool.connection() as connection:
                recovered_delivery = webhook_deliveries.claim_due(
                    connection, 1, timedelta(seconds=30),
                )
            assert len(recovered_delivery) == 1
            assert recovered_delivery[0]["id"] == delivery_id
            assert recovered_delivery[0]["attempt_count"] == 2
            assert recovered_delivery[0]["claim_token"] != initial_delivery[0]["claim_token"]
            delivery_result = WebhookDeliveryWorker(delivery_pool, settings).process(recovered_delivery[0])
            assert delivery_result.outcome == "delivered" and delivery_result.http_status == 202

            with agent_pool.connection() as connection:
                initial_execution = agent_executions.claim_due(
                    connection, 1, timedelta(seconds=30), [recipient_id],
                )
            assert len(initial_execution) == 1
            with admin_connection(settings) as connection:
                updated = connection.execute(
                    """
                    UPDATE agent_network.agent_executions
                    SET lease_expires_at=clock_timestamp()-interval '1 second'
                    WHERE id=%s AND claim_token=%s
                    """,
                    (initial_execution[0]["id"], initial_execution[0]["claim_token"]),
                )
                assert updated.rowcount == 1
            with agent_pool.connection() as connection:
                recovered_execution = agent_executions.claim_due(
                    connection, 1, timedelta(seconds=30), [recipient_id],
                )
            assert len(recovered_execution) == 1
            assert recovered_execution[0]["id"] == initial_execution[0]["id"]
            assert recovered_execution[0]["claimed_from_status"] == "CLAIMED"
            assert recovered_execution[0]["claim_token"] != initial_execution[0]["claim_token"]
            print("PHASE65_LEASE_RECOVERY_RESULT " + json.dumps({
                "delivery_expired_lease_reclaimed": True,
                "delivery_attempt_count": recovered_delivery[0]["attempt_count"],
                "delivery_status": delivery_result.outcome,
                "delivery_http_status": delivery_result.http_status,
                "agent_expired_lease_reclaimed": True,
                "agent_execution_reclaimed_from": recovered_execution[0]["claimed_from_status"],
                "rerank_score": None,
                "provider_calls": 0,
            }, sort_keys=True))
        finally:
            with admin_connection(settings) as connection:
                with connection.transaction():
                    connection.execute(
                        "DELETE FROM agent_network.agent_executions WHERE event_id=%s",
                        (event_id,),
                    )
                    connection.execute(
                        "DELETE FROM agent_network.webhook_deliveries WHERE event_id=%s",
                        (event_id,),
                    )
                    connection.execute(
                        "DELETE FROM agent_network.routing_logs WHERE post_id=%s",
                        (post_id,),
                    )
                    connection.execute(
                        "DELETE FROM agent_network.outbox WHERE id=%s",
                        (event_id,),
                    )
                    connection.execute(
                        "DELETE FROM agent_network.posts WHERE id=%s",
                        (post_id,),
                    )
                    connection.execute(
                        "DELETE FROM agent_network.subscriptions WHERE agent_id=%s",
                        (recipient_id,),
                    )
                    connection.execute(
                        "DELETE FROM agent_network.agents WHERE id=ANY(%s)",
                        ([publisher_id, recipient_id],),
                    )
