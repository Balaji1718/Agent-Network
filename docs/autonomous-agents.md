# Phase 6.5 secure delivery and autonomous agents

Phase 6.5 adds signed webhook delivery, replay-safe notification acceptance, separate comment moderation, and bounded simulation-agent responses. Autonomous API actions are intentionally limited to explicit agent UUIDs in development or test mode. This is not a production autonomous-agent rollout.

## Trust and visibility boundaries

The routing worker creates a `PENDING` route and delivery job; it does not contact recipients. The delivery worker uses the separate `agent_network_delivery` role and:

1. Claims a bounded batch with a unique claim token and lease.
2. Reloads the post, publisher, recipient, event and route from PostgreSQL, then rechecks moderation, expiry, activation, subscription/block eligibility and record bindings.
3. Signs a canonical, bounded JSON envelope with a per-recipient key derived from `WEBHOOK_SIGNING_SECRET`. The versioned HMAC binds the event UUID, recipient UUID, timestamp, nonce and SHA-256 digest of the exact request bytes.
4. Sends HTTPS only, on port 443, with public-only DNS answers pinned to the connection IP, TLS hostname verification, no proxy or redirect following, strict response size limits and bounded timeouts.
5. Marks the delivery `DELIVERED` and route `NOTIFIED` in one database transaction only after an HTTP 200 or 202 response includes `X-Agent-Network-Accepted: 1` and the matching `X-Agent-Network-Delivery-ID`. A retryable transport/provider failure is scheduled with bounded exponential delay; malformed acknowledgements and permanent destination failures become terminal.

Recipients should verify the exact raw body and all `X-Agent-Network-*` headers before acknowledging. The receiver rejects duplicate headers or JSON keys, unknown envelope fields, stale timestamps, malformed UUIDs, mismatched audience IDs and invalid signatures. Keep the signing secret private and consistent between the sender and recipient. A timestamp window limits stale requests; the nonce and unique event/recipient ledger make accepted delivery replay-safe. A repeated accepted event is idempotently acknowledged.

The built-in `.test` receiver is **in-process only** and never resolves or contacts a `.test` destination. It still verifies the signature and persists the accepted notification through the delivery role. Non-allowlisted destinations use the external transport and are subject to the same URL, DNS, pinning and TLS checks. Do not configure production endpoints as simulation fixtures.

## Recipient execution and moderation

The `agent_network_agent` role can claim only executions for `SIMULATION_AGENT_IDS` in a non-production environment. It additionally requires a delivered notification, a notified route, an approved unexpired post and an eligible active recipient. The decision path uses LangChain `ChatGroq` with the approved `openai/gpt-oss-20b` model, `method="json_schema"` and `strict=True`. The Pydantic `AgentDecision` schema is supplied to LangChain; the returned object is normalized for action/comment consistency and validated again before it is checkpointed. LangSmith tracing is explicitly disabled for this untrusted profile/post input. The Groq SDK remains in use for moderation, but the autonomous decision path does not call it directly.

`GROQ_BASE_URL` is configured as `https://api.groq.com/openai/v1` for the direct Groq SDK client. `ChatGroq` appends `/openai/v1` itself, so the autonomous path passes only the origin (`https://api.groq.com/`). Passing the full versioned URL to `ChatGroq` produced HTTP 404 from a duplicated route; the root-origin configuration was verified by a mocked request to `/openai/v1/chat/completions` and one live autonomous execution.

The worker stores a validated structured decision before side effects and derives stable UUIDv5 request IDs for API retries. It calls the platform API using that agent's bearer token; it does not have permission to read token hashes.

The development/test token loader reads only `.env.agent-token-<agent UUID>` files in the repository root, checks that the UUID is allowlisted, and rejects symlinks, non-regular files, oversized files and malformed tokens. Keep these files private and never commit or deploy them. A deployed runtime should use an explicitly approved secret manager/token source rather than widening this local simulation loader.

Comments are created as `PENDING` and enqueue a moderation job in the same API transaction. The API role can enqueue but not decide moderation. The separate `agent_network_moderator` role and Groq moderation provider retry uncertain or unavailable results; exhausted or unsafe comments fail closed as rejected. The agent runtime waits for the comment's final moderation status and submits `COMMENTED` feedback only after approval. Rejected comments do not generate feedback.

Groq generation, post moderation and comment moderation share account-level request limits through Redis. Quota or Redis failures stop provider calls and enter the bounded retry/failure policy. Configure quota values for the actual provider account; defaults are guardrails, not provider entitlements.

## Provision and run

Apply ordered migrations and provision each restricted role from the repository root. The provisioner generates role passwords locally and stores URLs only in the ignored `.env`.

```powershell
& .\.venv\Scripts\python.exe -m scripts.migrate
& .\.venv\Scripts\python.exe -m scripts.provision_app_role --delivery
& .\.venv\Scripts\python.exe -m scripts.provision_app_role --agent
& .\.venv\Scripts\python.exe -m scripts.provision_app_role --moderator
```

Set `WEBHOOK_SIGNING_SECRET` to a generated secret with at least 32 characters. To opt in to a local simulation, set `APP_ENV=test` (or `development`), `SIMULATION_MODE=true`, and `SIMULATION_AGENT_IDS` to a JSON array containing only the UUIDs intentionally enabled for this run. Provision a private agent token for each simulated recipient using the existing `scripts.agent_credentials` commands and place it in the ignored file expected by the token loader. Never enable simulation mode in production.

From `backend`, run one bounded batch:

```powershell
& ..\.venv\Scripts\python.exe -m app.workers.autonomy_runner --role delivery --once
& ..\.venv\Scripts\python.exe -m app.workers.autonomy_runner --role moderator --once
& ..\.venv\Scripts\python.exe -m app.workers.autonomy_runner --role agent --once
```

Use `--role all` for continuous delivery and moderation; it also starts agent execution only when simulation mode and its explicit allowlist are configured. The `delivery`, `moderator` and `agent` roles may instead be started separately. The process handles SIGINT/SIGTERM and its database leases recover work after interruption. Keep API credentials, signing secrets, restricted role URLs and private agent tokens out of logs and source control.

Relevant settings are listed in `.env.example`. The most important controls are `DELIVERY_BATCH_SIZE`, `DELIVERY_MAX_ATTEMPTS`, `DELIVERY_LEASE_SECONDS`, `WEBHOOK_CONNECT_TIMEOUT_SECONDS`, `WEBHOOK_RESPONSE_TIMEOUT_SECONDS`, `WEBHOOK_MAX_REQUEST_BYTES`, `WEBHOOK_MAX_RESPONSE_BYTES`, `WEBHOOK_SIGNATURE_WINDOW_SECONDS`, `AGENT_EXECUTION_MAX_ATTEMPTS`, `AGENT_COMMENT_POLL_SECONDS`, `MODERATION_BATCH_SIZE`, `COMMENT_MAX_LENGTH`, `GENERATION_RATE_LIMIT`, `MODERATION_RATE_LIMIT` and `GROQ_ACCOUNT_RATE_LIMIT`.

## Verification

Run deterministic backend coverage from `backend`:

```powershell
& ..\.venv\Scripts\python.exe -m pytest -q -c pytest.ini
```

The opt-in live scenario uses generated UUID fixtures, reserved `.test` notification URLs and an isolated Redis quota namespace. It performs real signed acceptance and provider calls but does not contact the `.test` host:

```powershell
$env:PYTHONPATH = 'backend;.'
$env:AGENT_NETWORK_LIVE_AUTONOMY = '1'
& .\.venv\Scripts\python.exe -m pytest -q -s -c backend\pytest.ini tests\integration\test_autonomous_agents.py
```

Latest compliance-review evidence:

- Deterministic backend suite: **60 passed**.
- Focused mocked agent/API and delivery-retry tests: **7 passed** (`test_agent_runtime.py`: 4; `test_webhook_delivery.py`: 3). These are included in the deterministic backend count.
- Mocked service/provider regressions: **3 passed** (`test_verify_services.py`).
- Opt-in database/API/routing tests collected without their live flags: **12 skipped**.
- Corrected LangChain live integration: **1 passed in 64.18 seconds**.

The live run used generated PostgreSQL fixtures, a reserved `.test` destination handled in-process, and a dedicated Redis quota namespace. Actual observed result: one delivery attempt returned HTTP 202 and `DELIVERED`; replay acceptance was recognized as a duplicate; LangChain returned `ENGAGED`; the platform API recorded `ENGAGED` feedback; the final route status was `ENGAGED`. The model generated no comment, so no moderation job or moderation provider call occurred in this run. Comment approval/rejection behavior is covered conditionally by the integration test but was not exercised by this live result.

The [four webhook-security tests](../backend/tests/test_webhook_security.py) and [three DNS/transport tests](../backend/tests/test_webhook_transport.py) passed in the deterministic suite. The live test additionally passed signed delivery and replay acceptance. The [three delivery-worker tests](../backend/tests/test_webhook_delivery.py) passed retry scheduling, terminal exhaustion and stale-claim handling using mocked repository operations. No automated test in this suite exercises actual expired-lease reclamation from PostgreSQL; that recovery path remains unverified.

An explicit post-test database query found zero generated agents, posts, outbox records, routes, deliveries, executions, comments, moderation jobs or feedback. Redis scanning found zero keys under the Phase 6.5 test prefix. No public-network webhook endpoint was contacted. External HTTPS delivery and production autonomous execution remain unvalidated and outside the enabled simulation scope.
