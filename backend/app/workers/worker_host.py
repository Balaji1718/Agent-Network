"""Consolidated single-process worker host preserving isolated restricted DB pools and stage fault isolation."""

import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import signal
from threading import Event

import psycopg
from psycopg_pool import PoolTimeout
from redis.exceptions import RedisError

from ..core.config import Settings
from ..core.database import (
    ApplicationDatabaseError,
    create_agent_runtime_pool,
    create_delivery_pool,
    create_learning_pool,
    create_moderator_pool,
    create_worker_pool,
)
from ..core.rate_limit import RateLimiter, redis_client
from ..services.routing_providers import RoutingProviders
from .agent_runtime_worker import AgentRuntimeWorker
from .comment_moderation_worker import CommentModerationWorker
from .learning_worker import LearningWorker
from .outbox_relay import run_relay_once
from .routing_worker import RoutingWorker
from .stream_consumer import StreamConsumer
from .webhook_delivery import WebhookDeliveryWorker


def write_status(path: Path | None, payload: dict[str, object]) -> None:
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="Run one bounded pass for all stages and exit.")
    args = parser.parse_args()
    stopped = Event()

    def stop(_signum, _frame):
        stopped.set()

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)

    settings: Settings | None = None
    try:
        settings = Settings()
        redis = redis_client(settings)
        if redis is None:
            raise ApplicationDatabaseError("REDIS_URL is required for worker_host.")

        with ExitStack() as resources:
            resources.enter_context(redis)
            worker_pool = resources.enter_context(create_worker_pool(settings))
            delivery_pool = resources.enter_context(create_delivery_pool(settings))
            moderator_pool = resources.enter_context(create_moderator_pool(settings))
            learning_pool = resources.enter_context(create_learning_pool(settings))
            agent_pool = (
                resources.enter_context(create_agent_runtime_pool(settings))
                if settings.simulation_mode and settings.simulation_agent_ids
                else None
            )

            providers = RoutingProviders(settings, RateLimiter(redis))
            consumer = StreamConsumer(worker_pool, redis, settings)
            routing_worker = RoutingWorker(worker_pool, providers, settings)
            delivery_worker = WebhookDeliveryWorker(delivery_pool, settings)
            moderator_worker = CommentModerationWorker(moderator_pool, providers, settings)
            learning_worker = LearningWorker(learning_pool, settings)
            agent_worker = (
                AgentRuntimeWorker(agent_pool, providers, settings)
                if agent_pool is not None
                else None
            )

            demo_agents = (
                list(settings.simulation_agent_ids)
                if settings.simulation_mode and settings.simulation_agent_ids
                else None
            )
            group_ready = False
            base_poll = min(
                settings.worker_poll_seconds,
                settings.delivery_poll_seconds,
                settings.learning_poll_seconds,
            )
            max_poll = max(
                settings.worker_idle_max_seconds,
                settings.delivery_idle_max_seconds,
                settings.learning_idle_max_seconds,
            )
            interval = base_poll
            write_status(
                settings.worker_status_file,
                {
                    "status": "starting",
                    "pid": os.getpid(),
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                    "relevance_judge_mode": settings.relevance_judge_mode,
                    "simulation_mode": settings.simulation_mode,
                    "simulation_agent_enabled": agent_worker is not None,
                    "stage_errors": {},
                },
            )

            while not stopped.is_set():
                relayed, processed, delivered, moderated, executed = [], [], [], [], []
                received = rejected = 0
                learned: dict[str, int] = {}
                stage_errors: dict[str, str] = {}

                if not stopped.is_set():
                    try:
                        relayed = run_relay_once(
                            worker_pool, redis, settings, author_agent_ids=demo_agents,
                        )
                    except (RedisError, psycopg.Error, PoolTimeout, TimeoutError) as err:
                        stage_errors["relay"] = type(err).__name__

                if not stopped.is_set():
                    try:
                        if not group_ready:
                            consumer.ensure_group()
                            group_ready = True
                        received, rejected = consumer.receive_once()
                    except (RedisError, psycopg.Error, PoolTimeout, TimeoutError) as err:
                        group_ready = False
                        stage_errors["consumer"] = type(err).__name__

                if not stopped.is_set():
                    try:
                        processed = routing_worker.run_once(author_agent_ids=demo_agents)
                    except (RedisError, psycopg.Error, PoolTimeout, TimeoutError) as err:
                        stage_errors["routing"] = type(err).__name__

                if not stopped.is_set():
                    try:
                        delivered = delivery_worker.run_once(target_agent_ids=demo_agents)
                    except (psycopg.Error, PoolTimeout, TimeoutError) as err:
                        stage_errors["delivery"] = type(err).__name__

                if not stopped.is_set():
                    try:
                        moderated = moderator_worker.run_once(author_agent_ids=demo_agents)
                    except (RedisError, psycopg.Error, PoolTimeout, TimeoutError) as err:
                        stage_errors["moderator"] = type(err).__name__

                if agent_worker is not None and not stopped.is_set():
                    try:
                        executed = agent_worker.run_once()
                    except (RedisError, psycopg.Error, PoolTimeout, TimeoutError) as err:
                        stage_errors["agent"] = type(err).__name__

                if not stopped.is_set():
                    try:
                        learned = learning_worker.run_once(agent_ids=demo_agents)
                    except (psycopg.Error, PoolTimeout, TimeoutError) as err:
                        stage_errors["learning"] = type(err).__name__

                active = bool(
                    relayed or processed or received or rejected
                    or delivered or moderated or executed or any(learned.values())
                )
                write_status(
                    settings.worker_status_file,
                    {
                        "status": "degraded" if stage_errors else "running",
                        "pid": os.getpid(),
                        "updated_at": datetime.now(timezone.utc).isoformat(),
                        "relevance_judge_mode": settings.relevance_judge_mode,
                        "simulation_mode": settings.simulation_mode,
                        "simulation_agent_enabled": agent_worker is not None,
                        "stage_errors": stage_errors,
                    },
                )

                if active or args.once or stage_errors:
                    print(
                        json.dumps({
                            "relayed": [item.outcome for item in relayed],
                            "received": received,
                            "rejected_entries": rejected,
                            "processed": [item.outcome for item in processed],
                            "delivered": [item.outcome for item in delivered],
                            "moderated": [item.outcome for item in moderated],
                            "agent_executions": [item.get("outcome") for item in executed],
                            "learned": learned,
                            "stage_errors": stage_errors,
                        }),
                        flush=True,
                    )

                if args.once:
                    return int(bool(stage_errors))

                interval = base_poll if active else min(max_poll, interval * 2)
                stopped.wait(interval)

        write_status(
            settings.worker_status_file,
            {
                "status": "stopped",
                "pid": os.getpid(),
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "stage_errors": {},
            },
        )
    except (ApplicationDatabaseError, ValueError):
        print("Worker host configuration is missing or invalid.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
