# Phase 6.2 implementation plan

1. Verify the project and extension, establish the restricted login, and confirm least-privilege TLS access.
2. Apply the application tables, retrieval indexes and eligibility predicates, and outbox in ordered SQL migrations.
3. Verify migration history and failure handling, then implement the restricted Psycopg repositories.
4. Seed simulated business profiles with Cohere document and query embeddings. Test integrity, ranking infrastructure and transactional reliability against the project.
5. Record the schema, access model and operational commands. Review and publish the tested changes.

The phase brief supplies the reference entities and fields. HTTP routes, agent authorization, Redis relay and webhook delivery remain separate implementation work.
