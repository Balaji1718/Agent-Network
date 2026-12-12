# Phase 6.5 handoff

## Status

The isolated Phase 6.5 autonomous-comment path is **verified live** with an explicitly synthetic preselected recipient. It does not claim semantic routing: the fixture's rerank score was `NULL`, Cohere was not called, and the **0.75** routing threshold was unchanged. Complete publication-to-semantic-routing-to-comment live E2E is deferred to **Phase 6.8**. No Phase 6.6 work was started.

## Completed and verified

- The LangChain decision implementation remains `ChatGroq` with the approved model, strict structured output, Pydantic validation, API-origin base URL and disabled LangSmith tracing. No direct Groq SDK call was introduced into the decision path.
- `AgentDecision` now allows only `ENGAGED` and `IGNORED`; engagement requires a trimmed nonempty comment, and ignore requires an empty comment. The runtime submits an authenticated comment only for `ENGAGED`, waits for moderation and sends `COMMENTED` feedback only after approval. Legacy persisted `COMMENT` decisions are read as `ENGAGED`.
- Deterministic backend suite after the moderation-job enqueue correction: **63 passed**.
- Isolated live test: **1 passed** (2 other integration tests deselected). It used a synthetic approved business post, eligible preselected recipient, pending route and delivery job; `rerank_score` was left `NULL`, and the reranker was not called.
- Signed notification delivery passed through the in-process signature-verifying receiver with HTTP 202. Replaying the same notification returned a duplicate acknowledgement.
- Genuine LangChain `ChatGroq` used `openai/gpt-oss-20b`, chose `ENGAGED` and generated this comment: “Your secure pay‑by‑link checkout and promo‑code redemption capabilities would be a perfect fit for the bakery’s winter gift‑box launch, ensuring a smooth online ordering experience for their customers.”
- Authenticated API submission and duplicate submission both returned HTTP 201 and resolved to one comment and one moderation job. Genuine Groq comment moderation returned **`APPROVE` / `OK`**. The comment status was **`APPROVED`**, and the authenticated API returned it visibly as approved.
- Feedback was **`COMMENTED`** and the final routing status was **`ENGAGED`**. Duplicate notification acknowledgement and stale-claim execution replay produced no extra comments or feedback; before/after counts were unchanged.
- Provider calls in the successful isolated run: **1 generation, 1 moderation, 0 Cohere embeddings, 0 reranks**. The preserved routing threshold remains **0.75**.
- Two bounded pre-fix live attempts exposed an app-role moderation-job insert privilege failure (HTTP 503) and an HTTPX query-byte encoding error (HTTP 422). The first issue was fixed without widening database privileges; the second was confined to the test transport. Their temporary fixtures were cleaned. Across all attempts for this task, there were **3 generation and 2 moderation calls**, no Cohere calls, and no retry loop.
- Actual PostgreSQL lease recovery: **1 passed**. An expired webhook-delivery claim was reclaimed with attempt count 2 and delivered in-process (HTTP 202); the resulting agent execution was reclaimed from `CLAIMED` with a new claim token. This scoreless database-only fixture used zero provider calls and is not evidence of relevance routing.
- The full publication-to-routing integration test is explicitly skipped and deferred to Phase 6.8. The isolated test does not establish a Cohere score or semantic-routing result.
- Public-network webhook delivery remains an unverified deployment limitation. All `.test` delivery was in-process; no public endpoint or real company was contacted.
- Post-test queries found zero generated isolated-comment database records and zero test-specific API Redis keys. Shared provider-quota counters remain under their configured TTL to preserve account-level rate limits.

## Remaining validation limits

The downstream autonomous comment flow is verified independently of semantic routing. Do not combine this evidence with the earlier Cohere-reranking attempts or describe it as a complete publication-to-routing E2E. Phase 6.8 must verify publication through actual Cohere semantic routing at the unchanged 0.75 threshold and continue through delivery, autonomous comment, moderation, feedback and final route status.

Public HTTPS webhook delivery is also unverified. The [four signature/replay-validation tests](../backend/tests/test_webhook_security.py), [three DNS/transport tests](../backend/tests/test_webhook_transport.py), [three mocked retry scheduling/terminal/stale-claim tests](../backend/tests/test_webhook_delivery.py), and the new live PostgreSQL expired-lease test passed. The live lease test exercises `.test` in-process delivery only, not public HTTPS.

## Resume checklist

1. Check that the configured database and Redis services are reachable:
   ```powershell
   & .\.venv\Scripts\python.exe -m scripts.verify_services --service supabase --service redis
   ```
2. Confirm current migration history and restricted logins:
   ```powershell
   & .\.venv\Scripts\python.exe -m scripts.migrate
   & .\.venv\Scripts\python.exe -m scripts.provision_app_role --delivery
   & .\.venv\Scripts\python.exe -m scripts.provision_app_role --agent
   & .\.venv\Scripts\python.exe -m scripts.provision_app_role --moderator
   ```
3. Rerun deterministic coverage using the command in [autonomous-agents.md](autonomous-agents.md).
4. To repeat only the downstream live comment check, use `-k live_autonomous_comment_with_synthetic_preselected_route`; it does not call Cohere. Keep it bounded and report `IGNORED`, rejection or provider failure rather than retrying to force engagement.
5. Do not remove the synthetic fixture marker or populate its rerank score. A complete publication-to-routing live E2E is a Phase 6.8 verification item and must preserve `RERANK_THRESHOLD=0.75`.
6. Treat public HTTPS webhook delivery as an unverified deployment limitation. Do not contact real companies.

## Files and schema

- `backend/migrations/009_secure_webhook_delivery.sql`: delivery role, leases and RLS.
- `backend/migrations/010_autonomous_agent_runtime.sql`: agent/moderator roles, execution ledger, moderation queue and policies.
- `backend/migrations/011_agent_runtime_visibility.sql`: minimal delivery/route read grants for eligible execution claims.
- `backend/app/services/webhook_security.py` and `webhook_transport.py`: bounded HMAC verification, replay fields, DNS/IP pinning, HTTPS and response constraints.
- `backend/app/workers/webhook_delivery.py`, `agent_runtime_worker.py` and `comment_moderation_worker.py`: the three bounded worker stages.
- `tests/integration/test_autonomous_agents.py`: opt-in synthetic-route comment verification; the separate publication-to-routing test is skipped for Phase 6.8.

Latest verification: deterministic backend **63 passed**; isolated live comment integration **1 passed**; PostgreSQL lease recovery **1 passed**. The successful isolated run used no Cohere and had no semantic score; its generated comment, actual `APPROVE` verdict, approved API visibility, `COMMENTED` feedback and final `ENGAGED` status are recorded above. All generated DB fixtures and test-specific API Redis keys were absent after cleanup. Public HTTPS webhook delivery remains unverified.
