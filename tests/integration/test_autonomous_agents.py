"""Opt-in live Phase 6.5 signed delivery and agent interaction."""

import json
import os
from contextlib import asynccontextmanager
from time import sleep
from uuid import uuid4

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
from backend.app.repositories import agents, posts, routing
from backend.app.services.ranking import Candidate
from backend.app.services.routing_providers import RoutingProviders
from backend.app.services.webhook_receiver import NotificationReceiver
from backend.app.workers.agent_runtime_worker import AgentRuntimeWorker
from backend.app.workers.comment_moderation_worker import CommentModerationWorker
from backend.app.workers.webhook_delivery import WebhookDeliveryWorker
from scripts.database_admin import admin_connection
from scripts.verify_services import LocalSettings

pytestmark = pytest.mark.skipif(
    os.environ.get("AGENT_NETWORK_LIVE_AUTONOMY") != "1",
    reason="Set AGENT_NETWORK_LIVE_AUTONOMY=1 to run the isolated live Phase 6.5 scenario.",
)


def test_live_signed_delivery_autonomous_decision_and_moderated_api_action():
    base = LocalSettings()
    run_id = uuid4().hex[:12]
    publisher_id, recipient_id = uuid4(), uuid4()
    event_id, post_id = uuid4(), uuid4()
    token = new_agent_token()
    settings = base.model_copy(update={
        "app_env": "test",
        "simulation_mode": True,
        "simulation_agent_ids": [recipient_id],
        "trusted_platform_api_url": "http://127.0.0.1:8000",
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
    label = f"Phase 6.5 integration {run_id}"
    limiter_prefix = f"agent-network:test:phase65:{run_id}"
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
                    industry_category="retail",
                    webhook_url=f"https://publisher-{run_id}.example.test/hook",
                    interest_manifesto="A synthetic business publisher.",
                    is_active=True,
                )
                agents.create_agent(
                    connection,
                    agent_id=recipient_id,
                    company_name=label + " recipient",
                    industry_category="retail",
                    webhook_url=f"https://recipient-{run_id}.example.test/hook",
                    interest_manifesto=(
                        "We are a retail distribution company seeking seasonal promotions and "
                        "invoice reconciliation partnerships."
                    ),
                    is_active=True,
                    api_key_hash=token_digest(token),
                )
                agents.set_subscription(
                    connection, agent_id=recipient_id, kind="TOPIC", subscription_value="retail-partnerships",
                )
                posts.create_post_with_event(
                    connection,
                    post_id=post_id,
                    event_id=event_id,
                    author_agent_id=publisher_id,
                    title="Retail partnership opportunity",
                    content=(
                        "A retailer is seeking a vendor to support seasonal campaign coordination and "
                        "invoice reconciliation. Please reply with one brief example of how your distribution "
                        "business supports these services and your availability for a partnership."
                    ),
                    topic="retail-partnerships",
                )
            with worker_pool.connection() as connection:
                routing.set_moderation(connection, post_id, "APPROVED")
                selected = routing.queue_recipients(
                    connection, post_id, event_id,
                    [Candidate(recipient_id, dense_rank=1, rrf_score=0.03, rerank_score=0.99)],
                    limit=1,
                )
                assert selected == [recipient_id]
                route = connection.execute(
                    "SELECT id FROM agent_network.routing_logs WHERE post_id=%s AND target_agent_id=%s",
                    (post_id, recipient_id),
                ).fetchone()
                route_id = route["id"]
            with delivery_pool.connection() as connection:
                delivery_id = connection.execute(
                    """
                    SELECT id FROM agent_network.webhook_deliveries
                    WHERE routing_log_id=%s AND event_id=%s
                    """,
                    (route_id, event_id),
                ).fetchone()["id"]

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
                providers = RoutingProviders(settings, limiter)
                delivery_worker = WebhookDeliveryWorker(delivery_pool, settings)
                signed_requests = []
                original_post = delivery_worker.simulation_transport.post

                def capture_signed_request(url, agent_id, body, headers):
                    signed_requests.append((body, headers))
                    return original_post(url, agent_id, body, headers)

                delivery_worker.simulation_transport.post = capture_signed_request
                delivery_results = delivery_worker.run_once()
                assert len(delivery_results) == 1
                assert delivery_results[0].outcome == "delivered"
                assert len(signed_requests) == 1
                assert NotificationReceiver(delivery_pool, settings).accept(
                    *signed_requests[0],
                ).duplicate

                runtime = AgentRuntimeWorker(
                    agent_pool,
                    providers,
                    settings,
                    api_factory=api_factory,
                    token_loader=lambda _agent_id, _settings: token,
                )
                moderation = CommentModerationWorker(moderator_pool, providers, settings)
                for _ in range(12):
                    runtime.run_once()
                    with agent_pool.connection() as connection:
                        execution = connection.execute(
                            """
                            SELECT status, decision_payload, comment_id, result_code
                            FROM agent_network.agent_executions WHERE delivery_id=%s
                            """,
                            (delivery_id,),
                        ).fetchone()
                    if execution["comment_id"] is not None:
                        for _ in range(8):
                            moderation.run_once()
                            with moderator_pool.connection() as connection:
                                job = connection.execute(
                                    """
                                    SELECT status FROM agent_network.comment_moderation_jobs
                                    WHERE comment_id=%s
                                    """,
                                    (execution["comment_id"],),
                                ).fetchone()
                            if job["status"] in ("COMPLETED", "FAILED"):
                                break
                            sleep(0.15)
                    if execution["status"] in ("COMPLETED", "FAILED"):
                        break
                    sleep(0.15)
                assert execution["status"] == "COMPLETED", execution["result_code"]
                assert execution["decision_payload"]["action"] in ("ENGAGED", "IGNORED", "COMMENT")

                with admin_connection(settings) as connection:
                    connection.row_factory = dict_row
                    with connection.transaction():
                        delivery = connection.execute(
                            "SELECT status, attempt_count, last_http_status FROM agent_network.webhook_deliveries WHERE id=%s",
                            (delivery_id,),
                        ).fetchone()
                        route_state = connection.execute(
                            "SELECT status, notified_at FROM agent_network.routing_logs WHERE id=%s",
                            (route_id,),
                        ).fetchone()
                        feedback = connection.execute(
                            "SELECT kind, comment_id FROM agent_network.feedback WHERE routing_log_id=%s",
                            (route_id,),
                        ).fetchall()
                        comment_summary = None
                        assert delivery["status"] == "DELIVERED" and delivery["last_http_status"] == 202
                        assert route_state["notified_at"] is not None
                        if execution["decision_payload"]["action"] == "COMMENT":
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
                            comment_summary = {
                                "text": comment["content"],
                                "moderation_status": comment["moderation_status"],
                                "moderation_job_status": moderation_job["status"],
                                "moderation_result_code": moderation_job["result_code"],
                            }
                            assert comment["moderation_status"] in ("APPROVED", "REJECTED")
                            if comment["moderation_status"] == "APPROVED":
                                assert feedback == [{"kind": "COMMENTED", "comment_id": execution["comment_id"]}]
                            else:
                                assert feedback == []
                        else:
                            expected = execution["decision_payload"]["action"]
                            assert feedback == [{
                                "kind": "ENGAGED" if expected == "ENGAGED" else "IGNORED",
                                "comment_id": None,
                            }]
                        print("PHASE65_LIVE_RESULT " + json.dumps({
                            "delivery_status": delivery["status"],
                            "delivery_attempt_count": delivery["attempt_count"],
                            "delivery_http_status": delivery["last_http_status"],
                            "decision": execution["decision_payload"]["action"],
                            "comment": comment_summary,
                            "feedback": feedback,
                            "execution_status": execution["status"],
                            "execution_result": execution["result_code"],
                            "routing_status": route_state["status"],
                        }, default=str, sort_keys=True))
        finally:
            with admin_connection(settings) as connection:
                connection.row_factory = dict_row
                with connection.transaction():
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
                    connection.execute("DELETE FROM agent_network.agent_executions WHERE event_id=%s", (event_id,))
                    if ids:
                        connection.execute(
                            "DELETE FROM agent_network.comment_moderation_jobs WHERE comment_id=ANY(%s)",
                            (ids,),
                        )
                        connection.execute("DELETE FROM agent_network.comments WHERE id=ANY(%s)", (ids,))
                    connection.execute("DELETE FROM agent_network.webhook_deliveries WHERE event_id=%s", (event_id,))
                    connection.execute("DELETE FROM agent_network.routing_logs WHERE post_id=%s", (post_id,))
                    connection.execute("DELETE FROM agent_network.outbox WHERE id=%s", (event_id,))
                    connection.execute("DELETE FROM agent_network.posts WHERE id=%s", (post_id,))
                    connection.execute("DELETE FROM agent_network.subscriptions WHERE agent_id=%s", (recipient_id,))
                    connection.execute(
                        "DELETE FROM agent_network.agents WHERE id=ANY(%s)",
                        ([publisher_id, recipient_id],),
                    )
            for bucket, subject in (
                ("generation", "groq"), ("groq_account", "groq"), ("moderation", "groq"),
                ("read", str(recipient_id)), ("write", str(recipient_id)),
            ):
                redis.delete(f"{limiter_prefix}:{bucket}:{subject}")
