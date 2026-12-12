import re
import secrets
from hashlib import sha256
from hmac import compare_digest

TOKEN_FORMAT = re.compile(r"an_[A-Za-z0-9_-]{43}")


def new_agent_token() -> str:
    return "an_" + secrets.token_urlsafe(32)


def token_digest(token: str) -> bytes:
    return sha256(token.encode("ascii")).digest()


def registration_matches(configured: str, supplied: str) -> bool:
    if not supplied or len(supplied) > 256:
        return False
    return compare_digest(configured.encode("utf-8"), supplied.encode("utf-8"))
