"""Provision one restricted service login in the ignored local .env."""

import argparse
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

WORKER_ROLE = "agent_network_worker"
DELIVERY_ROLE = "agent_network_delivery"
AGENT_ROLE = "agent_network_agent"
MODERATOR_ROLE = "agent_network_moderator"
LEARNING_ROLE = "agent_network_learning"
ROLE_SETTINGS = {
    APP_ROLE: "APP_DATABASE_URL",
    WORKER_ROLE: "WORKER_DATABASE_URL",
    DELIVERY_ROLE: "DELIVERY_DATABASE_URL",
    AGENT_ROLE: "AGENT_RUNTIME_DATABASE_URL",
    MODERATOR_ROLE: "MODERATOR_DATABASE_URL",
    LEARNING_ROLE: "LEARNING_DATABASE_URL",
}


def check_login(url: str, role: str, field: str) -> None:
    checked = Settings(_env_file=None, **{field.lower(): url})
    with psycopg.connect(getattr(checked, field.lower()).get_secret_value(), connect_timeout=8) as connection:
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
            role, "postgres", True, False, False, False, False, True
        ):
            raise DatabaseAdminError("Restricted login connected with unexpected privileges or TLS state.")


def install_url(url: str, field: str) -> None:
    original = PROJECT_ENV_FILE.read_bytes()
    text = original.decode("utf-8")
    line = field + "=" + json.dumps(url)
    text, count = re.subn(rf"(?m)^{field}=[^\r\n]*", lambda _: line, text)
    if count > 1:
        raise DatabaseAdminError(f"The local .env contains multiple {field} assignments.")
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


def provision(settings: LocalSettings, role_name: str = APP_ROLE) -> None:
    field = ROLE_SETTINGS[role_name]
    pending = PROJECT_ENV_FILE.with_name(f".env.{role_name.replace('_', '-')}.pending")
    with admin_connection(settings) as connection, migration_lock(connection):
        role = connection.execute(
            "SELECT rolcanlogin, rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication "
            "OR rolbypassrls OR rolinherit, "
            "EXISTS (SELECT FROM pg_auth_members WHERE member = r.oid) "
            "FROM pg_roles r WHERE rolname = %s", (role_name,)
        ).fetchone()
        if role is None or role[1] or role[2]:
            raise DatabaseAdminError("Apply the security migration and verify the restricted role first.")
        configured = getattr(settings, field.lower())
        if configured is not None:
            check_login(configured.get_secret_value(), role_name, field)
            return
        if not pending.exists():
            if role[0]:
                raise DatabaseAdminError("The login is already enabled. Supply its existing URL or recover the pending URL.")
            password = secrets.token_urlsafe(48)
            admin_url = urlsplit(settings.database_url.get_secret_value())
            authority = f"{role_name}.{PROJECT_REF}:{quote(password, safe='')}@{admin_url.hostname}:5432"
            url = urlunsplit(admin_url._replace(netloc=authority))
            with pending.open("x", encoding="utf-8") as stream:
                stream.write(url)
        url = pending.read_text(encoding="utf-8")
        parts = urlsplit(url)
        admin_parts = urlsplit(settings.database_url.get_secret_value())
        if (
            parts.username != f"{role_name}.{PROJECT_REF}" or not parts.password
            or (parts.scheme, parts.hostname, parts.port, parts.path, parts.query)
            != (admin_parts.scheme, admin_parts.hostname, admin_parts.port, admin_parts.path, admin_parts.query)
        ):
            raise DatabaseAdminError("The pending login URL does not match the verified pooler settings.")
        if not role[0]:
            verifier = connection.pgconn.encrypt_password(
                parts.password.encode(), role_name.encode(), b"scram-sha-256"
            ).decode()
            with connection.transaction():
                connection.execute(
                    sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
                        sql.Identifier(role_name), sql.Literal(verifier)
                    )
                )
        check_login(url, role_name, field)
        install_url(url, field)
        pending.unlink()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    roles = parser.add_mutually_exclusive_group()
    roles.add_argument("--worker", action="store_const", const=WORKER_ROLE, dest="role")
    roles.add_argument("--delivery", action="store_const", const=DELIVERY_ROLE, dest="role")
    roles.add_argument("--agent", action="store_const", const=AGENT_ROLE, dest="role")
    roles.add_argument("--moderator", action="store_const", const=MODERATOR_ROLE, dest="role")
    roles.add_argument("--learning", action="store_const", const=LEARNING_ROLE, dest="role")
    args = parser.parse_args()
    try:
        role = args.role or APP_ROLE
        provision(LocalSettings(), role)
    except DatabaseAdminError as error:
        print(error)
        return 1
    except (psycopg.Error, ValueError, OSError) as error:
        state = getattr(error, "sqlstate", None) or "unavailable"
        print(f"Restricted role provisioning could not finish (SQLSTATE {state}). Check TLS, login and the ignored pending file.")
        return 1
    print(f"{role} authenticated with verify-full TLS and expected restricted privileges.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
