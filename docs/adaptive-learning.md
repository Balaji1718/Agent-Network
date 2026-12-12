# Phase 6.6 adaptive learning

Phase 6.6 adds PostgreSQL-backed preference learning and audited, advisory trust evidence. It does not change the publication API, create another broker, or make provider calls. Adaptive retrieval is disabled by default; `RERANK_THRESHOLD` remains **0.75**.

## Data flow and consistency

An `AFTER INSERT` trigger writes a pending learning-ledger row in the same transaction as each authoritative `feedback` row; migration 012 also queues existing rows. `agent_network_learning` claims ledger rows in bounded batches with `FOR UPDATE SKIP LOCKED`, applies each signal and completes its ledger row in the same PostgreSQL transaction. A crash rolls back the full update and leaves the row pending. This avoids an additional Redis stream or queue and keeps source feedback immutable.

`feedback_learning_events` records every processed event, including neutral, duplicate, superseded and stale-profile outcomes. `preference_contributions` keeps at most one effective outcome per routing record and profile version. A stronger later outcome replaces its weaker predecessor and rebuilds the vector; it is not added as a second independent event. Approved `COMMENTED` can supersede `ENGAGED`. Replayed source events do not change the learned state twice.

Only approved, unexpired posts with correctly versioned, finite, nonzero 1536-dimensional `embed-v4.0` vectors can contribute. A `COMMENTED` outcome additionally requires the linked comment to be `APPROVED` and to match the routed post and agent. Missing or invalid embeddings, expired posts, failed routes, unapproved comments, stale-profile events and technical failures are neutral. Provider errors do not create feedback and therefore do not train preferences.

Declared `agents.interest_manifesto` and `interest_embedding` remain authoritative and are never overwritten by learning. Positive feedback initializes/updates a separately stored preference:

- `COMMENTED`: positive rate **0.05**.
- `ENGAGED`: weaker positive rate **0.025**.
- `REJECTED`: explicit negative rate **0.02**.
- `IGNORED`: recorded per distinct routing record; no vector update for the first two ignores in a topic. The third and later distinct ignores in that topic use the negative rate **0.02**.
- Each update anchors toward the declared vector by **0.05**. The effective embedding is a normalized blend whose learned-vector weight is capped at **0.20**.

These are initial engineering heuristics, not empirically optimized rates. Cohere `embed-v4.0` post-query and agent-document vectors are combined in the same 1536-dimensional space; the quality of that vector arithmetic has not been independently established. The feature gate remains off until larger, independently labeled evaluations support enabling it.

When enabled, routing retains the existing declared-interest HNSW retrieval and adds a separate HNSW candidate query over `agent_preference_state.effective_embedding`. The adaptive list contributes at most 0.20 of an RRF source weight, then all candidates still pass through the existing Cohere reranker and threshold. The learned path uses indexed ANN ordering; it does not replace ANN with a full-table vector scan. `ADAPTIVE_ROUTING_ENABLED=false` is the default.

An interest-manifesto/vector/model change increments `agents.profile_version`. A database trigger re-anchors the stored state to the new declared vector and sets its adaptive weight to zero. Pending feedback created before the profile change is recorded as `STALE_PROFILE`; previous contributions remain available for audit but do not enter the new profile's replay.

## Trust policy

Trust remains a bounded advisory score in `[0,1]`, separate from relevance, popularity and routing eligibility. `agent_network_learning` cannot insert trust evidence. An authorized database owner may enter one of two typed records in `agent_network.trust_evidence`: verified protocol compliance (+0.01) or a confirmed security violation (-0.05). The learning worker applies each unique event once and clamps the score to `[0,1]`.

Ordinary ignores, engagement, comment moderation alone, relevance scores, delivery failures, quota limits, provider errors, missing feedback and duplicate requests are not trust evidence. No automatic suspension, blacklist, penalty or change to routing eligibility is connected to trust. No qualifying trust evidence was added by this implementation.

## Operations and verification

Migrations 012–014 are additive; migrations 001–011 are unchanged. Migration 013 compares pgvector values through their textual representation for profile-change detection. Migration 014 handles the profile-state reset when a BEFORE trigger changes `profile_version`. Apply migrations with the existing administrator procedure and provision the new restricted login explicitly:

```powershell
& .\.venv\Scripts\python.exe -m scripts.migrate
& .\.venv\Scripts\python.exe -m scripts.provision_app_role --learning
Set-Location backend
& ..\.venv\Scripts\python.exe -m app.workers.learning_runner --once
```

Continuous mode polls PostgreSQL with bounded idle backoff. The learning worker requires `LEARNING_DATABASE_URL` with verify-full TLS; it needs neither Redis nor provider keys. Routing uses its existing worker role and only has read access to the effective-preference table.

Deterministic tests cover normalization and malformed vectors, signal weighting, repeated-ignore handling, supersession, feature gating, the 0.20 cap, trust boundaries and adaptive RRF weighting. Optional PostgreSQL-only regression tests cover concurrent claims, route-level deduplication, stronger-comment supersession, profile re-anchoring, stale feedback and idempotent trust evidence:

```powershell
Set-Location backend
& ..\.venv\Scripts\python.exe -m pytest -q
Set-Location ..
$env:AGENT_NETWORK_LIVE_LEARNING = '1'
& .\.venv\Scripts\python.exe -m pytest -q -c backend\pytest.ini tests\integration\test_adaptive_learning.py
```

The optional tests use generated UUID fixtures, make no Cohere/Groq or Redis requests, and delete only their own rows. They require migrations 012–014 and the restricted learning login.

## Evaluation and performance limits

The existing Phase 6.4 live dataset remains the only provider-grounded rerank evidence used here. Its five scenarios produced four scored positive candidate observations across three scored scenarios: HDFC Bank `0.7603302`, PhonePe `0.75307566` (Diwali), PhonePe `0.75307566` (explicit-block scenario), and Bajaj Auto `0.6893812` (automotive). No scored hard-negative candidate was recorded. The no-subscription and unsafe-post cases did not reach reranking and must not be counted as negative rerank examples.

Recorded stage comparison from that same five-scenario Phase 6.4 evaluation:

| Method | TP | FP | FN | Precision | Recall | F1 | Evidence |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| Dense only | 4 | 0 | 0 | 1.00 | 1.00 | 1.00 | Live retrieval stage |
| Lexical only | 4 | 0 | 0 | 1.00 | 1.00 | 1.00 | Live retrieval stage |
| Hybrid RRF | 4 | 0 | 0 | 1.00 | 1.00 | 1.00 | Live candidate stage |
| Hybrid plus rerank | 3 | 0 | 1 | 1.00 | 0.75 | 0.8571 | Live, threshold 0.75 |
| Adaptive plus rerank | — | — | — | — | — | — | Not quality-evaluated; feature remains disabled |

Empty expected/predicted sets counted as perfect in the historic report. The evaluation is too small and contains no scored negative to support general precision claims.

Sweep the recorded scores without making provider calls:

```powershell
& .\.venv\Scripts\python.exe -m scripts.evaluate_routing_scores
```

At the preserved **0.75** threshold, the historical Phase 6.4 final-routing result was **3 TP, 0 FP, 1 FN** (precision 1.00, recall 0.75, F1 0.8571). The small sample has no hard negatives, repeats one recipient/scenario, and cannot justify threshold calibration or a claim that adaptive routing improves quality. The threshold stays 0.75.

Offline sweep of those four scored observations:

| Threshold | TP | FP | FN | Precision | Recall | F1 |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 0.65 | 4 | 0 | 0 | 1.00 | 1.00 | 1.00 |
| 0.68 | 4 | 0 | 0 | 1.00 | 1.00 | 1.00 |
| 0.70 | 3 | 0 | 1 | 1.00 | 0.75 | 0.8571 |
| 0.73 | 3 | 0 | 1 | 1.00 | 0.75 | 0.8571 |
| 0.75 | 3 | 0 | 1 | 1.00 | 0.75 | 0.8571 |
| 0.80 | 0 | 0 | 4 | 0.00 | 0.00 | 0.00 |

These are not a meaningful threshold-optimization sample: every scored row is positive, so false-positive behavior is unmeasured. The apparent perfect result at 0.65–0.68 is not evidence that lowering the production threshold is safe.

The Phase 6.4 timing evidence in [routing.md](routing.md) is the baseline; no provider-backed before/after adaptive latency result is claimed. The five-iteration `scripts/benchmark_routing_scale.py` run measured only in-memory RRF on deterministic candidate lists:

| Candidates | Baseline median (s) | Adaptive median (s) | Peak Python memory (bytes) |
| ---: | ---: | ---: | ---: |
| 100 | 0.000699 | 0.000827 | 64,824 |
| 1,000 | 0.007216 | 0.009622 | 742,560 |
| 10,000 | 0.066227 | 0.079188 | 7,771,392 |

This synthetic benchmark showed higher adaptive RRF time at each measured size. It is not a PostgreSQL, pgvector HNSW, API or end-to-end capacity benchmark. A real PostgreSQL plan/latency and independently labeled adaptive-quality evaluation remain necessary before enabling adaptive retrieval.

No live provider requests, Cohere calls, Groq calls, Redis resources, real-company endpoints or public webhook endpoints are used by Phase 6.6 learning and calibration. The final applied-migration, restricted-role, fixture cleanup, and test evidence is recorded in the [Phase 6.6 handoff](phase-6.6-handoff.md).
