"""Initialize owner registration or provision a named simulation's credential."""

import argparse
import json
import os
import re
import secrets
import tempfile
from uuid import UUID

from backend.app.core.config import PROJECT_ENV_FILE
from backend.app.core.credentials import new_agent_token, token_digest
from backend.app.core.database import create_application_pool
from backend.app.repositories.agents import change_token_hash, get_agent
from scripts.seed_demo import PROFILES, seed_id
from scripts.verify_services import LocalSettings, describe_error


class CredentialCommandError(Exception):
    """A credential operation diagnostic that contains no secret material."""


def configure_registration() -> bool:
    initial = PROJECT_ENV_FILE.read_bytes()
    if LocalSettings().agent_registration_secret is not None:
        return False
    assignment = "AGENT_REGISTRATION_SECRET=" + json.dumps(secrets.token_urlsafe(48))
    updated, occurrences = re.subn(
        r"(?m)^[ \t]*(?:export[ \t]+)?AGENT_REGISTRATION_SECRET[ \t]*=[^\r\n]*",
        lambda _: assignment, initial.decode("utf-8"),
    )
    if occurrences > 1:
        raise CredentialCommandError("Use a single registration-secret assignment in .env.")
    if occurrences == 0:
        updated = updated.rstrip("\r\n") + "\n" + assignment + "\n"
    with tempfile.NamedTemporaryFile(dir=PROJECT_ENV_FILE.parent, prefix=".env.registration-", delete=False) as pending:
        pending.write(updated.encode("utf-8"))
        private_path = pending.name
    try:
        if PROJECT_ENV_FILE.read_bytes() != initial:
            raise CredentialCommandError("Local configuration changed. Retry initialization.")
        os.replace(private_path, PROJECT_ENV_FILE)
    finally:
        if os.path.exists(private_path):
            os.unlink(private_path)
    return True


def provision_demo(agent_id: UUID, *, rotate: bool) -> str:
    if agent_id not in {seed_id("agent", label) for label in PROFILES}:
        raise CredentialCommandError("Choose an existing demo profile from the Phase 6.2 seed.")
    path = PROJECT_ENV_FILE.with_name(f".env.agent-token-{agent_id}")
    if path.exists():
        raise CredentialCommandError("Move the previous private token file before provisioning this agent.")
    token = new_agent_token()
    with create_application_pool(LocalSettings()) as pool, pool.connection() as connection:
        row = get_agent(connection, agent_id)
        if row is None:
            raise CredentialCommandError("The demo profile does not exist.")
        previous = row["api_key_hash"]
        if previous is not None and not rotate:
            raise CredentialCommandError("The demo already has a token. Use --rotate to replace it explicitly.")
        if not change_token_hash(connection, agent_id, expected_digest=previous, digest=token_digest(token)):
            raise CredentialCommandError("The profile is inactive, rejected or changed concurrently.")
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="ascii") as destination:
            destination.write(token + "\n")
            destination.flush()
            os.fsync(destination.fileno())
        # Keep the private file on an ambiguous commit failure so the owner can
        # test the new credential without losing it after a successful server commit.
    return path.name


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init-registration")
    provision = commands.add_parser("provision-demo")
    provision.add_argument("agent_id", type=UUID)
    provision.add_argument("--rotate", action="store_true")
    args = parser.parse_args()
    try:
        if args.command == "init-registration":
            print("Configured the ignored registration secret." if configure_registration()
                  else "Registration secret already configured.")
        else:
            filename = provision_demo(args.agent_id, rotate=args.rotate)
            print(f"Token saved to ignored private file {filename}. Move it to the owner's secret store.")
    except CredentialCommandError as error:
        print(error)
        return 1
    except Exception as error:
        print(f"Credential command stopped. {describe_error(error)}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
