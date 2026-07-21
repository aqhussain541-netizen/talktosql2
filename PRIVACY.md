# Privacy — Data Handling in QueryFloor

This document explains what data QueryFloor sends where, what it stores, and
what controls exist over both. It's written for whoever is evaluating this
product on behalf of a customer, or answering a customer's own privacy
questions. It is **not a legal privacy policy** — if you need one of those
(for a public-facing product, a signed DPA, etc.), have it drafted by counsel;
this document is the accurate engineering-level input for that process, not a
replacement for it.

---

## 1. What gets sent to the LLM provider

QueryFloor uses an LLM (configured via `GROQ_API_KEY`/`GROQ_MODEL` — see
`backend/app/sql_generator.py`) for two distinct steps in the query pipeline,
and they send different things:

| Step | What's sent | What's NOT sent |
|---|---|---|
| **SQL generation** (`generate_sql`) | The user's question text, plus the *schema context* — table/column names, business glossary terms, relationship descriptions, table-purpose descriptions | Actual row data. This step runs before any query executes — there is no result data yet to send. |
| **Result summarization** (`summarize_result`) | The question, the result **column names**, and a sample of the actual **result rows** (up to 15) | Nothing beyond that — the raw HTTP response body of the LLM call is not stored anywhere except transiently by the LLM provider per their own policy |

**The result-summarization step is the one that sends real customer data** —
whatever's actually in the rows a query returns. If that's sensitive to a
customer, see §3 for how to turn it off per-connection.

The LLM endpoint itself is configurable (`GROQ_BASE_URL` in `.env`) — nothing
in this codebase assumes traffic must go to one fixed regional endpoint.

## 2. We do not train on customer data

QueryFloor itself has no training or fine-tuning pipeline of any kind — every
LLM call in this codebase is a plain inference request (`chat.completions.create`).
Nothing about a customer's schema, questions, or query results is ever used to
train, fine-tune, or otherwise improve any model this app doesn't run.

That said, **this is a statement about QueryFloor's own code, not about the
LLM provider's data-retention/training policy.** Whether Groq (or whichever
provider `GROQ_BASE_URL` points at) itself retains or trains on API request
content is governed by *their* terms, not this codebase — check the current
provider's API data-usage policy directly, and get that in writing (typically
via their enterprise/business terms) before relying on it for any customer
that cares about this.

## 3. Per-connection control: `send_result_rows_to_llm`

Every connection (each customer's own database, see §4) has a
`send_result_rows_to_llm` setting, **default `true`**:

- **`true`** (default): result rows are sent to the LLM for the plain-language
  summary, as described in §1.
- **`false`**: `summarize_result()` is never called for this connection —
  result rows never reach the LLM for that step. The frontend computes a
  simple summary itself instead, purely from data already in the browser (row
  count + column names — see `src/App.jsx`'s `summarizeResultClientSide`).

This does **not** affect SQL generation (§1) — that step never sends row data
regardless of this setting, since there's no result yet at that point in the
pipeline.

Toggle it per connection in the admin UI (Connections list — "Rows → LLM: on/off"),
or via `PATCH /connections/{id}/privacy-settings`. Set the default at creation
time with `send_result_rows_to_llm: false` in the `POST /connections` body.

## 4. Tenant isolation

"Tenant" in QueryFloor's current architecture means **one customer's
database connection** (see `PROJECT_DOCUMENTATION.md` for the full
multi-tenancy model — this is many *users* isolated by role within one
deployment, not many separate customer *organizations* sharing one
deployment). Isolation between connections and between users is enforced in
several independent layers:

- **Row/column access rules** (`access_rules.py`) — an admin can hide entire
  tables or specific columns from a user group, and enforce "only your own
  rows" filtering, all applied before a query ever reaches the LLM or the
  customer database.
- **Chat history isolation** — every chat session, message, and piece of
  feedback is scoped to the user who created it at the database-query level
  (never just checked after fetching by id) — see `backend/tests/test_idor.py`
  for the regression coverage.
- **Credential isolation** — each connection's database credentials are
  encrypted independently (§5) and only decrypted in-memory for that specific
  connection's own queries.
- **Dashboard tiles** — the Dashboards feature saves a *snapshot* of a query
  result (columns + rows + visualization JSON) as a tile at save time
  (`dashboards`/`dashboard_tiles` tables). This stores actual result rows **at
  rest** — the same row-data-at-rest class as `LLMCallLog`'s captured summary
  rows. Dashboards are **private per-user**: every read and write filters by
  `user_id` at the query level, so cross-user *and* cross-org access both
  return 404 (same IDOR posture as chat history above), and the
  `organization_id` on a dashboard is stamped from the owning user, never
  trusted from request input. There is **no automatic retention/scrub sweep for
  dashboard tiles yet** — a tile keeps its snapshotted rows until the owning
  user deletes the tile or its dashboard.

## 5. Encryption

| What | At rest | In transit |
|---|---|---|
| User passwords | bcrypt (one-way hash, never stored or logged in plaintext) | N/A — sent once at login/signup over HTTPS (see below) |
| Customer database credentials | Fernet-encrypted (`ENCRYPTION_KEY`), decrypted only in-memory when opening a connection | Standard driver-level TLS to the customer's own database, where that database supports it (configure this on the database side — QueryFloor doesn't downgrade or force a connection type) |
| BigQuery service-account JSON | Fernet-encrypted (`ENCRYPTION_KEY`, same key/path as DB credentials — stored in `connections.encrypted_extra_secret`), decrypted only in-memory at connect-build time and passed to the driver as `credentials_info` — never logged, never returned in an API response (admin responses expose only a `service_account_configured: true` marker) | Driver-level TLS to Google BigQuery |
| API keys | SHA-256 hash only — the plaintext is never stored anywhere, shown once at creation | Sent as a header value, same transport security as everything else below |
| Session tokens (JWT) | Signed, not encrypted (standard JWT) — contains only a user id and role, no sensitive data | Sent over HTTPS |
| All API traffic | — | **This app does not terminate TLS itself.** `deploy/nginx-textsql.conf` is provided as an HTTPS-terminating reverse proxy — TLS is a deployment configuration responsibility. Verify the actual deployed instance only accepts HTTPS before handling real customer data. |

## 6. Audit logging

Every request is logged (structured JSON, see `backend/app/logging_config.py`)
with: method, path, status code, latency, **caller identity** (user id or
"api-key"/"anonymous"), **timestamp**, and client IP — see `main.py`'s
`log_requests` middleware. Every chat query additionally gets a full audit
row (`QueryLog`): question, generated SQL, status, row count, token usage,
timestamp — visible to admins via `GET /audit-log`.

Logs currently go to stdout (JSON) — wiring that into a centralized,
retained log store (CloudWatch/Loki/Datadog/etc.) is a deployment-time step,
not something this codebase does automatically. `SENTRY_DSN` is
integration-ready for error tracking if you want that separately.

## 6a. Cloud-warehouse connectors (Snowflake / BigQuery)

- **BigQuery has no DB-side statement timeout QueryFloor can set**, and a
  running BigQuery job cannot be cancelled from the app — only the 30s
  wall-clock cutoff (`query_executor.py`) applies, which frees the API thread
  but leaves the BQ job running server-side. **BigQuery queries are billed by
  bytes scanned**, so a large/expensive query can incur cost even after the API
  has stopped waiting for it. Use a least-privilege service account (BigQuery
  Data Viewer + Job User, no Data Editor) and be aware of the billing model.
  For this reason the read-only probe does NOT run a write test on BigQuery
  (DML is billed and can't be rolled back) — it returns "unknown" with guidance
  instead.
- **Snowflake** gets a real session-level statement timeout
  (`STATEMENT_TIMEOUT_IN_SECONDS`), same 30s clamp as the other server DBs.
- The BigQuery service-account credential JSON is encrypted at rest — see §5.

## 7. What this document does not cover

- A signed Data Processing Agreement (DPA) or similar contractual privacy
  commitment — that's a legal document, not this file.
- Data residency guarantees — where data physically lives depends entirely on
  where you deploy this (your own database's host, wherever `APP_DB_URL`
  points, and whichever region the LLM provider's endpoint routes to).
- Data subject access/deletion request handling (e.g. GDPR/CCPA workflows) —
  not automated by this codebase today; would need to be built or handled
  manually against the underlying tables in §4 of `PROJECT_DOCUMENTATION.md`.
