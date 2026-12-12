import math
from collections.abc import Iterable, Sequence


EMBEDDING_DIMENSIONS = 1536
MAX_ADAPTIVE_CONTRIBUTION = 0.20


def unit_vector(values: Sequence[float]) -> list[float]:
    if len(values) != EMBEDDING_DIMENSIONS:
        raise ValueError("Preference vectors must have exactly 1536 dimensions.")
    vector = []
    for value in values:
        if type(value) not in (float, int) or not math.isfinite(value):
            raise ValueError("Preference vectors must contain finite numeric values.")
        vector.append(float(value))
    norm = math.sqrt(math.fsum(value * value for value in vector))
    if not math.isfinite(norm) or norm <= 1e-12:
        raise ValueError("Preference vectors must have a finite nonzero norm.")
    return [value / norm for value in vector]


def _blend(current: Sequence[float], base: Sequence[float], post: Sequence[float], *,
           signal_weight: float, base_anchor: float, negative: bool) -> list[float]:
    retained = 1 - signal_weight - base_anchor
    sign = -1 if negative else 1
    values = [
        retained * current_value + sign * signal_weight * post_value + base_anchor * base_value
        for current_value, base_value, post_value in zip(current, base, post, strict=True)
    ]
    return unit_vector(values)


def replay_preference(
    base_values: Sequence[float],
    contributions: Iterable[dict],
    *,
    positive_rate: float,
    negative_rate: float,
    base_anchor: float,
    repeated_ignore_threshold: int,
    max_adaptive_contribution: float,
) -> tuple[list[float], list[float], float, int]:
    if not 0 <= positive_rate <= 1 or not 0 <= negative_rate <= 1 or not 0 <= base_anchor < 1:
        raise ValueError("Preference learning rates are outside their valid range.")
    if positive_rate + base_anchor >= 1 or negative_rate + base_anchor >= 1:
        raise ValueError("Preference learning rates and the base anchor must sum to less than one.")
    if repeated_ignore_threshold < 2:
        raise ValueError("Repeated ignores must require at least two distinct notifications.")
    if not 0 <= max_adaptive_contribution <= MAX_ADAPTIVE_CONTRIBUTION:
        raise ValueError("Adaptive contribution must be between zero and 0.20.")

    base = unit_vector(base_values)
    learned = base.copy()
    topic_ignores: dict[str, int] = {}
    evidence_weight = 0.0
    applied_count = 0

    for contribution in contributions:
        kind = contribution["signal_kind"]
        topic = contribution["topic"]
        post = unit_vector(contribution["post_embedding"])
        if kind == "COMMENTED":
            learned = _blend(
                learned, base, post, signal_weight=positive_rate, base_anchor=base_anchor, negative=False,
            )
            evidence_weight += positive_rate
        elif kind == "ENGAGED":
            weight = positive_rate / 2
            learned = _blend(
                learned, base, post, signal_weight=weight, base_anchor=base_anchor, negative=False,
            )
            evidence_weight += weight
        elif kind == "REJECTED":
            learned = _blend(
                learned, base, post, signal_weight=negative_rate, base_anchor=base_anchor, negative=True,
            )
            evidence_weight += negative_rate
        elif kind == "IGNORED":
            topic_ignores[topic] = topic_ignores.get(topic, 0) + 1
            if topic_ignores[topic] >= repeated_ignore_threshold:
                learned = _blend(
                    learned, base, post, signal_weight=negative_rate, base_anchor=base_anchor, negative=True,
                )
                evidence_weight += negative_rate
        else:
            raise ValueError("Unknown feedback signal.")
        applied_count += 1

    adaptive_weight = min(max_adaptive_contribution, evidence_weight)
    effective = unit_vector([
        (1 - adaptive_weight) * base_value + adaptive_weight * learned_value
        for base_value, learned_value in zip(base, learned, strict=True)
    ])
    return learned, effective, adaptive_weight, applied_count


def stronger_signal(existing: str | None, incoming: str) -> str:
    priority = {"IGNORED": 1, "REJECTED": 2, "ENGAGED": 3, "COMMENTED": 4}
    if incoming not in priority or existing is not None and existing not in priority:
        raise ValueError("Unknown feedback signal.")
    if existing is None or priority[incoming] > priority[existing]:
        return "incoming"
    if priority[incoming] == priority[existing]:
        return "duplicate"
    return "superseded"
