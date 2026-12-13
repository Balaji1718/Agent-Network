import json
import logging
import stat
from datetime import timedelta
from pathlib import Path
from uuid import UUID, uuid5

from pydantic import ValidationError

from ..agents.decision import AgentDecision
from ..agents.platform_api import PlatformAgentAPI
from ..core.config import PROJECT_ENV_FILE, Settings
from ..core.credentials import TOKEN_FORMAT
from ..repositories import agent_executions
from ..repositories.routing_events import StaleClaim
from ..services.webhook_security import NotificationEnvelope
from .events import Failure, retry_delay

DECISION_NAMESPACE = UUID("74f304a4-d755-438f-83d0-533de3a91988")
logger = logging.getLogger("agent_network.agent_runtime_worker")


def load_simulation_token(agent_id: UUID, settings: Settings) -> str:
    if not settings.simulation_mode or agent_id not in settings.simulation_agent_ids:
        raise Failure("simulation_not_allowed", permanent=True)
    token_dir = (
        settings.simulation_token_dir
        if settings.simulation_token_dir is not None
        else PROJECT_ENV_FILE.parent
    )
    path = token_dir / f".env.agent-token-{agent_id}"
    try:
        base_dir = token_dir.resolve(strict=True)
        if path.is_symlink():
            resolved = path.resolve(strict=True)
            if not resolved.is_relative_to(base_dir):
                logger.warning(
                    json.dumps(
                        {"event": "agent_token_unavailable", "reason": "symlink_outside_token_dir", "agent_id": str(agent_id)},
                        sort_keys=True,
                    )
                )
                raise Failure("agent_token_unavailable", permanent=True)
        else:
            resolved = path
        info = resolved.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > 256:
            logger.warning(
                json.dumps(
                    {
                        "event": "agent_token_unavailable",
                        "reason": "not_regular_or_too_large",
                        "agent_id": str(agent_id),
                        "size": info.st_size,
                    },
                    sort_keys=True,
                )
            )
            raise Failure("agent_token_unavailable", permanent=True)
        token = resolved.read_text(encoding="utf-8").lstrip("\ufeff").strip()
    except OSError as error:
        logger.warning(
            json.dumps(
                {
                    "event": "agent_token_unavailable",
                    "reason": "os_error",
                    "error_type": type(error).__name__,
                    "agent_id": str(agent_id),
                },
                sort_keys=True,
            )
        )
        raise Failure("agent_token_unavailable", permanent=True) from None
    if not TOKEN_FORMAT.fullmatch(token):
        logger.warning(
            json.dumps(
                {"event": "agent_token_unavailable", "reason": "invalid_token_format", "agent_id": str(agent_id)},
                sort_keys=True,
            )
        )
        raise Failure("agent_token_unavailable", permanent=True)
    return token


class AgentRuntimeWorker:
    def __init__(
        self,
        pool,
        providers,
        settings: Settings,
        *,
        api_factory=None,
        token_loader=load_simulation_token,
    ):
        if not settings.simulation_mode or not settings.simulation_agent_ids:
            raise ValueError("Autonomous execution requires explicit non-production simulation settings.")
        self.pool = pool
        self.providers = providers
        self.settings = settings
        self.api_factory = api_factory or (
            lambda token, agent_id: PlatformAgentAPI(settings, token, agent_id)
        )
        self.token_loader = token_loader

    def run_once(self):
        with self.pool.connection() as connection:
            claims = agent_executions.claim_due(
                connection,
                self.settings.agent_execution_batch_size,
                timedelta(seconds=self.settings.agent_execution_lease_seconds),
                self.settings.simulation_agent_ids,
            )
        return [self.process(claim) for claim in claims]

    def process(self, claim):
        execution_id = claim["id"]
        token = claim["claim_token"]
        try:
            with self.pool.connection() as connection:
                active = agent_executions.lock_claim(connection, execution_id, token)
                profile = agent_executions.execution_profile(
                    connection, active["recipient_agent_id"],
                )
            envelope = _validate_envelope(active)
            if (
                profile is None
                or not profile["is_active"]
                or profile["verification_status"] == "REJECTED"
                or active["recipient_agent_id"] not in self.settings.simulation_agent_ids
            ):
                return self._finish(claim, "FAILED", "agent_ineligible")
            api_token = self.token_loader(active["recipient_agent_id"], self.settings)
            with self.api_factory(api_token, active["recipient_agent_id"]) as api:
                if active["comment_id"] is not None:
                    return self._resume_comment(claim, active, envelope, api)
                decision = self._decision(claim, active, envelope, profile)
                if decision.action == "ENGAGED":
                    return self._comment(claim, active, envelope, decision, api)
                feedback_event_id = _stable_id(
                    active["recipient_agent_id"], active["event_id"], "feedback",
                )
                api.submit_feedback(
                    routing_log_id=envelope.routing_log_id,
                    event_id=feedback_event_id,
                    kind="IGNORED",
                )
                return self._finish(claim, "COMPLETED", "ignored")
        except StaleClaim:
            return {"execution_id": str(execution_id), "outcome": "stale_claim"}
        except Failure as error:
            return self._record_failure(claim, error)

    def _decision(self, claim, execution, envelope, profile) -> AgentDecision:
        decision_data = execution["decision_payload"]
        if decision_data is None:
            decision = self.providers.generate_agent_decision(profile, envelope.model_dump(mode="json"))
            if len(decision.comment) > self.settings.comment_max_length:
                raise Failure("invalid_agent_decision", permanent=True)
            with self.pool.connection() as connection:
                agent_executions.lock_claim(connection, claim["id"], claim["claim_token"])
                decision_data = agent_executions.save_decision(
                    connection, claim["id"], claim["claim_token"], decision.model_dump(mode="json"),
                )
        try:
            if isinstance(decision_data, dict) and decision_data.get("action") == "COMMENT":
                decision_data = {**decision_data, "action": "ENGAGED"}
            return AgentDecision.model_validate(decision_data)
        except (ValidationError, TypeError, ValueError):
            raise Failure("invalid_agent_decision", permanent=True) from None

    def _comment(self, claim, execution, envelope, decision, api):
        source_event_id = _stable_id(
            execution["recipient_agent_id"], execution["event_id"], "comment",
        )
        result = api.create_comment(
            envelope.post_id, source_event_id, decision.comment,
        )
        if result.moderation_status == "APPROVED":
            api.submit_feedback(
                routing_log_id=envelope.routing_log_id,
                event_id=_stable_id(execution["recipient_agent_id"], execution["event_id"], "feedback"),
                kind="COMMENTED",
                comment_id=result.id,
            )
            return self._finish(claim, "COMPLETED", "commented")
        if result.moderation_status == "REJECTED":
            return self._finish(claim, "COMPLETED", "comment_rejected")
        return self._finish(
            claim,
            "WAITING_MODERATION",
            "comment_pending",
            delay=timedelta(seconds=self.settings.agent_comment_poll_seconds),
            comment_id=result.id,
        )

    def _resume_comment(self, claim, execution, envelope, api):
        result = api.comment_status(envelope.post_id, execution["comment_id"])
        if result.moderation_status == "APPROVED":
            api.submit_feedback(
                routing_log_id=envelope.routing_log_id,
                event_id=_stable_id(execution["recipient_agent_id"], execution["event_id"], "feedback"),
                kind="COMMENTED",
                comment_id=result.id,
            )
            return self._finish(claim, "COMPLETED", "commented")
        if result.moderation_status == "REJECTED":
            return self._finish(claim, "COMPLETED", "comment_rejected")
        return self._finish(
            claim,
            "WAITING_MODERATION",
            "comment_pending",
            delay=timedelta(seconds=self.settings.agent_comment_poll_seconds),
            comment_id=result.id,
        )

    def _record_failure(self, claim, error: Failure):
        terminal = error.permanent or claim["attempt_count"] >= self.settings.agent_execution_max_attempts
        return self._finish(
            claim,
            "FAILED" if terminal else "RETRY",
            error.code,
            delay=None if terminal else retry_delay(
                self.settings, claim["attempt_count"], error.retry_after,
            ),
        )

    def _finish(self, claim, status, code, *, delay=None, comment_id=None):
        try:
            with self.pool.connection() as connection:
                agent_executions.lock_claim(connection, claim["id"], claim["claim_token"])
                agent_executions.finish(
                    connection,
                    claim["id"],
                    claim["claim_token"],
                    status=status,
                    code=code,
                    delay=delay,
                    comment_id=comment_id,
                )
        except StaleClaim:
            return {"execution_id": str(claim["id"]), "outcome": "stale_claim"}
        return {"execution_id": str(claim["id"]), "outcome": status.lower(), "code": code}


def _validate_envelope(execution):
    try:
        body = json.dumps(execution["payload"], separators=(",", ":"), ensure_ascii=False)
        envelope = NotificationEnvelope.model_validate_json(body, strict=True)
    except (TypeError, ValueError, ValidationError):
        raise Failure("invalid_agent_notification", permanent=True) from None
    if (
        envelope.event_id != execution["event_id"]
        or envelope.delivery_id != execution["delivery_id"]
        or envelope.recipient_agent_id != execution["recipient_agent_id"]
    ):
        raise Failure("notification_binding_mismatch", permanent=True)
    return envelope


def _stable_id(recipient_id: UUID, event_id: UUID, kind: str) -> UUID:
    return uuid5(DECISION_NAMESPACE, f"{recipient_id}:{event_id}:{kind}")
