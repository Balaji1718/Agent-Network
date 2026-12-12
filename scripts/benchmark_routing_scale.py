"""Measure in-memory RRF cost on deterministic synthetic retrieval result sets."""

import json
import statistics
import time
import tracemalloc
from uuid import UUID

from backend.app.services.ranking import fuse


def rows(count: int, *, kind: str) -> list[dict]:
    if kind == "dense":
        ids = range(1, count + 1)
        return [{"id": UUID(int=value), "cosine_similarity": 1 - value / (count + 1)} for value in ids]
    if kind == "lexical":
        ids = range(count, 0, -1)
        return [{"id": UUID(int=value), "lexical_score": 1 - value / (count + 1)} for value in ids]
    ids = range(1, count + 1, 2)
    return [{"id": UUID(int=value), "cosine_similarity": 1 - value / (count + 1)} for value in ids]


def measure(count: int) -> dict[str, int | float]:
    tracemalloc.start()
    dense = rows(count, kind="dense")
    lexical = rows(count, kind="lexical")
    adaptive = rows(count, kind="adaptive")
    _, peak_bytes = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    baseline_times = []
    adaptive_times = []
    baseline = adaptive_result = []
    for _ in range(5):
        start = time.perf_counter()
        baseline = fuse(dense, lexical, k=60, limit=50)
        baseline_times.append(time.perf_counter() - start)

        start = time.perf_counter()
        adaptive_result = fuse(
            dense, lexical, adaptive=adaptive, adaptive_weight=.20, k=60, limit=50,
        )
        adaptive_times.append(time.perf_counter() - start)
    return {
        "input_candidates_per_list": count,
        "baseline_top_k": len(baseline),
        "adaptive_top_k": len(adaptive_result),
        "timed_iterations": 5,
        "baseline_rrf_median_seconds": statistics.median(baseline_times),
        "adaptive_rrf_median_seconds": statistics.median(adaptive_times),
        "peak_python_bytes": peak_bytes,
    }


if __name__ == "__main__":
    print(json.dumps({
        "scope": "in-memory ranking only; synthetic inputs; no PostgreSQL, ANN, provider, or network calls",
        "results": [measure(count) for count in (100, 1000, 10000)],
    }, indent=2))
