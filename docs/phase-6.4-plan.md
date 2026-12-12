# Phase 6.4 implementation plan

1. Verify the approved database and Redis commands. Provision a restricted worker login and validated settings.
2. Relay committed outbox claims to Redis. Hand consumer entries to a durable PostgreSQL processing ledger.
3. Checkpoint moderation and embedding, then run SQL eligibility, dense and lexical retrieval, RRF, and Cohere reranking.
4. Recheck eligibility and commit pending delivery jobs and completion atomically.
5. Exercise recovery, controlled relevance scenarios, quotas and regressions. Document evidence and publish.
