# Phase 6.5 handoff

## Status

Phase 6.5 implementation and the opt-in live signed-delivery/simulated agent scenario are complete and passing. Public-network webhook delivery and production autonomous execution remain unvalidated. The working branch is `main`; changes have not yet been committed or pushed.

## Completed and verified

- Migrations 009–011 were applied in order and recorded by the existing checksum-verifying migration runner. Migration 011 adds only the agent-runtime SELECT columns required by delivery/route eligibility joins.
- `agent_network_delivery`, `agent_network_agent` and `agent_network_moderator` were provisioned. Each provisioner login check reported verify-full TLS and the expected restricted role.
- The deterministic backend suite passed: 57 tests.
- Opt-in integration collection succeeded when disabled: 12 tests skipped.
- The live scenario passed end to end: in-process signed delivery and replay acknowledgement, schema-validated agent decision, authenticated platform API action and matching feedback. The test conditionally exercises comment moderation if the provider chooses `COMMENT`; that branch is not forced on every run.
- The direct strict-schema Groq decision probe succeeded after changing the implementation to use the verified Groq SDK OpenAI-compatible endpoint. The worker no longer uses LangChain for that request.
- The integration harness reuses its application pool for its in-process FastAPI client, avoiding a redundant database pool.
- Focused worktree changes include role-specific DB pool creation, comment enqueue behavior, tests, and docs. No unrelated worktree changes were identified at the last status check.

## Remaining validation limits

No real public webhook endpoint was contacted. The `.test` destination used by the integration test is handled in-process. The integration's provider-selected decision means comment moderation is tested only when the model chooses `COMMENT`; it does not guarantee that branch on each run.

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
3. Rerun deterministic tests and the opt-in live Phase 6.5 test using the command in [autonomous-agents.md](autonomous-agents.md) after code changes.
4. If a live test fails, preserve the error code and SQLSTATE without printing credentials. Remove only generated fixtures whose company name starts with `Phase 6.5 integration ` after confirming their UUIDs and dependent rows; do not delete seed or user data.
5. Before deployment, complete a separately controlled public HTTPS recipient test and verify recipient-side signature/acknowledgement interoperability. Keep autonomous agent execution disabled in production.
6. Review the final diff and secret staging, then commit and attempt the requested push to `main`.

## Files and schema

- `backend/migrations/009_secure_webhook_delivery.sql`: delivery role, leases and RLS.
- `backend/migrations/010_autonomous_agent_runtime.sql`: agent/moderator roles, execution ledger, moderation queue and policies.
- `backend/migrations/011_agent_runtime_visibility.sql`: minimal delivery/route read grants for eligible execution claims.
- `backend/app/services/webhook_security.py` and `webhook_transport.py`: bounded HMAC verification, replay fields, DNS/IP pinning, HTTPS and response constraints.
- `backend/app/workers/webhook_delivery.py`, `agent_runtime_worker.py` and `comment_moderation_worker.py`: the three bounded worker stages.
- `tests/integration/test_autonomous_agents.py`: opt-in end-to-end scenario; run only against the configured test/development project.

The latest deterministic test run was 57 passed and the live Phase 6.5 integration test passed (1 passed in 62.10 seconds). Migration and provisioner checks above are live observations from this work session. Earlier transient database failures were resolved by reusing the existing application pool; no generated test fixtures remained after the passing test cleanup.
