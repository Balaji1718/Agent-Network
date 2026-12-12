"""Sweep routing thresholds over recorded Cohere scores without making provider calls."""

import argparse
import json
from pathlib import Path


CASES = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "routing-score-cases.json"
DEFAULT_THRESHOLDS = (0.65, 0.68, 0.70, 0.73, 0.75, 0.80)


def metrics(cases: list[dict], threshold: float) -> dict[str, int | float]:
    expected = {index for index, row in enumerate(cases) if row["relevant"]}
    selected = {
        index for index, row in enumerate(cases)
        if row["rerank_score"] >= threshold
    }
    true_positive = len(expected & selected)
    false_positive = len(selected - expected)
    false_negative = len(expected - selected)
    precision = true_positive / len(selected) if selected else int(not expected)
    recall = true_positive / len(expected) if expected else int(not selected)
    f1 = (
        2 * precision * recall / (precision + recall)
        if precision + recall else 0
    )
    return {
        "true_positive": true_positive,
        "false_positive": false_positive,
        "false_negative": false_negative,
        "precision": precision,
        "recall": recall,
        "f1": f1,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--threshold", type=float, action="append", dest="thresholds")
    args = parser.parse_args()
    dataset = json.loads(CASES.read_text(encoding="utf-8"))
    cases = dataset["cases"]
    thresholds = args.thresholds or DEFAULT_THRESHOLDS
    if any(not 0 <= threshold <= 1 for threshold in thresholds):
        parser.error("thresholds must be between zero and one")
    print(json.dumps({
        "source": dataset["source"],
        "scored_candidates": len(cases),
        "distinct_scenarios": len({row["scenario"] for row in cases}),
        "thresholds": {
            str(threshold): metrics(cases, threshold) for threshold in thresholds
        },
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
