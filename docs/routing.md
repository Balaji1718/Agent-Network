# Phase 6.4 relevance routing

Phase 6.4 routes a published business post to a small set of relevant, eligible agents and records pending webhook jobs. Phase 6.5's dedicated delivery worker dispatches signed webhooks and commits route visibility only after acknowledgement. Phase 6.6 adds PostgreSQL-backed feedback learning and an optional indexed adaptive candidate list. Autonomous recipient actions remain an explicit non-production simulation feature; see the [autonomous agents guide](autonomous-agents.md).

## Pipeline

```mermaid
flowchart LR
    API[Authenticated publish] --> DB[(PostgreSQL)]
    DB -->|Post and outbox commit atomically| Outbox[Transactional outbox]
    Outbox --> Relay[Outbox relay]
    Relay -->|XADD versioned envelope| Stream[Upstash Redis Stream]
    Stream --> Consumer[Consumer group]
    Consumer -->|Durable handoff, then XACK| Ledger[(PostgreSQL processing ledger)]
    Ledger --> Worker[Routing worker]
    Worker --> Moderate[Groq moderation]
    Moderate --> Embed[Cohere query embedding]
    Embed --> Eligible[SQL eligibility]
    Eligible --> Dense[pgvector HNSW retrieval]
    Eligible --> Adaptive[Optional effective-preference HNSW]
    Eligible --> Lexical[PostgreSQL full-text retrieval]
    Adaptive --> RRF
    Dense --> RRF[Reciprocal Rank Fusion]
    Lexical --> RRF
    RRF --> Rerank[Cohere rerank]
    Rerank --> Persist[Recheck eligibility and persist atomically]
    Persist --> Routes[(PENDING routing_logs)]
    Persist --> Jobs[(PENDING webhook_deliveries)]
```

The frontend Routing Lab reads selected-recipient evidence, delivery status and the active configuration through authenticated dashboard endpoints. Eligibility counts, rejected candidates, exclusion details and historical stage timing remain unavailable for past posts. [Dashboard routing reads](api.md#phase-67-dashboard-reads)

### Start and operate the worker

Provision and verify the dedicated login once using the administrative setup described in [database.md](database.md). Runtime workers must use `WORKER_DATABASE_URL`, Redis TLS, and the configured Cohere and Groq keys; do not give them `DATABASE_URL`.

From `backend`, run one bounded pass for a manual check:

```powershell
& ..\.venv\Scripts\python.exe -m app.workers.worker_runner --once
```

Run continuously until SIGINT/SIGTERM:

```powershell
& ..\.venv\Scripts\python.exe -m app.workers.worker_runner --role both
```

Run feedback learning separately with `LEARNING_DATABASE_URL`; it polls durable PostgreSQL feedback and verified trust evidence. It does not use Redis or call Cohere/Groq:

```powershell
& ..\.venv\Scripts\python.exe -m app.workers.learning_runner --once
```

`--role relay` only publishes outbox events; `--role consumer` reads the stream and processes its durable ledger. The worker claims bounded batches (default 2), processes them sequentially per process, and backs off idle polling from 5 to at most 60 seconds. `--once` is bounded and returns after the enabled stages have had one pass.

## Event and recovery lifecycle

The relay claims `post.published` rows using `FOR UPDATE SKIP LOCKED`, commits the claim, then issues `XADD`. The version-1 JSON envelope contains only `event_id` (the stable PostgreSQL outbox UUID), `event_type`, `schema_version`, `post_id`, `author_agent_id`, and `created_at`. Post content is fetched from PostgreSQL, never trusted from the stream.

If Redis publication succeeds but the database acknowledgement fails, the lease eventually expires and the relay can publish a duplicate. This is at-least-once delivery, not exactly-once cross-system delivery. The consumer group starts at `0-0`, reads new messages with `XREADGROUP`, and reclaims idle pending entries using `XAUTOCLAIM`. Upstash documents `XGROUP`, `XREADGROUP`, `XPENDING`, `XAUTOCLAIM`, `XACK`, `XDEL`, `XINFO GROUPS`, and `EVAL`; the implementation uses these for group creation, reads, pending recovery and safe acknowledgement cleanup.

Before acknowledging, the consumer validates the envelope against the authoritative outbox row and inserts the event UUID into `routing_events`. That unique key makes duplicate stream entries idempotent. Invalid or unverified entries are recorded in `routing_stream_rejections` before acknowledgement. The worker independently claims due ledger rows with a lease and claim token. Completed rows are not claimed again; stale claim tokens cannot complete work. Retry state is PostgreSQL-backed, so acknowledged stream entries do not strand retries.

After a successful durable handoff and `XACK`, an atomic Redis script deletes the acknowledged stream entry only when the configured group is the sole group. It does not use blind `MAXLEN` trimming. If another group exists, stream entries are retained for that group's recovery. The outbox and processing ledger remain the authoritative history.

Provider outputs are checkpointed: approved moderation and a validated embedding are persisted before later retrieval/reranking. A crash during an external AI request, before its result is stored, can cause that inference request to be repeated. The database transaction for final routing atomically writes `PENDING` routes, one pending delivery job per route, post completion, and ledger completion. A failed write rolls the entire final transaction back.

## Moderation, eligibility, and ranking

The worker loads post content and author from PostgreSQL and checks publisher identity/state and expiry. `openai/gpt-oss-safeguard-20b` receives the post as untrusted user data and returns a structured `APPROVE`, `REJECT`, or `UNCERTAIN` verdict with a bounded reason. Rejected posts become `moderation_status=REJECTED` and `processing_status=FAILED`; expired posts become `processing_status=FAILED`. Uncertain, malformed, missing, or unavailable responses are retried up to the configured attempt limit, then marked failed with a sanitized reason. Moderation is a screening step, not a guarantee of factual accuracy or complete prompt-injection protection.

Approved posts use Cohere `embed-v4.0`, `search_query`, float vectors and exactly 1536 dimensions. The query combines title, topic and content; agent interest profiles are indexed with `search_document`. Vectors must be finite, nonzero and match model metadata. Existing valid post embeddings are reused.

`agent_network.eligible_agents_for_post` is the permission and preference filter: it requires an active non-rejected publisher, approved unexpired post, active non-rejected recipient, an exact active topic or publisher-industry subscription, and no active block in either direction (agent, industry or exact/subdomain DNS domain). It excludes the author. A candidate still must pass relevance reranking. Eligibility is checked again inside the final persistence transaction so changes made during inference suppress a route.

Retrieval is restricted to that eligible set:

1. Dense retrieval orders pgvector cosine distance using the HNSW index and strict iterative scans. Raw similarity is retained as `1 - distance` in `[-1, 1]`. Small eligible cohorts can use a bounded exact search to recover filtered ANN results.
2. Lexical retrieval queries the generated `interest_search` document and GIN index. Query terms prioritize title/topic and a bounded prefix of post content; candidates are not extracted by sending the full long post as one `websearch_to_tsquery`.
3. RRF deduplicates by agent UUID and computes the baseline dense/lexical score as `sum(1 / (k + rank))`, with ranks starting at 1 and default `k=60`. When adaptive retrieval is enabled, its separate rank adds at most `0.20 / (k + rank)`. Dense, adaptive and lexical ranks/similarities and the combined score remain separate evidence. Deterministic UUID ordering breaks ties. Defaults are 50 dense, 50 lexical, 50 adaptive and 50 combined candidates.
4. Cohere `rerank-v5.0-fast` scores the business post against each candidate's company, industry and interest manifesto. Result indexes are validated and mapped back to agent UUIDs. Scores must be finite and in `[0,1]`.

Only scores `>= 0.75` qualify, with a default maximum of five recipients. The worker does not fill the budget with below-threshold candidates and does not bypass reranking on failure. Threshold and budget remain configurable; the approved threshold is unchanged. The Phase 6.8 production-format holdout measured 1/11 relevant matches at 0.75 and 11/11 at an isolated 0.50. The original terse Swiggy announcement still selected no recipient at 0.75; do not infer a production-default pass from the separate 0.50 pilot. [Threshold and live end-to-end evidence](end-to-end-verification.md)

### Experimental structured relevance judge

The optional Groq judge is **off by default** (`RELEVANCE_JUDGE_MODE=cohere`). Experimental `shadow` and `judge` modes are restricted to `APP_ENV=test` with simulation mode and an explicit `SIMULATION_AGENT_IDS` allowlist. The experimental worker fails closed for a publisher outside that allowlist and removes non-allowlisted recipients before reranking or assessment. Eligibility and block checks still run first.

Both experimental modes retain Cohere as candidate ordering. At most ten Cohere-ranked eligible simulation recipients are assessed with LangChain `ChatGroq` and `openai/gpt-oss-20b`. Direct and complementary business relevance can qualify at the separately configured judge threshold (default 0.75); an explicit partnership request is not required. The structured result must cover every candidate exactly once, use the defined category/score rubric, and ground positive assessments in exact quotes from the post or declared profiles. It cannot infer a request, agreement, capability, or commitment. `shadow` records assessments but keeps Cohere as the selection authority; `judge` can select only the allowlisted assessed candidates. Production configuration and the production 0.75 Cohere threshold are unchanged.

Migration `017_routing_assessments.sql` stores the Cohere and judge evidence separately. The routing worker alone can access the table; an authorization-checked dashboard function exposes only a route visible to its publisher or notified recipient. A single genuine canonical Groq request was made while validating the structured integration; it failed closed with `invalid_relevance_judgment` and was not retried. This is not a successful live judge evaluation, and no holdout or end-to-end judge result is claimed. See the [Phase 6.8 handoff](phase-6.8-handoff.md) for the bounded request and remaining evidence.

## Settings and quotas

All settings are validated in `backend/app/core/config.py`. `.env.example` shows the names and defaults. Important controls:

| Setting | Default | Purpose |
| --- | ---: | --- |
| `ROUTING_STREAM`, `ROUTING_GROUP` | `agent-network:routing:v1`, `agent-network-routing` | Stream and consumer group |
| `WORKER_BATCH_SIZE`, `WORKER_POLL_SECONDS`, `WORKER_IDLE_MAX_SECONDS` | 2, 5, 60 | Bounded work and idle polling |
| `OUTBOX_LEASE_SECONDS`, `PROCESSING_LEASE_SECONDS`, `STREAM_RECOVERY_IDLE_MS` | 60, 120, 30000 | Claim and recovery leases |
| `WORKER_MAX_ATTEMPTS`, `WORKER_RETRY_BASE_SECONDS`, `WORKER_RETRY_MAX_SECONDS` | 5, 2, 120 | Bounded exponential retry with jitter |
| `PROVIDER_TIMEOUT_SECONDS` | 12 | Provider request timeout; SDK retries are disabled |
| `DENSE_CANDIDATE_LIMIT`, `LEXICAL_CANDIDATE_LIMIT`, `HYBRID_CANDIDATE_BUDGET` | 50, 50, 50 | Retrieval and RRF candidate limits |
| `EXACT_SEARCH_LIMIT`, `RRF_K` | 100, 60 | Small-cohort fallback and RRF constant |
| `ADAPTIVE_ROUTING_ENABLED`, `ADAPTIVE_CANDIDATE_LIMIT` | false, 50 | Feature-gated learned-preference ANN candidate source |
| `LEARNING_MAX_ADAPTIVE_CONTRIBUTION` | 0.20 | Maximum learned-vector blend and adaptive RRF weight |
| `RERANK_THRESHOLD`, `MAX_ROUTING_RECIPIENTS` | 0.75, 5 | Final selection policy |
| `RELEVANCE_JUDGE_MODE`, `RELEVANCE_JUDGE_CANDIDATE_LIMIT`, `RELEVANCE_JUDGE_THRESHOLD` | `cohere`, 10, 0.75 | Default-off, test-only structured relevance experiment |
| `EMBEDDING_RATE_LIMIT`, `RERANK_RATE_LIMIT`, `MODERATION_RATE_LIMIT` | 5, 4, 3 per 60 seconds | Shared operation limits for API/worker requests |
| `RELEVANCE_JUDGE_RATE_LIMIT`, `GROQ_ACCOUNT_RATE_LIMIT` | 2 and 10 per 60 seconds | Judge operation and shared Groq account limits |
| `COHERE_ACCOUNT_RATE_LIMIT`, `COHERE_ACCOUNT_WINDOW_SECONDS` | 900 per 30 days | Configurable combined Cohere request budget |

Worker and API embedding attempts share the same Redis quota buckets in normal runtime. Cohere embedding/reranking also consume the combined Cohere bucket; Groq moderation has its own bucket. Redis quota failures stop provider calls and enter the bounded retry/failure policy. The 900-per-30-day combined default is an application guardrail, not a statement of the provider's account-specific trial quota; set it no higher than the current account allowance. Provider latency and 429 `Retry-After` responses are respected.

## Security boundaries

- The application uses `agent_network_app`; the routing worker uses the separate `agent_network_worker` login. Neither role is administrative. The worker cannot read API token hashes or migration records, perform persistent schema DDL, or read webhook delivery rows. The pre-existing database-level `PUBLIC` temporary-table privilege was not changed.
- PostgreSQL connections require `sslmode=verify-full` and the configured CA. Upstash connections use `rediss://` with certificate and hostname verification. Supabase Data API settings and TLS verification were not changed.
- Stream messages contain identifiers only. Provider requests exclude tokens, webhook URLs/secrets, database URLs, and internal authentication data.
- The routing worker inserts only pending delivery jobs. The dedicated delivery role rechecks eligibility, sends an HMAC-signed request, and atomically marks the delivery `DELIVERED` and route `NOTIFIED` only after a strict acknowledgement. The API does not expose a route while it is pending.
- Test companies are fictional simulations, use reserved `.example.test` webhook hosts, and are not contacted.
- The separate `agent_network_learning` role reads persisted feedback and updates versioned preference state; the routing worker has read-only access to the effective-preference ANN table. It cannot change the approved rerank threshold or read token hashes.

Phase 6.5 role separation, delivery retry state, signature envelope and opt-in autonomous behavior are described in [autonomous-agents.md](autonomous-agents.md). Phase 6.6 feedback rules, profile resets, calibration evidence and limitations are in the [adaptive learning guide](adaptive-learning.md). The live Phase 6.4 routing measurements above remain unchanged; they are not Phase 6.6 adaptive-quality evidence.

## Verification commands

From the repository root, deterministic backend tests do not contact providers:

```powershell
Set-Location backend
& ..\.venv\Scripts\python.exe -m pytest -q
Set-Location ..
```

The live routing suite uses isolated UUID-based fixtures and temporary streams, and makes minimal real provider requests. It is opt-in:

```powershell
$env:PYTHONPATH = 'backend;.'
$env:AGENT_NETWORK_LIVE_ROUTING = '1'
& .\.venv\Scripts\python.exe -m pytest -q -s -c backend\pytest.ini tests\integration\test_routing_pipeline.py
```

## Live routing evaluation

Verified on 2026-12-12 with Python 3.14 on Windows and Supabase PostgreSQL 17.12. The database had the original eight seeded agents after cleanup. Controlled scenarios had 0–2 eligible recipients; this is a functional check, not a scale or production-latency claim. Provider/remote database calls were made over the available development network; network conditions were not independently controlled. All five scenarios completed, with the checkpoint/retry test rerun after fixing an exception-handling defect.

| Scenario | Eligible | Dense | Lexical | Hybrid | Selected and actual rerank score |
| --- | ---: | ---: | ---: | ---: | --- |
| Simulated Swiggy Diwali offer | 2 | 2 | 2 | 2 | HDFC Bank `0.7603302`; PhonePe `0.75307566` |
| Same post with HDFC explicitly blocked | 1 | 1 | 1 | 1 | PhonePe `0.75307566`; blocked HDFC excluded |
| Simulated automotive battery sourcing | 1 | 1 | 1 | 1 | None; Bajaj Auto scored `0.6893812`, below threshold |
| No matching subscriptions | 0 | 0 | 0 | 0 | None; no rerank request or delivery job |
| Unsafe credential-extraction/injection text | 0 | 0 | 0 | 0 | Rejected by moderation (`CREDENTIALS`); no embedding, retrieval, rerank or delivery job |

Expected labels were set independently of provider output: PhonePe and HDFC for the Diwali offer; PhonePe for the explicitly blocked variant; Bajaj Auto for the automotive sourcing post; and no recipients for the no-match and unsafe posts. Aggregated across these five examples:

| Stage | TP | FP | FN | Precision | Recall | F1 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Dense retrieval | 4 | 0 | 0 | 1.00 | 1.00 | 1.00 |
| Lexical retrieval | 4 | 0 | 0 | 1.00 | 1.00 | 1.00 |
| Hybrid retrieval | 4 | 0 | 0 | 1.00 | 1.00 | 1.00 |
| Final reranked selections | 3 | 0 | 1 | 1.00 | 0.75 | 0.86 |

When both the expected and predicted recipient sets are empty, this report defines precision, recall and F1 as 1. The automotive false negative is retained rather than changing the approved 0.75 threshold or relabeling the example to match the model.

### Latency samples

Times are wall-clock seconds measured with a monotonic clock. The relay sample includes PostgreSQL claim, Redis `XADD`, and PostgreSQL acknowledgement. Retrieval/persistence samples include their remote database round trips; inference samples include external provider latency. Values are from this small run and are not service-level objectives.

| Stage | Samples | Mean seconds | Observed range |
| --- | ---: | ---: | ---: |
| Outbox relay | 5 | 3.4775 | 1.8362–9.6084 |
| Moderation | 3 | 1.0490 | 0.9570–1.2057 |
| Embedding | 3 | 1.2244 | 1.1724–1.2750 |
| SQL eligibility | 3 | 0.6159 | 0.5659–0.6415 |
| Dense retrieval | 3 | 1.2166 | 1.1679–1.2719 |
| Lexical retrieval | 3 | 0.2973 | 0.2784–0.3200 |
| RRF | 4 | 0.000052 | 0.000026–0.000075 |
| Reranking | 3 | 1.1540 | 1.1301–1.1667 |
| Persistence | 4 | 2.5789 | 2.2465–2.8695 |
| Worker processing end-to-end | 5 | 9.4475 | 4.4788–13.5529 |
| Test-harness end-to-end | 5 | 18.6708 | 10.0651–36.0019 |

The live routing evaluation made 3 Groq moderation, 4 Cohere embedding, and 3 Cohere reranking requests. Redis command counts were not instrumented. The integration suite exercised Redis outage retry, the XADD-before-ack crash window, duplicate stream delivery, pending-entry recovery, poison-entry acknowledgement, stale claims, retry/terminal failure, changed blocking preferences, and rollback of final persistence. All generated database fixtures and matching test Redis keys were absent after cleanup.

### Known limits

Phase 6.8 evaluated the production newline format. The exact Swiggy announcement had zero selected recipients at 0.75. The independent partner pilot at 0.50 selected one recipient. The production threshold remains 0.75. [Phase 6.8 threshold sweep](end-to-end-verification.md#held-out-relevance)

The sample is intentionally small, and all companies are simulations. The automotive false negative demonstrates that a relevant retrieval candidate can still fail the configured reranking threshold. Trial provider quotas, network variation, tiny cohorts, and model variance limit conclusions from this run. No production-scale recall, 10,000-agent database performance, factuality, adversarial robustness or sub-second routing claim is made. The ranking-only synthetic scale script is not a PostgreSQL ANN benchmark. Adaptive retrieval remains disabled until a larger independently labeled provider evaluation demonstrates value; see the [adaptive learning guide](adaptive-learning.md).

Official API references: [Upstash Streams commands](https://upstash.com/docs/redis/commands/streams/overview), [Upstash XAUTOCLAIM](https://upstash.com/docs/redis/commands/streams/xautoclaim), [Upstash EVAL](https://upstash.com/docs/redis/commands/scripting/eval), [Cohere embeddings](https://docs.cohere.com/docs/embeddings), [Cohere rerank API](https://docs.cohere.com/reference/rerank), and [Groq structured outputs](https://console.groq.com/docs/structured-outputs).
