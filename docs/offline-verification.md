# Offline Verification Baseline

Verified on 2026-12-24 with no live-service environment flags set.

| Check | Result |
|---|---|
| Backend dependency install | Passed |
| Backend tests | 118 passed |
| Integration tests | 3 passed, 29 skipped |
| Frontend dependency install | Passed |
| Vite production build | Passed |
| Playwright tests | 31 passed, 3 skipped |

The skipped integration and Playwright tests require opt-in live-service configuration. No Supabase, Redis, PostgreSQL, Cohere, Groq, or other live-service call was made.
