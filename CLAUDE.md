you are restricted to E:\talktosql folder only. 
never go outside this directory. 
never delete any files without asking me first.

---

# QueryFloor — Full Project Documentation

The content below is the complete, current project documentation (kept in sync with `PROJECT_DOCUMENTATION.md` — that file has the same content in a form meant for humans/READMEs; this copy exists so it's automatically loaded into context every session). See also `PRIVACY.md` for the data-handling doc (what's sent to the LLM provider, and the per-connection control over it).

**General-purpose text-to-SQL tool** — connect any business database (not tied to any one industry) and query it in plain language.
Backend: FastAPI (Python) · Frontend: React + Vite

---

## 1. What this software does

A user asks a question in plain English/Hinglish (e.g. *"total sales dikhao is region ke against"*). The system:

1. Looks up the connected database's schema
2. Retrieves the relevant tables (TF-IDF, optionally embeddings), resolves business terms and known join relationships
3. Sends everything to an LLM to generate a SQL `SELECT` statement
4. Validates the SQL is safe (read-only, no dangerous keywords)
5. Executes it against the customer's database (via a role-restricted connection)
6. Returns results + a plain-language summary — computed deterministically, never by sending result rows to the LLM

This works against any relational schema — retail, finance, logistics, SaaS metrics, or anything else — there's nothing industry-specific baked into the pipeline; the Business Glossary/Semantic Layer/Business Metrics features (§2) are what let an admin teach it a particular business's own vocabulary, whatever that business is.

**LLM provider is configurable, not fixed to one vendor.** `app/llm_provider.py` supports Groq, OpenAI, Anthropic (Claude), Google Gemini, and OpenRouter behind one interface (`generate_completion`/`resolve_provider_and_model`) — set `DEFAULT_LLM_PROVIDER` (+ that provider's API key/model env vars, §7) to pick one, with an optional `LLM_FALLBACK_PROVIDER` for resilience. Each organization can also **override** the global default with its own provider/model/API key (`Organization.llm_provider/llm_model/llm_api_key_encrypted`, resolved by `resolve_org_llm`) — e.g. so one customer's usage bills against their own API key instead of the platform's.

**Multi-tenancy is two layers.** The platform hosts many **organizations** (separate companies), each fully data-isolated (§6); within one organization, access is further controlled **per-user-group** via row/column-level rules (Access Rules, Capabilities) — the original single-layer model this app started with. See `PRIVACY.md` for exactly what data is sent to the LLM provider and what controls exist over that.

---

## 2. Architecture — the query pipeline

```
User Question
     ↓
Schema Fetcher          (app/schema_fetcher.py)      — reads live DB structure (cached, see Metadata Store below)
     ↓
Schema Retriever        (app/schema_retriever.py)     — picks the relevant tables: TF-IDF by default, real
                        + app/embedding_generator.py     embeddings as an opt-in upgrade (falls back to TF-IDF
                                                          on any failure — never a hard dependency)
     ↓
Relationship Analyzer    (app/relationship_analyzer.py) — naming-convention join detection (confirmed-only)
     ↓
Business Glossary        (app/glossary.py + glossary_generator.py) — domain term → table/column (confirmed-only)
     ↓
Business Metrics         (BusinessMetric rows)          — canonical KPI formulas an admin authored, injected
                                                           when a question matches (confirmed-only)
     ↓
Semantic Layer           (app/semantic_layer.py)        — table purposes + combines everything above
     ↓
Conversation Context     (app/conversation_context.py)  — last few turns in this session, for follow-up questions
     ↓
Prompt Builder           (app/prompt_builder.py)        — assembles final LLM messages
     ↓
LLM                      (app/llm_provider.py +         — generates SQL (any configured provider)
                          app/sql_generator.py)
     ↓
SQL Validator             (app/sql_validator.py)        — blocks anything but SELECT
     ↓
SQL Cost Estimator        (app/sql_cost_estimator.py)   — blocks/warns on likely-runaway queries before execution
     ↓
Query Executor            (app/query_executor.py)       — runs it, with timeout protection
     ↓  (on an execution error)
SQL Repair                (app/sql_repair.py)           — one guided LLM-assisted repair attempt, then re-validated
     ↓
Result + Summary (client-side/deterministic, never LLM-summarized)
```

**Key design principle**: every LLM-assisted step (Relationship Analyzer, Business Glossary Generator, Semantic Layer) produces *suggestions only*. Nothing reaches a real query until an admin reviews and confirms it in the UI. This prevents an LLM hallucination from silently corrupting how the system understands the customer's data. A confirm/reject/edit/delete on any of these (or a schema refresh) also **clears that connection's query cache** (`app/cache_manager.clear_cache`) immediately — a cached SQL query predates the fix and must not keep being served unchanged until its TTL happens to expire on its own.

**Privacy note**: only the question text and schema context are sent to the LLM — **result rows are never sent** (the old summarization step that did has been removed). See `PRIVACY.md` for exactly what's sent at each step; the per-connection `send_result_rows_to_llm` flag is retained but now moot.

---

## 3. Backend modules (`backend/app/`)

| File | Responsibility |
|---|---|
| `main.py` | All API routes, request handling, orchestrates the full query pipeline. Also: request-audit logging middleware and the global unhandled-exception handler |
| `models.py` | SQLAlchemy ORM models (see §5) + self-migrating `init_db()` |
| `config.py` | All environment-driven settings, with production safety checks and hard-clamped query-timeout ceiling |
| `org_scope.py` | Multi-tenancy enforcement helpers — `get_owned_connection`/`get_owned_user` (404 on cross-org, super_admin sees connection/user METADATA across every org for account-level support) and `org_scoped()`/`stamp_organization_id()` |
| `auth.py` | Password hashing, JWT creation/validation, API key hashing/lookup — `get_current_user` accepts EITHER a JWT bearer token OR an `X-API-Key` header |
| `sso.py` | Generic OIDC client — discovery/JWKS fetching+caching, authorize-URL building, code-for-token exchange, ID token verification, signed CSRF `state` (see §13) |
| `saml.py` | SAML 2.0 SP client (SP-initiated only) — thin adapter over `python3-saml`: AuthnRequest building, Response/Assertion signature verification, NameID/attribute extraction. Reuses `sso.py`'s CSRF `state` as RelayState rather than duplicating it (see §13) |
| `sso_code_store.py` | One-time login code hand-off between the SSO callback redirect and the frontend's token exchange (Redis-or-memory, same pattern as `rate_limiter.py`) — shared by both OIDC and SAML |
| `input_sanitizer.py` | Identifier validation (table/column names that get concatenated into raw SQL) + free-text control-character stripping (chat questions, names) |
| `security.py` | Encrypts/decrypts customer DB passwords and per-org LLM API keys (Fernet) |
| `db_connector.py` | Builds SQLAlchemy engines for customer DBs (Postgres/MySQL/MSSQL/SQLite + Snowflake/BigQuery); caches one pooled engine per connection_id (`get_cached_engine`, or `engine_for_connection(conn)` from an ORM row) instead of opening a fresh pool every request. The two cloud-warehouse drivers are OPTIONAL extras (`backend/requirements-cloud.txt`) and are **lazy-imported** inside their provider branch — the module imports fine (and the whole app/test suite runs) with neither installed; a cloud connection used without its driver raises a clear "requires '…'" error |
| `schema_fetcher.py` | Reads table/column/**primary-key**/FK metadata from a customer DB via `inspect(engine)`; also has a naive keyword-based relevance scorer (`find_relevant_tables`, legacy/simple fallback — the real query pipeline uses `schema_retriever.py` instead, below) |
| `schema_retriever.py` | The actual schema-linking used by `/chat/query` (`retrieve_relevant_tables`) — TF-IDF cosine similarity over a per-table "document" (name + columns + confirmed description + confirmed glossary terms), with an optional real-embeddings backend (below) that transparently falls through to TF-IDF on any failure |
| `embedding_generator.py` | Optional neural-embeddings upgrade over the TF-IDF retriever (catches unanticipated synonyms like "invoice" ~ "bill"). Genuinely optional: `sentence-transformers`/torch is a heavy dependency, so every entry point degrades to "unavailable" rather than ever breaking the app if it's missing or fails to load |
| `metadata_store.py` | Caches a connection's fetched schema (`SchemaCache`, TTL via `METADATA_CACHE_TTL_MINUTES`) so a large customer schema isn't re-introspected on every chat message; `force_refresh=True` (the admin "Refresh schema" action) bypasses it |
| `schema_profiler.py` | Admin-triggered: samples a bounded number of real rows per table to compute null%/distinct-value estimates and detect lookup tables; `include_sample_values=True` additionally includes a few real values per column (sensitive-looking columns — password/ssn/salary/etc. — are always redacted regardless). Its output is reused by the Business Glossary Generator (below) to correctly interpret cryptic column names like `p1`/`c1` from real data content, not just the column name |
| `relationship_analyzer.py` | Detects likely joins via column-naming convention where no FK constraint exists. Two patterns: (A) `<x>_id`-style columns matched against a target table's real primary key (from `schema_fetcher`'s PK metadata — not hardcoded to a column literally named `id`), including a same-pattern **abbreviation fallback** (`cust_id` → `Customers`, matched via `Customers`'s singular form starting with `cust`, only when unambiguous); (B) a column matching a target's real non-`id` primary key name directly (e.g. `product_sku` → `products.sku`) |
| `glossary.py` | Matches business terms in a question against confirmed glossary entries (literal word-boundary substring match on the term or a synonym — a paraphrase that doesn't hit the exact confirmed wording won't match; a real limitation, see §10) |
| `glossary_generator.py` | LLM-assisted auto-suggestion of glossary terms from schema — optionally enriched with `schema_profiler.py`'s sample values (see above) — plus a *reactive* path: when a question fails with `needs_clarification`, `suggest_term_from_unresolved_question` drafts a candidate glossary term from that failure for an admin to review, closing the loop without needing anyone to notice the gap first |
| `semantic_layer.py` | LLM-assisted table-purpose descriptions; combines schema+relationships+glossary+metrics into one context block |
| `conversation_context.py` | Lets a follow-up question ("sirf shipped ke liye karo") resolve against the last few successful question/SQL pairs in the same chat session |
| `prompt_builder.py` | Assembles the final system+user messages sent to the LLM |
| `llm_provider.py` | Provider-agnostic LLM calling (`generate_completion`) across Groq/OpenAI/Claude/Gemini/OpenRouter, provider/model resolution, per-org override resolution (`resolve_org_llm`), and `extract_json_text` — strips a markdown code fence a model may wrap its JSON answer in, used everywhere a JSON response is parsed |
| `sql_generator.py` | Calls the LLM to generate SQL from the assembled prompt. The default system prompt instructs the model to normalize case/whitespace on free-text GROUP BY/filter columns (`LOWER(TRIM(...))`) and to strip currency symbols/thousands separators before casting a TEXT-typed numeric column, since real customer data is routinely this messy. Also still contains a deprecated, no-longer-called `summarize_result` (kept only because tests import it — see §14) |
| `sql_validator.py` | SELECT-only enforcement, blocked-keyword check, row-limit enforcement, aggregate/WHERE detection, per-column blocking (`_enforce_blocked_columns`) |
| `sql_cost_estimator.py` | Heuristic pre-execution risk check (missing WHERE on a large table, cartesian-product-shaped JOINs) — blocks/warns rather than letting an expensive query run unchecked |
| `sql_repair.py` | One guided LLM-assisted repair attempt when a validated query fails at EXECUTION time (e.g. a misspelled column) — never fires on a security block, and the repaired SQL is re-validated through the exact same gate before it runs |
| `query_executor.py` | Executes validated SQL with dialect-specific + universal timeout protection (hard-capped at 30s) |
| `cache_manager.py` | Repeat-question cache — always-fresh (§14) |
| `access_rules.py` | Row/column-level access rules per user group; row-level identity matching is case- **and whitespace**-tolerant (`LOWER(TRIM(...))` on both sides) since a stored value or an admin-typed match value can carry a stray space |
| `capabilities.py` | Role-level feature gating (bulk-listing, export, max row count) per connection+group, with per-user overrides |
| `rate_limiter.py` | Per-user query rate limiting + IP-based login brute-force protection (in-memory or Redis) |
| `logging_config.py` | Structured JSON logging |
| `scheduler.py` | Scheduled Reports core (§ below) — fire-time re-authorization, double-fire-safe claiming |
| `report_formatting.py` | Pure CSV/HTML formatting for a Scheduled Report's already-fetched, already-access-controlled result — no DB, no network |
| `email_sender.py` | Stdlib-only SMTP delivery for Scheduled Reports (`EMAIL_ENABLED` gates it) |
| `whatsapp_sender.py` | Outbound WhatsApp delivery for Scheduled Reports via Twilio (`WHATSAPP_ENABLED` gates it) |
| `twilio_verify.py` | Verifies Twilio's `X-Twilio-Signature` on the inbound `/whatsapp` webhook — without this, that endpoint would be an unauthenticated public path that runs SQL against a customer database |
| `learning_store.py` | Consolidates 👍/👎 chat feedback + any admin-supplied corrected SQL into an exportable shape (few-shot examples, fine-tuning data, or just a review-priority queue) — read-only over existing signal, doesn't change runtime behavior itself |

---

## 4. Frontend (`src/`)

- **`api.js`** — single source of truth for all backend API calls. On any `401` response it clears the stored session AND dispatches a `window` `auth:expired` event, so an expired/invalidated token drops the user back to the login screen immediately instead of leaving a stale chat UI on screen.
- **`App.jsx`** — main React app: chat interface, Boards (dashboards), Reports (scheduled reports), and a full Admin panel (Connections, Access Rules, Capabilities, Users & Roles, Organizations, Relationship Analyzer, Business Glossary, Business Metrics, Semantic Layer, SQL Prompt editor, Audit Log, WhatsApp user mapping).
  - Listens for `auth:expired` and shows "Your session expired — please log in again." on the login screen.
  - Every query result with rows has a **Download CSV** button (client-side, from the already-fetched/already-access-controlled result — no extra backend round trip).
  - **Save to dashboard** defaults the tile title to the actual question asked (not the reply summary) — still editable before saving.
  - A saved dashboard **tile fetches its own live data only on an explicit Refresh (or edit-question) click, never automatically on open** — a board with several tiles would otherwise fire that many live queries against the customer's database just from being viewed. Once loaded, a tile's data is kept in an in-memory (module-level, not localStorage/backend) cache keyed by tile id, so navigating away to Chat and back to Boards doesn't reset it back to an unloaded state — only an actual browser page reload clears it.
  - **Users & Roles** has an Active/Disabled toggle per user (`PATCH /users/{id}/status`) mirroring the backend's own rules client-side (a user can't disable themselves; only a super_admin may disable another super_admin).
  - For **super_admin**, the Connections panel doesn't eagerly load every connection across every organization (would get slow and unusably large with many real orgs) — it shows an organization picker + "Load connections" button instead, loading one organization's connections on demand (`GET /connections?organization_id=`).
  - Signup always requests `group: "admin"`; the backend only ever actually grants it (as `super_admin`) to the very first account on a fresh deployment (see §6), so this is what lets a brand-new deployment's first admin be created through the product UI at all. `LoginScreen` also fetches `/auth/config` to conditionally show a "Continue with SSO" button, and the top-level `App()` watches for `?sso_code=` on mount to complete an SSO login (see §13).
- Interactive elements carry `data-testid` attributes (login form, nav, chat input/send, connection form, user menu/logout, CSV export button, SSO login button, dashboard org-picker/load button, tile refresh button) for the Playwright e2e suite in `e2e/` (see §9).

Config: `VITE_API_URL` in the frontend's `.env` points to the backend.

---

## 5. Database schema (app's own metadata DB — SQLite by default)

This is **not** the customer's data — it's QueryFloor's own operational database.

| Table | Purpose |
|---|---|
| `organizations` | A paying customer company. Everything else (users, connections, and everything hanging off those) is isolated per-organization — see §6 |
| `users` | Login accounts. `group` is the access-role label (`"user"`/`"hr"`/`"finance"`/anything) that Access Rules/Capabilities match against; `role` is the separate admin tier (`super_admin`/`org_admin`/`member`); `organization_id`; `is_active` (admin-disable flag — checked on every request, not just at login); `sso_subject`/`sso_provider` (set when provisioned/linked via SSO — see §13) |
| `api_keys` | Long-lived enterprise-integration credentials (`X-API-Key` header, alternative to a JWT). Only a SHA-256 hash is stored; the plaintext key is shown exactly once, at creation |
| `connections` | Saved customer DB connections (password stored encrypted); `db_type` is postgresql/mysql/sqlite/mssql/**snowflake**/**bigquery**; `extra_params` (nullable JSON of NON-secret cloud-warehouse metadata) and `encrypted_extra_secret` (nullable, Fernet-encrypted BigQuery service-account JSON) are NULL for the four original types; `organization_id`; `send_result_rows_to_llm` (default `true`, now moot — see §14) |
| `connection_access` | Coarse connection-level visibility per group — no rows = visible to everyone (backward-compatible default); one or more rows = only those groups (admins always see everything) |
| `access_rules` | Row/column visibility rules per group per connection |
| `role_capabilities` / `user_capability_overrides` | Feature-level permission gating (bulk-list, export, max rows), per role and optionally per individual user |
| `user_identity_map` | Maps a QueryFloor user to their identity in the customer's own data (for "my own records" style rules) — matched case- and whitespace-tolerantly |
| `chat_sessions` / `queries` (QueryLog) | Chat history + full audit trail (question, post-filter `generated_sql`, the RAW pre-row-level-filter `raw_generated_sql` used for refreshable tiles/cache re-runs, tokens used, status, 👍/👎 feedback) |
| `llm_call_logs` | One row per individual LLM API call (SQL generation, repair) with the raw prompt/response text + tokens/latency — super_admin-only observability, auto-swept after a retention window |
| `dashboards` / `dashboard_tiles` | Private per-user saved result tiles; no result data at rest (`columns_json`/`rows_json` are always an empty placeholder) — a tile stores the source connection + RAW generated SQL (`sql_text`, server-captured, never client-supplied, never returned to any client) + question, and is refreshed live on demand |
| `query_cache` | Repeat-question cache — **always-fresh**: stores the RAW generated SQL, NOT result rows. A hit re-runs the cached SQL through the same authorize+execute gate for the current user, skipping only the LLM call. Cleared immediately when an admin confirms/edits/deletes a relationship, glossary term, table description, or metric, or refreshes the schema — not just on its TTL (§2) |
| `business_glossary_terms` | Domain term → table/column mappings (status: suggested/confirmed/rejected) |
| `business_metrics` | Canonical named KPI formulas (e.g. "total revenue" → a specific `SUM(...)` expression) an admin defines once, so the LLM reuses one agreed definition instead of guessing a fresh aggregate every time (status: suggested/confirmed/rejected) |
| `inferred_relationships` | Naming-convention-detected joins (status: suggested/confirmed/rejected) |
| `table_descriptions` | Business-purpose description per table (status: suggested/confirmed/rejected) |
| `schema_cache` / `schema_profiles` | Cached fetched schema (Metadata Store) and cached Schema Profiler output, respectively |
| `scheduled_reports` / `scheduled_report_runs` | A saved natural-language question that re-runs on a recurring schedule (daily/weekly), delivered via email and/or WhatsApp; re-authorized fully at fire time under the owner's own identity, never elevated |
| `app_settings` | Key-value store — the admin-editable SQL system prompt, voice-input toggle, capture-all-LLM-calls toggle |

`init_db()` in `models.py` is **self-migrating**: it auto-adds new columns to existing tables on startup (tested against a simulated pre-migration DB — existing data is preserved).

---

## 6. Security measures

| Measure | Detail |
|---|---|
| Password hashing | bcrypt |
| Customer DB passwords / per-org LLM keys | Encrypted at rest (Fernet), decrypted only in-memory when needed |
| JWT session tokens | Signed with `JWT_SECRET_KEY` |
| **Multi-org data isolation** | Each organization's users/connections/everything hanging off them is isolated from every other org (`org_scope.py`). `super_admin` (the platform operator, not a real customer) sees connection/user METADATA across every org for account-level support (`get_owned_connection`/`org_scoped`) — but **cannot** run a query, refresh a dashboard tile, or sample real column values against another organization's connection (`user_can_access_connection` has no super_admin bypass for actual data access; a cross-org `profile-schema` call is refused the `include_sample_values` option specifically). A customer connecting their own database is this product's whole value proposition — the platform operator having ambient access to that data would undermine that trust boundary |
| SSO (OIDC & SAML) | Two independent, optional, off-by-default SSO mechanisms. OIDC: enable by setting `OIDC_ISSUER_URL`/`OIDC_CLIENT_ID`/`OIDC_CLIENT_SECRET`/`OIDC_REDIRECT_URI` (works with Okta, Azure AD/Entra, Google Workspace, or any standard OIDC provider). SAML (SP-initiated only): enable by setting the five `SAML_*` vars. See §13 |
| API key auth | `X-API-Key` header, alternative to a JWT for enterprise server-to-server integrations. `get_current_user` accepts either. Only a SHA-256 hash is stored (`app/auth.py`); revoking sets a flag, doesn't delete the row (audit trail preserved) |
| Account disable | Admins can set `is_active=False` on a user (`PATCH /users/{id}/status`) — checked on **every** authenticated request (both JWT and API key paths), not just at login, so a disabled account's existing token stops working immediately. Exposed in the admin UI as an Active/Disabled toggle |
| Production key enforcement | App **refuses to start** under `ENV=production` if `JWT_SECRET_KEY`/`ENCRYPTION_KEY` are missing — no silent insecure fallback |
| Signup privilege escalation | Public self-serve signup only ever does one useful thing: bootstrapping the very first account (`super_admin`) on a brand-new deployment — it's disabled (403) for everyone after that. Real users are created by an `org_admin` (`POST /users`, scoped to their own org) or, for a brand-new organization, by `super_admin` via `POST /organizations` + `POST /organizations/{id}/admin` |
| Login brute-force | IP-based rate limiting (5/min, 20/hour by default) on `/auth/login` and `/auth/signup` |
| Query rate limiting | Per-user (10/min, 300/day by default) on `/chat/query` — protects LLM cost and customer DB load. Redis-backed (`REDIS_URL`) when set, so the limit is correctly shared across multiple uvicorn workers/instances instead of being multiplied by worker count; falls back to in-memory automatically when unset |
| Input sanitization | `app/input_sanitizer.py` — free-text fields (chat question, names) have control characters stripped and length-bounded (`ChatQueryIn.question` capped at 2000 chars); admin-supplied identifiers that get concatenated directly into raw SQL (`AccessRuleIn`/`IdentityMapIn` table/column/owner-column names, used by `access_rules.py`'s row-level-filter rewriting) are validated against a plain alphanumeric/underscore pattern, rejecting anything injection-shaped |
| IDOR protection | Chat sessions, chat history, dashboards, scheduled reports, and query feedback are all scoped to `current_user.id` at the query-filter level (never just checked after fetching by raw id) — covered by `backend/tests/test_idor.py` |
| SQL injection / destructive queries | Multi-layer: LLM only ever shown a read-only framing → `sql_validator.py` blocks non-SELECT and blocked keywords → query runs through a read-only DB role. Note: `REPLACE` is deliberately NOT a blocked keyword — the dangerous form is always `REPLACE INTO ...`, which the separate `INTO` block already catches; the bare keyword would otherwise false-positive-block the ordinary, safe `REPLACE(col, from, to)` string function that generated SQL legitimately needs to clean up messy currency-formatted text columns |
| CORS | Configurable via `FRONTEND_URLS`, not hardcoded to localhost |
| Query timeout | Real server-side cancellation on Postgres/MySQL; universal wall-clock cutoff as a fallback for any DB dialect (including MSSQL). **Hard-capped at 30s** regardless of `.env` values |
| Twilio webhook signature verification | `app/twilio_verify.py` — the inbound `/whatsapp` webhook verifies Twilio's `X-Twilio-Signature` on every request; without it that endpoint would be an unauthenticated public path that runs SQL against a customer database |
| Audit trail | Every request logged (JSON) with method/path/status/latency/caller identity/timestamp/client IP (`main.py`'s `log_requests` middleware) |
| Unhandled errors | A global `@app.exception_handler(Exception)` catches anything a route didn't already turn into an `HTTPException`, logs full structured context, and returns a generic 500 to the client — never leaks internals |

---

## 7. Environment variables (`.env`)

```bash
# Core
APP_DB_URL=sqlite:///./app_data.db
JWT_SECRET_KEY=<generate: python -c "import secrets; print(secrets.token_hex(32))">
ENCRYPTION_KEY=<generate: python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())">
ENV=production                     # "production" hard-fails on missing secrets above

# LLM provider — pick one (or set a fallback too)
DEFAULT_LLM_PROVIDER=groq          # groq | openai | claude | gemini | openrouter
LLM_FALLBACK_PROVIDER=             # optional — tried if the default provider call fails
GROQ_API_KEY=<from console.groq.com/keys>
GROQ_MODEL=llama-3.3-70b-versatile
GROQ_BASE_URL=                      # optional — empty = the Groq SDK's own default endpoint
OPENAI_API_KEY=
OPENAI_MODEL=gpt-4.1-mini
CLAUDE_API_KEY=
CLAUDE_MODEL=claude-3-5-sonnet-latest
GEMINI_API_KEY=
GEMINI_MODEL=gemini-2.5-flash
OPENROUTER_API_KEY=
OPENROUTER_MODEL=openai/gpt-4o-mini
# Each organization can also override provider/model/key for itself
# (Organization.llm_provider/llm_model/llm_api_key_encrypted via the admin API) —
# these env vars are only the platform-wide default.

# Frontend/CORS
FRONTEND_URLS=https://your-frontend-domain.com    # comma-separated for multiple

# Limits
MAX_ROWS=500
QUERY_TIMEOUT_SECONDS=10
QUERY_HARD_TIMEOUT_SECONDS=15
MAX_SQL_GEN_TOKENS=600
CACHE_TTL_MINUTES=30                # ceiling only — cleared sooner on any admin curation change, see §2
METADATA_CACHE_TTL_MINUTES=60       # how long a fetched customer schema is cached before re-introspecting
LLM_TEXT_GRACE_DAYS=7               # how long llm_call_logs keeps raw prompt/response text for a successful, non-downvoted query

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

# Connection pooling for CUSTOMER database engines
DB_POOL_SIZE=5
DB_MAX_OVERFLOW=10

# Optional — SSO via generic OIDC. Unset any one of these and SSO is disabled. See §13.
OIDC_ISSUER_URL=
OIDC_CLIENT_ID=
OIDC_CLIENT_SECRET=
OIDC_REDIRECT_URI=
OIDC_PROVIDER_NAME=sso

# Optional — SSO via SAML 2.0 (SP-initiated only). See §13.
SAML_IDP_ENTITY_ID=
SAML_IDP_SSO_URL=
SAML_IDP_X509_CERT=
SAML_SP_ENTITY_ID=
SAML_SP_ACS_URL=
SAML_PROVIDER_NAME=saml
SAML_EMAIL_ATTRIBUTE=email
SAML_NAME_ATTRIBUTE=name
SAML_SP_SIGN_REQUESTS=false
SAML_SP_PRIVATE_KEY=
SAML_SP_CERT=

# Optional — Scheduled Reports delivery
SMTP_HOST=                          # + SMTP_FROM both set = EMAIL_ENABLED
SMTP_PORT=587
SMTP_USER=
SMTP_PASSWORD=
SMTP_FROM=
SMTP_USE_TLS=true
TWILIO_ACCOUNT_SID=                 # + TWILIO_AUTH_TOKEN + TWILIO_WHATSAPP_NUMBER = WHATSAPP_ENABLED
TWILIO_AUTH_TOKEN=
TWILIO_WHATSAPP_NUMBER=
SCHEDULER_TICK_SECRET=              # shared secret for POST /internal/run-scheduled
SCHEDULER_IN_PROCESS=false          # true = run an in-process tick loop instead of relying on an external cron
```

Frontend `.env`:
```bash
VITE_API_URL=https://your-backend-domain.com
```

---

## 8. Deployment

### Docker (recommended for a fresh deployment)

- **`backend/Dockerfile`** — non-root user, `HEALTHCHECK` against `/health`, `--workers` controlled by `WEB_CONCURRENCY` (default 1). Installs `libxmlsec1`/`libxml2` runtime libs for `python3-saml`'s SAML support.
- **`docker-compose.yml`** (project root) — backend + Redis + MySQL, wired together. MySQL and Redis both gate the backend's startup via `depends_on: condition: service_healthy`.
- **`.env.example`** (project root) — copy to `.env`, fill in `JWT_SECRET_KEY`/`ENCRYPTION_KEY`/an LLM provider key, then:
  ```bash
  docker compose up -d --build
  ```
  Safe to raise `WEB_CONCURRENCY` above 1 in this setup since `REDIS_URL` is always set.

### Bare-metal / systemd

- **`deploy/textsql-backend.service`** — systemd unit (auto-restart, single worker — see note below)
- **`deploy/nginx-textsql.conf`** — HTTPS reverse proxy, forwards real client IP
- **`deploy/backup.sh`** — daily SQLite backup with 30-day retention

**Important**: keep `--workers 1` in the systemd service unless `REDIS_URL` is configured. If Scheduled Reports are used without an external cron, set `SCHEDULER_IN_PROCESS=true` on exactly one instance.

---

## 9. Testing

### Backend — pytest (`backend/tests/`), **472 tests, all passing**

50 test files. Highlights:

| File | Covers |
|---|---|
| `test_sql_validator.py` | SELECT-only enforcement, blocked keywords (including the `REPLACE`-vs-`REPLACE INTO` distinction), row limits, aggregate/WHERE detection |
| `test_relationship_analyzer.py` | Naming-convention join detection: exact `_id` match, real-non-`id`-PK match, abbreviated-prefix match (with ambiguity-safe skip), false-positive avoidance |
| `test_glossary.py` / `test_glossary_generator.py` | Business term matching (word-boundary correctness) and LLM-assisted term suggestion, including using Schema Profiler sample values to disambiguate cryptic column names |
| `test_schema_profiler.py` / `test_schema_retriever.py` / `test_embedding_generator.py` | Row sampling + sensitive-column redaction; TF-IDF table retrieval; embeddings fallback safety |
| `test_multi_tenancy.py` / `test_org_isolation.py` | Cross-org isolation for connections/users/everything hanging off them; super_admin sees connection metadata across orgs but cannot query, refresh a tile, or sample real values on another org's connection |
| `test_cache_manager.py` / `test_cache_rerun.py` / `test_cache_invalidation_on_admin_actions.py` | Always-fresh cache semantics (re-runs cached SQL, never serves stored rows); newly-blocked-column enforcement survives a cache hit; each of the 11 admin curation actions (relationship/glossary/table-description/metric review, schema refresh) clears exactly its own connection's cache |
| `test_access_rules_row_filter.py` | Row-level identity-match SQL construction, including case- and whitespace-tolerant matching |
| `test_rate_limiter.py` / `test_redis_rate_limiter.py` | In-memory and Redis-backed limiter semantics |
| `test_auth_security.py` | Signup privilege-escalation fix, login brute-force protection, auth flows |
| `test_idor.py` | Cross-user chat session/history/dashboard/report access is rejected (404, not leaked data) |
| `test_api_keys.py` | API key create/use/revoke |
| `test_admin_panel.py` | User list includes `is_active`; disable/re-enable immediately affects an already-issued token |
| `test_input_sanitization.py` | SQL-injection-shaped identifiers rejected; oversized/empty questions rejected |
| `test_sso.py` / `test_saml.py` | OIDC and SAML flows, mocked IdP calls, XML Signature Wrapping regression pin for SAML |
| `test_tile_refresh.py` | Refreshable dashboard tiles: server-side RAW-SQL capture, fresh-rows-without-LLM refresh, re-enforcement of newly-added blocked-column/own_row rules, cross-user AND cross-org refresh/edit → 404 |
| `test_connection_delete.py` | Deleting a connection removes every dependent row across all ~15 FK-referencing tables (chat sessions → queries → llm_call_logs, access rules, identity maps, capabilities, glossary, metrics, relationships, table descriptions, schema cache/profile, query cache, connection access, scheduled reports → runs); a dashboard tile survives as a frozen (no-longer-refreshable) snapshot instead of blocking the delete |
| `test_metrics.py` / `test_scheduled_reports_api.py` / `test_scheduled_reports_core.py` | Business Metrics CRUD/review; Scheduled Reports CRUD, fire-time re-authorization, double-fire safety |
| `test_whatsapp.py` / `test_twilio_verify.py` | WhatsApp webhook routing/provisioning; Twilio signature verification |
| `test_cloud_connectors.py` | Snowflake/BigQuery connectors with no real drivers installed |
| `test_llm_provider.py` | Provider/model resolution, markdown-fence JSON extraction, Gemini-specific `responseMimeType`/token-floor handling |
| *(remaining files)* | Conversation context, learning store, metadata store, permission-error detection, cost estimator, SQL repair, viz planner, report formatting, query executor timeout, org LLM config, dashboards, connection update/access |

Run with:
```bash
pip install -r requirements-dev.txt
pytest
```

### Frontend — Playwright e2e (`e2e/`), **3 specs**

| File | Covers |
|---|---|
| `01-query.spec.js` | Runs first (fresh DB → this signup becomes the bootstrap admin): add a SQLite connection, ask a real question through the actual LLM pipeline, verify a result renders, download the CSV export |
| `02-auth.spec.js` | Signup → logout → login again with the same credentials; wrong-password error; duplicate-email rejection; SSO button correctly absent when unconfigured |
| `03-multi-tenant.spec.js` | Two independent regular-user browser sessions never see each other's chat sessions, even sharing the same connection |

Run with:
```bash
npm run test:e2e
```
This spins up a real backend (isolated `backend/e2e_test.db`) and the Vite dev server, then drives everything through a real Chromium browser — including a real LLM call, not a mock.

---

## 10. Known limitations (honest, not hidden)

- **Schema-linking** (`schema_retriever.py`) is TF-IDF character-ngram similarity by default (embeddings are an optional, best-effort upgrade) — genuinely better than plain keyword overlap at catching a business term ("insurer") that doesn't literally appear in the schema, PROVIDED that word is folded into a table's confirmed description or glossary term. A schema-linking failure on a word with **zero** overlap anywhere (no matching table/column/description/glossary) still relies on the reactive glossary-suggestion loop (`suggest_term_from_unresolved_question`) to close the gap after the first failed attempt, not the retriever itself.
- **Relationship Analyzer** only ever finds a join it has SOME naming signal for — a column/table pair with genuinely zero naming convention in common (e.g. tables literally named `t1`/`t2` with a column `r1` referencing `t1.id`) will never be suggested, by design (safer to under-suggest than guess wrong). In that exact scenario, live testing showed the LLM's own reasoning can often still find the join correctly on its own, but only once it has enough business vocabulary from confirmed glossary terms to understand what the columns mean in the first place — a fully nameless schema with zero glossary curation will not resolve.
- **Business Glossary matching** (`glossary.py`) is a literal word-boundary substring match against a term or its confirmed synonyms — a paraphrase that doesn't hit the exact confirmed wording (or one of its listed synonyms) won't match, even if a human would consider it obviously the same concept.
- **Mixed-format data within one column is only partially handled.** Case/whitespace variance in free-text columns and currency-formatted numeric-as-text columns are both explicitly handled in the SQL-generation system prompt. Genuinely inconsistent date-string FORMATS within one TEXT-typed date column (e.g. one row `06/20/2023`, the rest `2023-06-20` — possible on SQLite/legacy systems with no real DATE type) are NOT — a date-range filter can silently miss a differently-formatted row. Most production databases (Postgres/MySQL/MSSQL) store DATE/TIMESTAMP as a real typed column, which this can't happen to.
- **Query timeout** has real server-side cancellation for Postgres/MySQL only; other dialects (MSSQL, SQLite) rely on a wall-clock cutoff (hard-capped at 30s) that protects the API from hanging but can't guarantee the DB-side query stops running.
- **SAML SSO is SP-initiated only** — IdP-initiated login is not supported. A deliberate v1 scope decision.
- **SSO has not been tested against a live IdP** — both flows are implemented and unit-tested with the identity-provider calls/signatures mocked or self-signed-test-cert-verified, but neither has been verified end-to-end against a real provider yet.
- **LLM data flow needs a deliberate decision for sensitive data** — see `PRIVACY.md`. Question text always goes to the LLM; result rows never do, regardless of the (now-moot) `send_result_rows_to_llm` flag. For any customer whose data is regulated, check the configured LLM provider's own data-handling terms.
- **CSV export** is client-side from the already-fetched result set (bounded by `MAX_ROWS`/capability `max_rows`) — there's no separate "export more than what's on screen" path, by design.
- **Embeddings-based schema retrieval** depends on `sentence-transformers`/torch, a heavy optional dependency — genuinely unverified end-to-end in every environment (see `embedding_generator.py`'s own honest note); the TF-IDF path is the thoroughly-tested default.

---

## 11. Admin panel API (enterprise)

All under `require_admin` (org_admin or super_admin) unless noted:

| Endpoint | Purpose |
|---|---|
| `GET /users` | List users in your organization (super_admin: across every organization), including `is_active` |
| `POST /users` | Create a user directly in your own org (`org_admin`) or, for `super_admin`, in any org via `organization_id` |
| `PATCH /users/{id}/status` | Disable/re-enable a user — takes effect immediately, can't be used on your own account |
| `PATCH /users/{id}/group` / `PATCH /users/{id}/role` | Change a user's access-role label / admin tier |
| `GET /admin/usage-stats` | Usage totals, per-user query count + token usage, date-range and pagination support |
| `POST /organizations` / `GET /organizations` / `PATCH /organizations/{id}` / `DELETE /organizations/{id}` | **super_admin only** — create/list/update an organization; delete only when it has no users/connections left |
| `POST /organizations/{id}/admin` | **super_admin only** — create the first `org_admin` for an organization |
| `GET /connections?organization_id=` | For super_admin: load one organization's connections on demand (empty without a param — see §4) |

## 12. API key authentication (enterprise integration)

Any authenticated user (JWT or existing API key) can manage their own keys:

| Endpoint | Purpose |
|---|---|
| `POST /api-keys` | Create a new key — plaintext key returned **once** |
| `GET /api-keys` | List your own keys (name, prefix, timestamps — never the plaintext or full hash) |
| `DELETE /api-keys/{id}` | Revoke a key |

Send the key as `X-API-Key: sk_live_...` instead of an `Authorization: Bearer` header on any endpoint.

---

## 13. SSO (OIDC & SAML)

Two independent SSO mechanisms, each optional and off by default. Both share the same signed, short-lived CSRF token (`sso.create_sso_state()`/`verify_sso_state()`) and the same one-time login-code hand-off to the frontend (`app/sso_code_store.py`, `POST /auth/sso/exchange`).

### OIDC

Set the four `OIDC_*` env vars (§7) to enable. Works with any provider that publishes a standard discovery document.

**Flow** (`app/sso.py`): `GET /auth/sso/login` → IdP → `GET /auth/sso/callback?code&state` (state verified, code exchanged, ID token verified against JWKS) → one-time code redirect to the frontend → `App()` exchanges it.

### SAML (SP-initiated only)

Set the five required `SAML_*` env vars (§7) to enable. Uses `python3-saml` for signature verification (protects against XML Signature Wrapping — confirmed by a regression test that a two-Assertion Response is rejected outright).

**Flow** (`app/saml.py`): `GET /auth/saml/login` → IdP → `POST /auth/saml/acs` (RelayState verified, Response/Assertion verified) → same one-time-code redirect as OIDC. `GET /auth/saml/metadata` publishes this SP's metadata XML.

A disabled user is rejected at the callback/ACS step for both protocols.

**Not yet done**: end-to-end verification against a real IdP tenant (see §10).

---

## 14. Privacy control: result rows are never sent to the LLM

See `PRIVACY.md` for the full picture. **No code path sends result rows to the LLM at all.** The plain-language summary is computed deterministically from data already in the browser (`summarizeResultClientSide` in `src/App.jsx`) or, for WhatsApp, by a local non-LLM helper. `summarize_result` still exists in `app/sql_generator.py` (imported by tests) but is deprecated and unused in production.

The per-connection `send_result_rows_to_llm` flag and its `PATCH /connections/{id}/privacy-settings` endpoint are **retained for backward compatibility but now MOOT**.

The **Schema Profiler**'s `include_sample_values` option is the one place a small number of real customer data VALUES (not full result rows) can reach the LLM, and only when an admin explicitly opts into it per profiling run — sensitive-looking columns are always redacted regardless, and it's blocked entirely across organizations (§6).

### Refreshable saved dashboard tiles

A dashboard tile saved from a chat result can be refreshed. It stores server-side only (never returned to any client) the source connection + the RAW pre-row-level-filter generated SQL + question. `POST /dashboards/{id}/tiles/{tile_id}/refresh` re-runs that RAW SQL through the FULL authorize+execute security gate from scratch for the current user and returns the live result — nothing is ever written back. `PATCH /.../tiles/{tile_id}/question` regenerates SQL from a new question through the same gate. Chat + refresh + edit-question + cache re-run all share ONE module-level security path (`_authorize_filter_execute` in `app/main.py`).

---

## 15. Current status

Solid, tested (472 backend tests + 3 e2e specs, all passing), with real enterprise-hardening in place: multi-organization data isolation (including a locked-down platform-operator/super_admin role that sees account metadata but never a customer's actual data without genuine org membership), input sanitization, IDOR-tested authorization, disabled-account enforcement, structured audit logging, a global error handler, Redis-backed rate limiting, pooled customer-DB connections, a 30s hard query-timeout ceiling, an admin panel (user disable + usage stats + organization management), API key auth, SSO (OIDC & SAML), multi-LLM-provider support with per-organization overrides, Business Metrics, Scheduled Reports (email/WhatsApp delivery), a WhatsApp chat channel, CSV export, and a Docker Compose deployment path.

A round of live testing against deliberately messy real-world data (mixed-case values, NULLs, cryptic column names, currency-formatted text, abbreviated foreign keys, hidden/nameless relationships) found and fixed several genuine correctness gaps in the query pipeline — markdown-fenced JSON answers being silently discarded, Gemini's internal "thinking" tokens truncating short JSON responses, non-`id` and abbreviated foreign keys invisible to the Relationship Analyzer, cryptic columns getting useless glossary guesses without real sample-value grounding, text values fragmenting on case/whitespace in grouping and filters, and currency-formatted text columns silently zeroing out in aggregates (which in turn surfaced and fixed a `REPLACE()` false-positive in the SQL security validator). See §10 for what's still a known, documented limitation rather than silently hidden. See `PRIVACY.md` before connecting any database with sensitive data — there's a data-flow decision to make about what reaches the LLM provider.
