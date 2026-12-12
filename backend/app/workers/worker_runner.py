"""Run bounded relay and routing batches, or poll until SIGINT/SIGTERM."""

import argparse
import json
import signal
from threading import Event

import psycopg
from psycopg_pool import PoolTimeout
from redis.exceptions import RedisError

from ..core.config import Settings
from ..core.database import ApplicationDatabaseError, create_worker_pool
from ..core.rate_limit import RateLimiter, redis_client
from ..services.routing_providers import RoutingProviders
from .outbox_relay import run_relay_once
from .routing_worker import RoutingWorker
from .stream_consumer import StreamConsumer


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--role", choices=("relay", "consumer", "both"), default="both")
    parser.add_argument("--once", action="store_true", help="Run at most one bounded batch for each enabled stage.")
    args = parser.parse_args()
    stopped = Event()

    def stop(_signum, _frame):
        stopped.set()

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    try:
        settings = Settings()
        redis = redis_client(settings)
        if redis is None:
            raise ApplicationDatabaseError("REDIS_URL is required for the routing worker.")
        with redis, create_worker_pool(settings) as pool:
            consumer = StreamConsumer(pool, redis, settings)
            providers = RoutingProviders(settings, RateLimiter(redis))
            worker = RoutingWorker(pool, providers, settings)
            group_ready = False
            interval = settings.worker_poll_seconds
            while not stopped.is_set():
                relayed, processed = [], []
                received = rejected = 0
                unavailable = False
                try:
                    if args.role in ("relay", "both"):
                        relayed = run_relay_once(pool, redis, settings)
                    if args.role in ("consumer", "both") and not stopped.is_set():
                        try:
                            if not group_ready:
                                consumer.ensure_group()
                                group_ready = True
                            received, rejected = consumer.receive_once()
                        except RedisError:
                            group_ready = False
                            unavailable = True
                        if not stopped.is_set():
                            processed = worker.run_once()
                except (RedisError, psycopg.Error, PoolTimeout):
                    unavailable = True
                active = bool(relayed or processed or received or rejected)
                if active or args.once or unavailable:
                    print(json.dumps({
                        "relayed": [item.outcome for item in relayed], "received": received, "rejected_entries": rejected,
                        "processed": [item.outcome for item in processed], "provider_attempts": providers.calls,
                        "dependency_unavailable": unavailable,
                    }), flush=True)
                if args.once:
                    return int(unavailable)
                interval = settings.worker_poll_seconds if active else min(settings.worker_idle_max_seconds, interval * 2)
                stopped.wait(interval)
    except (ApplicationDatabaseError, ValueError):
        print("Worker configuration is missing or invalid.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
