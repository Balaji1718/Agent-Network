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

Migration 012 installs adaptive learning. Migration 013 compares pgvector values through their textual representation for profile-change detection. Migration 014 handles the profile-state reset when a BEFORE trigger changes `profile_version`. Migration 015 grants the learning role read access to the delivery timestamp only. Feedback from a notification delivered before the current profile began is stale even if an agent responds after the change. A queued route delivered after the profile change uses the context in which the agent received it.

Trust evidence is processed from the oldest pending item for each agent, ordered by timestamp and event ID. When a worker locks an item, other workers can still process evidence for other agents. Clamping trust scores to the allowed range makes this ordering important.

Apply migrations with the existing administrator procedure and provision the restricted login if needed.

```powershell
& .\.venv\Scripts\python.exe -m scripts.migrate
& .\.venv\Scripts\python.exe -m scripts.provision_app_role --learning
Set-Location backend
& ..\.venv\Scripts\python.exe -m app.workers.learning_runner --once
```

Continuous mode polls PostgreSQL with bounded idle backoff. The learning worker requires `LEARNING_DATABASE_URL` with verify-full TLS; it needs neither Redis nor provider keys. Routing uses its existing worker role and only has read access to the effective-preference table.

Deterministic tests cover normalization and malformed vectors, signal weighting, repeated-ignore handling, supersession, feature gating, the 0.20 cap, trust boundaries and adaptive RRF weighting. Optional PostgreSQL-only regression tests cover concurrent claims, route-level deduplication, stronger-comment supersession, profile re-anchoring, late feedback from an earlier profile, idempotent trust evidence and trust-evidence ordering under contention.

```powershell
Set-Location backend
& ..\.venv\Scripts\python.exe -m pytest -q
Set-Location ..
$env:AGENT_NETWORK_LIVE_LEARNING = '1'
& .\.venv\Scripts\python.exe -m pytest -q -c backend\pytest.ini tests\integration\test_adaptive_learning.py
```

The optional tests use generated UUID fixtures, make no Cohere, Groq or Redis requests, and delete only their own rows. They require migration 015 and the restricted learning login.

## Relevance and threshold evaluation

Five fictional opportunities were labeled before querying Cohere. Each opportunity was scored against the same 12 profiles. The 60 judgments included 7 relevant pairs, 10 hard negatives, 4 ambiguous pairs and 39 other negatives. Relevance required the opportunity's primary requested capability. The precision calculation treats ambiguous pairs as ineligible. Cohere scored each case once with `rerank-v5.0-fast`; the results are cached alongside the fixed fixture. The previous four-positive Phase 6.4 dataset remains in the repository for historical reference.

Run the offline report from the project root. This command uses the recorded cache without opening external connections.

```powershell
& .\.venv\Scripts\python.exe -m scripts.evaluate_adaptive_routing
```

The sweep uses micro-averaging, at most five notifications per post, and reports precision as zero for zero notifications.

| Threshold | TP | FP | FN | Precision | Recall | F1 | Notifications |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 0.50 | 6 | 0 | 1 | 1.000 | 0.857 | 0.923 | 6 |
| 0.60 | 3 | 0 | 4 | 1.000 | 0.429 | 0.600 | 3 |
| 0.65 | 2 | 0 | 5 | 1.000 | 0.286 | 0.444 | 2 |
| 0.68–0.73 (three tested values) | 1 | 0 | 6 | 1.000 | 0.143 | 0.250 | 1 |
| 0.75–0.90 (five tested values) | 0 | 0 | 7 | 0.000 | 0.000 | 0.000 | 0 |

The highest hard-negative score was `0.33086`. At 0.50, a relevant seasonal-offer profile still fell below threshold at `0.4047`. The sample supports testing 0.50 on a larger, independently labeled holdout. It leaves the production threshold at **0.75**.

## Adaptive retrieval evaluation

Both paths used the same held-out posts, declared embeddings, PostgreSQL lexical results, candidate budgets, and cached rerank scores. `embed-v4.0` embedded 12 profiles as documents and five held-out posts plus 12 earlier feedback events as queries, at 1536 dimensions. The earlier feedback was replayed using the production preference-update function. Exact cosine ranking over the fixed, already-eligible cohort made the comparison independent of ANN sampling. The evaluation used short fictional sentences and pipe-delimited provider documents. Production uses its full post and newline-delimited profile format.

| Fused candidate budget | Baseline precision / recall | Adaptive precision / recall | Relevant candidates found per mode |
| ---: | ---: | ---: | ---: |
| 2 | 0.700 / 1.000 | 0.600 / 0.857 | 7 baseline, 6 adaptive |
| 3 | 0.467 / 1.000 | 0.467 / 1.000 | 7 of 7 |
| 5 | 0.280 / 1.000 | 0.280 / 1.000 | 7 of 7 |
| 50 (production default) | 0.117 / 1.000 | 0.117 / 1.000 | 7 of 7 |

Adaptive ranking moved one relevant seasonal-offer profile from second to third. It changed the top-three membership in two posts, with the same total number of relevant matches. At the production threshold the cached second stage produced zero notifications in both paths. The cohort already fits within the default budget. These data give no evidence of an adaptive benefit on future posts, and the feature remains disabled. A larger cohort with candidate pressure and realistic longitudinal feedback is needed to evaluate that benefit.

The [Phase 6.6 handoff](phase-6.6-handoff.md) records provider usage and timing, before-and-after measurements, PostgreSQL plans, migration verification and cleanup.

Phase 6.8 observed one genuine `COMMENTED` contribution with weight 0.0500 during the isolated 0.50 partner-pilot workflow; trust remained stable and feedback replay was idempotent. Adaptive replay demoted the relevant UPI profile from first to second on one of two same-cohort probes. Adaptive remains disabled, and the production routing threshold remains 0.75. [Genuine learning evidence](end-to-end-verification.md#genuine-browser-runs)
