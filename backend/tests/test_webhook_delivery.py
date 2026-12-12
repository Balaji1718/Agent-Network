from contextlib import contextmanager
from datetime import timedelta
from uuid import uuid4

from app.core.config import Settings
from app.repositories import webhook_deliveries
from app.repositories.routing_events import StaleClaim
from app.services.webhook_transport import WebhookFailure
from app.workers.webhook_delivery import WebhookDeliveryWorker


class FakePool:
    @contextmanager
    def connection(self):
        yield object()


def build_worker():
    settings = Settings(
        _env_file=None,
        webhook_signing_secret="s" * 48,
        delivery_max_attempts=3,
        delivery_retry_base_seconds=2,
        delivery_retry_max_seconds=8,
    )
    return WebhookDeliveryWorker(FakePool(), settings, transport=object())


def test_retryable_delivery_failure_schedules_a_bounded_retry(monkeypatch):
    worker = build_worker()
    claim = {"id": uuid4(), "claim_token": uuid4(), "attempt_count": 1}
    finished = {}

    monkeypatch.setattr(webhook_deliveries, "lock_claim", lambda *_args: None)
    monkeypatch.setattr(
        webhook_deliveries,
        "finish",
        lambda _connection, _delivery_id, _token, **kwargs: finished.update(kwargs),
    )

    result = worker._record_failure(
        claim,
        WebhookFailure("receiver_unavailable", permanent=False, http_status=503),
    )

    assert result.outcome == "retry"
    assert finished["status"] == "RETRY"
    assert finished["error_code"] == "receiver_unavailable"
    assert finished["http_status"] == 503
    assert timedelta(seconds=1) <= finished["delay"] <= timedelta(seconds=2)


def test_delivery_failure_becomes_terminal_after_attempt_limit(monkeypatch):
    worker = build_worker()
    claim = {"id": uuid4(), "claim_token": uuid4(), "attempt_count": 3}
    finished = {}

    monkeypatch.setattr(webhook_deliveries, "lock_claim", lambda *_args: None)
    monkeypatch.setattr(
        webhook_deliveries,
        "finish",
        lambda _connection, _delivery_id, _token, **kwargs: finished.update(kwargs),
    )

    result = worker._record_failure(
        claim,
        WebhookFailure("receiver_unavailable", permanent=False, http_status=503),
    )

    assert result.outcome == "failed"
    assert finished["status"] == "FAILED"
    assert finished["delay"] is None


def test_delivery_failure_with_stale_lease_does_not_update_job(monkeypatch):
    worker = build_worker()
    claim = {"id": uuid4(), "claim_token": uuid4(), "attempt_count": 1}
    finished = []

    def stale_claim(*_args):
        raise StaleClaim()

    monkeypatch.setattr(webhook_deliveries, "lock_claim", stale_claim)
    monkeypatch.setattr(webhook_deliveries, "finish", lambda *_args, **_kwargs: finished.append(True))

    result = worker._record_failure(
        claim,
        WebhookFailure("receiver_unavailable", permanent=False, http_status=503),
    )

    assert result.outcome == "stale_claim"
    assert not finished
