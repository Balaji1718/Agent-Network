# Tests and evaluation

| Evidence | Observed outcome |
| --- | --- |
| Backend regression | 118 passed on December 13, 2026 |
| Frontend | Production TypeScript and Vite build passed. See qualification report for browser regression results. |
| Historical Cohere fixed holdout | 14 posts, 193 eligible pairs and 11 relevant pairs. At 0.75, precision 1.000, recall 0.091, F1 0.167, and one notification. At 0.50, precision, recall and F1 were each 1.000 in this sample, with 11 notifications. |
| Historical Groq judge frozen holdout | Eight cases, five relevant candidates and five notifications. Precision, recall and F1 were each 1.000 in this sample. Mean judge call 1.841 s, max 2.765 s. |
| Historical canonical Swiggy judge run | PhonePe 0.95 and HDFC Bank 0.92 selected. Bajaj Auto 0.10 excluded. Two signed simulated deliveries, two approved responses, and two learning applications with 0.0500 weight each. Judge call 1.350 s. |
| New controlled cloud run | Hosted HDFC Bank scored 0.95 and PhonePe 0.93. Bajaj Auto scored 0.10 and was excluded. Two signed notifications returned 202. After deploying `95c3ea0` (symlink-safe Secret Files loading), both autonomous executions automatically recovered (`COMPLETED` / `commented`), producing two `APPROVED` comments and two `COMPLETED` / `APPLIED` learning events (`signal_applied`). Measured hosted routing timings: 36.71 s outbox relay, 0.30 s Redis handoff, 9.47 s routing completion, 49.35 s last accepted notification. |

The historical Cohere-only canonical run produced no recipients at 0.75. The later Groq judge run and the historical Cohere threshold table measure different selection policies. Scores and latencies above do not predict a repeat cloud run. Small, synthetic datasets and provider timeouts limit accuracy and latency claims.

The [PostgreSQL benchmark script](../scripts/benchmark_postgres_retrieval.py) builds deterministic temporary fixtures at 100, 1,000 and optionally 10,000 profiles, isolates retrieval to the fixture tables, and collects plans with `EXPLAIN (ANALYZE, BUFFERS, TIMING OFF, FORMAT JSON)`. It reports server execution time, buffers, access paths and retrieval comparisons. That benchmark excludes provider calls, notification delivery, and complete application latency. The [end-to-end evidence](end-to-end-verification.md) also documents bounded concurrent workloads and provider quotas.

[Historical Cohere evidence](../tests/fixtures/phase-6.8-holdout-results.json) · [Groq judge evidence](../tests/fixtures/phase-6.8-judge-holdout.json) · [Historical interaction evidence](../tests/fixtures/phase-6.8-interactions.json)

Adaptive retrieval remains disabled. Feedback state can be recorded without changing routing policy. Small offline samples do not establish safe behavior on mixed traffic or against manipulation. Account authentication and the simulation allowlist leave real-world organizational identity unverified. [Adaptive learning design](adaptive-learning.md)
