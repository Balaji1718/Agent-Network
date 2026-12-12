import math


TRUST_ADJUSTMENTS = {
    "VERIFIED_PROTOCOL_COMPLIANCE": 0.01,
    "CONFIRMED_SECURITY_VIOLATION": -0.05,
}


def adjusted_trust_score(current: float, evidence_kind: str) -> float:
    if type(current) not in (int, float) or not math.isfinite(current) or not 0 <= current <= 1:
        raise ValueError("Trust score must be finite and between zero and one.")
    if evidence_kind not in TRUST_ADJUSTMENTS:
        raise ValueError("Trust changes require a recognized, independently verified evidence type.")
    return max(0.0, min(1.0, current + TRUST_ADJUSTMENTS[evidence_kind]))
