from contextlib import contextmanager
from urllib.parse import urlsplit

import psycopg
from psycopg.conninfo import conninfo_to_dict

from scripts.verify_services import LocalSettings

PROJECT_REF = "whdkqlsucsddkfwqyfqt"
APP_ROLE = "agent_network_app"
POOLER_HOST = "aws-1-ap-southeast-2.pooler.supabase.com"
MIGRATION_LOCK = 60422002602


class DatabaseAdminError(Exception):
    """A diagnostic safe to display without connection details."""


@contextmanager
def admin_connection(settings: LocalSettings):
    if settings.database_url is None:
        raise DatabaseAdminError("DATABASE_URL is required for administrative commands.")
    dsn = settings.database_url.get_secret_value()
    url = urlsplit(dsn)
    info = conninfo_to_dict(dsn)
    if (
        url.hostname != POOLER_HOST or url.port != 5432
        or url.username != f"postgres.{PROJECT_REF}"
        or info.get("host") != POOLER_HOST or info.get("port") != "5432"
        or info.get("user") != f"postgres.{PROJECT_REF}" or info.get("dbname") != "postgres"
        or info.get("hostaddr") or info.get("service")
        or info.get("sslmode") != "verify-full" or not info.get("sslrootcert")
    ):
        raise DatabaseAdminError("The administrative URL does not match the verified project and TLS settings.")
    with psycopg.connect(dsn, connect_timeout=8, autocommit=True) as connection:
        identity = connection.execute("SELECT current_user, current_database()").fetchone()
        vector = connection.execute(
            "SELECT n.nspname, e.extversion FROM pg_extension e "
            "JOIN pg_namespace n ON n.oid = e.extnamespace WHERE e.extname = 'vector'"
        ).fetchone()
        if not connection.pgconn.ssl_in_use or identity != ("postgres", "postgres"):
            raise DatabaseAdminError("Unexpected PostgreSQL session identity or TLS state.")
        if vector != ("extensions", "0.8.2"):
            raise DatabaseAdminError("Expected pgvector 0.8.2 installed in the discovered extensions schema.")
        yield connection


@contextmanager
def migration_lock(connection):
    locked = connection.execute("SELECT pg_try_advisory_lock(%s)", (MIGRATION_LOCK,)).fetchone()
    if locked != (True,):
        raise DatabaseAdminError("Another Agent-Network database administration operation holds the lock.")
    try:
        yield
    finally:
        if not connection.closed and not connection.broken:
            connection.execute("SELECT pg_advisory_unlock(%s)", (MIGRATION_LOCK,))
