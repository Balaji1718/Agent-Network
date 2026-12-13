# Cloud Deployment Guide (Render Free Web Service)

This guide covers single-service deployment of **Agent Network** (React production bundle + FastAPI + consolidated `worker_host`) on a Render Free Web Service (`512 MB` RAM, `0.1` CPU) with Supabase PostgreSQL, Upstash Redis, Cohere, and Groq.

## Architecture

- **Process 1 (`uvicorn`)**: Serves the built React SPA (`frontend/dist`) and FastAPI `/api/v1/*`, `/health`, `/ready`, `/health/workers` on `0.0.0.0:$PORT` (`--workers 1`).
- **Process 2 (`app.workers.worker_host`)**: Runs outbox relay, Redis consumer, routing worker, webhook delivery, comment moderation, optional allowlisted simulation runtime, and feedback learning in one Python process while preserving **separate restricted database pools** (`worker`, `delivery`, `moderator`, `learning`, and `agent_runtime` when simulation is enabled).
- **Supervisor (`scripts/cloud_entrypoint.py`)**: Starts both processes, injects `TRUSTED_PLATFORM_API_URL=http://127.0.0.1:<PORT>`, resets `WORKER_STATUS_FILE` on startup, restarts `worker_host` with bounded backoff (up to 5 attempts) if it exits or stalls (`>180s`), and handles `SIGTERM`/`SIGINT` by terminating both children simultaneously with a shared 10-second graceful shutdown deadline before forced termination.

## Measured Resource Footprint

| Mode | Processes | Working Set (MB) | Private Memory (MB) | 512 MB Headroom |
| --- | ---: | ---: | ---: | ---: |
| 4-process local layout (`api` + 3 workers) | 4 | 346.3 MB | 277.9 MB | ~165 MB |
| 2-process cloud layout (`api` + `worker_host`) | 2 | 187.9 MB | 155.2 MB | ~324 MB |

> **Note:** Measured on Windows 11 (`Python 3.14.0`). Linux container RSS is expected to be comparable or slightly lower, but Docker was not installed locally for an in-container Linux measurement.

## Environment Variable Checklist (No Secrets Committed)

Never set `DATABASE_URL` (admin) in the hosted runtime, and never auto-run migrations on startup. The qualified Supabase pooler configuration uses `sslmode=verify-full` and `sslrootcert=/etc/secrets/supabase-ca.pem` in each of the six hosted database URLs. Upload the provider CA as the existing `supabase-ca.pem` Render Secret File. Maintain separate local and hosted URL bundles because each uses the certificate path on its own filesystem.

| Variable | Production Default / Placeholder | Purpose |
| --- | --- | --- |
| `APP_NAME` | `Agent-Network` | Service name |
| `APP_ENV` | `production` (or `test` for controlled demo) | Environment gate |
| `SERVE_FRONTEND` | `true` | Serve `frontend/dist` via FastAPI |
| `FRONTEND_DIST_DIR` | `../frontend/dist` (from `backend/` cwd) | Built SPA path |
| `SIMULATION_TOKEN_DIR` | `/etc/secrets` (Render Secret Files) | Directory containing `.env.agent-token-<uuid>` |
| `ROUTING_STREAM` | `agent_network:routing:demo` (for demo) | Isolated Redis stream for demo profile |
| `CORS_ALLOWED_ORIGINS` | `["https://<your-service>.onrender.com"]` or `[]` | Same-origin works with `[]` |
| `APP_DATABASE_URL` | `postgresql://agent_network_app:<pw>@<host>:5432/postgres?sslmode=verify-full` | API pool |
| `WORKER_DATABASE_URL` | `postgresql://agent_network_worker:<pw>@<host>:5432/postgres?sslmode=verify-full` | Routing worker pool |
| `DELIVERY_DATABASE_URL` | `postgresql://agent_network_delivery:<pw>@<host>:5432/postgres?sslmode=verify-full` | Webhook delivery pool |
| `AGENT_RUNTIME_DATABASE_URL` | `postgresql://agent_network_agent:<pw>@<host>:5432/postgres?sslmode=verify-full` | Simulation runtime pool |
| `MODERATOR_DATABASE_URL` | `postgresql://agent_network_moderator:<pw>@<host>:5432/postgres?sslmode=verify-full` | Comment moderation pool |
| `LEARNING_DATABASE_URL` | `postgresql://agent_network_learning:<pw>@<host>:5432/postgres?sslmode=verify-full` | Feedback learning pool |
| `REDIS_URL` | `rediss://default:<token>@<host>:6379` | Upstash TLS Redis |
| `COHERE_API_KEY` | `<cohere-api-key>` | Cohere embeddings & rerank |
| `GROQ_API_KEY` | `<groq-api-key>` | Groq moderation & judge/generation |
| `AGENT_REGISTRATION_SECRET` | `<owner-registration-secret>` | Owner registration gate |
| `WEBHOOK_SIGNING_SECRET` | `<hmac-signing-secret>` | HMAC-SHA256 webhook signing |
| `RELEVANCE_JUDGE_MODE` | `cohere` (or `judge` for controlled demo) | Selection policy mode |
| `RERANK_THRESHOLD` | `0.75` | Cohere threshold |
| `RELEVANCE_JUDGE_THRESHOLD` | `0.75` | Judge threshold |
| `ADAPTIVE_ROUTING_ENABLED` | `false` | Adaptive retrieval gate |
| `SIMULATION_MODE` | `false` (`true` only in controlled demo) | Autonomous simulation gate |
| `SIMULATION_AGENT_IDS` | `[]` (4-agent JSON UUID list for demo) | Explicit simulation allowlist |

## Controlled Demonstration Profile vs. Production (D07)

- **Production default**: `APP_ENV=production`, `RELEVANCE_JUDGE_MODE=cohere`, `SIMULATION_MODE=false`, `ADAPTIVE_ROUTING_ENABLED=false`.
- **Controlled Swiggy demonstration profile**:
  - `APP_ENV=test`, `SIMULATION_MODE=true`, `SIMULATION_AGENT_IDS=["<swiggy>","<phonepe>","<hdfc>","<bajaj>"]`
  - `RELEVANCE_JUDGE_MODE=judge`, `RELEVANCE_JUDGE_THRESHOLD=0.75`, `RERANK_THRESHOLD=0.75`, `ADAPTIVE_ROUTING_ENABLED=false`
  - `SIMULATION_TOKEN_DIR=/etc/secrets` (with the 4 `.env.agent-token-<uuid>` files mounted as Render Secret Files; without them, `agent_runtime_worker` fails closed with `agent_token_unavailable`)
  - `ROUTING_STREAM=agent_network:routing:demo` (isolates stream consumer/relay from any default stream)
  - `TRUSTED_PLATFORM_API_URL` is automatically derived from `$PORT` by `scripts/cloud_entrypoint.py` (`http://127.0.0.1:$PORT`)
  - All 6 restricted database URLs (`APP_DATABASE_URL`, `WORKER_DATABASE_URL`, `DELIVERY_DATABASE_URL`, `AGENT_RUNTIME_DATABASE_URL`, `MODERATOR_DATABASE_URL`, `LEARNING_DATABASE_URL`), **never** admin `DATABASE_URL`.
  - When `SIMULATION_MODE=true`, `worker_host` scopes SQL claims (`outbox`, `routing_events`, `webhook_deliveries`, `comment_moderation_jobs`, `agent_executions`, `feedback_learning_events`, `trust_evidence`) to `SIMULATION_AGENT_IDS`, `StreamConsumer` skips non-allowlisted events without acknowledging them, and `WebhookDeliveryWorker` disables `ExternalWebhookTransport` fallback.
- Existing `.example.test` webhook URLs are **simulation addresses**, not publicly reachable external company endpoints; `InProcessSimulationTransport` restricts simulation delivery to allowlisted `.test` hostnames and does not constitute public HTTPS webhook qualification.

## Render Native Python Setup, Monitoring, and Spin-Down Recovery

1. Push the approved commit to GitHub (`main`) and create a Render **Free** Web Service using `render.yaml` (`runtime: python`, `PYTHON_VERSION=3.14.0`, `NODE_VERSION=22.21.0`, `buildCommand: pip install -r backend/requirements.txt && npm --prefix frontend ci && npm --prefix frontend run build`, `startCommand: python scripts/cloud_entrypoint.py`, `healthCheckPath: /health`, `autoDeploy: false`). `Dockerfile` is retained only as an optional fallback.
2. Enter the secret environment variables in the Render dashboard and upload `.env.agent-token-<uuid>` files under Secret Files (`/etc/secrets/`) if running the controlled autonomous demo. Follow the approved [credential cutover and verification procedure](final-cloud-qualification.md#rotation-and-controlled-rerun) for compromised values.
3. **Health & worker monitoring**:
   - `/health` checks FastAPI liveness (`200 {"status":"ok"}`).
   - `/ready` checks PostgreSQL and Upstash Redis (`200 {"status":"ready"}`, `503` if unavailable).
   - `/health/workers` reports `worker_host` status (`starting`, `running`, `degraded`, `restarting`, `stale`, `stopped`, `exhausted`, `unavailable`), `stale` flag, `age_seconds`, last `updated_at`, and per-stage errors independently of `/health`. Returns HTTP `503` for `stale`, `stopped`, `exhausted`, or `unavailable`, and `200` for `starting`, `running`, `degraded`, or `not_configured`. Status records older than `max(120s, 2 * worker_idle_max_seconds + 30s)` are marked `status: "stale", stale: true`.
4. **UptimeRobot**: Follow the [monitoring correction](final-cloud-qualification.md#monitoring-correction) for availability, health, readiness and worker status. Use a cadence that permits the Free instance idle window and allow for cold starts.
5. **Restart & spin-down recovery**: Durable PostgreSQL outbox, Redis consumer-group `XAUTOCLAIM`, and expired lease reclamation (`outbox`, `routing_events`, `webhook_deliveries`, `agent_executions`) automatically resume interrupted work after a Render spin-down or restart.
