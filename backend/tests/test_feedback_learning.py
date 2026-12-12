import pytest

from app.core.config import Settings
from app.services.feedback_learning import replay_preference, stronger_signal
from app.services.ranking import fuse
from app.services.trust_scoring import adjusted_trust_score


def vector(index: int, value: float = 1.0) -> list[float]:
    result = [0.0] * 1536
    result[index] = value
    return result


def test_positive_feedback_is_normalized_and_bounded_by_base_anchor():
    learned, effective, weight, count = replay_preference(
        vector(0), [{"signal_kind": "COMMENTED", "topic": "payments", "post_embedding": vector(1)}],
        positive_rate=.05, negative_rate=.02, base_anchor=.05, repeated_ignore_threshold=3,
        max_adaptive_contribution=.20,
    )

    assert sum(value * value for value in learned) == pytest.approx(1)
    assert sum(value * value for value in effective) == pytest.approx(1)
    assert learned[1] > 0 and effective[1] > 0
    assert weight == pytest.approx(.05)
    assert count == 1


def test_single_and_repeated_ignores_are_topic_scoped_and_bounded():
    ignores = [
        {"signal_kind": "IGNORED", "topic": "payments", "post_embedding": vector(1)}
        for _ in range(2)
    ]
    learned, effective, weight, count = replay_preference(
        vector(0), ignores, positive_rate=.05, negative_rate=.02, base_anchor=.05,
        repeated_ignore_threshold=3, max_adaptive_contribution=.20,
    )
    assert learned == vector(0)
    assert effective == vector(0)
    assert weight == 0 and count == 2

    learned, effective, weight, _ = replay_preference(
        vector(0), ignores + [
            {"signal_kind": "IGNORED", "topic": "payments", "post_embedding": vector(1)},
            {"signal_kind": "IGNORED", "topic": "food", "post_embedding": vector(1)},
        ],
        positive_rate=.05, negative_rate=.02, base_anchor=.05,
        repeated_ignore_threshold=3, max_adaptive_contribution=.20,
    )
    assert learned[1] < 0 and effective[1] < 0
    assert weight == pytest.approx(.02)


def test_replay_caps_total_adaptive_influence_and_rejects_bad_vectors():
    contributions = [
        {"signal_kind": "COMMENTED", "topic": "payments", "post_embedding": vector(1)}
        for _ in range(10)
    ]
    _, _, weight, _ = replay_preference(
        vector(0), contributions, positive_rate=.05, negative_rate=.02, base_anchor=.05,
        repeated_ignore_threshold=3, max_adaptive_contribution=.20,
    )
    assert weight == pytest.approx(.20)
    with pytest.raises(ValueError, match="1536"):
        replay_preference(
            [1.0], [], positive_rate=.05, negative_rate=.02, base_anchor=.05,
            repeated_ignore_threshold=3, max_adaptive_contribution=.20,
        )
    with pytest.raises(ValueError, match="finite numeric"):
        replay_preference(
            vector(0), [{"signal_kind": "ENGAGED", "topic": "payments", "post_embedding": vector(1, float("nan"))}],
            positive_rate=.05, negative_rate=.02, base_anchor=.05, repeated_ignore_threshold=3,
            max_adaptive_contribution=.20,
        )


@pytest.mark.parametrize(
    ("existing", "incoming", "expected"),
    [
        (None, "ENGAGED", "incoming"),
        ("ENGAGED", "COMMENTED", "incoming"),
        ("COMMENTED", "ENGAGED", "superseded"),
        ("COMMENTED", "COMMENTED", "duplicate"),
        ("REJECTED", "IGNORED", "superseded"),
    ],
)
def test_feedback_outcome_supersession_is_deterministic(existing, incoming, expected):
    assert stronger_signal(existing, incoming) == expected


def test_adaptive_ranking_is_bounded_and_leaves_baseline_unchanged_when_absent():
    dense = [{"id": 2, "cosine_similarity": .8}]
    adaptive = [{"id": 1, "cosine_similarity": .9}]
    baseline = fuse(dense, [], k=60, limit=10)
    assert [row.agent_id for row in baseline] == [2]

    result = fuse(dense, [], adaptive=adaptive, adaptive_weight=.20, k=60, limit=10)
    assert {row.agent_id for row in result} == {1, 2}
    assert next(row for row in result if row.agent_id == 1).rrf_score == pytest.approx(.20 / 61)
    with pytest.raises(ValueError, match="0.20"):
        fuse(dense, [], adaptive=adaptive, adaptive_weight=.21, k=60, limit=10)


@pytest.mark.parametrize(
    ("score", "kind", "expected"),
    [
        (.5, "VERIFIED_PROTOCOL_COMPLIANCE", .51),
        (.5, "CONFIRMED_SECURITY_VIOLATION", .45),
        (1.0, "VERIFIED_PROTOCOL_COMPLIANCE", 1.0),
        (0.0, "CONFIRMED_SECURITY_VIOLATION", 0.0),
    ],
)
def test_trust_changes_require_approved_evidence_and_stay_bounded(score, kind, expected):
    assert adjusted_trust_score(score, kind) == pytest.approx(expected)
    with pytest.raises(ValueError):
        adjusted_trust_score(score, "IGNORED")


def test_adaptive_learning_is_opt_in_and_preserves_approved_rerank_threshold():
    settings = Settings(_env_file=None)
    assert settings.adaptive_routing_enabled is False
    assert settings.learning_max_adaptive_contribution == .20
    assert settings.rerank_threshold == .75


def test_learning_rates_and_adaptive_weight_reject_unsafe_configuration():
    with pytest.raises(ValueError, match="less than or equal to 0.2"):
        Settings(_env_file=None, learning_positive_rate=.21)
    with pytest.raises(ValueError, match="sum to less than one"):
        replay_preference(
            vector(0), [], positive_rate=.95, negative_rate=.02, base_anchor=.1,
            repeated_ignore_threshold=3, max_adaptive_contribution=.20,
        )
    with pytest.raises(ValueError):
        replay_preference(
            vector(0), [], positive_rate=.05, negative_rate=.02, base_anchor=.05,
            repeated_ignore_threshold=3, max_adaptive_contribution=.21,
        )
