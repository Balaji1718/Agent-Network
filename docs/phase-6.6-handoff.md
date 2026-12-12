# Phase 6.6 handoff

## Status

Phase 6.6 implementation and targeted verification are complete locally. Phase 6.7 has not started. Adaptive routing remains disabled by default, the production rerank threshold remains **0.75**, and no provider calls, Redis resources, or public webhook requests were made for this phase.

## Implementation and migrations

Migrations 012–014 are applied to the configured PostgreSQL project; migrations 001–014 have matching recorded checksums. Migration 012 adds the durable learning ledger, preference contributions/state, trust evidence, restricted login grants, and feedback/profile triggers. Migrations 013 and 014 fix profile-version handling for pgvector equality and trigger ordering. These are forward-only migrations; do not edit the applied migration files.

The learning worker processes persisted feedback transactionally, deduplicates/supersedes route outcomes, replays preference state from authoritative contributions, and applies only typed trust evidence. Declared interests remain unchanged. Adaptive retrieval is separately indexed and gated off by default, with its RRF source weight capped at 0.20.

## Verification results

- Deterministic backend suite: **79 passed**. The suite result is reported as a whole; mocked-provider cases were not separately counted.
- PostgreSQL learning integration suite: **2 passed**. It covered concurrent claiming, repeated-ignore behavior, route-level idempotency, `ENGAGED` to approved `COMMENTED` supersession, stale-profile handling/re-anchoring, and idempotent trust evidence.
- Live Cohere/Groq/provider integrations: **0 run**. No live provider requests were made.
- Migration verification: **14/14 checksums match**.
- Role checks were run with distinct result aliases. The learning role was denied migration-history, token-hash, webhook-delivery, post-content, and comment-content reads, and trust-evidence insertion; it was allowed to update trust score and preference state. The routing role can select but cannot update preference state. The application role cannot select preference state.
- Cached-score evaluation at 0.75: **3 TP, 0 FP, 1 FN**, precision **1.00**, recall **0.75**, F1 **0.8571**. Evidence consists of four positive scored observations and no scored hard negatives; it does not validate general precision or justify changing the threshold.
- Synthetic in-memory RRF benchmark (five iterations; not a database or end-to-end benchmark):

  | Candidates | Baseline median (s) | Adaptive median (s) | Peak Python memory (bytes) |
  | ---: | ---: | ---: | ---: |
  | 100 | 0.000699 | 0.000827 | 64,824 |
  | 1,000 | 0.007216 | 0.009622 | 742,560 |
  | 10,000 | 0.066227 | 0.079188 | 7,771,392 |

  The adaptive calculation was slower at each measured size. These results are useful only as a deterministic ranking-cost baseline.

## Database cleanup and preserved data

After integration tests, the configured project returned to its prior population: **8 agents, 3 posts, 0 feedback rows, 0 comments, 0 preference-state rows, 0 learning events, 0 preference contributions, and 0 trust-evidence rows**. No fixture agent or post remained. Existing records were preserved. No Redis resource was created by this phase.

The learning account was provisioned locally using verify-full TLS. Its secret is kept in the local environment file and must not be committed or copied into documentation.

## Limitations and follow-up

- Four positive observations and no scored hard negatives are insufficient for a meaningful quality or threshold calibration.
- No live feedback existed after fixture cleanup, so this run does not demonstrate preference adaptation on enduring real-agent feedback.
- The RRF measurements use in-memory synthetic data only. PostgreSQL/pgvector query plans, production-scale latency, memory, and end-to-end capacity remain unverified.
- Adaptive retrieval must remain disabled until independently labeled quality and database performance evaluations justify enabling it.
- No company endpoint or public webhook was contacted; public-network delivery remains an unverified deployment limitation.
- Provider-backed Phase 6.5 behavior is outside this phase's tests and was not repeated.

## Local delivery

The requested local commit message is:

```text
feat(learning): implement adaptive agent preferences and routing performance optimization (Phase 6.6)
```

Do not push automatically. The project owner handles GitHub authentication and pushing.
