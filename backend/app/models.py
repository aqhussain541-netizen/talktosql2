import datetime
from sqlalchemy import create_engine, Column, Integer, String, Text, DateTime, ForeignKey, Boolean
from sqlalchemy.orm import declarative_base, sessionmaker, relationship
from app.config import settings

engine = create_engine(
    settings.APP_DB_URL,
    connect_args={"check_same_thread": False} if settings.APP_DB_URL.startswith("sqlite") else {},
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
Base = declarative_base()


class Organization(Base):
    """
    A paying customer company. Introduced for multi-tenancy: each org's users,
    connections, and everything hanging off those (access rules, glossary,
    chat history, etc. — via connection_id/user_id FK chains) is invisible to
    every other org. See app/org_scope.py for the enforcement helpers.
    """
    __tablename__ = "organizations"
    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)
    slug = Column(String, unique=True, nullable=False)
    is_active = Column(Boolean, default=True)
    # Reserved for future billing/plan enforcement — nullable = unlimited/unset.
    plan = Column(String, nullable=True)
    max_users = Column(Integer, nullable=True)
    max_connections = Column(Integer, nullable=True)
    # This org's dedicated Twilio WhatsApp number (E.164, e.g. "+14155238886")
    # — each paying company gets its own number, used to route an inbound
    # /whatsapp webhook POST to the right org via the Twilio "To" field.
    whatsapp_number = Column(String, nullable=True, unique=True)
    # Optional per-organization LLM override. When llm_provider AND
    # llm_api_key_encrypted are both set, this org's /chat/query uses its own
    # provider/model/API key (each org uses/pays for its own LLM account);
    # when unset, the global env default (app/config.py) is used. The key is
    # stored as Fernet ciphertext via app/security.py:encrypt() — never plaintext.
    llm_provider = Column(String, nullable=True)   # "groq"|"openai"|"claude"|"gemini"|"openrouter"; NULL = global default
    llm_model = Column(String, nullable=True)       # NULL = provider default model
    llm_api_key_encrypted = Column(String, nullable=True)  # Fernet ciphertext; NULL = no org key
    created_at = Column(DateTime, default=datetime.datetime.utcnow)


class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True)
    email = Column(String, unique=True, nullable=False)
    name = Column(String, nullable=False)
    password_hash = Column(String, nullable=False)
    group = Column(String, default="user")  # access-role label, e.g. "user"/"hr"/"finance" — drives AccessRule/RoleCapability matching, NOT admin tier
    # Admin tier, separate from `group` (see org_scope.py). nullable=True only
    # because the self-migrating init_db() can't retrofit NOT NULL onto an
    # existing table — every code path always writes a real value.
    role = Column(String, default="member")  # "super_admin" | "org_admin" | "member"
    # nullable=True for the same reason — existing rows are backfilled to a
    # "Default Organization" on startup, see _backfill_default_organization().
    organization_id = Column(Integer, ForeignKey("organizations.id"), nullable=True)
    is_active = Column(Boolean, default=True)  # False = disabled by an admin, blocked at auth time
    created_at = Column(DateTime, default=datetime.datetime.utcnow)
    # SSO-provisioned accounts (see app/sso.py). password_hash is still always
    # set (to an unusable random value) for these — deliberately NOT made
    # nullable, since the self-migrating init_db() only ever ADDS columns and
    # can't retrofit a loosened NOT NULL constraint onto an existing DB; storing
    # an unguessable hash accomplishes the same thing ("password login can
    # never succeed for this account") without touching that constraint.
    sso_subject = Column(String, nullable=True, unique=True)  # IdP's stable "sub" claim
    sso_provider = Column(String, nullable=True)  # cosmetic label, e.g. "okta"/"azure"/"google"


class Connection(Base):
    __tablename__ = "connections"
    id = Column(Integer, primary_key=True)
    owner_id = Column(Integer, ForeignKey("users.id"))
    # nullable=True for the same ADD-COLUMN-only migration reason as User.organization_id.
    organization_id = Column(Integer, ForeignKey("organizations.id"), nullable=True)
    name = Column(String, nullable=False)          # friendly name, e.g. "hr_db"
    db_type = Column(String, nullable=False)        # postgresql | mysql | sqlite | mssql | snowflake | bigquery
    host = Column(String)
    port = Column(Integer)
    database = Column(String)
    username = Column(String)
    encrypted_password = Column(String)
    # Cloud-warehouse provider metadata (Snowflake/BigQuery). NON-secret JSON
    # string of provider fields the standard host/port/database columns can't
    # hold — Snowflake: {account, warehouse, schema, role}; BigQuery:
    # {project, dataset}. NULL for the four original db_types. Reused existing
    # columns where they fit: Snowflake user/password/database map onto
    # username/encrypted_password/database; BigQuery uses only the two columns
    # below. Self-migrates (ADD COLUMN, nullable) — see _run_lightweight_migrations.
    extra_params = Column(Text, nullable=True)
    # BigQuery's service-account credential JSON, encrypted at rest with the
    # same Fernet key as encrypted_password (app/security.py:encrypt). Decrypted
    # in-memory only at connect-build time, never logged/serialized. NULL for
    # every db_type except BigQuery.
    encrypted_extra_secret = Column(String, nullable=True)
    status = Column(String, default="unknown")      # connected | error | unknown
    created_at = Column(DateTime, default=datetime.datetime.utcnow)
    # Privacy control — RETAINED FOR BACKWARD COMPATIBILITY, NOW MOOT. Historically
    # this gated whether result rows were sent to the LLM provider to generate a
    # plain-language summary. As of the "refreshable saved queries" change, NO code
    # path sends result rows to the LLM anymore — the summary is always computed
    # deterministically (row count + column names), client-side on the web and via
    # _deterministic_summary() for WhatsApp. This column and its PATCH endpoint are
    # kept so existing deployments/tests don't break, but the flag no longer changes
    # any behavior: result rows never leave this backend for summarization either
    # way. SQL generation itself only ever sends the question + schema, never row
    # data — see PRIVACY.md.
    send_result_rows_to_llm = Column(Boolean, default=True)


class AccessRule(Base):
    __tablename__ = "access_rules"
    id = Column(Integer, primary_key=True)
    connection_id = Column(Integer, ForeignKey("connections.id"))
    table_name = Column(String, nullable=False)
    column_name = Column(String, nullable=False)     # "*" = whole table
    rule_type = Column(String, nullable=False)        # "block" | "own_row"
    owner_column = Column(String, nullable=True)       # column that ties a row to a user, e.g. user_id
    applies_to_group = Column(String, default="user")  # which access group this rule applies to


class UserIdentityMap(Base):
    __tablename__ = "user_identity_map"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"))
    connection_id = Column(Integer, ForeignKey("connections.id"))
    table_name = Column(String, nullable=False)      # which table this mapping applies to, e.g. "employees"
    match_column = Column(String, nullable=False)     # e.g. "email" or "employee_code"
    match_value = Column(String, nullable=False)      # e.g. "fatima@company.sa"


class RoleCapability(Base):
    __tablename__ = "role_capabilities"
    id = Column(Integer, primary_key=True)
    connection_id = Column(Integer, ForeignKey("connections.id"))
    group = Column(String, nullable=False)              # role name, e.g. "hr", "insurance", "dr"
    table_name = Column(String, nullable=False)          # capabilities apply per table, not connection-wide —
                                                            # e.g. "insurance" can run reports on claims but not on salary
    can_view_reports = Column(Boolean, default=True)      # aggregate/summary queries (SUM, AVG, COUNT, GROUP BY)
    can_bulk_list = Column(Boolean, default=True)          # False = query MUST filter to a specific record (no full-table dumps)
    can_export = Column(Boolean, default=True)            # CSV/Excel export
    max_rows = Column(Integer, nullable=True)              # None = use the connection-wide default (settings.MAX_ROWS)


class UserCapabilityOverride(Base):
    __tablename__ = "user_capability_overrides"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"))
    connection_id = Column(Integer, ForeignKey("connections.id"))
    table_name = Column(String, nullable=False)
    # Nullable = "inherit from the role/group capability" — only set the fields
    # this specific user needs to override, leave the rest untouched.
    can_view_reports = Column(Boolean, nullable=True)
    can_bulk_list = Column(Boolean, nullable=True)
    can_export = Column(Boolean, nullable=True)


class ChatSession(Base):
    __tablename__ = "chat_sessions"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"))
    connection_id = Column(Integer, ForeignKey("connections.id"))
    title = Column(String, default="New chat")
    created_at = Column(DateTime, default=datetime.datetime.utcnow)


class QueryLog(Base):
    __tablename__ = "queries"
    id = Column(Integer, primary_key=True)
    session_id = Column(Integer, ForeignKey("chat_sessions.id"))
    user_id = Column(Integer, ForeignKey("users.id"))
    question = Column(Text, nullable=False)
    generated_sql = Column(Text)     # the POST-row-level-filter safe_sql that actually ran (audit)
    # The RAW LLM-generated SQL BEFORE apply_row_level_filters — the honest,
    # re-authorizable query. This is what a refreshable Dashboard tile captures
    # (server-side, never from the client) so that a refresh re-runs the pipeline
    # from scratch (re-validating blocked tables/columns, capabilities, and
    # re-applying the CURRENT user's row-level filters) instead of replaying an
    # already-filtered snapshot. On a successful repair, this holds the REPAIRED
    # raw SQL (the one that actually ran), not the broken original.
    raw_generated_sql = Column(Text, nullable=True)
    status = Column(String)          # ok | blocked | error
    error_message = Column(Text, nullable=True)
    row_count = Column(Integer, default=0)
    model_used = Column(String)
    input_tokens = Column(Integer, default=0)
    output_tokens = Column(Integer, default=0)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)
    # Feedback Loop — thumbs up/down per response, plus an optional user-supplied
    # corrected SQL when they say the generated one was wrong. This gives future
    # prompt/glossary/relationship improvements real signal instead of guessing
    # at what's going wrong from audit logs alone.
    feedback = Column(String, nullable=True)          # "up" | "down" | null (no feedback given)
    corrected_sql = Column(Text, nullable=True)        # only present when feedback == "down" and user supplied a fix


class LLMCallLog(Base):
    """
    One row per individual LLM API call made while answering a /chat/query
    request — SQL generation, result summary, and any one-shot SQL repair are
    each a separate call and each get their own row here, all linked to the same
    parent QueryLog via query_log_id. Captures the raw prompt/response text plus
    token counts and latency, for super_admin-only observability/debugging of
    what the model was actually shown and said.

    Tenant isolation: organization_id is STAMPED from the querying user at
    write time (main._persist_llm_calls), never taken from request input — same
    model as every other org-scoped table. Only a super_admin can read these
    rows back (main.audit_log_llm_calls); org_admins cannot.

    Retention (see _sweep_llm_call_logs): the whole row is hard-deleted after
    30 days; prompt_text/response_text are scrubbed to NULL earlier (after
    LLM_TEXT_GRACE_DAYS) for rows whose parent query succeeded and wasn't
    downvoted — text is kept longer only where it's diagnostically useful
    (errored/downvoted), or globally while the capture-all toggle is on.
    prompt_text can contain schema and (for the summary call) sample result
    rows — see PRIVACY.md.
    """
    __tablename__ = "llm_call_logs"
    id = Column(Integer, primary_key=True)
    query_log_id = Column(Integer, ForeignKey("queries.id"), index=True)
    organization_id = Column(Integer, ForeignKey("organizations.id"), index=True)
    call_type = Column(String)   # "sql_generation" | "summary" | "repair"
    provider = Column(String, nullable=True)
    model = Column(String, nullable=True)
    prompt_text = Column(Text, nullable=True)
    response_text = Column(Text, nullable=True)
    input_tokens = Column(Integer, default=0)
    output_tokens = Column(Integer, default=0)
    latency_ms = Column(Integer, default=0)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)


class AppSetting(Base):
    """
    Generic key-value store for admin-editable runtime settings — e.g. the
    SQL-generation system prompt. Keeping this as key-value (rather than a
    dedicated column per setting) means new editable settings can be added
    later without a migration.
    """
    __tablename__ = "app_settings"
    key = Column(String, primary_key=True)
    value = Column(Text, nullable=False)
    updated_at = Column(DateTime, default=datetime.datetime.utcnow, onupdate=datetime.datetime.utcnow)


def org_scoped_key(organization_id: int, base_key: str) -> str:
    """
    AppSetting's PK is a plain String `key` — it can't gain a composite
    (organization_id, key) PK via the ADD-COLUMN-only migration mechanism, so
    settings that need to be per-org (WhatsApp sender map, voice setting, SQL
    prompt) are scoped by prefixing the key instead.
    """
    return f"org:{organization_id}:{base_key}"


class BusinessGlossaryTerm(Base):
    """
    Maps domain/business vocabulary (insurance terms, internal jargon, abbreviations)
    to the real table/column it refers to — e.g. "TPA" -> connections.provider_name,
    "claim status" -> claims.status. This is what lets the LLM correctly resolve a
    question phrased in business language even when it doesn't literally match a
    column name, without the LLM having to guess.
    """
    __tablename__ = "business_glossary_terms"
    id = Column(Integer, primary_key=True)
    connection_id = Column(Integer, ForeignKey("connections.id"))
    term = Column(String, nullable=False)             # canonical term, e.g. "TPA"
    synonyms = Column(String, nullable=True)           # comma-separated alt phrasings, e.g. "third party administrator, insurer"
    table_name = Column(String, nullable=False)
    column_name = Column(String, nullable=True)        # nullable = term refers to the whole table, not one column
    description = Column(Text, nullable=True)          # short business-meaning note shown to the LLM
    # "confirmed" (manually added via the admin UI, or reviewed) | "suggested"
    # (auto-generated by the glossary generator, unreviewed) | "rejected".
    # Only "confirmed" terms are ever matched against a real question — this
    # default keeps every term added before this column existed behaving exactly
    # as it did (manually-added = trusted = confirmed).
    status = Column(String, default="confirmed")
    created_at = Column(DateTime, default=datetime.datetime.utcnow)


class BusinessMetric(Base):
    """
    A canonical business metric / KPI: a named aggregate the admin has defined
    once (e.g. "total revenue" -> SUM(orders.total_amount)) so the LLM uses the
    ONE agreed formula instead of guessing a fresh aggregate every time — the
    same problem the glossary solves for vocabulary, this solves for measures.

    The sql_expression is PROMPT-ONLY text: it's injected into the LLM context
    so the model reuses the canonical definition, it is NEVER executed on its
    own. The final generated SQL still passes through sql_validator.py + the
    read-only executor exactly like any other query — this table can't widen the
    query surface.

    status: "confirmed" (manually added via the admin UI, or reviewed — the only
    status ever injected into a real prompt) | "suggested" (unreviewed) |
    "rejected". Default "confirmed" because a metric is manually authored by an
    admin, so it's trusted immediately, same as a manually-added glossary term.
    """
    __tablename__ = "business_metrics"
    id = Column(Integer, primary_key=True)
    connection_id = Column(Integer, ForeignKey("connections.id"))  # sole isolation anchor (transitive via get_owned_connection)
    name = Column(String, nullable=False)               # canonical name, e.g. "total revenue"
    synonyms = Column(String, nullable=True)            # comma-separated alt phrasings
    sql_expression = Column(Text, nullable=False)       # the canonical formula (prompt-only, never executed)
    table_name = Column(String, nullable=True)          # primary table anchor; nullable so multi-join metrics are allowed
    description = Column(Text, nullable=True)           # short business-meaning note shown to the LLM
    status = Column(String, default="confirmed")        # confirmed | suggested | rejected
    created_at = Column(DateTime, default=datetime.datetime.utcnow)


class InferredRelationship(Base):
    """
    Table-to-table join relationships the Relationship Analyzer detected by naming
    convention (e.g. claims.patient_id -> patients.id) that are NOT declared as an
    actual FK constraint in the client DB. Real-world DBs (especially older
    insurance/legacy systems) very often skip declaring FK constraints even though
    the relationship is real — this is what lets the LLM still know the correct
    JOIN path in those cases.

    status: "suggested" (analyzer proposed it, unreviewed) | "confirmed" (admin
    verified it's correct — safe to use in prompts) | "rejected" (admin says this
    is a false positive, e.g. two unrelated columns that happen to share a name
    pattern). Only "confirmed" relationships are ever sent to the LLM — an
    unreviewed guess must never silently shape a real customer's SQL.
    """
    __tablename__ = "inferred_relationships"
    id = Column(Integer, primary_key=True)
    connection_id = Column(Integer, ForeignKey("connections.id"))
    from_table = Column(String, nullable=False)
    from_column = Column(String, nullable=False)
    to_table = Column(String, nullable=False)
    to_column = Column(String, nullable=False)
    confidence = Column(String, default="medium")   # high | medium | low — naming-match strength
    reason = Column(String, nullable=True)           # short human-readable "why" for the admin reviewing it
    status = Column(String, default="suggested")     # suggested | confirmed | rejected
    created_at = Column(DateTime, default=datetime.datetime.utcnow)


class TableDescription(Base):
    """
    A short business-purpose description per table (e.g. "claims: one row per
    submitted insurance claim, linked to a patient and provider"). This is the
    Semantic Layer's core content — it's what lets the LLM understand what a
    table is FOR, not just what columns it has. Auto-generated by the Semantic
    Layer Generator (LLM-assisted, see app/semantic_layer.py) and admin-reviewed
    the same way as glossary terms and relationships — nothing here reaches a
    real query prompt until confirmed.
    """
    __tablename__ = "table_descriptions"
    id = Column(Integer, primary_key=True)
    connection_id = Column(Integer, ForeignKey("connections.id"))
    table_name = Column(String, nullable=False)
    description = Column(Text, nullable=False)
    status = Column(String, default="suggested")   # suggested | confirmed | rejected
    created_at = Column(DateTime, default=datetime.datetime.utcnow)


class SchemaCache(Base):
    """
    Metadata Store: caches the live-fetched schema (tables/columns/PK/FK) per
    connection so we don't hit the customer's DB's information_schema on every
    single chat query — only when the cache is stale (see METADATA_CACHE_TTL_MINUTES
    in config.py) or an admin explicitly refreshes it. Stored as JSON text; the
    schema dict shape matches exactly what schema_fetcher.fetch_schema() returns.
    """
    __tablename__ = "schema_cache"
    connection_id = Column(Integer, ForeignKey("connections.id"), primary_key=True)
    schema_json = Column(Text, nullable=False)
    row_counts_json = Column(Text, nullable=True)   # approximate row counts, see query_executor.estimate_table_row_counts
    fetched_at = Column(DateTime, default=datetime.datetime.utcnow)


class SchemaProfile(Base):
    """
    Cached Schema Profiler output (null%, distinct-value estimates, lookup-table
    detection, optional redacted-of-sensitive-columns sample values). Admin-
    triggered, not automatic — profiling reads real rows from the customer's DB
    (a bounded sample, not a full scan, see schema_profiler.py), so it's treated
    like the other admin actions (analyze-relationships, generate-glossary) rather
    than something that runs silently on every query.
    """
    __tablename__ = "schema_profiles"
    connection_id = Column(Integer, ForeignKey("connections.id"), primary_key=True)
    profile_json = Column(Text, nullable=False)
    included_sample_values = Column(Boolean, default=False)
    profiled_at = Column(DateTime, default=datetime.datetime.utcnow)


class ApiKey(Base):
    """
    Enterprise integration auth: a long-lived credential (alternative to a JWT,
    which expires and is meant for an interactive browser session) that a
    customer's own backend/integration can send as `X-API-Key` instead of
    logging in. Only the hash is stored — the plaintext key is shown to the
    user exactly once, at creation time, same principle as GitHub/Stripe keys.
    """
    __tablename__ = "api_keys"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    name = Column(String, nullable=False)
    key_prefix = Column(String, nullable=False)   # first few chars, shown in the UI so a user can tell keys apart
    key_hash = Column(String, nullable=False, unique=True)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)
    last_used_at = Column(DateTime, nullable=True)
    revoked = Column(Boolean, default=False)


class QueryCache(Base):
    """
    Repeat-question cache — ALWAYS-FRESH semantics. A cache HIT no longer replays
    stored rows; it re-runs the cached RAW SQL (raw_generated_sql) through the same
    authorize+execute pipeline as the current user, so every returned row set is
    re-validated (blocked columns/tables, capabilities, row-level filters, row
    limit, cost check) and reflects the live database. What the cache actually
    saves is the LLM generate_sql call — the SQL is reused, the DATA is re-fetched.

    result_json therefore no longer stores rows at rest (a privacy improvement —
    empty {"columns": [], "rows": []} is written); the TTL (CACHE_TTL_MINUTES)
    bounds how long the same generated SQL is reused before forced regeneration
    (to pick up schema/glossary/semantic changes), NOT data staleness.
    raw_generated_sql is the RAW pre-row-level-filter SQL re-run on a hit; a NULL/
    empty value (pre-migration row) is treated as a cache MISS and never served.
    """
    __tablename__ = "query_cache"
    id = Column(Integer, primary_key=True)
    connection_id = Column(Integer, ForeignKey("connections.id"))
    question_hash = Column(String, index=True)
    question_text = Column(Text)
    generated_sql = Column(Text)
    raw_generated_sql = Column(Text, nullable=True)
    result_json = Column(Text)
    summary_text = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)


class ConnectionAccess(Base):
    """
    Which user groups may see/use a connection. This is coarse, connection-level
    gating that decides whether a connection appears in a user's picker and can
    be queried at all — distinct from AccessRule/RoleCapability, which restrict
    what's visible WITHIN a connection a user already has.

    Semantics (deliberately backward-compatible): a connection with NO rows here
    is unrestricted — visible to every user, exactly as before this table
    existed. Add one or more rows and it becomes visible only to those groups
    (admins always see everything regardless).
    """
    __tablename__ = "connection_access"
    id = Column(Integer, primary_key=True)
    connection_id = Column(Integer, ForeignKey("connections.id"))
    group = Column(String, nullable=False)   # role label, e.g. "hr", "finance"


class Dashboard(Base):
    """
    A private, per-user collection of saved result "tiles" (charts/tables) — the
    Dashboards feature (charts Phase 2). Dashboards are PRIVATE to the owning
    user: every read and write filters by user_id at the query level (see
    main._get_owned_dashboard), so another user — even inside the same org — gets
    a 404, never someone else's board (the same IDOR posture as chat sessions and
    get_owned_connection).

    Tenant isolation: organization_id is STAMPED from the owning user at write
    time (from current_user, never taken from request input) — same model as
    LLMCallLog and every other org-scoped table. It's a defense-in-depth stamp;
    the primary isolation choke point is the strict user_id filter above.

    Privacy (rows at rest): a dashboard's tiles freeze a SNAPSHOT of the result
    columns/rows at save time (see DashboardTile.rows_json) — actual customer
    result data stored at rest, same data class as LLMCallLog's captured summary
    rows. Readable only by the owning user; no retention sweep yet. See PRIVACY.md.
    """
    __tablename__ = "dashboards"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), index=True)
    # nullable=True for the same ADD-COLUMN-only migration reason as
    # User.organization_id; always stamped from current_user at write time.
    organization_id = Column(Integer, ForeignKey("organizations.id"), nullable=True)
    name = Column(String, nullable=False)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)


class DashboardTile(Base):
    """
    One saved tile on a Dashboard. A tile stores only what's needed to RE-RUN a
    query — connection_id + sql_text (the RAW pre-row-level-filter LLM SQL) +
    question — it does NOT store the result data at rest: columns_json/
    rows_json are always written as an empty placeholder ("[]") and are never
    populated by refresh or edit-question either (see those endpoints in
    main.py) — every view fetches live data on demand instead. Scoped
    transitively via dashboard_id: it's only ever reachable through a Dashboard
    the current user owns, so there's no separate user_id here — authorization
    happens on the parent (see main._get_owned_dashboard).

    Privacy: no result data is persisted here at all — see PRIVACY.md. (A tile
    created by an earlier version of this feature, before this change, may
    still hold its original frozen snapshot in columns_json/rows_json; that
    existing data is not retroactively cleared, but no NEW data is ever written
    to these columns going forward.)

    Refreshability: connection_id/sql_text/question are captured SERVER-SIDE
    from the owning QueryLog at save time (raw_generated_sql, status "ok") —
    the client never supplies the SQL. A refresh re-runs that RAW SQL through
    the FULL authorize+execute pipeline from scratch for the CURRENT user
    (re-validating blocked tables/columns, capabilities, and re-applying the
    user's own row-level filters) and returns the live result WITHOUT writing
    it back. These three columns are nullable and ADD-COLUMN self-migrated — a
    legacy tile from before the refresh feature (all NULL) is simply not
    refreshable. sql_text is NEVER returned to any client (see
    get_dashboard's serializer).
    """
    __tablename__ = "dashboard_tiles"
    id = Column(Integer, primary_key=True)
    dashboard_id = Column(Integer, ForeignKey("dashboards.id"), index=True)
    # Refreshability metadata — all nullable; NULL = legacy snapshot-only tile.
    connection_id = Column(Integer, ForeignKey("connections.id"), nullable=True)
    sql_text = Column(Text, nullable=True)       # RAW pre-row-level-filter LLM SQL (server-captured, never client-supplied)
    question = Column(Text, nullable=True)       # the natural-language question that produced this tile
    title = Column(String, nullable=False)
    # Always "[]" for a tile created after data-at-rest was removed — kept
    # NOT NULL (no schema migration needed) purely as an empty placeholder.
    columns_json = Column(Text, nullable=False)
    rows_json = Column(Text, nullable=False)
    visualization_json = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)


class ScheduledReport(Base):
    """
    A saved natural-language QUESTION scheduled to run against a connection on a
    recurring basis, with the result delivered out-of-band (email/WhatsApp). At
    fire time the OWNER's identity is re-established and the FULL /chat/query
    pipeline is re-invoked in-process as that owner (see app/scheduler.py) — so
    every security gate (blocked tables/columns, capabilities, row-level
    filters, cost estimator, SELECT-only, per-org LLM) applies exactly as if the
    owner ran the question interactively. Nothing here can widen the query
    surface; it only re-runs an already-authorized question on a timer.

    Isolation: user_id is the OWNER; organization_id is STAMPED from the creating
    user at write time (never taken from request input), same model as Dashboard/
    LLMCallLog. Every CRUD path filters by user_id — a report is private to its
    owner (404 for anyone else, even in the same org), same IDOR posture as
    Dashboard/get_owned_connection.

    Fire-time re-authorization (app/scheduler._run_one_report): the owner's
    is_active flag, the org's is_active flag, connection ownership
    (get_owned_connection) AND group-level access (user_can_access_connection)
    are ALL re-checked at fire time, not create time — a disabled owner,
    suspended org, deleted/cross-org connection, or a group that lost access
    causes the run to be skipped without executing any query. This replaces the
    is_active / access checks that get_current_user + the /chat/query preamble
    normally perform but which the in-process call bypasses.

    next_run_at is the double-fire guard: run_due_reports claims a due report by
    a portable compare-and-set UPDATE (advance next_run_at WHERE next_run_at is
    still due) and only proceeds if exactly one row was updated, so two
    overlapping ticks (or two workers) can never both fire the same report.
    """
    __tablename__ = "scheduled_reports"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), index=True)  # OWNER — fired under this identity
    # nullable=True for the same ADD-COLUMN-only migration reason as
    # Dashboard.organization_id; always stamped from current_user at write time.
    organization_id = Column(Integer, ForeignKey("organizations.id"), nullable=True)
    connection_id = Column(Integer, ForeignKey("connections.id"))
    # Reserved for later "schedule a tile/dashboard" sources; today only
    # "question" is ever written.
    source_type = Column(String, default="question")
    question = Column(Text, nullable=False)      # ≤2000, control-char stripped like ChatQueryIn.question
    title = Column(String, nullable=False)
    frequency = Column(String, nullable=False)   # "daily" | "weekly"
    hour = Column(Integer, nullable=False)        # 0-23, UTC
    minute = Column(Integer, nullable=False)      # 0-59, UTC
    day_of_week = Column(Integer, nullable=True)  # 0=Mon..6=Sun (Python weekday()); required for weekly
    channel = Column(String, nullable=False)      # "email" | "whatsapp" | "both"
    recipient_email = Column(String, nullable=True)      # defaults to owner.email when channel includes email
    recipient_whatsapp = Column(String, nullable=True)   # E.164, required when channel includes whatsapp
    is_active = Column(Boolean, default=True)
    next_run_at = Column(DateTime, index=True)    # UTC; the compare-and-set double-fire guard
    last_run_at = Column(DateTime, nullable=True)
    last_status = Column(String, nullable=True)   # ok | delivery_failed | query_failed | skipped_* | error
    last_error = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)


class ScheduledReportRun(Base):
    """
    Append-only audit row per fire of a ScheduledReport (see app/scheduler.py).
    organization_id is copied from the parent report (already stamped) purely so
    a run is org-attributable on its own. Bounded retention sweep below
    (_sweep_scheduled_report_runs), mirroring _sweep_llm_call_logs.
    """
    __tablename__ = "scheduled_report_runs"
    id = Column(Integer, primary_key=True)
    scheduled_report_id = Column(Integer, ForeignKey("scheduled_reports.id"), index=True)
    organization_id = Column(Integer, ForeignKey("organizations.id"), nullable=True, index=True)
    fired_at = Column(DateTime, default=datetime.datetime.utcnow)
    status = Column(String)          # ok | delivery_failed | query_failed | skipped_* | error
    row_count = Column(Integer, default=0)
    channel = Column(String, nullable=True)
    error = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)


def _run_lightweight_migrations():
    """
    Base.metadata.create_all() only creates tables that don't exist yet — it never
    adds a new column to a table that's already there. For a project this size,
    pulling in full Alembic is overkill, so this does the minimal safe equivalent:
    for each declared column, check if it's actually present in the existing table
    and ALTER TABLE ADD COLUMN if not. Existing rows keep their data; the new
    column gets NULL (or the Python-level default doesn't retroactively apply to
    old rows — handle that in application logic, as done for BusinessGlossaryTerm.status).
    """
    from sqlalchemy import inspect
    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())

    for table in Base.metadata.sorted_tables:
        if table.name not in existing_tables:
            continue  # brand new table — create_all() already handles this correctly
        existing_columns = {c["name"] for c in inspector.get_columns(table.name)}
        for column in table.columns:
            if column.name in existing_columns:
                continue
            col_type = column.type.compile(engine.dialect)
            default_clause = ""
            if column.default is not None and column.default.is_scalar:
                default_val = column.default.arg
                if isinstance(default_val, str):
                    default_clause = f" DEFAULT '{default_val}'"
                elif isinstance(default_val, (int, float)):
                    default_clause = f" DEFAULT {default_val}"
            with engine.connect() as conn:
                conn.exec_driver_sql(
                    f"ALTER TABLE {table.name} ADD COLUMN {column.name} {col_type}{default_clause}"
                )
                conn.commit()
            print(f"[MIGRATION] Added column {table.name}.{column.name}")


def _backfill_default_organization():
    """
    organization_id lands NULL on every pre-existing users/connections row the
    first time this version runs (ADD COLUMN can't set a real FK default).
    Idempotently create-or-fetch one "Default Organization" and backfill any
    NULL row into it, so an already-running single-tenant deployment keeps
    working unchanged — same "app-level backfill" pattern already used for
    BusinessGlossaryTerm.status (see _run_lightweight_migrations' docstring).
    Cheap no-op on every startup after the first.
    """
    db = SessionLocal()
    try:
        needs_backfill = (
            db.query(User).filter(User.organization_id.is_(None)).first() is not None
            or db.query(Connection).filter(Connection.organization_id.is_(None)).first() is not None
        )
        if not needs_backfill:
            return

        default_org = db.query(Organization).filter(Organization.slug == "default").first()
        if not default_org:
            default_org = Organization(name="Default Organization", slug="default")
            db.add(default_org)
            db.commit()
            db.refresh(default_org)

        db.query(User).filter(User.organization_id.is_(None)).update(
            {User.organization_id: default_org.id}, synchronize_session=False
        )
        db.query(Connection).filter(Connection.organization_id.is_(None)).update(
            {Connection.organization_id: default_org.id}, synchronize_session=False
        )
        # ADD COLUMN gave every existing row role='member' (the SQL-level
        # DEFAULT). Anyone who was already group="admin"/"superadmin" under
        # the old model must NOT be silently demoted to member — promote them
        # to super_admin so nobody is locked out of admin access by this
        # migration. New deployments after this version never hit this path
        # (role is set explicitly at every user-creation call site).
        db.query(User).filter(
            User.role == "member", User.group.in_(["admin", "superadmin"])
        ).update({User.role: "super_admin"}, synchronize_session=False)
        db.commit()
        print(f"[MIGRATION] Backfilled organization_id -> {default_org.id} ('{default_org.name}') for existing users/connections")
    finally:
        db.close()


LLM_TEXT_RETENTION_DAYS = 30


def _sweep_llm_call_logs():
    """
    Retention/scrub sweep for LLMCallLog, mirroring cache_manager.py's
    cutoff+delete pattern. Runs on startup (from init_db) and is safe to call
    directly (tests do). Two passes:

    (a) Hard-delete any row older than LLM_TEXT_RETENTION_DAYS (30d) entirely.

    (b) Grace-window scrub — for rows older than settings.LLM_TEXT_GRACE_DAYS
        (default 7d) whose parent QueryLog was a clean success (status=="ok")
        AND was NOT downvoted (feedback != "down"), null out prompt_text/
        response_text but keep the row (counts/latency). Text is deliberately
        kept for any NON-successful query (status in blocked/error/
        clarification_needed) OR any downvoted one — those are exactly where the
        prompt/response is the diagnostic value — until the 30-day hard delete.

    Implementation-1 toggle behavior: when the global "capture_all_llm_calls"
    AppSetting is on, pass (b) is skipped entirely — while full-capture is
    enabled, ok/non-downvoted text is retained globally rather than scrubbed
    (up to the 30-day hard cap in (a), which always applies).

    Robustness: the whole sweep is wrapped so a failure can NEVER propagate out
    of init_db() and block app startup — a retention hiccup must never take the
    service down. The scrub also batches its id list so it can't blow past
    SQLite's bound-variable limit (default app DB) on a high-volume deployment.
    """
    import logging
    db = SessionLocal()
    try:
        now = datetime.datetime.utcnow()

        hard_cutoff = now - datetime.timedelta(days=LLM_TEXT_RETENTION_DAYS)
        db.query(LLMCallLog).filter(LLMCallLog.created_at < hard_cutoff).delete(
            synchronize_session=False
        )

        capture_all_row = db.query(AppSetting).get("capture_all_llm_calls")
        capture_all = capture_all_row is not None and capture_all_row.value == "true"

        if not capture_all:
            grace_cutoff = now - datetime.timedelta(days=settings.LLM_TEXT_GRACE_DAYS)
            scrub_ids = [
                row_id
                for (row_id,) in (
                    db.query(LLMCallLog.id)
                    .join(QueryLog, LLMCallLog.query_log_id == QueryLog.id)
                    .filter(
                        LLMCallLog.created_at < grace_cutoff,
                        QueryLog.status == "ok",
                        (QueryLog.feedback.is_(None)) | (QueryLog.feedback != "down"),
                    )
                    .all()
                )
            ]
            # Batch to stay well under SQLite's 999 bound-variable cap regardless
            # of how many rows fall in the grace window.
            for i in range(0, len(scrub_ids), 400):
                chunk = scrub_ids[i:i + 400]
                db.query(LLMCallLog).filter(LLMCallLog.id.in_(chunk)).update(
                    {LLMCallLog.prompt_text: None, LLMCallLog.response_text: None},
                    synchronize_session=False,
                )
        db.commit()
    except Exception as e:
        # Never let retention crash startup — log and move on.
        logging.getLogger("textsql").warning(f"LLMCallLog retention sweep failed (non-fatal): {e}")
        try:
            db.rollback()
        except Exception:
            pass
    finally:
        db.close()


SCHEDULED_REPORT_RUN_RETENTION_DAYS = 90


def _sweep_scheduled_report_runs():
    """
    Bounded retention for ScheduledReportRun audit rows, mirroring
    _sweep_llm_call_logs' "never crash startup" posture: hard-delete any run row
    older than SCHEDULED_REPORT_RUN_RETENTION_DAYS. Wrapped so a failure can
    never propagate out of init_db() and block app startup.
    """
    import logging
    db = SessionLocal()
    try:
        cutoff = datetime.datetime.utcnow() - datetime.timedelta(days=SCHEDULED_REPORT_RUN_RETENTION_DAYS)
        db.query(ScheduledReportRun).filter(ScheduledReportRun.created_at < cutoff).delete(
            synchronize_session=False
        )
        db.commit()
    except Exception as e:
        logging.getLogger("textsql").warning(f"ScheduledReportRun retention sweep failed (non-fatal): {e}")
        try:
            db.rollback()
        except Exception:
            pass
    finally:
        db.close()


def init_db():
    Base.metadata.create_all(bind=engine)
    _run_lightweight_migrations()
    _backfill_default_organization()
    _sweep_llm_call_logs()
    _sweep_scheduled_report_runs()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
