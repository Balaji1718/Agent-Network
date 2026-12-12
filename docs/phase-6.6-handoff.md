# Phase 6.6 handoff

Phase 6.6 review, corrections and evaluation are complete locally. The production rerank threshold remains **0.75**, adaptive routing remains disabled by default, and the maximum adaptive RRF contribution remains **0.20**. A larger, independently labeled evaluation is required before changing the threshold or enabling adaptive routing. Phase 6.7 and deployment remain outside this work.

## Implementation review

The handoff baseline was Copilot commit `7e4516b`. The feedback ledger and per-route contributions use independent idempotency keys. Stronger approved feedback supersedes the prior contribution, and the normalized preference state is replayed from canonical contributions. Profile changes re-anchor existing state to the declared embedding. Trust changes require typed, independently verified evidence. The routing worker reads the effective vector only when its profile version matches and rechecks eligibility before persisting recipients.

- Late feedback from a notification delivered before a profile reset is now recorded as `STALE_PROFILE`. Migration `015_learning_notification_time.sql` grants the learning role read access to `routing_logs.notified_at`. Applied migration files 001–014 remain unchanged.
- Trust workers now apply at most the oldest outstanding evidence item per agent in each pass. In the concurrency regression, a locked compliance item held back a later violation. The final score was `0.95` from `1.00`, consistent with chronological application and clamping.
- Adaptive lookup takes the exact path directly for eligible cohorts at or below the configured bound of 100. It uses the existing ANN query above the bound. RRF allocates candidate objects only for IDs it has yet to encounter. Ranking and candidate metadata matched the handoff implementation in both local benchmark modes.

## Cohere evaluation

The fixed fixtures contain 60 judgments across five synthetic posts and twelve profiles, with seven relevant pairs, ten hard negatives, four ambiguous pairs and 39 other negatives. At 0.75, all seven relevant opportunities were missed. At 0.50, six would have been notified with zero observed false positives, giving precision 1.000, recall 0.857 and F1 0.923. The highest hard-negative score was 0.33086. **Keep 0.75 in production and use 0.50 as a candidate in a larger holdout.**

Baseline and adaptive retrieval each returned all seven relevant pairs at budgets 3, 5 and 50. At budget 2, baseline returned seven and adaptive returned six. Both paths produced zero notifications at 0.75. The test replayed synthetic feedback rather than relying on enduring real-agent feedback. See [adaptive learning](adaptive-learning.md) for the full sweep, fixture method and reproduction command.

The run used **five Cohere rerank requests and two embedding batch requests**, with seven successful responses and no moderation, generation or webhook calls. It used the shared Redis provider quota counters. The four rerank operations without a quota pause took 1.097–3.026 seconds each. The fifth took 55.346 seconds including the local rate-limit pause. The two embedding operations took 1.416 and 1.292 seconds. Operation times include quota checks, client setup, network and model responses. The fifth request has no isolated model latency because the pause was not timed separately. Redis stream queue waiting and webhook latency were outside this measurement.

## Local RRF performance

Same-host comparison against `7e4516b` used the same deterministic inputs from `scripts/benchmark_routing_scale.py`, a fused cap of 50, and 21 paired samples in alternating order. Dense and lexical each have N entries, and adaptive has about N/2. Times are median milliseconds per call, excluding database and provider I/O.

| N | Baseline before | Baseline after | Adaptive before | Adaptive after |
| ---: | ---: | ---: | ---: | ---: |
| 50 | 0.2128 | 0.1773 | 0.2533 | 0.2004 |
| 100 | 0.4225 | 0.3459 | 0.5251 | 0.4223 |
| 1,000 | 4.4355 | 3.6937 | 5.4978 | 4.3981 |
| 10,000 | 48.7919 | 42.2342 | 61.6228 | 49.9729 |

Adaptive RRF still adds about 0.023 ms at N=50 after the change. This cost is small relative to a database round trip. The larger inputs are synthetic stress workloads. Production retrieval and fusion each bound lists before reranking.

## PostgreSQL retrieval benchmark

The benchmark ran on Supabase PostgreSQL 17.12 with pgvector 0.8.2 under the existing routing role and verify-full TLS. It used a single connection, session-local tables, synthetic 1536-dimensional vectors, generated search fields, mirrored retrieval indexes, and the deployed eligibility function and query text. The fixture includes active and rejected agents, subscriptions, blocks and stale preference versions. All benchmark work was rolled back. No AI provider was called for the benchmark.

`scripts.benchmark_postgres_retrieval` defaults to sizes 100 and 1,000. An explicit `--sizes 10000` requests the larger workload. Review project capacity before using it. The benchmark uses one worker, a 40-second statement limit, 32 MB index maintenance memory, and no parallel index maintenance. Each size uses five alternating-order timed trials. Client measurements include round trips and transaction or savepoint setup for ANN. Server execution measurements come from separate `EXPLAIN ANALYZE` statements. Planner settings for the HNSW diagnostic apply only inside the benchmark transaction.

| Agents | Eligible | Client SQL eligibility (ms) | Client dense / lexical (ms) | Client adaptive before / after (ms) | Dense / lexical / adaptive returned | Fused baseline / adaptive |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 100 | 33 | 270.417 | 1067.718 / 270.717 | 1335.328 / 268.902 | 33 / 33 / 11 | 33 / 33 |
| 1,000 | 332 | 280.528 | 1084.208 / 285.833 | 1084.449 / 1083.296 | 50 / 50 / 50 | 50 / 50 |
| 10,000 | 3,318 | 1121.935 | 4085.914 / 1159.140 | 2149.309 / 1905.357 | 50 / 50 / 50 | 50 / 50 |

| Agents | Server eligibility (ms) | Server dense / lexical (ms) | Server adaptive ANN / exact (ms) | Diagnostic HNSW dense / adaptive (ms) | Temporary footprint |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 100 | 1.506 | 1.895 / 2.001 | 1.621 / 0.264 | 3.376 / 2.704 | 2.66 MiB |
| 1,000 | 14.547 | 19.811 / 17.312 | 15.694 / n/a | 41.121 / 38.368 | 24.52 MiB |
| 10,000 | 844.943 | 3008.158 / 971.016 | 1128.642 / n/a | 2776.804 / 2821.321 | 242.38 MiB |

The small-cohort adaptive lookup returned the same 11 rows with a median of 268.902 ms, about 80% below the old ANN-plus-exact path. Above the exact bound, both versions run the same adaptive query. The two medians there reflect timing variation. Candidate membership satisfied SQL eligibility and returned counts stayed within the default per-source and fused limits of 50.

The default planner chose joins and sorts for vector retrieval at every size and used the GIN index for lexical retrieval. Both HNSW indexes appeared in diagnostic plans. At 10,000 agents, diagnostic HNSW was modestly faster for dense retrieval and substantially slower for adaptive retrieval. Eligibility alone took 844.943 ms on the server, and dense retrieval reached 4.086 seconds on the client. These results establish the bounded workload completed and identify the SQL eligibility path as an area to investigate before any high-volume rollout. No planner settings were changed outside the temporary transaction.

The 1,000-agent index build took 3.272 seconds including setup round trips, and the database was approximately 14.2 MiB before the larger run. Free-tier capacity and the measured 24.52 MiB temporary footprint at 1,000 supported the one bounded 10,000-agent run. Its index build took 41.472 seconds across statements. The benchmark verified removal of the temporary tables after all three sizes. The [Supabase database size guidance](https://supabase.com/docs/guides/platform/database-size) describes free-tier storage limits.

The initial benchmark setup hit the restricted role's table-copy permission boundary. The benchmark creates explicit temporary fixture definitions using the existing grants.

## Verification and handoff

- Deterministic backend suite passed **82 tests**, including three adaptive path and feature-gating cases. Mocked service verification passed **3 tests**.
- Live PostgreSQL learning suite passed **3 tests**. It covered concurrent feedback claims, duplicate events, repeated ignores, comment supersession, profile resets, late feedback and concurrent trust ordering. It made no provider calls.
- The learning role can read notification timestamps and update preference state and trust. It cannot change notification timestamps, read token hashes, post or comment contents, webhook delivery rows or migration history, or insert trust evidence. The routing role can read preference state. The application role cannot read preference state.
- All 15 migration checksums matched. Fixture cleanup restored the recorded population of **8 agents and 3 posts** with no feedback, comments, or learning or trust rows.

The quality fixture is small and fully synthetic. The benchmark uses one session and measures retrieval through RRF inputs. Concurrent queue workloads, full end-to-end latency and public webhook delivery remain outside its scope. Keep the current rollout settings for Phase 6.7. Push the two local Phase 6.6 commits manually when ready.
