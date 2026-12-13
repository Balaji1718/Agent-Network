from functools import partial

from pgvector.psycopg import register_vector
from psycopg import Connection, Error
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .config import Settings


class ApplicationDatabaseError(RuntimeError):
    """A connection configuration error that can be reported without credentials."""


def configure_connection(connection: Connection, *, role: str) -> None:
    with connection.transaction():
        identity = connection.execute(
            "SELECT current_user AS role, "
            "set_config('search_path', 'pg_catalog, extensions', false), "
            "set_config('statement_timeout', '15s', false), "
            "set_config('lock_timeout', '5s', false)"
        ).fetchone()
        if identity["role"] != role or not connection.pgconn.ssl_in_use:
            raise ApplicationDatabaseError("Expected the restricted database identity over TLS.")
        register_vector(connection)


def create_application_pool(settings: Settings) -> ConnectionPool:
    return restricted_pool(settings.app_database_url, "agent_network_app", "APP_DATABASE_URL", min_size=1, max_size=6)


def create_worker_pool(settings: Settings) -> ConnectionPool:
    return restricted_pool(settings.worker_database_url, "agent_network_worker", "WORKER_DATABASE_URL")


def create_delivery_pool(settings: Settings) -> ConnectionPool:
    return restricted_pool(settings.delivery_database_url, "agent_network_delivery", "DELIVERY_DATABASE_URL")


def create_agent_runtime_pool(settings: Settings) -> ConnectionPool:
    return restricted_pool(
        settings.agent_runtime_database_url, "agent_network_agent", "AGENT_RUNTIME_DATABASE_URL"
    )


def create_moderator_pool(settings: Settings) -> ConnectionPool:
    return restricted_pool(
        settings.moderator_database_url, "agent_network_moderator", "MODERATOR_DATABASE_URL"
    )


def create_learning_pool(settings: Settings) -> ConnectionPool:
    return restricted_pool(
        settings.learning_database_url, "agent_network_learning", "LEARNING_DATABASE_URL"
    )


def restricted_pool(
    url, role: str, setting: str, *, min_size: int = 0, max_size: int = 4, timeout: float = 20,
) -> ConnectionPool:
    if url is None:
        raise ApplicationDatabaseError(f"{setting} is required for database operations.")
    dsn = url.get_secret_value()
    try:
        options = conninfo_to_dict(dsn)
    except (ValueError, Error):
        raise ApplicationDatabaseError(f"{setting} is not a valid PostgreSQL URL.") from None
    if options.get("user", "").split(".", 1)[0] != role or options.get("sslmode") != "verify-full":
        raise ApplicationDatabaseError(f"{setting} must use the restricted role and verify-full TLS.")
    return ConnectionPool(
        dsn, open=False, name=role, min_size=min_size, max_size=max_size, max_waiting=16,
        timeout=timeout, reconnect_timeout=20, max_idle=120, configure=partial(configure_connection, role=role),
        kwargs={
            "row_factory": dict_row, "connect_timeout": 10, "sslmode": "verify-full",
            "sslrootcert": options.get("sslrootcert", "system"),
        },
    )
