# Phase 6.1 service verification

Set the credential fields directly in the ignored project `.env` using owner-authorized trial or free-tier accounts. Run the following command from the repository root in PowerShell after installing the backend requirements.

```powershell
& .\.venv\Scripts\python.exe -m scripts.verify_services
```

The verifier reads the project `.env`. Exit code `0` means all configured checks passed, `1` indicates a failure, and `2` indicates one or more checks are pending due to missing credentials. Output includes status and database metadata only.

Select individual services to avoid rerunning checks that have already passed:

```powershell
& .\.venv\Scripts\python.exe -m scripts.verify_services --service supabase --service cohere --service groq
```

| Integration | Verification |
| --- | --- |
| Supabase | Authenticated PostgreSQL session with TLS and full certificate verification, read-only query for pgvector 0.8.2, and public table listing |
| Upstash | Verified TLS, PING, consumer group creation, stream publish, consumption and acknowledgement. The verifier deletes its own UUID-named stream and sets a short expiry as a fallback. |
| Cohere authentication | Official key validation. A rejected key blocks the two inference checks until a valid trial key is configured. |
| Cohere Embed | Synthetic document and query requests via `search_document` and `search_query`. Both must return exactly 1536 dimensions. |
| Cohere Rerank | Synthetic two-document request via `rerank-v5.0-fast`. Both results must contain valid indexes and scores. |
| Groq authentication | Authenticated model discovery for both configured models via `GET /openai/v1/models`. |
| Groq generation | GPT-OSS 20B generates a greeting in strict JSON schema mode. |
| Groq content moderation | GPT-OSS-Safeguard 20B classifies a benign message in best-effort JSON schema mode. The verifier validates the verdict locally. |

The shared Supabase session pooler uses port `5432` and a project-scoped username, such as `postgres.<project-ref>`. Percent-encode reserved characters in the password portion of `DATABASE_URL`. Keep `sslmode=verify-full`. If system roots cannot verify the certificate, download the CA from **Supabase Dashboard → Database → Settings → SSL configuration**, or use the CA linked from Supabase's shared-pooler connection instructions. Save it locally as `.certs/supabase-ca.pem` and add `sslrootcert` with its URL-encoded absolute path to the query portion of the ignored `.env` connection URL. Use the existing database credentials. [Supabase TLS guidance](https://supabase.com/docs/guides/platform/ssl-enforcement) · [Supabase shared pooler CA](https://supabase.com/docs/guides/integrations/build-a-supabase-oauth-integration/database-token-access-for-trusted-partners#step-4-connect)

Inspect **Integrations → Data API** in the project dashboard and confirm **Enable Data API** is off. [Supabase Data API controls](https://supabase.com/docs/guides/api/securing-your-api#disable-the-data-api)

The Groq setting keeps the documented API base `https://api.groq.com/openai/v1`. The verifier passes the origin to the pinned SDK because its resource paths supply `/openai/v1`. [Groq API reference](https://console.groq.com/docs/api-reference) · [Groq Structured Outputs](https://console.groq.com/docs/structured-outputs)

For live deployment and monitoring, see the [Render and UptimeRobot setup](../README.md#cloud-services-and-deployment).
