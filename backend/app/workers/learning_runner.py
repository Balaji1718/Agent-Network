"""Apply durable feedback and administrator-verified trust evidence."""

import argparse
import json
import signal
from threading import Event

import psycopg
from psycopg_pool import PoolTimeout

from ..core.config import Settings
from ..core.database import ApplicationDatabaseError, create_learning_pool
from .learning_worker import LearningWorker


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="Process at most one bounded batch.")
    args = parser.parse_args()
    stopped = Event()

    def stop(_signum, _frame):
        stopped.set()

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    try:
        settings = Settings()
        with create_learning_pool(settings) as pool:
            worker = LearningWorker(pool, settings)
            interval = settings.learning_poll_seconds
            while not stopped.is_set():
                try:
                    processed = worker.run_once()
                except (psycopg.Error, PoolTimeout) as error:
                    sqlstate = getattr(error, "sqlstate", None) or "unavailable"
                    print(json.dumps({"database_unavailable": sqlstate}), flush=True)
                    if args.once:
                        return 1
                    stopped.wait(interval)
                    continue
                active = any(processed.values())
                if active or args.once:
                    print(json.dumps({"processed": processed}), flush=True)
                if args.once:
                    return 0
                interval = (
                    settings.learning_poll_seconds
                    if active else min(settings.learning_idle_max_seconds, interval * 2)
                )
                stopped.wait(interval)
    except (ApplicationDatabaseError, ValueError):
        print("Learning worker configuration is missing or invalid.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
