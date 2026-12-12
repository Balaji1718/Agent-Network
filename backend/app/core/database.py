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
        identity = connection.execute("SELECT current_user AS role").fetchone()
        if identity["role"] != role or not connection.pgconn.ssl_in_use:
            raise ApplicationDatabaseError("Expected the restricted database identity over TLS.")
        connection.execute("SET search_path TO pg_catalog, extensions")
        connection.execute("SET statement_timeout TO '15s'")
        connection.execute("SET lock_timeout TO '5s'")
        register_vector(connection)


def create_application_pool(settings: Settings) -> ConnectionPool:
    return restricted_pool(settings.app_database_url, "agent_network_app", "APP_DATABASE_URL")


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


def restricted_pool(url, role: str, setting: str) -> ConnectionPool:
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
        dsn, open=False, name=role, min_size=0, max_size=4, max_waiting=16,
        timeout=8, reconnect_timeout=12, configure=partial(configure_connection, role=role),
        kwargs={
            "row_factory": dict_row, "connect_timeout": 8, "sslmode": "verify-full",
            "sslrootcert": options.get("sslrootcert", "system"),
        },
    )
