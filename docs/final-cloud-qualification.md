# Final cloud qualification

Qualification date: December 13, 2026 (IST). The original deployment checks were taken between 12:17 and 12:19 IST, before the approved credential cutover. The code deployed at that checkpoint matched GitHub and the local clean baseline at `e67f1c78d6a0a823e2764c4a89e3006c8d71773f`.

| Requirement | Status | Evidence |
| --- | --- | --- |
| GitHub commit | PASS | Remote main and the clean baseline matched the reviewed SHA. |
| Render deployment | PASS | Native Python, one Free instance, auto-deploy off. Render marked deployment `dep-dcf3p8utlv9c73ca77g0` live at 12:06:50 IST. |
| Public HTTPS | PARTIAL | All four public checks returned 200 at the initial checkpoint. Post-cutover liveness returned 200 and readiness returned 503. |
| Frontend routes | PASS | Overview, Network Feed, Agents, Routing Lab, Notifications, Evaluation and Security passed direct navigation and refresh in Edge. |
| Themes and public UI | PASS | Light default, Dark persistence, both System color settings, switching in place, connect dialog and 390 px mobile viewport. Anonymous storage contained only the theme key. |
| Agent authentication and authorization | BLOCKED | Four-agent requalification awaits restored hosted database TLS. The deterministic Playwright suite verified theme switching with a mocked authenticated session. |
| PostgreSQL TLS | PARTIAL | Read-only administrative connection with certificate hostname verification and pgvector 0.8.2. Hosted TLS recovery is tracked separately. |
| Redis | PASS | Cloud readiness returned ready; the demo consumer group reported zero pending and zero lag at preflight. |
| Worker health | FAIL | Healthy at the public checkpoint. After credential cutover, the new Linux instance reported degraded with six PoolTimeout stage errors. Its configured CA path blocks database TLS. |
| AI relevance routing | PARTIAL | Historical Groq judge evidence preserved. A fresh cloud post requires completed cutover and clean preflight. |
| Signed notification delivery | PARTIAL | Historical internal HMAC simulation verified. External HTTPS webhook interoperability remains unqualified. |
| Autonomous responses and moderation | PARTIAL | Historical two approved simulated responses. New hosted response paths await the cutover and controlled run. |
| Feedback learning | PARTIAL | Historical two applications. The read-only snapshot found zero unapplied trust rows. New learning evidence awaits the controlled run. |
| Resource usage | PARTIAL | The 12:23 IST sample measured 173.3 MiB and 0.00208 CPU cores. Startup and idle samples only. |
| UptimeRobot | BLOCKED | No authenticated dashboard access from this session. See the manual correction below. |
| Security and isolation | PARTIAL | Six restricted login role definitions checked. Six passwords and four tokens rotated and old credentials invalidated. The hosted certificate path still requires correction. |
| Free-tier behavior | PARTIAL | Public access verified. Idle spin-down, cold startup and provider quotas limit availability and throughput. |

## Credential cutover and hosted recovery

At 12:41 IST the six replacement database passwords passed restricted-role authentication with verified TLS. Six direct checks confirmed the old passwords were rejected. A read-only credential lookup returned four active replacement token digests and zero old digests. The administrator verified pgvector 0.8.2, and a separate TLS Redis connection returned PING and zero backlog.

Render deployed the approved SHA in deployment `dep-dcf4afnf3r2c73fm8h60`. Its new Linux instance received database URLs containing the local Windows certificate path. Render logs showed a missing CA file, `/health` returned 200, `/ready` returned 503, and the worker initially reported starting. At 12:47 IST it reported degraded with six PostgreSQL-backed stages showing PoolTimeout. The source of the error is the deployed CA path. The local role tests and Redis test passed. An owner-only import bundle contains the same replacement credentials and the corrected `/etc/secrets/supabase-ca.pem` path with `sslmode=verify-full`. Hosted readiness, authenticated authorizations and the new demonstration await the corrective deployment. No publication was sent during the failed readiness check.

## Verified Render correction

The last healthy deployment (`dep-dcf3p8utlv9c73ca77g0`) and the credential cutover deployment (`dep-dcf4afnf3r2c73fm8h60`) use the same Git commit. Their available Render service metadata matched, apart from the update timestamp. Every one of the 30 sampled error entries from the current instance identified a missing Windows CA path.

For all six restricted URL entries, the correction preserves the scheme, scoped username, pooler hostname, port, database, current rotated password, and connection options. Its only change from the failed staged entries is `sslrootcert=/etc/secrets/supabase-ca.pem`. Both `sslmode=verify-full` and the full non-secret connection-option set match the protected snapshot from the working deployment. All six corrected replacements authenticated live against the same Supabase endpoint with the local copy of the provider CA and expected restricted privileges. Hosted mount and readiness verification require the corrected values to be deployed.

The Render connector exposes variable names and service metadata. Historical secret values and mounted file contents cannot be compared through this interface. The correction consists of only the six audited URL entries. It leaves the existing CA file and four rotated token files in place. Keep separate Windows and Linux bundles and compare the six fields against the known working hosted snapshot before any future cutover.

## Queue preflight

The first snapshot found ten claimed routing rows while a prior Phase 6.8 local concurrency test was finishing. A follow-up found zero claimed rows, zero unapplied trust evidence, and both historical demonstration posts in APPROVED and PROCESSED states. The isolated benchmark stream remained as an empty key with zero pending deliveries. The demo stream consumer group reported zero pending and zero lag at the first snapshot. A fresh check at 12:24 IST found zero pending, retrying, or claimed jobs across all seven checked database categories, zero benchmark posts, and no existing cloud-qualification post. The demo consumer group still reported zero pending and zero lag. Some worker claim stages are recipient-scoped. Rerun read-only preflight immediately before publication.

## Render samples and logs

Render reported only one identified Agent-Network service. Its current deployment instance `vffsx` had a 512 MiB limit and used 173.3 MiB and 0.00208 CPU cores at 12:23 IST. The highest sample on that instance was 173.6 MiB, and initial sampled CPU was 0.0559 cores. The preceding `2nx4j` instance reached 214.8 MiB in the one-minute sample. The sampled warnings and errors belonged to the earlier `vdt5k` instance. The approved theme deployment took about 95 seconds from Render start to finish, which includes deployment work. No cold-start time or fresh end-to-end AI workload time was measured at this checkpoint.

## Rotation and controlled rerun

1. Stage the six restricted URLs and four simulated-agent files under the existing Render service's Environment settings using **Save only**. Keep the host, port, role names, provider secrets and deployment CA configuration intact. Store replacement values in ignored owner-only local files and Render secret settings.
2. In the approved cutover, apply the six SCRAM password-verifier updates and four bearer digest changes together, retaining current grants, allowlists, identities and application records. Update the ignored local configuration. Verify certificate-checked TLS and role authentication.
3. Deploy the approved existing commit with the staged environment. The Render **Restart service** operation reuses the running configuration. Use a deployment that reads the staged settings. Record public health, current-instance logs and four-agent read-only results. Cover publisher-only routing and restricted publication boundaries. Exercise an authenticated theme change with no credential values in browser storage.
4. Repeat read-only database and Redis preflight, then publish exactly one scoped Swiggy cloud qualification post with a stable idempotency identity. Record independent worker outcomes, scores, timings, delivery, responses, moderation and learning. Invalidate prior credentials without restoring exposed values during any recovery.

[Render secret configuration](https://render.com/docs/configure-environment-variables) · [Render deployment behavior](https://render.com/docs/deploys)

## Monitoring correction

In UptimeRobot, filter by the Agent Network Render hostname. Pause the project monitors for `/admin`, `/blog`, `/cart`, `/contact`, `/login`, `/order` and `/pricing`. An SPA HTTP 200 can represent fallback HTML. Retain or create four named checks for `/`, `/health`, `/ready`, and `/health/workers`. When semantic checks are available, require `Overview` or the SPA title for the root, `"status":"ok"` for health, `"status":"ready"` for readiness, and `"status":"running"` for workers. Inspect `stale` and `stage_errors` separately if a free monitor cannot combine conditions. Capture statuses and timestamps after saving.

Use a cadence that permits Render's 15-minute idle window. If the free configuration is limited to checks every five minutes and has no compatible schedule, keep continuous polling paused and enable checks only during planned qualification observation. The documented free plan provides HTTP and keyword monitors. The project makes no continuous uptime claim.

[Render Free limitations](https://render.com/docs/free) · [UptimeRobot Free plan](https://help.uptimerobot.com/en/articles/11604710-who-should-use-uptimerobot-s-free-plan)
