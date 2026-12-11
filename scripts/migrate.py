"""Apply and verify the ordered Agent-Network database migrations."""

import argparse
import hashlib
import re
from pathlib import Path

import psycopg

from scripts.database_admin import DatabaseAdminError, admin_connection, migration_lock
from scripts.verify_services import LocalSettings

DIRECTORY = Path(__file__).resolve().parents[1] / "backend" / "migrations"


def load_migrations():
    migrations = []
    for path in sorted(DIRECTORY.glob("*.sql")):
        match = re.fullmatch(r"([0-9]{3})_[a-z0-9_]+\.sql", path.name)
        if match is None or int(match[1]) != len(migrations) + 1:
            raise DatabaseAdminError("Migration filenames must use contiguous ascending versions.")
        source = path.read_text(encoding="utf-8")  # Canonical newlines across Windows and Linux.
        checksum = hashlib.sha256(source.encode("utf-8")).hexdigest()
        migrations.append((int(match[1]), path.name, checksum, source))
    if not migrations:
        raise DatabaseAdminError("No SQL migrations were found.")
    return migrations


def verify_history(applied, migrations) -> None:
    expected = [migration[:3] for migration in migrations[:len(applied)]]
    if applied != expected:
        raise DatabaseAdminError("Applied migration history or checksum differs from the ordered local files.")


def migrate(connection, migrations, through=None):
    history_exists = connection.execute(
        "SELECT to_regclass('agent_network.schema_migrations') IS NOT NULL"
    ).fetchone()[0]
    applied = connection.execute(
        "SELECT version, filename, checksum FROM agent_network.schema_migrations ORDER BY version"
    ).fetchall() if history_exists else []
    verify_history(applied, migrations)
    count = 0
    for version, filename, checksum, source in migrations[len(applied):through]:
        try:
            with connection.transaction():
                connection.execute("SET LOCAL lock_timeout = '8s'")
                connection.execute("SET LOCAL statement_timeout = '60s'")
                connection.execute(source, prepare=False)
                connection.execute(
                    "INSERT INTO agent_network.schema_migrations (version, filename, checksum) VALUES (%s, %s, %s)",
                    (version, filename, checksum),
                )
        except psycopg.Error as error:
            state = error.sqlstate or "unavailable"
            raise DatabaseAdminError(f"Migration {filename} rolled back (SQLSTATE {state}).") from None
        count += 1
        print(f"Applied {filename}")
    return len(applied), count


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--through", type=int, help="Apply through this migration number.")
    through = parser.parse_args().through
    try:
        migrations = load_migrations()
        if through is not None and not 1 <= through <= len(migrations):
            raise DatabaseAdminError("Requested migration version is outside the available range.")
        with admin_connection(LocalSettings()) as connection, migration_lock(connection):
            previous, count = migrate(connection, migrations, through)
        print(f"Verified {previous} existing migrations and applied {count}.")
    except DatabaseAdminError as error:
        print(error)
        return 1
    except (psycopg.Error, ValueError, OSError):
        print("Migration setup failed. Check the local database URL, TLS certificate and administrator access.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
