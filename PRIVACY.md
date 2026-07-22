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
`backend/app/sql_generator.py`) in the query pipeline, and **only ever sends the
question text plus schema context — never result row data**:

| Step | What's sent | What's NOT sent |
|---|---|---|
| **SQL generation** (`generate_sql`) | The user's question text, plus the *schema context* — table/column names, business glossary terms, relationship descriptions, table-purpose descriptions | Actual row data. This step runs before any query executes — there is no result data yet to send. |
| **SQL repair** (`repair_sql`, only on an execution error) | The question, the failing SQL, the DB error message, and the same schema context as above | Actual row data. |

**No result rows are ever sent to the LLM.** The old "result summarization"
step (`summarize_result`) that sent up to 15 real result rows to the provider
has been removed from the pipeline entirely — the plain-language summary is now
computed deterministically from data already in the browser
(`summarizeResultClientSide` in `src/App.jsx`) or, for WhatsApp, by a local
non-LLM helper (`_deterministic_summary` in `backend/app/main.py`). This is a
strict privacy improvement: the one step that used to transmit real customer
row data no longer exists.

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

## 3. Per-connection control: `send_result_rows_to_llm` (retained but now MOOT)

Every connection (each customer's own database, see §4) still has a
`send_result_rows_to_llm` setting (**default `true`**), and its
`PATCH /connections/{id}/privacy-settings` endpoint still works — but as of the
"refreshable saved queries" change it **no longer changes any behavior**.
Because no code path sends result rows to the LLM at all anymore (§1), the flag
is now a no-op either way: result rows never leave this backend for
summarization regardless of its value. The column and endpoint are kept only for
backward compatibility (existing deployments/integrations that set it) — you can
safely ignore this setting.

This never affected SQL generation (§1), and there is nothing left for it to
gate.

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
- **Dashboard tiles** — a dashboard tile stores only what's needed to RE-RUN a
  query — its connection + the RAW generated SQL (`dashboard_tiles.sql_text`)
  + the question — captured **server-side** from the user's own `QueryLog`
  (never supplied by the client, which only ever sees the redacted post-filter
  SQL). **Result rows are never stored at rest**: `columns_json`/`rows_json`
  are always written empty and are never populated by save, refresh, or
  edit-question — every view fetches live data on demand instead, and nothing
  is written back after a refresh. (A tile saved by an earlier version of this
  feature may still hold its original frozen snapshot; that existing data
  isn't retroactively cleared, but no new tile ever stores result data.) The
  raw SQL itself is **never returned to any client** — only a `refreshable`
  boolean is exposed. Dashboards are **private per-user**: every read and
  write filters by `user_id` at the query level, so cross-user *and* cross-org
  access both return 404 (same IDOR posture as chat history above), and the
  `organization_id` on a dashboard is stamped from the owning user, never
  trusted from request input.
  - **Refresh/edit-question** re-run that SQL through the full
    authorize+execute security gate from scratch for the current user
    (re-checking blocked tables/columns, capabilities, and re-applying the
    user's row-level filters) every single time a tile is viewed or refreshed,
    so a tile can never surface data the current user isn't presently allowed
    to see, even if access rules changed after the tile was saved.
- **Query cache** (`query_cache`) — the repeat-question cache is now
  **always-fresh** and **stores no result rows at rest** (a privacy
  improvement: `result_json` is written empty). A cache HIT does **not** replay
  stored rows; it re-runs the cached RAW SQL through the exact same
  authorize+execute security gate as the current user — re-checking blocked
  tables/columns, capabilities, and re-applying the user's row-level filters —
  so a cached question can never surface data the current user isn't presently
  allowed to see, even if access rules changed after it was cached. The cache
  key still includes the `user_id`, so one user's cache entry can never be
  served to another. `from_cache: true` in a chat response now means only "the
  LLM (SQL generation) was skipped", **not** "these are stale stored rows". The
  cache TTL (`CACHE_TTL_MINUTES`) bounds how long the same generated SQL is
  reused before forced regeneration (to pick up schema/glossary/semantic
  changes), **not** how stale the data can be — the data is always re-fetched
  live.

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

## 6b. Scheduled Reports — recurring, unattended data EGRESS

- Scheduled Reports (`app/scheduler.py`) re-run a saved question on a timer and
  **push the result OUT of this backend** — as an HTML table + full-CSV
  attachment by email, and/or a compact summary by WhatsApp. This is a genuine
  new egress path: result rows leave the deployment on a recurring, unattended
  basis, unlike an interactive query (which only ever returns rows to the
  requesting browser). It is **owner-opt-in per report** — nothing is scheduled
  unless a user explicitly creates a schedule.
- **The delivered data is the SAME access-controlled result the owner would see
  interactively.** At every fire the full pipeline is re-invoked *as the owner*
  (`_run_one_report`): the owner's `is_active` flag, their org's `is_active`
  flag, connection ownership, and group-level access are ALL re-checked at fire
  time, and blocked tables/columns + row-level filters + capabilities are
  re-applied. A disabled owner, suspended org, or lost access → the run is
  skipped and nothing is sent. The CSV attachment therefore contains only rows
  the owner is currently authorized to see — but it does leave the backend, so
  treat the recipient email/WhatsApp number as a data-egress destination.
- **Channels are disabled unless configured.** Email requires `SMTP_*`
  (`EMAIL_ENABLED`); WhatsApp requires the `TWILIO_*` vars (`WHATSAPP_ENABLED`).
  A report targeting an unconfigured channel records a delivery failure rather
  than sending anything.
- **This egress does NOT go to the LLM provider.** Result rows are never sent to
  the LLM at any point (see §1/§3); scheduled delivery sends them straight to
  the configured SMTP/Twilio destination. The question text still reaches the
  LLM to generate SQL, exactly as for an interactive query.
- The tick endpoint (`POST /internal/run-scheduled`) is guarded by a shared
  secret (`SCHEDULER_TICK_SECRET`, constant-time compared) and fails closed
  (503) when unset — an unauthenticated party can't trigger deliveries.

## 7. What this document does not cover

- A signed Data Processing Agreement (DPA) or similar contractual privacy
  commitment — that's a legal document, not this file.
- Data residency guarantees — where data physically lives depends entirely on
  where you deploy this (your own database's host, wherever `APP_DB_URL`
  points, and whichever region the LLM provider's endpoint routes to).
- Data subject access/deletion request handling (e.g. GDPR/CCPA workflows) —
  not automated by this codebase today; would need to be built or handled
  manually against the underlying tables in §4 of `PROJECT_DOCUMENTATION.md`.
