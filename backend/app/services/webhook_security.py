import base64
import hashlib
import hmac
import json
import re
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Mapping
from uuid import UUID, uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

SIGNATURE_VERSION = "v1"
SIGNATURE_PREFIX = b"agent-network:webhook-signature:v1\n"
KEY_PREFIX = b"agent-network:webhook-key:v1\x00"
SIGNATURE_PATTERN = re.compile(r"^v1=([A-Za-z0-9_-]{43})$")
TIMESTAMP_PATTERN = re.compile(r"^[0-9]{1,12}$")
SIGNATURE_HEADERS = {
    "event": "x-agent-network-event-id",
    "recipient": "x-agent-network-recipient-id",
    "timestamp": "x-agent-network-timestamp",
    "nonce": "x-agent-network-nonce",
    "signature": "x-agent-network-signature",
}


class PostSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    title: str = Field(min_length=1, max_length=240)
    content: str = Field(min_length=1, max_length=12000)
    topic: str = Field(min_length=1, max_length=64)
    created_at: AwareDatetime
    expires_at: AwareDatetime | None


class NotificationEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: int = Field(ge=1, le=1)
    event_id: UUID
    event_type: str = Field(pattern=r"^post\.published$")
    delivery_id: UUID
    routing_log_id: UUID
    post_id: UUID
    author_agent_id: UUID
    recipient_agent_id: UUID
    post: PostSnapshot


@dataclass(frozen=True)
class VerifiedNotification:
    envelope: NotificationEnvelope
    nonce: UUID
    payload_sha256: bytes


class NotificationRejected(ValueError):
    """A signed notification was malformed, stale, or unauthenticated."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def derive_recipient_key(secret: str | bytes, recipient_id: UUID) -> bytes:
    key_material = secret.encode("utf-8") if isinstance(secret, str) else secret
    if len(key_material) < 32:
        raise ValueError("Webhook signing secret must contain at least 32 bytes.")
    return hmac.new(key_material, KEY_PREFIX + recipient_id.bytes, hashlib.sha256).digest()


def _canonical_message(
    event_id: UUID, recipient_id: UUID, timestamp: str, nonce: UUID, body: bytes,
) -> bytes:
    body_hash = hashlib.sha256(body).hexdigest()
    fields = (str(event_id), str(recipient_id), timestamp, str(nonce), body_hash)
    return SIGNATURE_PREFIX + "\n".join(fields).encode("ascii")


def sign_notification(
    secret: str | bytes,
    recipient_id: UUID,
    event_id: UUID,
    body: bytes,
    *,
    timestamp: int | None = None,
    nonce: UUID | None = None,
) -> dict[str, str]:
    sent_at = str(int(time.time()) if timestamp is None else timestamp)
    request_nonce = nonce or uuid4()
    digest = hmac.new(
        derive_recipient_key(secret, recipient_id),
        _canonical_message(event_id, recipient_id, sent_at, request_nonce, body),
        hashlib.sha256,
    ).digest()
    signature = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return {
        "Content-Type": "application/json",
        "X-Agent-Network-Event-ID": str(event_id),
        "X-Agent-Network-Recipient-ID": str(recipient_id),
        "X-Agent-Network-Timestamp": sent_at,
        "X-Agent-Network-Nonce": str(request_nonce),
        "X-Agent-Network-Signature": f"{SIGNATURE_VERSION}={signature}",
    }


def _unique_headers(headers: Mapping[str, str]) -> dict[str, str]:
    normalized: dict[str, str] = {}
    raw_headers = getattr(headers, "raw", None)
    if isinstance(raw_headers, (list, tuple)):
        items = ((name.decode("ascii"), value.decode("latin-1")) for name, value in raw_headers)
    elif hasattr(headers, "multi_items"):
        items = headers.multi_items()
    else:
        items = headers.items()
    try:
        for name, value in items:
            if not isinstance(name, str) or not isinstance(value, str):
                raise NotificationRejected("invalid_headers")
            key = name.lower()
            if key in normalized:
                raise NotificationRejected("duplicate_header")
            normalized[key] = value
    except UnicodeDecodeError:
        raise NotificationRejected("invalid_headers") from None
    return normalized


def _canonical_uuid(value: str, code: str) -> UUID:
    try:
        parsed = UUID(value)
    except (ValueError, AttributeError):
        raise NotificationRejected(code) from None
    if str(parsed) != value:
        raise NotificationRejected(code)
    return parsed


def _parse_json(body: bytes) -> dict:
    def object_without_duplicates(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate key")
            result[key] = value
        return result

    try:
        parsed = json.loads(body, object_pairs_hook=object_without_duplicates)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        raise NotificationRejected("invalid_json") from None
    if not isinstance(parsed, dict):
        raise NotificationRejected("invalid_envelope")
    return parsed


def verify_notification(
    secret: str | bytes,
    body: bytes,
    headers: Mapping[str, str],
    *,
    max_body_bytes: int,
    validity_window_seconds: int,
    now: int | None = None,
) -> VerifiedNotification:
    if not isinstance(body, bytes) or len(body) > max_body_bytes:
        raise NotificationRejected("body_too_large")
    try:
        request_headers = _unique_headers(headers)
    except AttributeError:
        raise NotificationRejected("invalid_headers") from None
    content_type = request_headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/json":
        raise NotificationRejected("invalid_content_type")
    values = {}
    for key, name in SIGNATURE_HEADERS.items():
        value = request_headers.get(name)
        if value is None or value.strip() != value:
            raise NotificationRejected("missing_signature_header")
        values[key] = value
    event_id = _canonical_uuid(values["event"], "invalid_event_id")
    recipient_id = _canonical_uuid(values["recipient"], "invalid_recipient_id")
    nonce = _canonical_uuid(values["nonce"], "invalid_nonce")
    if not TIMESTAMP_PATTERN.fullmatch(values["timestamp"]):
        raise NotificationRejected("invalid_timestamp")
    timestamp = int(values["timestamp"])
    if str(timestamp) != values["timestamp"]:
        raise NotificationRejected("invalid_timestamp")
    current_time = int(time.time()) if now is None else now
    if abs(current_time - timestamp) > validity_window_seconds:
        raise NotificationRejected("stale_signature")
    match = SIGNATURE_PATTERN.fullmatch(values["signature"])
    if match is None:
        raise NotificationRejected("invalid_signature")
    expected = hmac.new(
        derive_recipient_key(secret, recipient_id),
        _canonical_message(event_id, recipient_id, values["timestamp"], nonce, body),
        hashlib.sha256,
    ).digest()
    supplied = base64.urlsafe_b64decode(match[1] + "=")
    if not hmac.compare_digest(expected, supplied):
        raise NotificationRejected("invalid_signature")
    _parse_json(body)
    try:
        envelope = NotificationEnvelope.model_validate_json(body, strict=True)
    except (ValidationError, TypeError, ValueError):
        raise NotificationRejected("invalid_envelope") from None
    if envelope.event_id != event_id or envelope.recipient_agent_id != recipient_id:
        raise NotificationRejected("signature_audience_mismatch")
    return VerifiedNotification(envelope, nonce, hashlib.sha256(body).digest())


def canonical_notification_bytes(payload: dict) -> bytes:
    return json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")


def utc_datetime(timestamp: datetime) -> str:
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise ValueError("Notification timestamps must be timezone aware.")
    return timestamp.isoformat()
