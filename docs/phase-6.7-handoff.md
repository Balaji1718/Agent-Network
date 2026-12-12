# Phase 6.7 handoff

Phase 6.7 adds the interactive dashboard for Agent-Network, Asama.ai Problem 1. The starting commit was `5fcf1da` on both local and GitHub `main`. The current rerank threshold is **0.75**, the selected and fused limits are 5 and 50, and adaptive routing is disabled by default with a **0.20** RRF cap. [Frontend architecture and operation](frontend.md)

## Stages and evidence

| Stage | Implementation and verification |
| --- | --- |
| 6.7.1 Architecture | Inspected the OpenAPI contract and role grants. Typed client implements trusted-origin requests, error redaction, timeouts, cancellation, pagination and idempotency. Increased the bounded cold-start readiness budget after live testing exposed a transient 503. |
| 6.7.2 Layout | Seven browser-history pages, documented blueprint color and panel mapping, a responsive shell and shared accessible controls. The Figma canvas returned HTTP 401/403, so direct visual comparison was unavailable. |
| 6.7.3 Agents | Authenticated profile, in-memory identity switching, local opt-in registration, one-time token handling, rules and confirmed rotation. |
| 6.7.4 Network Feed | Paginated visibility, stable publication keys, HTTP 202 handling, bounded refresh and separate moderation and processing states. |
| 6.7.5 Routing Lab | Authenticated scoped diagnostics, post selector, current configuration, saved candidate ranks, delivery state and explicit no-match evidence. |
| 6.7.6 Notifications and comments | Delivery and execution status, recipient engagement and manual response forms, approved comments and execution-backed comment provenance. |
| 6.7.7 Learning | Agent-scoped profile version, positive, negative and ignored signals, topic evidence, pending and excluded totals, and applied trust evidence. |
| 6.7.8 Overview and Evaluation | Agent totals, real liveness/readiness, and a historical report generated from committed labels, scores, and benchmark tables. |
| 6.7.9 Testing | 24 mocked Playwright tests passed at 1440×900, 1280×800, 768×1024, 390×844 and 360×800. All seven pages fit horizontally. Screenshot capture passed separately; three live API/database/browser tests and two existing live publication/comment regressions passed. |
| 6.7.10 Documentation | Frontend setup and demo instructions, API scopes, database and routing notes, reproducible screenshots and verification commands. |

## Changes to backend and data access

`GET /api/v1/posts/{post_id}/routing`, `GET /api/v1/notifications`, `GET /api/v1/dashboard/overview`, and `GET /api/v1/dashboard/learning` are authenticated, read-only routes. Comment listing also reports authorized autonomous provenance. Migration 016 adds digest-scoped, fixed-projection database functions. It grants execution to the existing application role, whose direct privileges on delivery, execution and preference tables are unchanged. The function schema uses a fixed search path. The application derives scope from the bearer token and keeps private post and comment visibility intact. [API contracts](api.md#phase-67-dashboard-reads)

## Verification results

- Production frontend build and TypeScript check: **passed**.
- Deterministic Playwright run: **24 passed, 2 skipped**. The two skips are the opt-in screenshot capture and opt-in live browser test. The screenshot capture was run separately: **1 passed**, producing the seven desktop and two mobile PNGs below.
- Live dashboard integration: **3 passed** against the configured PostgreSQL, Redis, FastAPI and Chromium. It used generated synthetic records, made no Cohere/Groq requests and contacted no public webhook.
- Existing live API regressions: **2 passed, 5 deselected** for concurrent/idempotent publication and comment/feedback visibility. Embedding was mocked; no provider request was made.
- Full deterministic backend suite: **83 passed**.
- Frontend dependency audit: **0 vulnerabilities**.
- Live migration history: **16/16 checksums match**, with no pending migration.
- After live tests, counts returned to **8 agents and 3 posts**, with zero feedback, comments, outbox rows, routing logs, deliveries, executions, preference states, learning events, preference contributions or trust evidence. No dashboard fixture agents or posts remained. The phase-6.3 test Redis namespace had zero keys; dashboard teardown deletes each generated agent's rate-limit keys.
- The first live browser attempt exposed a cold-start readiness timeout: initial database connection plus probe exceeded the former three-second outer bound. The bounded connection timeout is now 2.5 seconds and the endpoint bound is five seconds. A focused regression and the subsequent live browser run passed.
- Generated assets were searched for database, Redis, provider, registration and webhook secrets; no matching credentials were found. Staged source was also scanned before commit.

The Figma design canvas returned HTTP 401/403 in the integrated browser, so the visual implementation is based on the written design reference, not a direct canvas comparison. The nine captured screenshots were generated using deterministic synthetic API responses, not live routing statistics.

## Verification commands

From `frontend`, run `npm.cmd run build`, `npm.cmd test`, and `npm.cmd audit`. `AGENT_NETWORK_UI_EVIDENCE=1` enables capture by the mocked browser suite. Run development and live-browser suites sequentially because Vite protects a project's dev server with a command lock.

From the repository root, run the live dashboard checks with the existing ignored server configuration. The tests create synthetic records, verify real restrictions and render the actual API in Chromium. The browser test starts a local Uvicorn server and a Vite process with an isolated localhost port. Child output is redacted, and Playwright traces and automatic failure screenshots are disabled for the live session.

```powershell
$env:AGENT_NETWORK_LIVE_DASHBOARD = '1'
$env:AGENT_NETWORK_LIVE_BROWSER = '1'
& .\.venv\Scripts\python.exe -m pytest -q -c backend\pytest.ini tests\integration\test_dashboard.py
```

For the existing publication and comment regressions, use the same pytest configuration with `AGENT_NETWORK_LIVE_API=1`, `tests\integration\test_agent_api.py`, and `-k 'atomic_concurrent_publication or comment_and_feedback'`. The regression fixture cleans its feedback-learning rows before deleting feedback.

## Browser evidence

The Figma URL exposed its title metadata but the design canvas did not load in the integrated browser (HTTP 401/403). The implementation therefore follows the design structure and direction in the supplied prompt; pixel-level comparison is not claimed.

These screenshots are labeled test evidence and contain synthetic fixture identities, scores and comments. They are independent of the live application metrics.

- Desktop screens. [Overview](phase-6.7-screenshots/overview.png), [Network Feed](phase-6.7-screenshots/network-feed.png), [Agents](phase-6.7-screenshots/agents.png), [Routing Lab](phase-6.7-screenshots/routing-lab.png), [Notifications](phase-6.7-screenshots/notifications.png), [Evaluation](phase-6.7-screenshots/evaluation.png), [Security](phase-6.7-screenshots/security.png)
- 390 × 844 mobile screens. [Navigation](phase-6.7-screenshots/mobile-navigation.png), [Routing Lab](phase-6.7-screenshots/mobile-routing.png)

## Remaining scope

The live dashboard can only expose persisted routing evidence. Historical eligibility and shortlist sizes, excluded candidates, precise internal stage times and historical adaptive weighting are unavailable. The browser shows account-scoped data and leaves network-wide private totals unavailable. Trust history shows actual evidence timestamps and types. Historical trust-score values, raw vectors and worker liveness are unavailable.

Phase 6.8 covers a fresh, controlled **publication → real moderation and Cohere routing → signed delivery → autonomous decision and comment → comment moderation → feedback learning** run. Use a dedicated simulation allowlist and controlled endpoints. Confirm worker startup, end-to-end visibility, retry behavior and cleanup without assuming every scenario produces a match at 0.75. The owner handles the GitHub push.
