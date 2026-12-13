"""Run bounded webhook delivery, comment moderation, or simulation-agent work."""

import argparse
import json
import signal
from contextlib import ExitStack
from threading import Event

import psycopg
from psycopg_pool import PoolTimeout
from redis.exceptions import RedisError

from ..core.config import Settings
from ..core.database import (
    ApplicationDatabaseError,
    create_agent_runtime_pool,
    create_delivery_pool,
    create_moderator_pool,
)
from ..core.rate_limit import RateLimiter, redis_client
from ..services.routing_providers import RoutingProviders
from .agent_runtime_worker import AgentRuntimeWorker
from .comment_moderation_worker import CommentModerationWorker
from .webhook_delivery import WebhookDeliveryWorker


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--role", choices=("delivery", "agent", "moderator", "all"), default="delivery",
    )
    parser.add_argument("--once", action="store_true", help="Run at most one bounded batch per selected stage.")
    args = parser.parse_args()
    stopped = Event()

    def stop(_signum, _frame):
        stopped.set()

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    try:
        settings = Settings()
        selected = {
            "delivery": {"delivery"},
            "agent": {"agent"},
            "moderator": {"moderator"},
            "all": {"delivery", "moderator"} | (
                {"agent"} if settings.simulation_mode and settings.simulation_agent_ids else set()
            ),
        }[args.role]
        if "agent" in selected and not settings.simulation_mode:
            raise ApplicationDatabaseError("Agent execution requires explicit simulation settings.")
        with ExitStack() as resources:
            delivery = None
            agent = None
            moderator = None
            if "delivery" in selected:
                delivery_pool = resources.enter_context(create_delivery_pool(settings))
                delivery = WebhookDeliveryWorker(delivery_pool, settings)
            if "agent" in selected or "moderator" in selected:
                redis = redis_client(settings)
                if redis is None:
                    raise ApplicationDatabaseError("REDIS_URL is required for provider quotas.")
                resources.callback(redis.close)
                providers = RoutingProviders(settings, RateLimiter(redis))
                if "agent" in selected:
                    agent_pool = resources.enter_context(create_agent_runtime_pool(settings))
                    agent = AgentRuntimeWorker(agent_pool, providers, settings)
                if "moderator" in selected:
                    moderator_pool = resources.enter_context(create_moderator_pool(settings))
                    moderator = CommentModerationWorker(moderator_pool, providers, settings)

            interval = min(settings.worker_poll_seconds, settings.delivery_poll_seconds)
            while not stopped.is_set():
                delivered, moderated, executed = [], [], []
                unavailable = False
                try:
                    delivered = delivery.run_once() if delivery is not None else []
                    moderated = moderator.run_once() if moderator is not None else []
                    executed = agent.run_once() if agent is not None else []
                except (psycopg.Error, PoolTimeout, RedisError):
                    unavailable = True
                active = bool(delivered or moderated or executed)
                if active or args.once or unavailable:
                    providers_calls = providers.calls if "agent" in selected or "moderator" in selected else {}
                    print(json.dumps({
                        "delivered": [result.outcome for result in delivered],
                        "moderated": [result.outcome for result in moderated],
                        "agent_executions": [result.get("outcome") for result in executed],
                        "provider_attempts": providers_calls,
                        "dependency_unavailable": unavailable,
                    }), flush=True)
                if args.once:
                    return int(unavailable)
                interval = min(settings.worker_poll_seconds, settings.delivery_poll_seconds) if active else min(
                    settings.worker_idle_max_seconds, interval * 2,
                )
                stopped.wait(interval)
    except (ApplicationDatabaseError, ValueError):
        print("Autonomy worker configuration is missing or invalid.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
