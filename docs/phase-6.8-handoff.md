# Phase 6.8 handoff

The browser-originated POST → ROUTE → RESPOND workflow completed with genuine providers at the isolated threshold of **0.50**. At the unchanged production default of **0.75**, the original Swiggy announcement completed publication, moderation and routing with zero qualifying recipients. The production configuration remains an unresolved assignment-quality case. [Technical evidence and threshold sweep](end-to-end-verification.md)

A post-closure scoring-only context experiment used three additional Cohere reranks. Declared Swiggy industry and manifesto context increased PhonePe/HDFC canonical scores but left them at 0.1863/0.1645, below 0.75; a separately labeled internal-training-center hard negative selected no candidate before or after enrichment. This does not establish a generalizable correction. Stop further provider experiments, keep the production threshold at 0.75 and adaptive routing disabled, and see the [captured queries, scores and cost](../tests/fixtures/phase-6.8-context-experiment.json).

The follow-up implementation adds a default-off, structured Groq relevance-judge research mode; it does not change production Cohere routing. The initial `openai/gpt-oss-20b` canonical request failed with `invalid_relevance_judgment` because `CandidateRelevance` used `ConfigDict(strict=True)` with `candidate_id: UUID`, causing `LangChain` `PydanticOutputParser.model_validate` to reject JSON string UUIDs before application validation. That defect is fixed: `CandidateRelevance` now uses bounded request-local identifiers (`c1`..`c10`) mapped back to authoritative UUIDs, `with_structured_output(..., include_raw=True)` inspects raw responses and logs sanitized validation diagnostics (without credentials or hidden reasoning), and quote grounding normalizes typographic dashes/whitespace.

Bounded live Groq `openai/gpt-oss-20b` evaluation after the fix (at `0.75` judge threshold, production policy unchanged):
- Canonical Swiggy post (`"5% off all deliveries on Diwali."`) against PhonePe, HDFC Bank, Bajaj Auto, and four independent holdout hard negatives (`fraud`, `claims`, `cold`, `freight`): selected **PhonePe** (`DIRECT_RELEVANCE`, `0.95`) and **HDFC Bank** (`DIRECT_RELEVANCE`, `0.95`), and excluded **Bajaj Auto** (`IRRELEVANT`, `0.00`) and all four hard negatives (`fraud` `0.55`, `claims` `0.55`, `cold` `0.00`, `freight` `0.00`).
- Independent hard-negative post (`"Swiggy opens customer-support training center"`) against PhonePe, HDFC Bank, and Bajaj Auto: selected **zero** recipients (all `IRRELEVANT`, `0.00`).

Latest deterministic validation: **105 backend tests passed**; frontend production build/type check passed; **PostgreSQL adaptive-learning regression tests** and **bounded live concurrency benchmark** (`1`, `5`, and `10` simultaneous publications) passed with zero failures or retries. Production defaults remain `cohere`, threshold `0.75`, and `ADAPTIVE_ROUTING_ENABLED=false`.

## Stage outcomes

| Stage | Outcome |
| --- | --- |
| 6.8.1 Startup | Python 3.14.0, Node 22.21.0 and npm 10.9.4. Real FastAPI and Vite used loopback. All six restricted roles authenticated over verify-full TLS. Redis TLS, stream, group read and acknowledgement passed. Health, readiness, OpenAPI and authenticated profile returned 200 during both browser trials. |
| 6.8.2 Relevance | Genuine production-formatted scores for 14 held-out posts and 14 profiles. At 0.50, 11 of 11 eligible positives and zero observed false positives. At 0.75, 1 of 11. |
| 6.8.3 Original example | Zero recipients at 0.75. PhonePe and HDFC scored below threshold. Bajaj was SQL-eligible and fell below threshold. Inactive, unsubscribed and rollback-only blocked controls verified separate eligibility rules. |
| 6.8.4 Genuine interaction | Independent pilot at 0.50 selected HDFC. Verified post approval, 1,536-dimensional embedding, signed controlled delivery, independent LangChain engagement, HTTP 201 comment and feedback, approval and final `ENGAGED`. |
| 6.8.5 Learning | One real positive contribution applied. Adaptive weight became 0.0500, replay applied no second contribution, and profile and trust matched the baseline. Same-cohort adaptive replay dropped top-one recall from 2/2 to 1/2, and offline candidate-pressure evaluation (`budget=2`) dropped recall from 7/7 to 6/7 (precision 0.700 to 0.600). Adaptive routing remains disabled. |
| 6.8.6 Browser | Both posts came through Chromium. The pilot verified publisher and recipient views and produced genuine desktop screenshots. Evaluation distinguishes Phase 6.4, 6.6 and 6.8 history. Mobile layout is covered by deterministic Chromium tests. The harness has a mobile screenshot checkpoint for the next genuine run. |
| 6.8.7 Recovery | At original Phase 6.8 closure, the targeted PostgreSQL recovery test passed once with 0 provider calls: an expired delivery lease was reclaimed at attempt 2 and simulated delivery returned 202; an expired agent-execution lease was reclaimed from `CLAIMED`. That closure check covered 16 migrations and 12 permissions. Follow-up migration 017 later added assessment persistence and an authorization-checked read function; the current read-only state check verifies 17 migrations and 18 permission assertions. |
| 6.8.8 Performance | Instrumented Supabase PostgreSQL/Redis workload with mocked providers identified the `PoolTimeout` root cause: cold TLS connect (~1.8s) plus 6–7 sequential `configure_connection` round-trips (~5.7s) totaled ~7.5s against an 8s pool timeout. Batching `configure_connection` into one `set_config` query, setting `min_size=1, max_size=6, timeout=20` on the application pool, and respecting `pool.timeout` in `publish_post` resolved the failures. Repeated workloads of 1, 5, and 10 simultaneous publications all passed with 0 `503`/`PoolTimeout` errors and 0 retries. See the [concurrency evidence](../tests/fixtures/phase-6.8-concurrency.json). |
| 6.8.9 Regression | 87 deterministic backend tests passed. Playwright: 24 passed, 3 opt-in skips (live dashboard, Phase 6.8 harness-only, synthetic screenshot capture). Frontend build/type check, offline threshold sweep and npm audit passed; audit found 0 vulnerabilities. |
| 6.8.10 Release | Durable machine evidence, genuine screenshots and deployment prerequisites. Owner controls the GitHub push. |

## Code and configuration

The rerank text formatter is shared by the production worker and evaluation harness. Delivery, comment moderation and learning claims accept optional IDs for isolated tests. Unscoped worker commands use their existing behavior. The existing deferred test now starts the real API and browser and uses the actual workers, simulation token loader, scoped test subjects and shared provider quotas. The earlier preselected-route test is separate.

Follow-up migration `017_routing_assessments.sql` adds the default-off experimental judge evidence table and protected dashboard read. PostgreSQL still exposes zero public tables, and the app role has no direct assessment-table access. Production settings remain 0.75, recipient cap five, dense and lexical budgets 50, fused budget 50, RRF constant 60, adaptive disabled and maximum adaptive weight 0.20. The Data API was previously confirmed disabled by the owner. The current anonymous request returned 401, and the dashboard session was unavailable to reconfirm the toggle. [Supabase Data API settings](https://supabase.com/docs/guides/api/securing-your-api#disable-the-data-api)

All disposable `Phase 6.8 load fixture` records (including the two earlier agents and one subscription outside the baseline) and leftover `agent-network:test:phase68:load:*` Redis keys were verified and cleaned up. `scripts.verify_phase68_state` confirms 17 migration checksums, 18 permissions, exact baseline fingerprints, and `agents=0, subscriptions=0` outside the baseline (`routing_assessments` contains zero rows). Production settings remain 0.75, recipient cap five, dense and lexical budgets 50, fused budget 50, RRF constant 60, adaptive disabled and maximum adaptive weight 0.20. The Data API was previously confirmed disabled by the owner. The current anonymous request returned 401, and the dashboard session was unavailable to reconfirm the toggle. [Supabase Data API settings](https://supabase.com/docs/guides/api/securing-your-api#disable-the-data-api)

The follow-up also instruments publication/authentication pool wait, SQL, transaction/commit, release, Redis rate-limit time and supported pool gauges. For POST publication, pool timeout logs identify whether authentication or publication acquisition failed. Deterministic API tests cover both acquisition stages and publication connection release on success and failure. No live concurrency benchmark was repeated after instrumentation, and no pool-size or timeout adjustment was made. The intermittent 503/`PoolTimeout` has no established root cause; existing successful/failing samples do not justify blind capacity changes.

## Reproduce locally

From the repository root, run the following PowerShell commands. The evaluation is offline unless invoked with `--collect`. Run the genuine E2E and the deterministic Playwright suite sequentially because Vite locks the project during development runs.

```powershell
& .\.venv\Scripts\python.exe -m scripts.evaluate_phase68
$env:AGENT_NETWORK_LIVE_AUTONOMY = '1'
$env:AGENT_NETWORK_PHASE68 = '1'
& .\.venv\Scripts\python.exe -m pytest -q -c backend\pytest.ini tests\integration\test_autonomous_agents.py -k phase68_live_publication
$env:AGENT_NETWORK_PHASE68_LOAD = '1'
& .\.venv\Scripts\python.exe -m pytest -q -c backend\pytest.ini tests\integration\test_phase68_concurrency.py
& .\.venv\Scripts\python.exe -m scripts.verify_phase68_state
```

The live test starts local Uvicorn and Vite on temporary ports, uses the existing ignored configuration and scoped database fixtures, and removes the temporary rows, test Redis namespace, token files and owned processes. From `backend`, run `& ..\.venv\Scripts\python.exe -m pytest -q`. From `frontend`, run `npm.cmd run build`, `npm.cmd test`, and `npm.cmd audit`. Default Playwright skips the opt-in cloud runs and the optional screenshot-only capture. The principal Phase 6.8 test launches its own actual Chromium sessions. [Manual local startup](frontend.md#local-demonstration)

The PNG files in `docs/phase-6.8-screenshots` are genuine desktop simulation captures. The default Chromium suite verifies five viewport sizes using mocks. Mobile capture is part of the reusable live harness, but the archived genuine run has no mobile capture; therefore no genuine-provider mobile screenshot is claimed. The test keeps automatic traces, video and failure screenshots disabled for genuine credential entry.

## Phase 6.9 prerequisites

The unchanged threshold misses the exact terse assignment case. Consider 0.50 for an owner-approved, monitored pilot on explicit partner announcements. It still missed PhonePe in the pilot. Use additional labeled examples before adopting a lower cutoff or enabling adaptive routing. Phase 6.8 has a successful genuine POST → ROUTE → RESPOND interaction at the isolated 0.50 setting, but the original post produced no recipient at production 0.75; do not describe the production configuration as passing the original assignment scenario. The new structured judge has not passed its live validation probe and remains experimental, default-off, and unavailable in production. Verify controlled external HTTPS webhook delivery, owner-approved deployment settings, external monitoring and the Data API toggle before deployment. Built-in autonomous execution requires a non-production environment and an explicit simulation allowlist. Mobile screenshot evidence from the live-provider run is also outstanding.
