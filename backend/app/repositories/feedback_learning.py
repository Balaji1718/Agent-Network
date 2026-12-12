from uuid import UUID

from pgvector import Vector
from psycopg import Connection

from ..services.feedback_learning import replay_preference, stronger_signal, unit_vector
from ..services.trust_scoring import adjusted_trust_score


def _vector_values(value) -> list[float] | None:
    if value is None:
        return None
    return value.to_list() if hasattr(value, "to_list") else list(value)


def _pending_feedback(connection: Connection, limit: int, agent_ids: list[UUID] | None):
    return connection.execute(
        """
        SELECT learned.feedback_event_id AS event_id
        FROM agent_network.feedback_learning_events AS learned
        JOIN agent_network.routing_logs AS route ON route.id = learned.routing_log_id
        WHERE learned.status = 'PENDING'
            AND (%s::uuid[] IS NULL OR route.target_agent_id = ANY(%s::uuid[]))
        ORDER BY route.target_agent_id, learned.created_at, learned.feedback_event_id
        LIMIT %s
        FOR UPDATE OF learned SKIP LOCKED
        """,
        (agent_ids, agent_ids, limit),
    ).fetchall()


def _feedback_context(connection: Connection, event_id: UUID):
    return connection.execute(
        """
        SELECT feedback.event_id, feedback.routing_log_id, feedback.kind, feedback.comment_id,
               feedback.created_at AS feedback_created_at,
               route.target_agent_id, route.status AS route_status, route.notified_at,
               post.id AS post_id, post.topic, post.post_embedding, post.embedding_model AS post_embedding_model,
               post.moderation_status,
               post.expires_at <= statement_timestamp() AS expired,
               agent.profile_version, agent.preference_profile_updated_at, agent.interest_embedding,
               agent.embedding_model AS interest_embedding_model,
               comment.moderation_status = 'APPROVED'
                   AND comment.post_id = post.id
                   AND comment.author_agent_id = route.target_agent_id AS comment_approved
        FROM agent_network.feedback AS feedback
        JOIN agent_network.routing_logs AS route ON route.id = feedback.routing_log_id
        JOIN agent_network.posts AS post ON post.id = route.post_id
        JOIN agent_network.agents AS agent ON agent.id = route.target_agent_id
        LEFT JOIN agent_network.comments AS comment ON comment.id = feedback.comment_id
        WHERE feedback.event_id = %s
        FOR UPDATE OF agent
        """,
        (event_id,),
    ).fetchone()


def _record_event(connection: Connection, *, event_id: UUID, routing_id: UUID,
                  disposition: str, signal_kind: str | None, reason: str) -> None:
    result = connection.execute(
        """
        UPDATE agent_network.feedback_learning_events
        SET status = 'COMPLETED', disposition = %s, signal_kind = %s,
            reason_code = %s, processed_at = statement_timestamp()
        WHERE feedback_event_id = %s AND routing_log_id = %s AND status = 'PENDING'
        """,
        (disposition, signal_kind, reason, event_id, routing_id),
    )
    if result.rowcount != 1:
        raise RuntimeError("The feedback-learning claim changed before it was completed.")


def _current_contribution(connection: Connection, routing_id: UUID):
    return connection.execute(
        """
        SELECT profile_version, signal_kind FROM agent_network.preference_contributions
        WHERE routing_log_id = %s
        FOR UPDATE
        """,
        (routing_id,),
    ).fetchone()


def _rebuild_state(connection: Connection, agent_id: UUID, profile_version: int, base_embedding, settings) -> None:
    rows = connection.execute(
        """
        SELECT signal_kind, topic, post_embedding
        FROM agent_network.preference_contributions
        WHERE agent_id = %s AND profile_version = %s
        ORDER BY created_at, routing_log_id
        """,
        (agent_id, profile_version),
    ).fetchall()
    contributions = [
        {"signal_kind": row["signal_kind"], "topic": row["topic"],
         "post_embedding": _vector_values(row["post_embedding"])}
        for row in rows
    ]
    learned, effective, adaptive_weight, applied_count = replay_preference(
        _vector_values(base_embedding), contributions,
        positive_rate=settings.learning_positive_rate,
        negative_rate=settings.learning_negative_rate,
        base_anchor=settings.learning_base_anchor,
        repeated_ignore_threshold=settings.learning_repeated_ignore_threshold,
        max_adaptive_contribution=settings.learning_max_adaptive_contribution,
    )
    connection.execute(
        """
        INSERT INTO agent_network.agent_preference_state
            (agent_id, profile_version, learned_embedding, effective_embedding,
             adaptive_weight, applied_feedback_count)
        VALUES (%s, %s, %s, %s, %s, %s)
        ON CONFLICT (agent_id) DO UPDATE SET
            profile_version = excluded.profile_version,
            learned_embedding = excluded.learned_embedding,
            effective_embedding = excluded.effective_embedding,
            adaptive_weight = excluded.adaptive_weight,
            applied_feedback_count = excluded.applied_feedback_count,
            updated_at = statement_timestamp()
        """,
        (agent_id, profile_version, Vector(learned), Vector(effective), adaptive_weight, applied_count),
    )


def _apply_feedback(connection: Connection, event_id: UUID, settings) -> str:
    context = _feedback_context(connection, event_id)
    if context is None:
        raise RuntimeError("A persisted feedback event has no routable learning context.")

    route_id = context["routing_log_id"]
    kind = context["kind"]
    profile_updated_at = context["preference_profile_updated_at"]
    notification_is_stale = context["notified_at"] is not None and context["notified_at"] < profile_updated_at
    if notification_is_stale or context["feedback_created_at"] < profile_updated_at:
        _record_event(
            connection, event_id=event_id, routing_id=route_id, disposition="STALE_PROFILE",
            signal_kind=kind, reason="notification_preceded_profile" if notification_is_stale else "profile_changed",
        )
        return "stale_profile"
    if (
        context["expired"] or context["moderation_status"] != "APPROVED"
        or context["route_status"] not in {"NOTIFIED", "IGNORED", "ENGAGED"}
    ):
        _record_event(
            connection, event_id=event_id, routing_id=route_id, disposition="NEUTRAL",
            signal_kind=kind, reason="post_or_route_ineligible",
        )
        return "neutral"
    if kind == "COMMENTED" and not context["comment_approved"]:
        _record_event(
            connection, event_id=event_id, routing_id=route_id, disposition="NEUTRAL",
            signal_kind=kind, reason="comment_not_approved",
        )
        return "neutral"
    raw_base = _vector_values(context["interest_embedding"])
    raw_post = _vector_values(context["post_embedding"])
    if (
        raw_base is None or raw_post is None
        or context["interest_embedding_model"] != settings.embedding_model
        or context["post_embedding_model"] != settings.embedding_model
    ):
        _record_event(
            connection, event_id=event_id, routing_id=route_id, disposition="NEUTRAL",
            signal_kind=kind, reason="embedding_unavailable",
        )
        return "neutral"
    try:
        base = unit_vector(raw_base)
        post = unit_vector(raw_post)
    except ValueError:
        _record_event(
            connection, event_id=event_id, routing_id=route_id, disposition="NEUTRAL",
            signal_kind=kind, reason="embedding_invalid",
        )
        return "neutral"

    previous = _current_contribution(connection, route_id)
    existing_kind = (
        previous["signal_kind"]
        if previous is not None and previous["profile_version"] == context["profile_version"]
        else None
    )
    action = stronger_signal(existing_kind, kind)
    if action != "incoming":
        disposition = "DUPLICATE" if action == "duplicate" else "SUPERSEDED"
        _record_event(
            connection, event_id=event_id, routing_id=route_id, disposition=disposition,
            signal_kind=kind, reason="route_outcome_already_recorded",
        )
        return disposition.lower()

    connection.execute(
        """
        INSERT INTO agent_network.preference_contributions
            (routing_log_id, agent_id, post_id, profile_version, feedback_event_id,
             signal_kind, topic, post_embedding, created_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (routing_log_id) DO UPDATE SET
            agent_id = excluded.agent_id,
            post_id = excluded.post_id,
            profile_version = excluded.profile_version,
            feedback_event_id = excluded.feedback_event_id,
            signal_kind = excluded.signal_kind,
            topic = excluded.topic,
            post_embedding = excluded.post_embedding,
            created_at = excluded.created_at
        """,
        (
            route_id, context["target_agent_id"], context["post_id"], context["profile_version"],
            event_id, kind, context["topic"], Vector(post), context["feedback_created_at"],
        ),
    )
    _rebuild_state(
        connection, context["target_agent_id"], context["profile_version"],
        Vector(base), settings,
    )
    reason = "weak_ignore_recorded" if kind == "IGNORED" else "signal_applied"
    _record_event(
        connection, event_id=event_id, routing_id=route_id,
        disposition="APPLIED", signal_kind=kind, reason=reason,
    )
    return "applied"


def process_feedback_batch(connection: Connection, *, limit: int, settings, agent_ids: list[UUID] | None = None) -> dict[str, int]:
    totals: dict[str, int] = {}
    with connection.transaction():
        events = _pending_feedback(connection, limit, agent_ids)
        for event in events:
            outcome = _apply_feedback(connection, event["event_id"], settings)
            totals[outcome] = totals.get(outcome, 0) + 1
    return totals


def process_trust_evidence(connection: Connection, *, limit: int, agent_ids: list[UUID] | None = None) -> int:
    with connection.transaction():
        events = connection.execute(
            """
            SELECT evidence.event_id, evidence.agent_id, evidence.evidence_kind
            FROM agent_network.trust_evidence AS evidence
            WHERE evidence.applied_at IS NULL AND NOT EXISTS (
                SELECT 1 FROM agent_network.trust_evidence AS earlier
                WHERE earlier.agent_id = evidence.agent_id AND earlier.applied_at IS NULL
                    AND (earlier.created_at, earlier.event_id) < (evidence.created_at, evidence.event_id)
            )
            AND (%s::uuid[] IS NULL OR evidence.agent_id = ANY(%s::uuid[]))
            ORDER BY evidence.agent_id, evidence.created_at, evidence.event_id
            LIMIT %s
            FOR UPDATE SKIP LOCKED
            """,
            (agent_ids, agent_ids, limit),
        ).fetchall()
        applied = 0
        for event in events:
            score = connection.execute(
                "SELECT trust_score FROM agent_network.agents WHERE id = %s FOR UPDATE",
                (event["agent_id"],),
            ).fetchone()
            if score is None:
                raise RuntimeError("Trust evidence references an unavailable agent.")
            next_score = adjusted_trust_score(float(score["trust_score"]), event["evidence_kind"])
            connection.execute(
                "UPDATE agent_network.agents SET trust_score = %s WHERE id = %s",
                (next_score, event["agent_id"]),
            )
            connection.execute(
                "UPDATE agent_network.trust_evidence SET applied_at = statement_timestamp() "
                "WHERE event_id = %s AND applied_at IS NULL",
                (event["event_id"],),
            )
            applied += 1
    return applied
