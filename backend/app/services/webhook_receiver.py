from dataclasses import dataclass

from psycopg.types.json import Jsonb

from ..core.config import Settings
from .webhook_security import NotificationRejected, VerifiedNotification, verify_notification


@dataclass(frozen=True)
class ReceiverAcknowledgement:
    status_code: int
    headers: dict[str, str]
    duplicate: bool


class NotificationReceiver:
    def __init__(self, pool, settings: Settings):
        if settings.webhook_signing_secret is None:
            raise ValueError("WEBHOOK_SIGNING_SECRET is required for notification acceptance.")
        self.pool = pool
        self.settings = settings
        self.secret = settings.webhook_signing_secret.get_secret_value()

    def accept(self, body: bytes, headers: dict[str, str]) -> ReceiverAcknowledgement:
        verified = verify_notification(
            self.secret,
            body,
            headers,
            max_body_bytes=self.settings.webhook_max_request_bytes,
            validity_window_seconds=self.settings.webhook_signature_window_seconds,
        )
        if (
            not self.settings.simulation_mode
            or verified.envelope.recipient_agent_id not in self.settings.simulation_agent_ids
        ):
            raise NotificationRejected("simulation_not_allowed")
        with self.pool.connection() as connection:
            self._validate_authoritative_event(connection, verified)
            duplicate = self._store(connection, verified)
        delivery_id = str(verified.envelope.delivery_id)
        return ReceiverAcknowledgement(
            status_code=202,
            headers={
                "X-Agent-Network-Accepted": "1",
                "X-Agent-Network-Delivery-ID": delivery_id,
            },
            duplicate=duplicate,
        )

    def _validate_authoritative_event(self, connection, verified: VerifiedNotification) -> None:
        envelope = verified.envelope
        row = connection.execute(
            """
                SELECT delivery.id AS delivery_id, delivery.status AS delivery_status,
                    route.id AS routing_log_id, route.status AS route_status,
                    post.id AS post_id, post.author_agent_id, post.title, post.content, post.topic,
                    post.moderation_status, post.expires_at, post.created_at,
                    event.event_type, event.schema_version
                FROM agent_network.webhook_deliveries AS delivery
                JOIN agent_network.routing_logs AS route
                    ON route.id = delivery.routing_log_id
                    AND route.target_agent_id = delivery.target_agent_id
                JOIN agent_network.posts AS post ON post.id = route.post_id
                JOIN agent_network.outbox AS event
                    ON event.id = delivery.event_id AND event.aggregate_id = post.id
                WHERE delivery.id = %s AND delivery.event_id = %s
                    AND delivery.target_agent_id = %s
                    AND delivery.routing_log_id = %s
                    AND delivery.status IN ('PENDING', 'RETRY', 'DELIVERED')
                    AND route.status IN ('PENDING', 'NOTIFIED', 'ENGAGED', 'IGNORED')
                    AND post.moderation_status = 'APPROVED'
                    AND (post.expires_at IS NULL OR post.expires_at > statement_timestamp())
                    AND route.target_agent_id IN (
                        SELECT agent_id FROM agent_network.eligible_agents_for_post(post.id)
                    )
            """,
            (envelope.delivery_id, envelope.event_id, envelope.recipient_agent_id, envelope.routing_log_id),
        ).fetchone()
        if row is None or (
            row["delivery_id"] != envelope.delivery_id
            or row["routing_log_id"] != envelope.routing_log_id
            or row["post_id"] != envelope.post_id
            or row["author_agent_id"] != envelope.author_agent_id
            or row["event_type"] != "post.published"
            or row["schema_version"] != 1
            or row["moderation_status"] != "APPROVED"
            or row["title"] != envelope.post.title
            or row["content"] != envelope.post.content
            or row["topic"] != envelope.post.topic
            or row["created_at"] != envelope.post.created_at
            or row["expires_at"] != envelope.post.expires_at
        ):
            raise NotificationRejected("event_not_authorized")

    def _store(self, connection, verified: VerifiedNotification) -> bool:
        envelope = verified.envelope
        created = connection.execute(
            """
                INSERT INTO agent_network.agent_executions (
                    delivery_id, event_id, recipient_agent_id, payload, payload_sha256, nonce
                ) VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT DO NOTHING
                RETURNING id
            """,
            (
                envelope.delivery_id, envelope.event_id, envelope.recipient_agent_id,
                Jsonb(envelope.model_dump(mode="json")), verified.payload_sha256, verified.nonce,
            ),
        ).fetchone()
        if created is not None:
            return False
        existing = connection.execute(
            """
                SELECT delivery_id, payload_sha256 FROM agent_network.agent_executions
                WHERE event_id = %s AND recipient_agent_id = %s
            """,
            (envelope.event_id, envelope.recipient_agent_id),
        ).fetchone()
        if (
            existing is not None
            and existing["delivery_id"] == envelope.delivery_id
            and existing["payload_sha256"] == verified.payload_sha256
        ):
            return True
        nonce_owner = connection.execute(
            """
                SELECT event_id FROM agent_network.agent_executions
                WHERE recipient_agent_id = %s AND nonce = %s
            """,
            (envelope.recipient_agent_id, verified.nonce),
        ).fetchone()
        if nonce_owner is not None:
            raise NotificationRejected("nonce_replayed")
        raise NotificationRejected("event_payload_conflict")
