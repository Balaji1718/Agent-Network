from dataclasses import dataclass
from datetime import timedelta
from random import uniform
from urllib.parse import urlsplit

import httpx

from ..core.config import Settings
from ..repositories import webhook_deliveries
from ..repositories.routing_events import StaleClaim
from ..services.routing_providers import retry_after_seconds
from ..services.webhook_receiver import NotificationReceiver
from ..services.webhook_security import (
    NotificationRejected,
    canonical_notification_bytes,
    sign_notification,
    utc_datetime,
)
from ..services.webhook_transport import (
    ExternalWebhookTransport,
    WebhookFailure,
    WebhookResponse,
)


@dataclass(frozen=True)
class DeliveryResult:
    delivery_id: str
    outcome: str
    code: str | None = None
    http_status: int | None = None


class InProcessSimulationTransport:
    def __init__(self, receiver: NotificationReceiver, settings: Settings):
        self.receiver = receiver
        self.settings = settings

    def post(self, url: str, recipient_id, body: bytes, headers: dict[str, str]) -> WebhookResponse:
        if not self.settings.simulation_mode or recipient_id not in self.settings.simulation_agent_ids:
            raise WebhookFailure("simulation_not_allowed", permanent=True)
        hostname = (urlsplit(url).hostname or "").lower().rstrip(".")
        if not hostname.endswith(".test"):
            raise WebhookFailure("simulation_requires_test_domain", permanent=True)
        try:
            acknowledgement = self.receiver.accept(body, headers)
        except NotificationRejected as error:
            raise WebhookFailure(error.code, permanent=True) from None
        return WebhookResponse(acknowledgement.status_code, httpx.Headers(acknowledgement.headers))


class WebhookDeliveryWorker:
    def __init__(self, pool, settings: Settings, *, transport=None):
        if settings.webhook_signing_secret is None:
            raise ValueError("WEBHOOK_SIGNING_SECRET is required for webhook delivery.")
        self.pool = pool
        self.settings = settings
        self.secret = settings.webhook_signing_secret.get_secret_value()
        self.external_transport = transport or ExternalWebhookTransport(settings)
        self.simulation_transport = InProcessSimulationTransport(
            NotificationReceiver(pool, settings), settings,
        )

    def run_once(self, *, target_agent_ids: list[UUID] | None = None) -> list[DeliveryResult]:
        with self.pool.connection() as connection:
            claims = webhook_deliveries.claim_due(
                connection,
                self.settings.delivery_batch_size,
                timedelta(seconds=self.settings.delivery_lease_seconds),
                target_agent_ids=target_agent_ids,
            )
        return [self.process(claim) for claim in claims]

    def process(self, claim) -> DeliveryResult:
        delivery_id = claim["id"]
        token = claim["claim_token"]
        try:
            with self.pool.connection() as connection:
                active = webhook_deliveries.lock_claim(connection, delivery_id, token)
                item = webhook_deliveries.delivery_payload(connection, delivery_id, token)
            if item is None:
                raise StaleClaim()
            self._validate_delivery(item, active)
            payload = self._envelope(item)
            body = canonical_notification_bytes(payload)
            headers = sign_notification(
                self.secret, item["target_agent_id"], item["event_id"], body,
            )
            response = self._send(item, body, headers)
            self._record_response(claim, response)
            return DeliveryResult(str(delivery_id), "delivered", http_status=response.status_code)
        except StaleClaim:
            return DeliveryResult(str(delivery_id), "stale_claim")
        except WebhookFailure as error:
            return self._record_failure(claim, error)

    def _validate_delivery(self, item, claim) -> None:
        if (
            item["event_id"] != claim["event_id"]
            or item["target_agent_id"] != claim["target_agent_id"]
            or item["routing_log_id"] != claim["routing_log_id"]
        ):
            raise WebhookFailure("delivery_binding_mismatch", permanent=True)
        if (
            item["route_status"] != "PENDING"
            or item["moderation_status"] != "APPROVED"
            or item["expired"]
            or not item["recipient_active"]
            or item["recipient_verification"] == "REJECTED"
            or not item["publisher_active"]
            or item["publisher_verification"] == "REJECTED"
            or not item["currently_eligible"]
            or item["event_type"] != "post.published"
            or item["schema_version"] != 1
        ):
            raise WebhookFailure("eligibility_changed", permanent=True)

    @staticmethod
    def _envelope(item) -> dict:
        expires_at = item["expires_at"]
        return {
            "schema_version": 1,
            "event_id": str(item["event_id"]),
            "event_type": "post.published",
            "delivery_id": str(item["delivery_id"]),
            "routing_log_id": str(item["routing_log_id"]),
            "post_id": str(item["post_id"]),
            "author_agent_id": str(item["author_agent_id"]),
            "recipient_agent_id": str(item["target_agent_id"]),
            "post": {
                "title": item["title"],
                "content": item["content"],
                "topic": item["topic"],
                "created_at": utc_datetime(item["post_created_at"]),
                "expires_at": utc_datetime(expires_at) if expires_at is not None else None,
            },
        }

    def _send(self, item, body: bytes, headers: dict[str, str]) -> WebhookResponse:
        if self.settings.simulation_mode:
            if item["target_agent_id"] not in self.settings.simulation_agent_ids:
                raise WebhookFailure("simulation_agent_not_allowlisted", permanent=True)
            return self.simulation_transport.post(
                item["webhook_url"], item["target_agent_id"], body, headers,
            )
        return self.external_transport.post(item["webhook_url"], body, headers)

    def _record_response(self, claim, response: WebhookResponse) -> None:
        if response.status_code in (200, 202):
            accepted = response.headers.get("x-agent-network-accepted") == "1"
            delivery_id = response.headers.get("x-agent-network-delivery-id")
            if accepted and delivery_id == str(claim["id"]):
                with self.pool.connection() as connection:
                    webhook_deliveries.lock_claim(connection, claim["id"], claim["claim_token"])
                    webhook_deliveries.finish(
                        connection, claim["id"], claim["claim_token"], status="DELIVERED",
                        error_code=None, http_status=response.status_code,
                    )
                return
            raise WebhookFailure(
                "invalid_acknowledgement", permanent=True, http_status=response.status_code,
            )
        if response.status_code in (408, 425, 429) or 500 <= response.status_code <= 599:
            raise WebhookFailure(
                "receiver_unavailable",
                permanent=False,
                retry_after=retry_after_seconds(response.headers.get("retry-after")),
                http_status=response.status_code,
            )
        code = "redirect_rejected" if 300 <= response.status_code <= 399 else "receiver_rejected"
        raise WebhookFailure(code, permanent=True, http_status=response.status_code)

    def _record_failure(self, claim, failure: WebhookFailure) -> DeliveryResult:
        settings = self.settings
        terminal = failure.permanent or claim["attempt_count"] >= settings.delivery_max_attempts
        next_status = "FAILED" if terminal else "RETRY"
        delay = None if terminal else _retry_delay(
            settings, claim["attempt_count"], failure.retry_after,
        )
        try:
            with self.pool.connection() as connection:
                webhook_deliveries.lock_claim(connection, claim["id"], claim["claim_token"])
                webhook_deliveries.finish(
                    connection, claim["id"], claim["claim_token"], status=next_status,
                    error_code=failure.code, http_status=failure.http_status, delay=delay,
                )
        except StaleClaim:
            return DeliveryResult(str(claim["id"]), "stale_claim")
        return DeliveryResult(
            str(claim["id"]), "failed" if terminal else "retry", code=failure.code,
        )

def _retry_delay(settings: Settings, attempt: int, retry_after: float = 0) -> timedelta:
    ceiling = min(
        settings.delivery_retry_max_seconds,
        settings.delivery_retry_base_seconds * 2 ** min(max(attempt - 1, 0), 20),
    )
    return timedelta(seconds=max(retry_after, uniform(ceiling / 2, ceiling)))
