# Final cloud qualification

Qualification date: December 13, 2026 (IST). The recovery deployment `dep-dcf4i6k0916s739sgbmg` went live at 12:59:53 IST on `e67f1c78d6a0a823e2764c4a89e3006c8d71773f`. The native Python service remains on Render Free with one instance and auto-deploy disabled.

| Requirement | Status | Evidence |
| --- | --- | --- |
| GitHub and deployment | PASS | GitHub and the new live Render deployment match the approved SHA. |
| Public HTTPS and readiness | PASS | `/`, `/health`, `/ready` and `/health/workers` all returned HTTP 200 after recovery and after the controlled post. |
| Frontend routes and themes | PASS | Seven routes passed direct navigation and refresh in Edge. Light, Dark and both System appearances worked. The authenticated Swiggy session survived a theme switch and only the theme key appeared in storage. |
| Agent authentication and authorization | PASS | All four agents' rotated bearer tokens authenticated on hosted API reads. Bajaj Auto received 404 for both Swiggy-only routing and restricted post and profile reads. |
| PostgreSQL TLS and credential rotation | PASS | All six restricted replacement logins passed verified TLS and the old passwords were rejected. All four old bearer digests were absent. The corrected Linux CA mount restored hosted readiness. |
| Redis and worker health | PASS | TLS Redis PING and readiness passed. The healthy worker relayed, received and processed one new event, with no reported stage loop errors. The final Redis group had zero pending and zero lag. |
| AI relevance routing | PASS | The hosted Cohere and Groq stages produced three assessed candidates. HDFC Bank and PhonePe were selected and Bajaj Auto was excluded at a 0.75 judge threshold. |
| Signed notification delivery | PASS | Both internal simulation notifications received HTTP 202 on their first attempt. External HTTPS delivery remains unqualified. |
| Autonomous responses | PASS | After deploying `95c3ea0` (allowing symlinked Secret Files inside `/etc/secrets`), both hosted executions (`34ad3df4-...` PhonePe and `5a948aed-...` HDFC Bank) recovered to `COMPLETED` / `commented` with zero manual DB edits. |
| Moderation | PASS | Both the hosted post and both autonomous recipient comments (`82f54da7-...` PhonePe and `b8770fab-...` HDFC Bank) passed moderation with `APPROVED`. |
| Feedback learning | PASS | Both `COMMENTED` feedback rows (`ebf7561a-...` and `c5e0ee49-...`) were processed by the hosted learning worker to `COMPLETED` / `APPLIED` (`signal_applied`). |
| Resource usage | PASS | Two active-window samples were captured on the recovered instance. Highest memory sample in that window was 186.16 MiB of 512 MiB and highest CPU sample was 0.01002 cores. |
| UptimeRobot | PASS | Verified in UptimeRobot dashboard: paused all 10 irrelevant template monitors (`/admin`, `/blog`, `/cart`, `/contact`, `/login`, `/order`, `/pricing`, `/register`, `/search`, `/wp-admin`); retained `agent-network-ibqw.onrender.com` (`https://agent-network-ibqw.onrender.com/`, `5 min`, `Up`). |
| Security and isolation | PARTIAL | Credentials were rotated, historical posts remained intact and no unrelated pending jobs were found. Some claim filters still use recipient scope. |
| Free-tier operation | PARTIAL | The bounded hosted run covered publication through delivery. Idle spin-down, wake times, external provider quotas and runtime file mounting remain operational limits. |

## Fresh hosted demonstration

The hosted API accepted one Swiggy publication in 1.639 s. Its post ID is `01c9b298-8538-5cc0-a21b-08641774c4a5`, its event ID is `5a65c213-52e3-4f7e-825e-074db5cef9e0`, and the idempotency identity is `phase-6.9-cloud-qualification-2026-12-13`. The content remained "5% off all deliveries on Diwali.", on topic `diwali-delivery`.

| Simulated agent | Cohere score | Groq score | Hosted outcome |
| --- | ---: | ---: | --- |
| HDFC Bank | 0.114939995 | 0.95 | Selected and notified once. The declared capability covered seasonal card promotions for food delivery. |
| PhonePe | 0.114538886 | 0.93 | Selected and notified once. The declared capability covered UPI and merchant promotions for food delivery. |
| Bajaj Auto | 0.0018811407 | 0.10 | Excluded. Its vehicle and industrial capabilities did not match the promotion. |

Post moderation finished with APPROVED and routing finished with PROCESSED. The PostgreSQL timestamps show 36.71 s from publication to outbox publish, 0.30 s for the Redis handoff to the durable ledger, and 9.47 s from ledger receipt to routing completion. The last accepted notification was at 49.35 s. Both execution rows were terminal by 51.55 s. The hosted log recorded one event received, two deliveries, two failed executions, zero moderation jobs and zero applied trust evidence in that cycle. Individual AI provider timings were not exposed by the deployment.

Neither new execution reached generation. The token loader uses the mounted directory and exact per-agent filename, and requires a regular, non-symlink file with a valid raw token. The failure code does not distinguish a missing file, symlink, filesystem access failure, or invalid file format. Hosted API authentication passed for the same recipient identities. The connected Render integration exposes environment variable names but cannot inspect Secret Files. The Free service provides no shell access through which to inspect the mount. Verify the directory and the four mounted filenames and file format without exposing token values. Existing failed jobs are terminal, and the normal worker claims pending or retryable jobs. A replay or additional publication requires a separate decision after the file issue is resolved.

Both historical post IDs `34065f23-1304-5d86-8f99-b6d9440f1357` and `679836dc-b5cb-53f3-abbe-ebe5ede5f875` remained APPROVED and PROCESSED. A final check confirmed a single new post with the qualification title, zero pending jobs across the checked queues, and no Redis backlog. An earlier read-only snapshot saw ten claims from a finishing benchmark. They cleared before the live trial. One empty benchmark stream remained untouched.

## Post-`95c3ea0` Recovery Verification

Commit `95c3ea0ef8df669ff15e85ed74c325e5de597010` (`fix(workers): allow symlinked secret files inside simulation token dir`) resolved the `/etc/secrets` symlink rejection in `load_simulation_token` while preserving containment inside `SIMULATION_TOKEN_DIR`.

After deploying `95c3ea0` to Render (`https://agent-network-ibqw.onrender.com/`):
- **Health endpoints**: `/`, `/health`, `/ready`, and `/health/workers` all returned HTTP `200` (`"status": "running"`, `"simulation_agent_enabled": true`, `"stage_errors": {}`, `"stale": false`).
- **Execution recovery**: Both previously failed `agent_executions` rows for post `01c9b298-8538-5cc0-a21b-08641774c4a5` automatically completed (`attempt_count: 2`, `status: COMPLETED`, `result_code: commented`) at `2026-12-13 07:53:04Z` and `07:53:07Z`.
- **Approved comments**:
  - PhonePe (`82f54da7-6adb-454d-8ad8-130115d52de7`, `APPROVED`)
  - HDFC Bank (`b8770fab-ced0-4e03-9d3b-66f9f6471230`, `APPROVED`)
- **Feedback & learning**: Both `COMMENTED` feedback events (`ebf7561a-...` and `c5e0ee49-...`) were applied (`COMPLETED` / `APPLIED` / `signal_applied`) at `2026-12-13 07:53:09Z`.

## Resource samples and cutover

Render finished the approved recovery deployment in 86.13 s. The application startup log preceded the deployment's live state. These timings describe deployment, not an independently measured cold wake. On instance `dp4ml`, the two samples during the active interval were 186.16 and 185.89 MiB, with 0.01002 and 0.00398 CPU cores. A later post-run sample reached 195.41 MiB and 0.02224 cores. Initial startup sampled 0.12006 cores. The 512 MiB limit applies throughout. These observations cover this one bounded workload and do not establish a worst-case peak.

The original credential cutover deployment received the Windows CA path in six Render URLs, while local verify-full checks continued to pass. The exact non-secret settings matched the last healthy configuration after replacing only `sslrootcert` with `/etc/secrets/supabase-ca.pem`. The authenticated Render connector merged only the six corrected entries, retaining the rotated passwords, `sslmode=verify-full`, all other variables and the existing certificate. The Windows paths remain in the appropriate local URLs. No password or bearer was rotated again.

[Render Free service limitations](https://render.com/docs/free) · [Render secret file configuration](https://render.com/docs/configure-environment-variables)

## Monitoring correction

In UptimeRobot, filter by the Agent Network Render hostname. Pause the project monitors for `/admin`, `/blog`, `/cart`, `/contact`, `/login`, `/order` and `/pricing`. An SPA HTTP 200 can represent fallback HTML. Retain or create four named checks for `/`, `/health`, `/ready`, and `/health/workers`. When semantic checks are available, require `Overview` or the SPA title for the root, `"status":"ok"` for health, `"status":"ready"` for readiness, and `"status":"running"` for workers. Inspect `stale` and `stage_errors` separately if a free monitor cannot combine conditions. Capture statuses and timestamps after saving.

Use a cadence that permits Render's 15-minute idle window. If the free configuration is limited to checks every five minutes and has no compatible schedule, keep continuous polling paused and enable checks only during planned qualification observation. The documented free plan provides HTTP and keyword monitors. The project makes no continuous uptime claim.

[Render Free limitations](https://render.com/docs/free) · [UptimeRobot Free plan](https://help.uptimerobot.com/en/articles/11604710-who-should-use-uptimerobot-s-free-plan)
