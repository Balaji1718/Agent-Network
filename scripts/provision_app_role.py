"""Provision the Phase 6.2 login and install its URL in the ignored local .env."""

import json
import os
import re
import secrets
import tempfile
from urllib.parse import quote, urlsplit, urlunsplit

import psycopg
from psycopg import sql

from backend.app.core.config import PROJECT_ENV_FILE, Settings
from scripts.database_admin import APP_ROLE, PROJECT_REF, DatabaseAdminError, admin_connection, migration_lock
from scripts.verify_services import LocalSettings

PENDING_FILE = PROJECT_ENV_FILE.with_name(".env.agent-network-app.pending")


def check_login(url: str) -> None:
    checked = Settings(_env_file=None, app_database_url=url)
    with psycopg.connect(checked.app_database_url.get_secret_value(), connect_timeout=8) as connection:
        connection.read_only = True
        result = connection.execute(
            "SELECT current_user, current_database(), "
            "has_schema_privilege(current_user,'agent_network','USAGE'), "
            "has_schema_privilege(current_user,'agent_network','CREATE'), "
            "has_table_privilege(current_user,'agent_network.schema_migrations','SELECT'), "
            "has_schema_privilege(current_user,'auth','USAGE'), "
            "has_schema_privilege(current_user,'storage','USAGE'), "
            "has_schema_privilege(current_user,'extensions','USAGE')"
        ).fetchone()
        if not connection.pgconn.ssl_in_use or result != (
            APP_ROLE, "postgres", True, False, False, False, False, True
        ):
            raise DatabaseAdminError("Restricted login connected with unexpected privileges or TLS state.")


def install_url(url: str) -> None:
    original = PROJECT_ENV_FILE.read_bytes()
    text = original.decode("utf-8")
    line = "APP_DATABASE_URL=" + json.dumps(url)
    text, count = re.subn(r"(?m)^APP_DATABASE_URL=[^\r\n]*", lambda _: line, text)
    if count > 1:
        raise DatabaseAdminError("The local .env contains multiple APP_DATABASE_URL assignments.")
    if count == 0:
        text = text.rstrip("\r\n") + "\n" + line + "\n"
    with tempfile.NamedTemporaryFile(dir=PROJECT_ENV_FILE.parent, prefix=".env.app-", delete=False) as stream:
        staged = stream.name
        stream.write(text.encode("utf-8"))
    try:
        if PROJECT_ENV_FILE.read_bytes() != original:
            raise DatabaseAdminError("The local .env changed during provisioning.")
        os.replace(staged, PROJECT_ENV_FILE)
    finally:
        if os.path.exists(staged):
            os.unlink(staged)


def provision(settings: LocalSettings) -> None:
    with admin_connection(settings) as connection, migration_lock(connection):
        role = connection.execute(
            "SELECT rolcanlogin, rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication "
            "OR rolbypassrls OR rolinherit, "
            "EXISTS (SELECT FROM pg_auth_members WHERE member = r.oid) "
            "FROM pg_roles r WHERE rolname = %s", (APP_ROLE,)
        ).fetchone()
        if role is None or role[1] or role[2]:
            raise DatabaseAdminError("Apply the security migration and verify the restricted role first.")
        if settings.app_database_url is not None:
            check_login(settings.app_database_url.get_secret_value())
            return
        if not PENDING_FILE.exists():
            if role[0]:
                raise DatabaseAdminError("The login is already enabled. Supply its existing URL or recover the pending URL.")
            password = secrets.token_urlsafe(48)
            admin_url = urlsplit(settings.database_url.get_secret_value())
            authority = f"{APP_ROLE}.{PROJECT_REF}:{quote(password, safe='')}@{admin_url.hostname}:5432"
            url = urlunsplit(admin_url._replace(netloc=authority))
            with PENDING_FILE.open("x", encoding="utf-8") as stream:
                stream.write(url)
        url = PENDING_FILE.read_text(encoding="utf-8")
        parts = urlsplit(url)
        admin_parts = urlsplit(settings.database_url.get_secret_value())
        if (
            parts.username != f"{APP_ROLE}.{PROJECT_REF}" or not parts.password
            or (parts.scheme, parts.hostname, parts.port, parts.path, parts.query)
            != (admin_parts.scheme, admin_parts.hostname, admin_parts.port, admin_parts.path, admin_parts.query)
        ):
            raise DatabaseAdminError("The pending login URL does not match the verified pooler settings.")
        if not role[0]:
            verifier = connection.pgconn.encrypt_password(
                parts.password.encode(), APP_ROLE.encode(), b"scram-sha-256"
            ).decode()
            with connection.transaction():
                connection.execute(
                    sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
                        sql.Identifier(APP_ROLE), sql.Literal(verifier)
                    )
                )
        check_login(url)
        install_url(url)
        PENDING_FILE.unlink()


def main() -> int:
    try:
        provision(LocalSettings())
    except DatabaseAdminError as error:
        print(error)
        return 1
    except (psycopg.Error, ValueError, OSError) as error:
        state = getattr(error, "sqlstate", None) or "unavailable"
        print(f"Restricted role provisioning could not finish (SQLSTATE {state}). Check TLS, login and the ignored pending file.")
        return 1
    print("Restricted session-pooler login authenticated with verify-full TLS and expected schema privileges.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
