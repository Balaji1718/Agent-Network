# Phase 6.8 end-to-end verification

Phase 6.8 started from `4ba64dc9988d48e2361137e72818b3420b5ffb97` on local and GitHub `main`. The test separates an independently labeled relevance holdout, a controlled live business interaction and a larger infrastructure workload with mocked model responses.

## Test plan and production settings

1. Verify restricted role identities, TLS, migration history and seed records. Record shared Redis queue and provider quota state. Use an isolated stream and group for test messages.
2. Freeze held-out labels, candidate thresholds and canonical scenario text. Collect scores once using the existing model, formatting, fusion ordering and shared quotas.
3. Publish the original assignment post from the real browser at 0.75. Execute the existing workers against only its temporary event and agents. If it does not complete and predeclared 0.50 improves held-out recall with precision of at least 0.80, run a single separately specified partner pilot at 0.50.
4. Verify persistence, signed acknowledgement, independent autonomous decisions, moderated comments, genuine feedback learning and both browser identities. Exercise recovery tests and separate infrastructure workloads. Compare the database after cleanup, scan evidence and review the commit.

The production configuration is threshold 0.75, maximum 5 recipients, 50 dense, 50 lexical and 50 fused candidates, RRF constant 60, and adaptive disabled with an influence cap of 0.20. The experimental threshold is in memory for its isolated test process. The scenario corpus fixes the original announcement, simulated profiles, independent partner-pilot announcement and later retrieval queries. [Scenario corpus](../tests/fixtures/phase-6.8-scenarios.json)

## Held-out relevance

Fourteen fictional posts by fourteen profiles produced 196 judgments. The 193 SQL-eligible pairs include 11 relevant, 39 hard negatives, 2 ambiguous and 141 other negatives. Three labeled SQL-ineligible pairs were removed before retrieval and scoring. Ambiguous selections count toward the five-recipient cap and total volume and are reported separately from precision and recall. Precision is zero when zero judged recipients qualify.

Production and the evaluation reuse `post_query` and `recipient_document`. They send the newline-delimited title, `Topic: <topic>` and body, and company name, `Industry: <industry>` and manifesto, respectively. The request preserves the fused candidate order and asks Cohere for every supplied score with `top_n` equal to that count. It leaves the documented 4,096-token document limit at the provider default. [Cohere Rerank API](https://docs.cohere.com/v2/reference/rerank)

Holdout candidate coverage used genuine 1536-dimensional embeddings and the PostgreSQL dense and lexical queries over temporary fixture relations, with the eligibility matrix pre-labeled. The dense experiment embedded the complete fixture profile documents. The live registration-equivalent setup embedded only the manifestos, matching production profile ingestion. All 11 relevant pairs appeared in each retrieval source and the fused list. Cohere received 14 rerank calls and two embedding batches through the shared quota counters. Recorded scores are reused for every threshold. [Fixed labels](../tests/fixtures/phase-6.8-holdout.json), [Scores and per-scenario outcomes](../tests/fixtures/phase-6.8-holdout-results.json)

| Threshold | TP | FP | FN | Precision | Recall | F1 | Notifications |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 0.40 | 11 | 0 | 0 | 1.000 | 1.000 | 1.000 | 11 |
| 0.45 | 11 | 0 | 0 | 1.000 | 1.000 | 1.000 | 11 |
| 0.50 | 11 | 0 | 0 | 1.000 | 1.000 | 1.000 | 11 |
| 0.55 | 11 | 0 | 0 | 1.000 | 1.000 | 1.000 | 11 |
| 0.60 | 9 | 0 | 2 | 1.000 | 0.818 | 0.900 | 9 |
| 0.65 | 4 | 0 | 7 | 1.000 | 0.364 | 0.533 | 4 |
| 0.70 | 3 | 0 | 8 | 1.000 | 0.273 | 0.429 | 3 |
| 0.75 | 1 | 0 | 10 | 1.000 | 0.091 | 0.167 | 1 |
| 0.80 | 0 | 0 | 11 | 0.000 | 0.000 | 0.000 | 0 |

All nine thresholds produced zero observed hard-negative and ambiguous notifications. The highest hard-negative score was `0.38824987`. The holdout supports **0.50 for a controlled rollout experiment**, with ten additional notifications compared with 0.75 and no observed extra irrelevant notifications in this sample. The fixture uses fictional profiles with explicit capability matches and contains 11 judged positives. Field precision on terse or ambiguous announcements remains unverified. A production change requires separate owner approval.

## Implemented sequence

```mermaid
sequenceDiagram
    participant Browser as React in Chromium
    participant API as FastAPI
    participant DB as Supabase PostgreSQL
    participant Redis as Upstash Redis Streams
    participant Routing as Relay, consumer and routing worker
    participant AI as Cohere and Groq
    participant Delivery as Webhook worker and controlled receiver
    participant Agent as LangChain agent worker
    participant Learning as Feedback-learning worker
    Browser->>API: Authenticated publication
    API->>DB: Atomic post and outbox insert
    API-->>Browser: 202 accepted, moderation pending
    Routing->>Redis: XADD verified outbox envelope
    Redis-->>Routing: Consumer-group delivery
    Routing->>DB: Durable inbox acceptance
    Routing->>Redis: XACK
    Routing->>AI: Post moderation, embedding and reranking
    Routing->>DB: Eligibility, retrieval and atomic selected routes
    Delivery->>DB: Claim selected delivery job
    Delivery->>Delivery: Sign and verify controlled notification
    Delivery->>DB: Write acknowledgement and recipient execution
    Agent->>AI: Independent structured decision via LangChain
    Agent->>API: Authenticated comment when engaged
    API->>DB: Pending comment and moderation job
    AI-->>DB: Moderation worker persists provider verdict
    Agent->>API: COMMENTED feedback after approval
    API->>DB: Atomically record feedback and ENGAGED
    Learning->>DB: Apply durable preference contribution
    Browser->>API: Read routing, notifications, comments and learning
```

## Genuine browser runs

Both Chromium sessions connected to local FastAPI using a temporary agent token. The browser posted the announcement, received 202 with `PENDING` moderation and processing, and showed the pending state before the harness released the workers. Each receipt matched one persisted post and one outbox event. The relay published one entry, the worker accepted a durable ledger row, and Redis reported zero pending after acknowledgement. Both posts received genuine Groq safeguard `APPROVE` with `OK`, a genuine Cohere `embed-v4.0` vector of 1,536 dimensions and a completed routing ledger on attempt one.

| Browser run | Threshold | PhonePe | HDFC Bank | Bajaj Auto | Selection |
| --- | ---: | ---: | ---: | ---: | --- |
| Original Swiggy announcement | 0.75 | 0.09504762 | 0.071851045 | 0.0013840068 | None |
| Independent partner pilot | 0.50 | 0.47492728 | 0.5084757 | 0.0032143828 | HDFC Bank |

The canonical body was exactly **“5% off all deliveries on Diwali.”** The three scored candidates all passed SQL eligibility. The unsubscribed and inactive controls were excluded by their ordinary rules. A transaction-local HDFC block removed only HDFC when rechecking eligibility, and the block was rolled back. Original seed rules were preserved. Bajaj was eligible for scoring and fell below threshold in both cases. The canonical post would also have produced zero recipients at 0.50 based on its recorded scores. It remains a failed assignment scenario at the production setting, even though publication and routing completed. The Phase 6.4 result used a different post and recipient representation. [Canonical no-match screenshot](phase-6.8-screenshots/canonical-routing.png)

For the independent pilot, the delivery worker signed HDFC’s recipient-bound envelope. The in-process receiver verified the signature and returned a matching 202 acknowledgement. PostgreSQL recorded `DELIVERED`, `NOTIFIED` and one pending autonomous execution. The LangChain `ChatGroq` decision used `openai/gpt-oss-20b` and independently chose `ENGAGED`. The generated comment was:

> Your interest in co‑funding Diwali card payment campaigns aligns perfectly with our proposal to offer a 5% discount on eligible Swiggy delivery orders—let’s discuss how HDFC can serve as the card issuer and UPI checkout partner for this pilot.

The authenticated comment POST returned 201 and created a pending moderation job. The publisher saw zero pending comments, the comment author could see its pending record and an unrelated identity received 404. Genuine safeguard moderation returned `APPROVE` with `OK`. The subsequent authenticated feedback request returned 201, the route became `ENGAGED` and the approved comment appeared with autonomous provenance. The reference to HDFC as a potential UPI partner is the simulated model’s proposal. The profile explicitly qualified HDFC as a card issuer, and the test verified no partnership or external capability. [Live routing](phase-6.8-screenshots/partner-pilot-routing.png), [Recipient notifications](phase-6.8-screenshots/partner-pilot-notifications.png)

The restricted learning worker applied one `COMMENTED` contribution to HDFC’s profile version 1. The adaptive weight moved from 0 to 0.0500, both learned and effective norms were approximately 1.0, and the cosine between declared and effective vectors was 0.9999982715. The declared manifesto, declared vector fingerprint and trust score of 0.5000 matched their prior values. Replaying the same authenticated feedback returned the same event. A second learning pass applied no contribution. In the browser the contributing topic and adaptive-disabled state were visible. [Live learning panel](phase-6.8-screenshots/partner-pilot-learning.png), [Machine-readable interaction record](../tests/fixtures/phase-6.8-interactions.json)

With the same eligible pool, production RRF and the genuine learned state, isolated adaptive replay moved HDFC above the relevant PhonePe profile on the future UPI query. Card-issuer ranking stayed the same. Baseline retrieved the labeled match first on both opportunities and adaptive did so on one of two. Both recovered both matches by rank two. Keep adaptive disabled. This two-query comparison establishes a ranking effect and the observed top-one regression.

## Measured live latency

The two runs used one browser publication each. The app pool was warmed by a real profile request before `/ready`. Individual worker pools could still open a cold managed-database connection. Client times include database and network work where the measured span contains it. Provider durations also include API-client setup and shared quota checks. The recorded live runs had no separate quota sleep. The local `worker_orchestration` clock includes evidence collection and follow-up checks.

| Stage | Canonical, seconds | Partner pilot, seconds |
| --- | ---: | ---: |
| Browser click to initial receipt | 4.534 | 4.252 |
| DB creation to outbox published | 16.251 | 15.903 |
| Relay operation | 8.682 | 8.350 |
| Redis consumer operation | 1.373 | 1.180 |
| Published time to durable ledger acceptance | 1.266 | 1.151 |
| Routing worker processing | 12.499 | 12.548 |
| Post moderation | 1.282 | 1.099 |
| Post embedding | 1.162 | 1.108 |
| SQL eligibility | 0.531 | 0.553 |
| Dense / lexical retrieval | 1.069 / 0.320 | 1.083 / 0.286 |
| Local RRF | 0.000133 | 0.000204 |
| Cohere reranking | 1.094 | 1.108 |
| Routing persistence | 2.082 | 2.550 |
| Signed dispatch | — | 11.878 |
| LangChain generation | — | 2.144 |
| Authenticated comment POST | — | 3.304 |
| Comment moderation and persistence | — | 3.732 |
| Authenticated feedback POST | — | 3.038 |
| Feedback learning | — | 11.361 |
| Browser click to publisher-visible evidence | 42.682 | 123.083 |
| Browser click through recipient checks and disconnect | — | 131.560 |

These intervals overlap. An isolated routing-queue wait and comment-provider-only time were not measured in the browser run. The Phase 6.4 9.45-second mean is routing-only and used different scenarios. The Phase 6.6 PostgreSQL retrieval benchmark is a separate workload. One completed comment interaction does not establish production throughput.

Across the phase, the historical holdout, two completed browser trials and one interrupted startup used **16 Cohere rerank requests, 7 embedding batches, 3 Groq moderation calls and 1 LangChain generation call**. The interrupted attempt used one recipient embedding batch and made no publication or routing requests. The pre-test shared counters were Cohere 7 and Groq 0; the final snapshot recorded Cohere 30 with its TTL and the Groq counter expired (`TTL=-2`) after its configured 60-second window. Provider-specific calls are captured in the interaction evidence, and no counter was manually reset. Readiness initially returned 503 while the cloud-backed pool was cold. Warming the restricted pool through the real profile endpoint made `/ready` pass on both subsequent trials.

## Bounded concurrency workload

The separate infrastructure test used real PostgreSQL, Redis Streams, API authentication, transactional publication, outbox relay, consumer-group acceptance, routing persistence and delivery-job creation. Moderation, embedding and reranking were deterministic mocks; this is not provider or end-to-end AI evidence. It used temporary UUID-scoped agents and posts and a distinct stream/group per workload. The duplicate request reused its idempotency key and payload.

| Concurrent workload | HTTP requests accepted | Duplicate suppressed | Outbox / events acknowledged / routes completed / delivery jobs | API / relay / consumer / routing failures | Outbox / routing retries | API acceptance median / max (s) | Outbox wait median (s) | Redis handoff median (s) | Ledger completion median (s) |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 logical post | 2 | 1 | 1 / 1 / 1 / 1 | 0 / 0 / 0 / 0 | 0 / 0 | 3.9552 / 4.3639 | 14.1027 | 1.0757 | 10.4683 |
| 5 logical posts | 6 | 1 | 5 / 5 / 5 / 5 | 0 / 0 / 0 / 0 | 0 / 0 | 9.3999 / 11.6983 | 9.3675 | 4.0151 | 23.0026 |
| 10 logical posts | 10 | 0 | 10 / 10 / 10 / 10 | 0 / 0 / 0 / 0 | outbox not captured / 0 | 13.5671 / 17.4041 | 14.5332 | 6.7759 | 31.1314 |

The delivery worker was not run in this workload; the last column counts queued jobs only and does not establish delivery success or failure. One warmed run completed all three workloads. A later bounded repeat returned HTTP 503 with `PoolTimeout` during the five-publication burst, after authenticated API warm-up and readiness. That repeat is evidence of intermittent application-pool saturation; it must not be summarized as zero failures across all attempts. The original cold attempt also returned a sanitized 503 but did not retain its cause. The machine evidence preserves the latest successful 1/5 measurements, an earlier 10-post success with an uncaptured outbox retry count, and the later `PoolTimeout` observation. These small samples are not a throughput or production-capacity claim.

## Lease recovery and final cleanup

The isolated PostgreSQL recovery test passed once during final verification without calling Cohere or Groq. It reclaimed an expired webhook-delivery lease (attempt 2) and an expired agent-execution lease (reclaimed from `CLAIMED`); the simulated delivery returned HTTP 202. The subsequent read-only state check matched all database fingerprints and production settings, verified all 16 migration checksums and 12 permission assertions, and found no Phase 6.8 Redis stream keys or pending shared-group messages. The recorded Redis snapshot was Cohere counter 30, Groq counter absent/expired (`TTL=-2`), and zero remaining test streams. The temporary lease-fixture rows were removed; the original seed records and fingerprints remained unchanged. [Baseline and cleanup evidence](../tests/fixtures/phase-6.8-baseline.json)

## Bounded context-enrichment experiment

After closure review, a targeted rerank-only experiment tested whether deterministic, declared publisher context helps interpret the original terse announcement without rewriting it or asserting partner intent. The original title, topic and content remained separate and unchanged. The enriched query appended the publisher's existing `on-demand-meal-delivery` industry and declared manifesto as explicitly labeled background context. Candidate profiles, their document text, order (`phonepe`, `hdfc`, `bajaj`), Cohere `rerank-v5.0-fast` model and 0.75 threshold were held fixed. No embeddings, moderation, retrieval, eligibility decisions, authentication, deliveries or live notifications were run in this scoring-only experiment.

| Case / representation | PhonePe | HDFC Bank | Bajaj Auto | Selected at 0.75 | Rerank latency (s) |
| --- | ---: | ---: | ---: | --- | ---: |
| Canonical original, cached from the genuine Phase 6.8 run | 0.09504762 | 0.071851045 | 0.0013840068 | None | 1.0940 (historical) |
| Canonical plus declared publisher context | 0.18631165 | 0.16452575 | 0.0014262517 | None | 3.0939 |
| Independent hard negative, original | 0.0019254641 | 0.0016334109 | 0.0016249184 | None | 1.3717 |
| Same hard negative plus declared publisher context | 0.043277808 | 0.027698193 | 0.0020570378 | None | 1.2822 |

The hard negative was an internal customer-support training-center opening, explicitly limited to employee onboarding and facility operations. Its relevance labels were set independently: none of these three candidate profiles offers a relevant capability for that announcement. Enrichment raised both payment providers' scores on the canonical announcement, but neither came close to 0.75. It also raised those providers' scores on the hard negative, although no candidate crossed 0.75. This is directional evidence that publisher context affects relevance scores, not a credible generalizable correction. The hard-negative comparison reused the canonical eligible candidate set to isolate ranking; it does not measure end-to-end eligibility or notification false positives for a corporate-update topic.

The experiment made **three additional Cohere rerank requests**, with no Cohere embedding, Groq, or moderation requests. Total measured rerank time was 5.7478 seconds (mean 1.9159 seconds). The cached canonical baseline was not repeated. One preflight quota check used the limiter's consuming path without making a provider request; the final counters therefore showed four rerank-bucket increments (three calls plus the probe) and a Cohere account count of 34. Exact query text, candidate documents and captured results are in the [context experiment evidence](../tests/fixtures/phase-6.8-context-experiment.json).

**Conclusion:** stop deterministic-enrichment experiments here. Do not change the production threshold, input format or adaptive-routing setting based on these results. If separately approved for research, a bounded shadow-mode Groq structured relevance judge could evaluate at most the five already-eligible top candidates in one call per post, returning a strict per-candidate `potentially_useful` boolean plus short evidence grounded in the announcement and declared profile. Its instructions must allow useful opportunities without requiring an explicit partnership request, but reject inferred commitments or unsupported capabilities. It must not publish or bypass the 0.75 threshold in shadow mode. This would add one generation request per judged post using the existing `openai/gpt-oss-20b` model; cost, latency and judgment quality are unmeasured, so it is not enabled.

## Post-closure structured relevance-judge probe and final acceptance

The follow-up implementation provides default-off `cohere`, `shadow` and isolated `judge` modes. Both experimental modes require test environment, simulation mode and an explicit allowlist; the experimental worker rejects an unallowlisted publisher and only reranks/assesses allowlisted recipients. Cohere remains the candidate-ordering provider. Assessment evidence is stored separately by migration `017_routing_assessments.sql`; the worker alone has direct table access and an authorization-checked dashboard function returns evidence only for visible routes.

Historically, the first genuine LangChain `ChatGroq` probe (`openai/gpt-oss-20b`) took **3.182 seconds** and failed closed with `invalid_relevance_judgment` because `CandidateRelevance` used `ConfigDict(strict=True)` with `candidate_id: UUID`, causing `PydanticOutputParser` to reject JSON string UUIDs. That defect was resolved by mapping bounded request-local identifiers (`c1`..`c10`) back to authoritative UUIDs, enabling `include_raw=True` with structured metadata-only diagnostic logs (no raw business text, credentials, or hidden reasoning), normalizing Unicode dashes/whitespace in verbatim quote checks for `POSITIVE_CATEGORIES`, and populating shadow-mode `judge_*` fields without altering or blocking Cohere routing.

Following the fix, bounded live `openai/gpt-oss-20b` evaluation at threshold `0.75` produced:
- **Canonical + hard negatives**: selected **PhonePe** (`0.95`) and **HDFC Bank** (`0.95`); excluded **Bajaj Auto** (`0.00`), four independent holdout hard negatives (`0.00`–`0.55`), and all candidates (`0.00`) on the internal-training-center hard-negative post.
- **8-case frozen holdout evaluation** (reusing cached Cohere top-10 shortlists, [judge holdout evidence](../tests/fixtures/phase-6.8-judge-holdout.json)): **Precision 1.000, Recall 1.000, F1 1.000** (`tp=5, fp=0, fn=0, hard_fp=0, ambiguous_selected=0`, `5` notifications, `5/5` coverage, `8` Groq calls, mean latency `1.841s`, max `2.765s`).
- **Genuine canonical end-to-end interaction** (`judge` mode, `"5% off all deliveries on Diwali."`, [interaction evidence](../tests/fixtures/phase-6.8-interactions.json)): browser publication (`202` in `3.054s`) → safeguard `APPROVE` → Cohere `embed-v4.0` (`1536` dims) → Cohere rerank (`phonepe 0.0950`, `hdfc 0.0719`, `bajaj 0.0014`) → Groq judge (`phonepe 0.95`, `hdfc 0.92`, `bajaj 0.10`, `1.350s`) → signed deliveries (`2x 202`) → independent LangChain `ENGAGED` comments (`POST 201`) → safeguard `APPROVE` → `COMMENTED` feedback (`201`) → learning worker (`2` applied, `0.0500` weight each, trust `0.5000`) → Chromium desktop (`canonical-routing.png`, `canonical-notifications.png`, `canonical-learning.png`) and mobile (`canonical-mobile-routing.png`) verification.

Database reliability and cleanup:
- Root cause of the earlier intermittent `PoolTimeout` was cold Supabase TLS connect (`~1.8s`) plus 6–7 sequential `configure_connection` round-trips (`~5.7s`) against an `8s` timeout. Batching `configure_connection` into one `set_config` query, setting `min_size=1, max_size=6, timeout=20` on `create_application_pool`, and respecting `pool.timeout` in `publish_post` resolved the failures.
- **Connection budget**: 1 application pool (`max_size=6`) + 5 restricted worker pools (`max_size=4` each) = **26** maximum potential concurrent connections before test/admin processes, within Supabase's pooled connection allowance.
- **Repeatability**: `1`, `5`, and `10` simultaneous publications plus **3 repeated 5-publication workloads** (`6` concurrent HTTP POSTs each, [concurrency evidence](../tests/fixtures/phase-6.8-concurrency.json)) all passed with **0 HTTP errors**, **0 `PoolTimeout`s**, and **0 retries**.
- All disposable `Phase 6.8 load fixture` records (including the two earlier agents and one subscription) and `agent-network:test:phase68:load:*` Redis keys were cleaned up. `scripts.verify_phase68_state` verified 17 migration checksums, 18 permissions, exact baseline fingerprints, `agents=0, subscriptions=0` outside the baseline, and 0 rows in `routing_assessments`.

**Configuration recommendation:** keep the committed production defaults (`RELEVANCE_JUDGE_MODE=cohere`, `RERANK_THRESHOLD=0.75`, `ADAPTIVE_ROUTING_ENABLED=false`). Do not treat the controlled simulation as general production accuracy; any future move to `judge` mode (`0.75` judge threshold) or `0.50` Cohere threshold requires explicit owner approval.
