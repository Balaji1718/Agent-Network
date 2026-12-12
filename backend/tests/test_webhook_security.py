import json
from uuid import UUID, uuid4

import pytest

from app.services.webhook_security import (
    NotificationRejected,
    canonical_notification_bytes,
    derive_recipient_key,
    sign_notification,
    verify_notification,
)

SECRET = "synthetic-webhook-secret-with-at-least-thirty-two-bytes"


def envelope():
    return {
        "schema_version": 1,
        "event_id": str(uuid4()),
        "event_type": "post.published",
        "delivery_id": str(uuid4()),
        "routing_log_id": str(uuid4()),
        "post_id": str(uuid4()),
        "author_agent_id": str(uuid4()),
        "recipient_agent_id": str(uuid4()),
        "post": {
            "title": "Synthetic promotion",
            "content": "A bounded test notification.",
            "topic": "promotions",
            "created_at": "2026-01-02T03:04:05Z",
            "expires_at": None,
        },
    }


def signed_request(payload=None, *, body=None, timestamp=1000, nonce=None):
    payload = envelope() if payload is None else payload
    recipient_id = payload["recipient_agent_id"]
    event_id = payload["event_id"]
    body = canonical_notification_bytes(payload) if body is None else body
    headers = sign_notification(
        SECRET, UUID(recipient_id), UUID(event_id), body, timestamp=timestamp, nonce=nonce,
    )
    return payload, body, headers


def verify(body, headers, *, now=1000, max_body_bytes=32768):
    return verify_notification(
        SECRET, body, headers, max_body_bytes=max_body_bytes,
        validity_window_seconds=300, now=now,
    )


def test_notification_signature_is_bound_to_exact_body_and_recipient():
    payload, body, headers = signed_request()

    accepted = verify(body, headers)

    assert str(accepted.envelope.event_id) == payload["event_id"]
    assert accepted.payload_sha256
    assert derive_recipient_key(SECRET, accepted.envelope.recipient_agent_id) != derive_recipient_key(
        SECRET, uuid4()
    )
    with pytest.raises(NotificationRejected, match="invalid_signature"):
        verify(body + b" ", headers)


def test_notification_rejects_stale_signatures_and_wrong_audience():
    payload, body, headers = signed_request(timestamp=1000)
    with pytest.raises(NotificationRejected, match="stale_signature"):
        verify(body, headers, now=1301)

    payload["recipient_agent_id"] = str(uuid4())
    forged_body = canonical_notification_bytes(payload)
    original_recipient = headers["X-Agent-Network-Recipient-ID"]
    forged_headers = sign_notification(
        SECRET,
        UUID(original_recipient),
        UUID(payload["event_id"]),
        forged_body,
        timestamp=1000,
    )
    with pytest.raises(NotificationRejected, match="signature_audience_mismatch"):
        verify(forged_body, forged_headers)


def test_notification_rejects_duplicate_json_keys_and_oversized_bodies():
    payload = envelope()
    body = json.dumps(payload).encode("utf-8")
    duplicate_body = body[:-1] + b',"schema_version":1}'
    headers = sign_notification(
        SECRET,
        UUID(payload["recipient_agent_id"]),
        UUID(payload["event_id"]),
        duplicate_body,
        timestamp=1000,
    )
    with pytest.raises(NotificationRejected, match="invalid_json"):
        verify(duplicate_body, headers)

    payload, body, headers = signed_request()
    with pytest.raises(NotificationRejected, match="body_too_large"):
        verify(body, headers, max_body_bytes=len(body) - 1)


def test_notification_rejects_duplicate_signature_headers():
    payload, body, headers = signed_request()
    headers["x-agent-network-event-id"] = headers["X-Agent-Network-Event-ID"]
    with pytest.raises(NotificationRejected, match="duplicate_header"):
        verify(body, headers)
