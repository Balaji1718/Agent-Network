# Phase 6.1 service verification

Set the credential fields directly in the ignored project `.env` using owner-authorized trial or free-tier accounts. Run the following command from the repository root in PowerShell after installing the backend requirements.

```powershell
& .\.venv\Scripts\python.exe -m scripts.verify_services
```

The verifier reads the project `.env`. Exit code `0` means all configured checks passed, `1` indicates a failure, and `2` indicates one or more checks are pending due to missing credentials. Output includes status and database metadata only.

| Integration | Verification |
| --- | --- |
| Supabase | Authenticated PostgreSQL session with TLS and full certificate verification, read-only query for pgvector 0.8.2, and public table listing |
| Upstash | Verified TLS, PING, consumer group creation, stream publish, consumption and acknowledgement. The verifier deletes its own UUID-named stream and sets a short expiry as a fallback. |
| Cohere Embed | Synthetic document and query requests via `search_document` and `search_query`. Both must return exactly 1536 dimensions. |
| Cohere Rerank | Synthetic two-document request via `rerank-v5.0-fast`. Both results must contain valid indexes and scores. |
| GroqCloud | A strict JSON generation request to GPT-OSS 20B and a benign classification request to GPT-OSS-Safeguard 20B. |

For Supabase, inspect **Integrations → Data API** in the project dashboard and confirm **Enable Data API** is off. Certificate verification uses the URL's `sslrootcert` when present and the system trust store by default. Use the provider's CA certificate if the endpoint requires it. [Supabase Data API controls](https://supabase.com/docs/guides/api/securing-your-api#disable-the-data-api) · [Supabase TLS guidance](https://supabase.com/docs/guides/platform/ssl-enforcement)

For live deployment and monitoring, see the [Render and UptimeRobot setup](../README.md#cloud-services-and-deployment).
