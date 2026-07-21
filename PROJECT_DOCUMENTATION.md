# QueryFloor — Software Documentation

**General-purpose text-to-SQL tool** — connect any business database (not tied to any one industry) and query it in plain language.
Last updated: July 2026 · Backend: FastAPI (Python) · Frontend: React + Vite

---

## 1. What this software does

A user asks a question in plain English/Hinglish (e.g. *"total sales dikhao is region ke against"*). The system:

1. Looks up the connected database's schema
2. Resolves business terms and finds relevant tables/relationships
3. Sends everything to an LLM (Groq) to generate a SQL `SELECT` statement
4. Validates the SQL is safe (read-only, no dangerous keywords)
5. Executes it against the customer's database (via a role-restricted connection)
6. Returns results + a plain-language summary

This works against any relational schema — retail, finance, logistics, SaaS metrics, or anything else — there's nothing industry-specific baked into the pipeline; the Business Glossary/Semantic Layer features (§2) are what let an admin teach it a particular business's own vocabulary, whatever that business is.

Multi-tenant: each customer connects their own database (`connections` table), and access is controlled per-user-group via row/column-level rules. See `PRIVACY.md` for exactly what data is sent to the LLM provider and what controls exist over that.

---

## 2. Architecture — the query pipeline

```
User Question
     ↓
Schema Fetcher          (app/schema_fetcher.py)     — reads live DB structure
     ↓
Relationship Analyzer    (app/relationship_analyzer.py) — naming-convention join detection
     ↓
Business Glossary        (app/glossary.py + glossary_generator.py) — domain term → table/column
     ↓
Semantic Layer           (app/semantic_layer.py)    — table purposes + combines everything above
     ↓
Prompt Builder           (app/prompt_builder.py)    — assembles final LLM messages
     ↓
LLM (Groq)                (app/sql_generator.py)     — generates SQL
     ↓
SQL Validator             (app/sql_validator.py)     — blocks anything but SELECT
     ↓
Query Executor            (app/query_executor.py)    — runs it, with timeout protection
     ↓
Result + Summary
```

**Key design principle**: every LLM-assisted step (Relationship Analyzer, Business Glossary Generator, Semantic Layer) produces *suggestions only*. Nothing reaches a real query until an admin reviews and confirms it in the UI. This prevents an LLM hallucination from silently corrupting how the system understands the customer's data.

**Privacy note**: only the question text and schema context are sent to the LLM — **result rows are never sent** (the old summarization step that did has been removed). See `PRIVACY.md` for exactly what's sent at each step; the per-connection `send_result_rows_to_llm` flag is retained but now moot.

---

## 3. Backend modules (`backend/app/`)

| File | Responsibility |
|---|---|
| `main.py` | All API routes, request handling, orchestrates the full query pipeline |
| `models.py` | SQLAlchemy ORM models (see §5) + self-migrating `init_db()` |
| `config.py` | All environment-driven settings, with production safety checks |
| `auth.py` | Password hashing, JWT creation/validation, API key hashing/lookup — `get_current_user` accepts EITHER a JWT bearer token OR an `X-API-Key` header |
| `sso.py` | Generic OIDC client — discovery/JWKS fetching+caching, authorize-URL building, code-for-token exchange, ID token verification, signed CSRF `state` (see §13) |
| `saml.py` | SAML 2.0 SP client (SP-initiated only) — thin adapter over `python3-saml`: AuthnRequest building, Response/Assertion signature verification, NameID/attribute extraction. Reuses `sso.py`'s CSRF `state` as RelayState rather than duplicating it (see §13) |
| `sso_code_store.py` | One-time login code hand-off between the SSO callback redirect and the frontend's token exchange (Redis-or-memory, same pattern as `rate_limiter.py`) — shared by both OIDC and SAML |
| `security.py` | Encrypts/decrypts customer DB passwords (Fernet) |
| `db_connector.py` | Builds SQLAlchemy engines for customer DBs (Postgres/MySQL/MSSQL/SQLite + Snowflake/BigQuery); caches one pooled engine per connection_id (`get_cached_engine`, or `engine_for_connection(conn)` from an ORM row) instead of opening a fresh pool every request. The two cloud-warehouse drivers are OPTIONAL extras (`backend/requirements-cloud.txt`) and are **lazy-imported** inside their provider branch — the module imports fine (and the whole app/test suite runs) with neither installed; a cloud connection used without its driver raises a clear "requires '…'" error |
| `input_sanitizer.py` | Identifier validation (table/column names that get concatenated into raw SQL) + free-text control-character stripping (chat questions, names) |
| `schema_fetcher.py` | Reads table/column/FK metadata from a customer DB; naive keyword-based table relevance scoring |
| `relationship_analyzer.py` | Detects likely joins via column-naming convention where no FK constraint exists |
| `glossary.py` | Matches business terms in a question against confirmed glossary entries |
| `glossary_generator.py` | LLM-assisted auto-suggestion of glossary terms from schema |
| `semantic_layer.py` | LLM-assisted table-purpose descriptions; combines schema+relationships+glossary into one context block |
| `prompt_builder.py` | Assembles the final system+user messages sent to the LLM |
| `sql_generator.py` | Calls Groq to generate SQL from the assembled prompt |
| `sql_validator.py` | SELECT-only enforcement, blocked-keyword check, row-limit enforcement, aggregate/WHERE detection |
| `query_executor.py` | Executes validated SQL with dialect-specific + universal timeout protection |
| `cache_manager.py` | Caches repeated identical queries |
| `access_rules.py` | Row/column-level access rules per user group |
| `capabilities.py` | Role-level feature gating (e.g. can this group run aggregate queries?) |
| `rate_limiter.py` | Per-user query rate limiting + IP-based login brute-force protection (in-memory or Redis) |
| `logging_config.py` | Structured JSON logging |

---

## 4. Frontend (`src/`)

- **`api.js`** — single source of truth for all backend API calls. On any `401` response it clears the stored session AND dispatches a `window` `auth:expired` event, so an expired/invalidated token drops the user back to the login screen immediately instead of leaving a stale chat UI on screen.
- **`App.jsx`** — main React app: chat interface + full Admin panel (Connections, Access Rules, Capabilities, Users, Relationship Analyzer, Business Glossary, Semantic Layer, SQL Prompt editor, Audit Log). Listens for `auth:expired` and shows "Your session expired — please log in again." on the login screen. Every query result with rows has a **Download CSV** button (client-side, from the already-fetched/already-access-controlled result — no extra backend round trip). Signup always requests `group: "admin"`; the backend only ever actually grants it to the very first account on a fresh deployment (see §6 Security), so this is what lets a brand-new deployment's first admin be created through the product UI at all, instead of requiring a raw API call or `promote_admin.py`.
- Interactive elements carry `data-testid` attributes (login form, nav, chat input/send, connection form, user menu/logout, CSV export button) for the Playwright e2e suite in `e2e/` (see §9).

Config: `VITE_API_URL` in the frontend's `.env` points to the backend.

---

## 5. Database schema (app's own metadata DB — SQLite by default)

This is **not** the customer's data — it's QueryFloor's own operational database.

| Table | Purpose |
|---|---|
| `users` | Login accounts, group (role) membership, `is_active` (admin-disable flag — checked on every request, not just at login), `sso_subject`/`sso_provider` (set when provisioned/linked via SSO — see §13) |
| `api_keys` | Long-lived enterprise-integration credentials (`X-API-Key` header, alternative to a JWT). Only a SHA-256 hash is stored; the plaintext key is shown exactly once, at creation |
| `connections` | Saved customer DB connections (password stored encrypted); `db_type` is postgresql/mysql/sqlite/mssql/**snowflake**/**bigquery**; `extra_params` (nullable JSON of NON-secret cloud-warehouse metadata — Snowflake account/warehouse/schema/role, BigQuery project/dataset) and `encrypted_extra_secret` (nullable, Fernet-encrypted BigQuery service-account JSON) are NULL for the four original types; `send_result_rows_to_llm` (default `true`) — see §14 and `PRIVACY.md` |
| `access_rules` | Row/column visibility rules per group per connection |
| `role_capabilities` / `user_capability_overrides` | Feature-level permission gating |
| `user_identity_map` | Maps a QueryFloor user to their identity in the customer's own data (for "my own records" style rules) |
| `chat_sessions` / `queries` (QueryLog) | Chat history + full audit trail (question, post-filter `generated_sql`, the RAW pre-row-level-filter `raw_generated_sql` used for refreshable tiles, tokens used, status) |
| `dashboards` / `dashboard_tiles` | Private per-user saved result tiles; a tile can be **refreshable** — it stores the source connection + RAW generated SQL (`sql_text`, server-captured, never client-supplied, never returned to any client) + question, so it can be re-run through the full security gate |
| `query_cache` | Repeat-question cache — **always-fresh**: stores the RAW generated SQL (`raw_generated_sql`), NOT result rows (`result_json` is written empty — no rows at rest). A hit re-runs the cached SQL through the same authorize+execute gate for the current user (fresh, re-authorized rows), skipping only the LLM. TTL bounds SQL-reuse age, not data staleness. See §14 |
| `app_settings` | Key-value store — currently used for the admin-editable SQL system prompt |
| `business_glossary_terms` | Domain term → table/column mappings (status: suggested/confirmed/rejected) |
| `inferred_relationships` | Naming-convention-detected joins (status: suggested/confirmed/rejected) |
| `table_descriptions` | Business-purpose description per table (status: suggested/confirmed/rejected) |

`init_db()` in `models.py` is **self-migrating**: it auto-adds new columns to existing tables on startup (tested against a simulated pre-migration DB — existing data is preserved).

---

## 6. Security measures

| Measure | Detail |
|---|---|
| Password hashing | bcrypt |
| Customer DB passwords | Encrypted at rest (Fernet), decrypted only in-memory when connecting |
| JWT session tokens | Signed with `JWT_SECRET_KEY` |
| SSO (OIDC & SAML) | Two independent, optional, off-by-default SSO mechanisms. OIDC: enable by setting `OIDC_ISSUER_URL`/`OIDC_CLIENT_ID`/`OIDC_CLIENT_SECRET`/`OIDC_REDIRECT_URI` (works with Okta, Azure AD/Entra, Google Workspace, or any standard OIDC provider). SAML (SP-initiated only): enable by setting the five `SAML_*` vars. See §13 |
| API key auth | `X-API-Key` header, alternative to a JWT for enterprise server-to-server integrations. `get_current_user` accepts either. Only a SHA-256 hash is stored (`app/auth.py`); revoking sets a flag, doesn't delete the row (audit trail preserved) |
| Account disable | Admins can set `is_active=False` on a user (`PATCH /users/{id}/status`) — checked on **every** authenticated request (both JWT and API key paths), not just at login, so a disabled account's existing token stops working immediately |
| Production key enforcement | App **refuses to start** under `ENV=production` if `JWT_SECRET_KEY`/`ENCRYPTION_KEY` are missing — no silent insecure fallback |
| Signup privilege escalation | Only the very first account (empty `users` table) can become admin via signup; every account after that is forced to `"user"` regardless of what the request asks for. The frontend always *requests* `group: "admin"` on signup — safe, because the backend is what actually enforces the one-time-only rule |
| Login brute-force | IP-based rate limiting (5/min, 20/hour by default) on `/auth/login` and `/auth/signup` |
| Query rate limiting | Per-user (10/min, 300/day by default) on `/chat/query` — protects LLM cost and customer DB load. Redis-backed (`REDIS_URL`) when set, so the limit is correctly shared across multiple uvicorn workers/instances instead of being multiplied by worker count; falls back to in-memory automatically when unset |
| Input sanitization | `app/input_sanitizer.py` — free-text fields (chat question, names) have control characters stripped and length-bounded (`ChatQueryIn.question` capped at 2000 chars); admin-supplied identifiers that get concatenated directly into raw SQL (`AccessRuleIn`/`IdentityMapIn` table/column/owner-column names, used by `access_rules.py`'s row-level-filter rewriting) are validated against a plain alphanumeric/underscore pattern, rejecting anything injection-shaped |
| IDOR protection | Chat sessions, chat history, and query feedback are all scoped to `current_user.id` at the query-filter level (never just checked after fetching by raw id) — covered by `backend/tests/test_idor.py` |
| SQL injection / destructive queries | Multi-layer: LLM only ever shown a read-only framing → `sql_validator.py` blocks non-SELECT and blocked keywords → query runs through a read-only DB role |
| CORS | Configurable via `FRONTEND_URLS`, not hardcoded to localhost |
| Query timeout | Real server-side cancellation on Postgres/MySQL; universal wall-clock cutoff as a fallback for any DB dialect (including MSSQL). **Hard-capped at 30s** regardless of `.env` values — `QUERY_TIMEOUT_SECONDS` and `QUERY_HARD_TIMEOUT_SECONDS` are both clamped in `config.py`, and `query_executor.py` clamps again defensively — no query can hold a customer-DB connection open longer than that even with a misconfigured `.env` |
| Audit trail | Every request logged (JSON) with method/path/status/latency/**caller identity**/**timestamp**/client IP (`main.py`'s `log_requests` middleware) — the caller identity is decoded best-effort from the JWT/API-key header without a DB round trip, for audit visibility only (never used for authorization) |
| Unhandled errors | A global `@app.exception_handler(Exception)` catches anything a route didn't already turn into an `HTTPException`, logs full structured context (path, caller, exception type, traceback), and returns a generic 500 to the client — never leaks internals like a stack trace or DB connection string |

---

## 7. Environment variables (`.env`)

```bash
# Core
APP_DB_URL=sqlite:///./app_data.db
JWT_SECRET_KEY=<generate: python -c "import secrets; print(secrets.token_hex(32))">
ENCRYPTION_KEY=<generate: python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())">
GROQ_API_KEY=<from console.groq.com/keys>
GROQ_MODEL=llama-3.1-8b-instant
GROQ_BASE_URL=                      # optional — empty = the Groq SDK's own default endpoint. Set to point at a region-specific or self-hosted/OpenAI-compatible-proxy endpoint instead.
ENV=production                     # "production" hard-fails on missing secrets above

# Frontend/CORS
FRONTEND_URLS=https://your-frontend-domain.com    # comma-separated for multiple

# Limits
MAX_ROWS=500
QUERY_TIMEOUT_SECONDS=10
QUERY_HARD_TIMEOUT_SECONDS=15
MAX_SQL_GEN_TOKENS=600
CACHE_TTL_MINUTES=30

# Rate limiting
RATE_LIMIT_PER_MINUTE=10
RATE_LIMIT_PER_DAY=300
LOGIN_RATE_LIMIT_PER_MINUTE=5
LOGIN_RATE_LIMIT_PER_HOUR=20

# Optional — scales rate limiting across multiple workers/instances
REDIS_URL=

# Optional — observability
LOG_LEVEL=INFO
SENTRY_DSN=

# Connection pooling for CUSTOMER database engines (db_connector.py caches one
# pooled engine per connection_id — these size each pool; no effect on SQLite
# customer connections, which have no real pool concept)
DB_POOL_SIZE=5
DB_MAX_OVERFLOW=10

# Optional — SSO via generic OIDC. Unset any one of these and SSO is disabled
# (email/password + API keys still work exactly as before). See §13.
OIDC_ISSUER_URL=                    # e.g. https://your-org.okta.com
OIDC_CLIENT_ID=
OIDC_CLIENT_SECRET=
OIDC_REDIRECT_URI=                  # this backend's own /auth/sso/callback, e.g. https://api.yourdomain.com/auth/sso/callback
OIDC_PROVIDER_NAME=sso              # cosmetic label only, shown in the admin Users list

# Optional — SSO via SAML 2.0 (SP-initiated only). A second, independent SSO
# mechanism alongside OIDC above, for IdPs that only speak SAML. Unset any of
# the first five and SAML stays disabled. See §13.
# SAML_IDP_X509_CERT/SAML_SP_PRIVATE_KEY/SAML_SP_CERT are PEM values — quote
# them in .env if they contain literal newlines (python-dotenv supports
# quoted multiline values).
SAML_IDP_ENTITY_ID=
SAML_IDP_SSO_URL=
SAML_IDP_X509_CERT=                 # the IdP's signing certificate (PEM body)
SAML_SP_ENTITY_ID=                  # e.g. https://api.yourdomain.com/auth/saml/metadata
SAML_SP_ACS_URL=                    # this backend's own /auth/saml/acs, e.g. https://api.yourdomain.com/auth/saml/acs
SAML_PROVIDER_NAME=saml             # cosmetic label only, shown in the admin Users list
SAML_EMAIL_ATTRIBUTE=email          # SAML attribute name varies by IdP — override per deployment
SAML_NAME_ATTRIBUTE=name
SAML_SP_SIGN_REQUESTS=false         # optional, most IdPs don't require SP-signed AuthnRequests
SAML_SP_PRIVATE_KEY=                # only used if SAML_SP_SIGN_REQUESTS=true
SAML_SP_CERT=
```

Frontend `.env`:
```bash
VITE_API_URL=https://your-backend-domain.com
```

---

## 8. Deployment

### Docker (recommended for a fresh deployment)

- **`backend/Dockerfile`** — non-root user, `HEALTHCHECK` against `/health`, `--workers` controlled by `WEB_CONCURRENCY` (default 1). Installs `libxmlsec1`/`libxml2` runtime libs (plus `-dev`/`pkg-config`/`build-essential` as a source-build fallback) for `python3-saml`'s SAML support — most other dependencies ship plain manylinux wheels and need no compiler.
- **`docker-compose.yml`** (project root) — backend + Redis + MySQL, wired together (`APP_DB_URL` points at the `mysql` service, `REDIS_URL` at the `redis` service). MySQL and Redis both gate the backend's startup via `depends_on: condition: service_healthy`.
- **`.env.example`** (project root) — copy to `.env`, fill in `JWT_SECRET_KEY`/`ENCRYPTION_KEY`/`GROQ_API_KEY` (compose refuses to start without them — see the `${VAR:?...}` entries in `docker-compose.yml`), then:
  ```bash
  docker compose up -d --build
  ```
  Safe to raise `WEB_CONCURRENCY` above 1 in this setup since `REDIS_URL` is always set — the rate limiter's Redis path is what makes that safe (see §6).

### Bare-metal / systemd (original deployment path, still supported)

- **`deploy/textsql-backend.service`** — systemd unit (auto-restart, single worker — see note below)
- **`deploy/nginx-textsql.conf`** — HTTPS reverse proxy, forwards real client IP (needed for login rate limiting to work correctly)
- **`deploy/backup.sh`** — daily SQLite backup with 30-day retention (tested: backup → restore → data verified intact)

**Important**: keep `--workers 1` in the systemd service unless `REDIS_URL` is configured — the rate limiter's in-memory mode doesn't share state across multiple processes.

---

## 9. Testing

### Backend — pytest (`backend/tests/`), **367 tests, all passing**

| File | Covers |
|---|---|
| `test_sql_validator.py` | SELECT-only enforcement, blocked keywords, row limits, aggregate/WHERE detection |
| `test_relationship_analyzer.py` | Naming-convention join detection, false-positive avoidance |
| `test_glossary.py` | Business term matching, word-boundary correctness |
| `test_rate_limiter.py` | In-memory limiter: sliding-window enforcement, per-key isolation |
| `test_redis_rate_limiter.py` | Redis-backed limiter (via `fakeredis`): same semantics, plus key-prefix isolation between the query and login limiters |
| `test_auth_security.py` | Signup privilege-escalation fix, login brute-force protection, auth flows (end-to-end via real FastAPI TestClient) |
| `test_idor.py` | Cross-user chat session/history access is rejected (404, not leaked data); non-admins blocked from admin-only endpoints |
| `test_api_keys.py` | API key create/use/revoke, scoping to the owning user, rejection of invalid/revoked keys |
| `test_admin_panel.py` | User list includes `is_active`; disable/re-enable immediately affects an already-issued token; self-disable blocked; usage-stats shape, pagination, date-range filtering, and invalid-input rejection |
| `test_input_sanitization.py` | SQL-injection-shaped table/column/owner-column names rejected (422); oversized/empty chat questions rejected; short passwords rejected |
| `test_sso.py` | OIDC SSO disabled by default; state signing (valid/tampered/wrong-purpose); one-time code store; full callback flow with the IdP calls mocked — new-user provisioning (non-admin), link-by-email, disabled-account rejection, invalid state, single-use code exchange |
| `test_saml.py` | SAML SSO disabled by default; full ACS flow with `saml.process_response` mocked — new-user provisioning, link-by-email, disabled-account rejection, missing/invalid RelayState; PLUS two tests with nothing mocked — real signature verification against a self-signed test IdP cert, and an XML Signature Wrapping regression-pin test (a two-Assertion Response is rejected outright) |
| `test_privacy_settings.py` | `send_result_rows_to_llm` defaults to `true`, is settable at creation and via `PATCH /connections/{id}/privacy-settings` (admin-only) — but is now MOOT: a real `/chat/query` proves `summarize_result` is NEVER called and `summary` is `None` regardless of the flag |
| `test_tile_refresh.py` | Refreshable dashboard tiles: server-side capture of RAW SQL from the owner's `QueryLog`; refresh returns fresh rows with NO LLM call; a newly-added blocked-column rule (SQL-level gate) or own_row rule is re-enforced on refresh; deleted-connection / legacy-NULL / tampered-non-SELECT all fail cleanly and preserve the snapshot; cross-user AND cross-org refresh/edit → 404; edit-question regenerates SQL through the same security gate, never summarizes |
| `test_cloud_connectors.py` | Snowflake/BigQuery connectors with NO real drivers installed (fake driver modules via `sys.modules`, mocked `create_engine`/`event.listens_for`): Snowflake URL carries account/warehouse/schema/role; BigQuery passes decrypted `credentials_info`; missing-driver → clear ValueError; service-account JSON encrypted at rest + round-trips; serialization never leaks password/secret; the two new columns self-migrate preserving old rows; `probe_read_only` for BigQuery returns "unknown" without touching the engine; conditional field validation → 400 |
| *(all other existing test files)* | Schema profiling, embeddings, conversation context, learning store, metadata store, permission-error detection, schema retriever, SQL cost estimator, SQL repair, viz planner |

Run with:
```bash
pip install -r requirements-dev.txt
pytest
```

### Frontend — Playwright e2e (`e2e/`), **5 tests, all passing**

| File | Covers |
|---|---|
| `01-query.spec.js` | Runs first (fresh DB → this signup becomes the bootstrap admin): add a SQLite connection, ask a real question through the actual Groq LLM pipeline, verify a result renders, download the CSV export |
| `02-auth.spec.js` | Signup → logout → login again with the same credentials; wrong-password error; duplicate-email rejection |
| `03-multi-tenant.spec.js` | Two independent regular-user browser sessions never see each other's chat sessions, even sharing the same connection |

Run with:
```bash
npm run test:e2e
```
This spins up a real backend (isolated `backend/e2e_test.db`, deleted and recreated fresh on every run — never touches `app_data.db`) and the Vite dev server via Playwright's `webServer`, then drives everything through a real Chromium browser — including a real LLM call, not a mock. `playwright.config.js` relaxes the login/signup rate limit for this run only (the suite naturally signs up/logs in many times in quick succession from `127.0.0.1`; the brute-force limiter itself is covered separately by `test_auth_security.py`).

---

## 10. Known limitations (honest, not hidden)

- **Schema-linking** (`find_relevant_tables`) is naive keyword matching, not embeddings — may miss relevant tables on very large/differently-worded schemas.
- **Query timeout** has real server-side cancellation for Postgres/MySQL only; other dialects (MSSQL, SQLite) rely on a wall-clock cutoff (hard-capped at 30s) that protects the API from hanging but can't guarantee the DB-side query stops running.
- **SAML SSO is SP-initiated only** — IdP-initiated login (starting from the IdP's own app dashboard rather than QueryFloor's login page) is not supported. A deliberate v1 scope decision, not a limitation of the underlying library.
- **SSO has not been tested against a live IdP** — both the OIDC flow (`app/sso.py`) and the SAML flow (`app/saml.py`) are implemented and unit-tested with the identity-provider calls/signatures mocked or self-signed-test-cert-verified (no real Okta/Azure/Google/ADFS tenant was available in this environment), but neither has been verified end-to-end against a real provider. Do that before relying on either for a real customer — see `LIVE_IDP_TEST_GUIDE.md` for the OIDC verification process (a SAML counterpart hasn't been written yet).
- **LLM data flow** — see `PRIVACY.md`. Question text always goes to the LLM (needed to generate SQL); **result rows never do** (the summarization step that used to send them has been removed — the per-connection `send_result_rows_to_llm` flag is now moot). For any customer whose data is regulated (health, financial, or otherwise), still check the LLM provider's own data-handling terms for the question/schema text that is sent.
- **Primary-key detection** in the Relationship Analyzer assumes a column literally named `id` — tables using a different convention won't get relationship suggestions (safe under-suggestion, not a wrong guess).
- **CSV export** is client-side from the already-fetched result set (bounded by `MAX_ROWS`/capability `max_rows` like every other query result) — there's no separate "export more than what's on screen" path, by design.

---

## 11. Admin panel API (enterprise)

All under `require_admin`:

| Endpoint | Purpose |
|---|---|
| `GET /users` | List all users, including `is_active` |
| `PATCH /users/{id}/status` | Disable/re-enable a user (`{"is_active": false}`) — takes effect immediately, can't be used on your own account |
| `GET /admin/usage-stats` | Total/active/disabled user counts, total queries, queries by status, per-user query count + token usage. Supports `start_date`/`end_date` (ISO date/datetime, inclusive) to scope query-derived figures to a window, and `page`/`page_size` to paginate the per-user list (default 50/page, max 500) |

## 12. API key authentication (enterprise integration)

Any authenticated user (JWT or existing API key) can manage their own keys:

| Endpoint | Purpose |
|---|---|
| `POST /api-keys` | Create a new key (`{"name": "..."}`) — plaintext key returned **once**, in this response only |
| `GET /api-keys` | List your own keys (name, prefix, created/last-used timestamps — never the plaintext or full hash) |
| `DELETE /api-keys/{id}` | Revoke a key |

Send the key as `X-API-Key: sk_live_...` instead of an `Authorization: Bearer` header on any endpoint.

---

## 13. SSO (OIDC & SAML)

Two independent SSO mechanisms, each optional and off by default — a
deployment can enable either, both, or neither. Both share the same signed,
short-lived CSRF token (`sso.create_sso_state()`/`verify_sso_state()`, reuses
`JWT_SECRET_KEY` — no server-side session/cookie needed) and the same
one-time login-code hand-off to the frontend (`app/sso_code_store.py`,
`POST /auth/sso/exchange`) — a browser lands back at the frontend with
`?sso_code=...` regardless of which protocol it came through, and the
frontend's exchange step is identical either way. User provisioning/linking
(find-by-subject → link-by-email → auto-provision, first-ever user still
becomes admin per the usual bootstrap rule, disabled accounts rejected) is
also shared, via `main.py`'s `_complete_sso_login` helper — the two flows
only differ in how they extract a verified subject/email/name from their
respective protocol.

### OIDC

Set the four `OIDC_*` env vars (§7) to enable. Works with any provider that
publishes a standard `/.well-known/openid-configuration` discovery document
(Okta, Azure AD/Entra, Google Workspace, etc.).

**Flow** (`app/sso.py`):
1. `GET /auth/sso/login` — redirects the browser to the IdP's authorize endpoint, carrying the signed `state` CSRF token.
2. The IdP redirects back to `GET /auth/sso/callback?code&state` — `state` is verified, `code` is exchanged for tokens, the ID token is verified against the IdP's JWKS (signature, issuer, audience) via `python-jose` (no new OAuth library needed).
3. The callback redirects the **browser** onward to the frontend with a one-time code (`?sso_code=...`) — **never the real session JWT** in a URL.
4. Frontend: `LoginScreen` calls `GET /auth/config` to decide whether to show "Continue with SSO" at all; `App()` watches for `?sso_code=` on mount, exchanges it, and strips it from the URL.

### SAML (SP-initiated only)

Set the five required `SAML_*` env vars (§7) to enable — `SAML_IDP_ENTITY_ID`,
`SAML_IDP_SSO_URL`, `SAML_IDP_X509_CERT`, `SAML_SP_ENTITY_ID`,
`SAML_SP_ACS_URL`. Uses `python3-saml` (OneLogin's toolkit, wraps `xmlsec1`)
rather than hand-rolled XML signature verification — see `app/saml.py`'s
docstring for why (XML Signature Wrapping, SAML's classic vulnerability
class, needs signature verification tied to the exact signed subtree, which
`python3-saml`/`xmlsec1` handle correctly by construction — confirmed by a
regression test in `tests/test_saml.py` that a Response with two Assertions
is rejected outright rather than risking the wrong one being read).

**IdP-initiated SSO is not supported** — login must start from QueryFloor's
own "Continue with SAML SSO" button, not from a link/tile in the IdP's own
app dashboard. A deliberate v1 scope decision (smaller attack surface, fewer
moving parts), not a limitation of the library.

**Flow** (`app/saml.py`):
1. `GET /auth/saml/login` — redirects the browser to the IdP's SSO endpoint with a SAML AuthnRequest, RelayState carrying the same `state` CSRF token OIDC uses.
2. The IdP **POSTs** back to `POST /auth/saml/acs` with `SAMLResponse`/`RelayState` (SAML uses HTTP-POST binding — a form POST, not a query string like OIDC's callback). RelayState is verified, the signed Response/Assertion is verified via `python3-saml` (signature, conditions, audience, destination — all library-checked), and NameID/attributes are extracted (attribute names are IdP-specific — configurable via `SAML_EMAIL_ATTRIBUTE`/`SAML_NAME_ATTRIBUTE`, since e.g. Azure AD/ADFS and Okta use different defaults).
3. Same one-time-code redirect to the frontend as OIDC.
4. `GET /auth/saml/metadata` publishes this SP's metadata XML (entityId, ACS URL, and SP cert if `SAML_SP_SIGN_REQUESTS` is on) — the standard artifact an IdP admin uploads/references when configuring their side of the integration. Not secret; unauthenticated.

A disabled user (`is_active=False`) is rejected at the callback/ACS step for both protocols, same as every other auth path.

**Not yet done** (both protocols): end-to-end verification against a real IdP tenant (see §10). SAML additionally doesn't support IdP-initiated login or SP-signed AuthnRequests by default (`SAML_SP_SIGN_REQUESTS` is available but opt-in — see §7).

---

## 14. Privacy control: result rows are never sent to the LLM

See `PRIVACY.md` for the full picture. As of the "refreshable saved queries"
change, **no code path sends result rows to the LLM at all**. The old
`summarize_result` step (which sent up to 15 real result rows to the provider)
is no longer called from the pipeline — the plain-language summary is computed
deterministically from data already in the browser (`summarizeResultClientSide`
in `src/App.jsx`) or, for WhatsApp, by a local non-LLM helper
(`_deterministic_summary` in `app/main.py`). `summarize_result` still exists in
`app/sql_generator.py` (imported by tests) but is deprecated and unused in
production.

The per-connection `send_result_rows_to_llm` flag (default `true`) and its
`PATCH /connections/{id}/privacy-settings` endpoint are **retained for backward
compatibility but are now MOOT** — the flag no longer changes any behavior,
since result rows never leave this backend for summarization either way.

SQL generation still only ever sends the question and schema — never row data.

### Always-fresh query cache

The repeat-question cache (`query_cache`) is **always-fresh**. A cache HIT (same
connection + user + question text, within TTL) no longer replays stored rows —
in fact no rows are stored at rest anymore (`result_json` is written empty, a
privacy improvement). Instead a hit re-runs the cached RAW SQL
(`raw_generated_sql`) through the **exact same authorize+execute security gate**
(`_authorize_filter_execute`) as the current user — re-validating SELECT-only,
blocked tables/columns, capabilities, row-level ownership filters, row limit,
and cost — so the returned rows are always freshly fetched AND re-authorized.
What a hit skips is the LLM (`generate_sql`); `from_cache: true` now means "the
LLM was skipped", **not** "these are stale rows". If the cached SQL no longer
validates/executes for the current user (e.g. a column was blocked, or the
schema changed), the request falls through to normal regeneration through the
same gate. The cache key still includes `user_id`, so one user's entry is never
served to another. `CACHE_TTL_MINUTES` now bounds how long the same generated
SQL is reused before forced regeneration (to pick up schema/glossary/semantic
changes), **not** data staleness. This mirrors the refreshable-tile path below.

### Refreshable saved dashboard tiles

A dashboard tile saved from a chat result can be **refreshed**: it stores (server-
side only) the connection and the RAW pre-row-level-filter generated SQL,
captured from the user's own `QueryLog` (`queries.raw_generated_sql`) — never
from the client, which only ever sees the redacted post-filter SQL.
`POST /dashboards/{id}/tiles/{tile_id}/refresh` re-runs that RAW SQL through the
FULL authorize+execute security gate from scratch for the current user
(re-validating SELECT-only, re-checking blocked tables AND columns via the new
SQL-level `sql_validator._enforce_blocked_columns`, re-checking capabilities, and
re-applying the user's row-level ownership filters) and overwrites the snapshot;
any failure leaves the snapshot untouched. `PATCH /.../tiles/{tile_id}/question`
regenerates SQL from a new question through the same gate. The raw `sql_text` is
never returned to any client — only a `refreshable` boolean. Chat + refresh +
edit-question all share one module-level security path (`_authorize_filter_execute`
in `app/main.py`).

---

## 16. Scheduled Reports

Recurring, unattended delivery of a saved natural-language QUESTION's result out
via email and/or WhatsApp. A user schedules a question against a connection
(daily or weekly, at a UTC time); at fire time the FULL `/chat/query` pipeline is
re-invoked **in-process as the report's owner** (`app/scheduler.py`), so every
security gate applies exactly as if the owner had asked the question
interactively — schema linking, blocked tables/columns, capabilities, row-level
filters, cost estimator, SELECT-only, per-org LLM. Nothing here widens the query
surface; it only re-runs an already-authorized question on a timer, then emails
the HTML table + full CSV and/or WhatsApps a compact summary.

**Modules**: `app/scheduler.py` (pure `_compute_next_run_at`; `run_due_reports`
tick; `_run_one_report` fire-time execution), `app/email_sender.py` (stdlib
`smtplib`, no new dependency), `app/whatsapp_sender.py` (Twilio Messages API,
reuses the `TWILIO_*` creds), `app/report_formatting.py` (pure CSV/HTML/WhatsApp
formatting).

**Fire-time re-authorization (the security crux)**: the in-process call bypasses
the `get_current_user` dependency, so `_run_one_report` re-checks, at fire time
(not create time): owner exists AND `is_active`; owner's org `is_active`;
connection still owned (`get_owned_connection`) AND still group-accessible
(`user_can_access_connection`). Any failing → the run is **skipped without
executing any query**. Blocked/access/rate-limit `HTTPException`s from
`chat_query` are translated into a recorded status, never propagated.

**Tick / double-fire model**: an external cron POSTs `/internal/run-scheduled`
with the `X-Scheduler-Secret` header (constant-time compared to
`SCHEDULER_TICK_SECRET`; unset → 503 fail-closed; bad/missing → 403). Each due
report is claimed by a portable compare-and-set `UPDATE` (advance `next_run_at`
WHERE it's still due) that only proceeds if exactly one row changed — so two
overlapping ticks or two workers can never both fire the same report (works on
SQLite AND MySQL). The claim commits BEFORE delivery. Any single report's failure
is caught and recorded (row `last_status`/`last_error` + a `ScheduledReportRun`
audit row) and never aborts the tick.

**Endpoints** (all owner-scoped, `get_current_user`; a report is private to its
owner — 404 for anyone else, same IDOR posture as Dashboards):
`POST /scheduled-reports`, `GET /scheduled-reports`, `GET /scheduled-reports/{id}`,
`PATCH /scheduled-reports/{id}`, `DELETE /scheduled-reports/{id}`,
`POST /scheduled-reports/{id}/run-now` (test delivery of your own report), plus
the unauthenticated-but-secret-gated `POST /internal/run-scheduled`. `user_id`
and `organization_id` are STAMPED from the caller, never from the body.

**New tables** (auto-created by `create_all`, no migration code): `scheduled_reports`
(the schedule + owner/org stamp + `next_run_at` double-fire guard + last-run
status) and `scheduled_report_runs` (append-only audit, bounded 90-day retention
sweep mirroring the LLM-log sweep). **New env vars** (all optional, unset =
disabled; no new production hard-fail): `SMTP_HOST`/`SMTP_PORT`/`SMTP_USER`/
`SMTP_PASSWORD`/`SMTP_FROM`/`SMTP_USE_TLS` (`EMAIL_ENABLED` = host+from set),
`SCHEDULER_TICK_SECRET`, `SCHEDULER_IN_PROCESS`; WhatsApp reuses `TWILIO_*`
(`WHATSAPP_ENABLED`).

**Privacy**: this is a recurring, unattended EGRESS of result rows OUT of the
deployment (email/WhatsApp) — owner-opt-in per report, channels off unless
configured; the CSV holds the full access-controlled result. See `PRIVACY.md`
§6b. Frontend: a "Reports" section (`ReportsView` in `src/App.jsx`) with a
create form + list (pause / delete / run-now), `data-testid`-tagged.

## 15. Current status

Solid, tested (367 backend + 5 e2e tests, all passing), production-safe for **one paying customer** with hands-on support, with real enterprise-hardening in place: input sanitization, IDOR-tested authorization, disabled-account enforcement, structured audit logging, a global error handler, Redis-backed rate limiting, pooled customer-DB connections, a 30s hard query-timeout ceiling, an admin panel (user disable + usage stats), API key auth for integrations, SSO (OIDC & SAML), a per-connection LLM-data-flow privacy control, CSV export, and a Docker Compose deployment path (Redis + MySQL + backend). Not yet "enterprise" in the sense of self-serve at scale across many separate customer *organizations* sharing one deployment (this app's multi-tenancy model today is many *users* within one deployment, isolated by role/rules — see §10 for what a true multi-org SaaS model would still need, e.g. per-organization data partitioning). See `PRIVACY.md` before connecting any database with sensitive data — there's a data-flow decision to make about what reaches the LLM provider.
