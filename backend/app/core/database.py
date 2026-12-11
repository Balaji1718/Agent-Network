from pgvector.psycopg import register_vector
from psycopg import Connection, Error
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .config import Settings


class ApplicationDatabaseError(RuntimeError):
    """A connection configuration error that can be reported without credentials."""


def configure_connection(connection: Connection) -> None:
    with connection.transaction():
        identity = connection.execute("SELECT current_user AS role").fetchone()
        if identity["role"] != "agent_network_app" or not connection.pgconn.ssl_in_use:
            raise ApplicationDatabaseError("Expected the restricted database identity over TLS.")
        connection.execute("SET search_path TO pg_catalog, extensions")
        connection.execute("SET statement_timeout TO '15s'")
        connection.execute("SET lock_timeout TO '5s'")
        register_vector(connection)


def create_application_pool(settings: Settings) -> ConnectionPool:
    if settings.app_database_url is None:
        raise ApplicationDatabaseError("APP_DATABASE_URL is required for database operations.")
    dsn = settings.app_database_url.get_secret_value()
    try:
        options = conninfo_to_dict(dsn)
    except (ValueError, Error):
        raise ApplicationDatabaseError("APP_DATABASE_URL is not a valid PostgreSQL URL.") from None
    if options.get("user", "").split(".", 1)[0] != "agent_network_app" or options.get("sslmode") != "verify-full":
        raise ApplicationDatabaseError("APP_DATABASE_URL must use the restricted role and verify-full TLS.")
    return ConnectionPool(
        dsn, open=False, name="agent-network-app", min_size=0, max_size=4, max_waiting=16,
        timeout=8, reconnect_timeout=12, configure=configure_connection,
        kwargs={
            "row_factory": dict_row, "connect_timeout": 8, "sslmode": "verify-full",
            "sslrootcert": options.get("sslrootcert", "system"),
        },
    )
