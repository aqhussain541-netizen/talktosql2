import re
import time
import json
import hmac
import secrets
import datetime
from typing import Optional
from xml.sax.saxutils import escape
from fastapi import FastAPI, Depends, HTTPException, Request, Form, Response
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session
from sqlalchemy import text
from pydantic import BaseModel, Field, field_validator, model_validator

from app.config import settings
from app.logging_config import configure_logging, logger

configure_logging(settings.LOG_LEVEL)

if settings.SENTRY_DSN:
    try:
        import sentry_sdk
        sentry_sdk.init(dsn=settings.SENTRY_DSN, traces_sample_rate=0.1)
        logger.info("Sentry error tracking enabled")
    except ImportError:
        logger.warning("SENTRY_DSN is set but sentry-sdk isn't installed — run: pip install sentry-sdk")

from app.models import init_db, get_db, Connection, ChatSession, QueryLog, LLMCallLog, AccessRule, User, UserIdentityMap, RoleCapability, UserCapabilityOverride, AppSetting, BusinessGlossaryTerm, BusinessMetric, InferredRelationship, TableDescription, SchemaProfile, ApiKey, QueryCache, ConnectionAccess, Organization, Dashboard, DashboardTile, ScheduledReport, ScheduledReportRun, org_scoped_key
from app.schema_profiler import profile_schema, lookup_table_names
from app.glossary import list_terms, match_glossary_terms, glossary_to_prompt_string, matched_table_names
from app.relationship_analyzer import analyze_relationships
from app.glossary_generator import generate_glossary_suggestions, GlossaryGenerationError, suggest_term_from_unresolved_question
from app.semantic_layer import generate_table_descriptions, build_semantic_context, SemanticLayerError
from app import metadata_store
from app.schema_retriever import retrieve_relevant_tables
from app.sql_repair import repair_sql, SqlRepairError
from app.sql_cost_estimator import estimate_risk, QueryRiskError
from app.conversation_context import build_context_block, get_recent_successful_turns
from app.viz_planner import plan_visualization
from app.learning_store import get_positive_examples, get_negative_examples, export_training_data, get_stats as get_learning_stats
from app.security import encrypt, decrypt, mask
from app.auth import (
    hash_password, verify_password, create_access_token, get_current_user, require_admin,
    require_org_admin, require_super_admin,
    generate_api_key, hash_api_key,
)
from app.org_scope import get_owned_connection, get_owned_user, org_scoped, stamp_organization_id
from app.db_connector import get_engine, get_cached_engine, engine_for_connection, invalidate_cached_engine, test_connection, probe_read_only
from app.schema_fetcher import fetch_schema, schema_to_prompt_string
from app.access_rules import (
    get_blocked_columns, get_blocked_tables, get_row_level_rules, apply_row_level_filters, MissingIdentityMappingError
)
from app.sql_validator import (
    validate_select_only, enforce_row_limit, check_no_blocked_tables,
    contains_aggregate, has_where_clause, find_unknown_tables, _enforce_blocked_columns,
    enforce_null_safe_ranking, SQLValidationError
)
from app.capabilities import get_capability, get_all_capabilities_for_group, get_effective_capabilities
from app.sql_generator import generate_sql, LLMGenerationError, DEFAULT_SYSTEM_PROMPT
from app.query_executor import execute_query, QueryExecutionError
from app.cache_manager import get_cached, set_cache, clear_cache
from app.rate_limiter import rate_limiter, RateLimitExceeded, login_rate_limiter
from app.input_sanitizer import validate_identifier, sanitize_free_text
from app import sso
from app.sso_code_store import sso_code_store
from app.twilio_verify import verify_signature as verify_twilio_signature, reconstruct_url
from app.llm_provider import resolve_provider_and_model, resolve_org_llm, _normalize_provider
from app import scheduler

try:
    # python3-saml (and its native xmlsec dependency) is only needed for SAML
    # SSO specifically — guard the import so a deployment/dev environment
    # that never sets any SAML_* env var (the default) doesn't need it
    # installed at all for the rest of the app to boot and run normally.
    from app import saml
    _SAML_LIBRARY_AVAILABLE = True
except ImportError:
    saml = None
    _SAML_LIBRARY_AVAILABLE = False
    logger.warning(
        "python3-saml is not installed — SAML SSO routes will return 404 even if "
        "SAML_* env vars are set. Run: pip install python3-saml"
    )

app = FastAPI(title="Text-to-SQL API")
DELETED_CHAT_TITLE = "__deleted__"

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,  # set FRONTEND_URL(S) in .env for production domains
    allow_methods=["*"],
    allow_headers=["*"],
)

init_db()


def _audit_identity(request: Request) -> str:
    """
    Best-effort caller identity for the audit log line below — decoded WITHOUT
    hitting the DB (no signature-expiry enforcement either) so this stays cheap
    enough to run on every single request in middleware. This is for audit
    trail visibility only; it is NEVER used for authorization — every route
    still enforces identity/expiry properly via get_current_user.
    """
    from jose import jwt as _jwt, JWTError as _JWTError
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        try:
            payload = _jwt.decode(
                auth[7:], settings.JWT_SECRET_KEY, algorithms=[settings.JWT_ALGORITHM],
                options={"verify_exp": False},
            )
            return f"user:{payload.get('sub', 'unknown')}"
        except _JWTError:
            return "anonymous"
    if request.headers.get("x-api-key"):
        return "api-key"  # resolving to a user_id needs a DB hash lookup — done at the route level, not here
    return "anonymous"


@app.middleware("http")
async def log_requests(request: Request, call_next):
    """Structured log line per request — method, path, status, latency, caller
    identity, and timestamp. This is the audit trail baseline: who did what,
    when, and how it went — the minimum needed to reconstruct an incident or
    answer a compliance question without a customer having to tell you first."""
    start = time.time()
    response = await call_next(request)
    duration_ms = round((time.time() - start) * 1000, 1)
    logger.info(
        f"{request.method} {request.url.path} {response.status_code}",
        extra={
            "method": request.method, "path": request.url.path,
            "status": response.status_code, "duration_ms": duration_ms,
            "user": _audit_identity(request),
            "timestamp": datetime.datetime.utcnow().isoformat() + "Z",
            "client_ip": _client_ip(request),
        },
    )
    return response


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    """
    Global safety net: any exception a route didn't already turn into an
    HTTPException lands here. Logs full context (path, method, caller identity,
    exception type/message, traceback) as a structured JSON error line — the
    exact thing you need in a log aggregator to get paged/notice a 500 spike —
    then returns a generic message to the client (never the raw exception,
    which could leak internals like a DB connection string or stack trace).
    """
    logger.error(
        f"Unhandled exception on {request.method} {request.url.path}: {exc}",
        exc_info=exc,
        extra={
            "method": request.method, "path": request.url.path,
            "user": _audit_identity(request),
            "client_ip": _client_ip(request),
            "timestamp": datetime.datetime.utcnow().isoformat() + "Z",
            "exception_type": type(exc).__name__,
        },
    )
    # A 500 raised here is produced by Starlette's ServerErrorMiddleware, which
    # sits OUTSIDE the CORSMiddleware — so without this the response carries no
    # Access-Control-Allow-Origin header and the browser reports a genuine
    # server error as a misleading "CORS policy" block, hiding the real cause.
    # Reflect the CORS headers for an allowed origin so the client sees the 500.
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error"},
        headers=_cors_headers_for(request),
    )


def _cors_headers_for(request: Request) -> dict:
    """CORS headers to attach to error responses that bypass CORSMiddleware
    (unhandled 500s). Mirrors the middleware's allow-list: reflect the request
    Origin only if it's permitted (or '*' if the app allows all)."""
    origin = request.headers.get("origin")
    if not origin:
        return {}
    allowed = settings.CORS_ORIGINS
    if "*" in allowed:
        return {"Access-Control-Allow-Origin": "*"}
    if origin in allowed:
        return {"Access-Control-Allow-Origin": origin, "Vary": "Origin"}
    return {}


@app.get("/health")
def health(db: Session = Depends(get_db)):
    """
    Liveness/readiness check — point your uptime monitor (UptimeRobot, a load
    balancer health check, etc.) at this. Checks the app's own DB (SQLite) is
    reachable; does NOT check every customer connection (that would be slow and
    isn't what a load balancer needs — use /connections/{id}/test for that).
    """
    try:
        db.execute(text("SELECT 1"))
        db_ok = True
    except Exception as e:
        db_ok = False
        logger.error(f"Health check DB failure: {e}")
    status_code = 200 if db_ok else 503
    body = {"status": "ok" if db_ok else "degraded", "database": "ok" if db_ok else "unreachable"}
    return JSONResponse(content=body, status_code=status_code)


class SignupIn(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    name: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=8, max_length=128)
    group: str = "user"  # in production, only an existing admin should be able to set group="admin"

    @field_validator("email")
    @classmethod
    def _clean_email(cls, v):
        return sanitize_free_text(v).lower()

    @field_validator("name")
    @classmethod
    def _clean_name(cls, v):
        cleaned = sanitize_free_text(v)
        if not cleaned:
            raise ValueError("name cannot be empty or only control characters")
        return cleaned


class LoginIn(BaseModel):
    email: str = Field(min_length=1, max_length=254)
    password: str = Field(min_length=1, max_length=128)


def _client_ip(request: Request) -> str:
    """
    request.client.host only gives the real browser IP for a DIRECT connection.
    Once this sits behind nginx/Caddy (which the deployment guide recommends),
    request.client.host would be the proxy's own IP for every request — making
    the login rate limiter useless (everyone looks like the same "client").
    X-Forwarded-For (set by the reverse proxy) carries the real IP instead.
    NOTE: only trust this header when a reverse proxy you control sets it —
    if this API were ever exposed directly to the internet without a proxy,
    a client could forge X-Forwarded-For to fake a different IP each request
    and bypass this limiter entirely.
    """
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


@app.post("/auth/signup")
def signup(request: Request, payload: SignupIn, db: Session = Depends(get_db)):
    try:
        login_rate_limiter.check(_client_ip(request))
    except RateLimitExceeded as e:
        raise HTTPException(429, str(e), headers={"Retry-After": str(e.retry_after_seconds)})

    if db.query(User).filter(User.email == payload.email).first():
        raise HTTPException(400, "An account with this email already exists")

    # Public self-serve signup only ever does one useful thing in the
    # multi-org model: bootstrapping the very first account (super_admin) on
    # a brand-new deployment, since org creation — and every org's first
    # org_admin — is otherwise super_admin-only (see POST /organizations,
    # POST /organizations/{id}/admin). A signup after that would create an
    # orphaned account with no organization and essentially no access to
    # anything, so it's disabled entirely rather than silently producing
    # useless accounts. Real users are created by their org_admin instead
    # (POST /users), scoped to the right org from the start.
    is_first_user = db.query(User).count() == 0
    if not is_first_user:
        raise HTTPException(
            403,
            "Signup is disabled. Ask your organization admin to create your account, "
            "or log in if you already have one.",
        )
    effective_group = payload.group if payload.group in {"admin", "superadmin"} else "admin"

    user = User(
        email=payload.email,
        name=payload.name,
        password_hash=hash_password(payload.password),
        group=effective_group,
        role="super_admin",
        organization_id=None,
    )
    db.add(user)
    db.commit()
    db.refresh(user)

    token = create_access_token(user.id, user.group, user.role, user.organization_id)
    return {"token": token, "user": {"id": user.id, "name": user.name, "email": user.email, "group": user.group, "role": user.role, "organization_id": user.organization_id}}


@app.post("/auth/login")
def login(request: Request, payload: LoginIn, db: Session = Depends(get_db)):
    try:
        login_rate_limiter.check(_client_ip(request))
    except RateLimitExceeded as e:
        raise HTTPException(429, str(e), headers={"Retry-After": str(e.retry_after_seconds)})

    user = db.query(User).filter(User.email == payload.email).first()
    if not user or not verify_password(payload.password, user.password_hash):
        raise HTTPException(401, "Incorrect email or password")

    token = create_access_token(user.id, user.group, user.role, user.organization_id)
    return {"token": token, "user": {"id": user.id, "name": user.name, "email": user.email, "group": user.group, "role": user.role, "organization_id": user.organization_id}}


@app.get("/auth/me")
def me(current_user: User = Depends(get_current_user)):
    return {
        "id": current_user.id,
        "name": current_user.name,
        "email": current_user.email,
        "group": current_user.group,
        "role": current_user.role,
        "organization_id": current_user.organization_id,
    }


class ChangePasswordIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


@app.post("/auth/change-password")
def change_password(payload: ChangePasswordIn, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if not verify_password(payload.current_password, current_user.password_hash):
        raise HTTPException(401, "Current password is incorrect")
    current_user.password_hash = hash_password(payload.new_password)
    db.commit()
    return {"success": True}


@app.get("/auth/config")
def auth_config(db: Session = Depends(get_db)):
    """Unauthenticated — the frontend calls this before rendering the login
    screen, to decide whether to show a "Continue with SSO" and/or "Continue
    with SAML SSO" button. sso_enabled means OIDC specifically (unchanged
    meaning — existing public API surface); saml_enabled is a separate,
    independently-configurable flag. voice_input_enabled is the admin-controlled
    toggle for the chat's mic / speech-to-text button (cosmetic, safe to expose
    unauthenticated). signup_available mirrors /auth/signup's own is_first_user
    gate — lets the frontend hide the "Sign up" link entirely once any
    account exists, while still allowing a genuinely fresh deployment to
    bootstrap its first (super_admin) account through the product UI."""
    return {
        "sso_enabled": settings.SSO_ENABLED,
        "saml_enabled": settings.SAML_ENABLED and _SAML_LIBRARY_AVAILABLE,
        "voice_input_enabled": get_voice_enabled(db),
        "signup_available": db.query(User).count() == 0,
    }


def _complete_sso_login(db: Session, *, subject: str, email: Optional[str], name: Optional[str], provider_name: str) -> RedirectResponse:
    """
    Shared by both the OIDC callback and the SAML ACS route: given a verified
    (subject, email, name) from whichever protocol, finds-or-links-or-
    provisions the local user and hands the browser off to the frontend with
    a one-time login code. This is deliberately protocol-agnostic — claims
    *extraction* differs (JWT decode vs XML signature verification) but what
    the app does with a validated identity does not, and duplicating this
    logic risks the two paths silently drifting apart over time.
    """
    if not email:
        raise HTTPException(400, "Identity provider did not return an email claim.")

    user = db.query(User).filter(User.sso_subject == subject).first()
    if not user:
        # Not seen this IdP subject before — link to an existing account with
        # the same email (e.g. an admin pre-created the user), or provision a
        # brand-new one. Either way password login stays impossible for this
        # account (see models.py:User.sso_subject for why password_hash is
        # still set, just to an unusable random value).
        user = db.query(User).filter(User.email == email).first()
        if user:
            user.sso_subject = subject
            user.sso_provider = provider_name
        else:
            is_first_user = db.query(User).count() == 0
            user = User(
                email=email,
                name=name or email,
                password_hash=hash_password(secrets.token_hex(32)),
                group="superadmin" if is_first_user else "user",
                role="super_admin" if is_first_user else "member",
                organization_id=None,
                sso_subject=subject,
                sso_provider=provider_name,
            )
            db.add(user)
        db.commit()
        db.refresh(user)

    if not user.is_active:
        raise HTTPException(403, "This account has been disabled.")

    login_code = sso_code_store.create(user.id)
    frontend_url = settings.CORS_ORIGINS[0] if settings.CORS_ORIGINS else "http://localhost:5173"
    return RedirectResponse(f"{frontend_url}?sso_code={login_code}")


@app.get("/auth/sso/login")
def sso_login():
    if not settings.SSO_ENABLED:
        raise HTTPException(404, "SSO is not configured on this deployment.")
    state = sso.create_sso_state()
    return RedirectResponse(sso.build_authorize_url(state))


@app.get("/auth/sso/callback")
def sso_callback(code: str, state: str, db: Session = Depends(get_db)):
    """
    The IdP redirects the browser here after the user authenticates. Verifies
    the round-trip, provisions/links the local user, and redirects the browser
    onward to the frontend with a one-time code — never the real session JWT
    (see app/sso_code_store.py for why).
    """
    if not settings.SSO_ENABLED:
        raise HTTPException(404, "SSO is not configured on this deployment.")
    sso.verify_sso_state(state)

    try:
        tokens = sso.exchange_code_for_tokens(code)
        claims = sso.verify_id_token(tokens["id_token"])
    except sso.SsoError as e:
        raise HTTPException(400, str(e))

    return _complete_sso_login(
        db, subject=claims["sub"], email=claims.get("email"), name=claims.get("name"),
        provider_name=settings.OIDC_PROVIDER_NAME,
    )


@app.get("/auth/saml/login")
def saml_login():
    if not settings.SAML_ENABLED or not _SAML_LIBRARY_AVAILABLE:
        raise HTTPException(404, "SAML SSO is not configured on this deployment.")
    state = sso.create_sso_state()
    return RedirectResponse(saml.build_authn_request(state))


@app.post("/auth/saml/acs")
def saml_acs(SAMLResponse: str = Form(...), RelayState: Optional[str] = Form(None), db: Session = Depends(get_db)):
    """
    Assertion Consumer Service — the IdP POSTs here (SAML uses HTTP-POST
    binding, unlike OIDC's GET-with-query-string callback). RelayState
    carries the same signed CSRF token OIDC's `state` param does (reused
    verbatim from app.sso, see app/saml.py's docstring) — SP-initiated-only
    means an absent/invalid RelayState is treated as suspicious, not
    tolerated.
    """
    if not settings.SAML_ENABLED or not _SAML_LIBRARY_AVAILABLE:
        raise HTTPException(404, "SAML SSO is not configured on this deployment.")
    if not RelayState:
        raise HTTPException(400, "Missing SAML RelayState.")
    sso.verify_sso_state(RelayState)

    try:
        claims = saml.process_response(SAMLResponse)
    except saml.SamlError as e:
        raise HTTPException(400, str(e))

    return _complete_sso_login(
        db, subject=claims["sub"], email=claims.get("email"), name=claims.get("name"),
        provider_name=settings.SAML_PROVIDER_NAME,
    )


@app.get("/auth/saml/metadata")
def saml_metadata():
    """SP metadata XML for the customer's IdP admin to upload/reference —
    the standard onboarding path for Okta/Azure AD/OneLogin. Not secret;
    unauthenticated (no user context available at this point anyway)."""
    if not settings.SAML_ENABLED or not _SAML_LIBRARY_AVAILABLE:
        raise HTTPException(404, "SAML SSO is not configured on this deployment.")
    try:
        return Response(saml.sp_metadata_xml(), media_type="application/xml")
    except saml.SamlError as e:
        raise HTTPException(400, str(e))


class SsoExchangeIn(BaseModel):
    code: str


@app.post("/auth/sso/exchange")
def sso_exchange(payload: SsoExchangeIn, db: Session = Depends(get_db)):
    """The frontend calls this immediately after being redirected back with
    ?sso_code=... — trades that one-time code for a real session token, same
    response shape as /auth/login and /auth/signup."""
    user_id = sso_code_store.consume(payload.code)
    if not user_id:
        raise HTTPException(400, "Invalid or expired SSO login code — please try logging in again.")
    user = db.get(User, user_id)
    if not user or not user.is_active:
        raise HTTPException(403, "This account is not available.")
    token = create_access_token(user.id, user.group, user.role, user.organization_id)
    return {"token": token, "user": {"id": user.id, "name": user.name, "email": user.email, "group": user.group, "role": user.role, "organization_id": user.organization_id}}


@app.post("/chat/sessions")
def create_session(connection_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if not user_can_access_connection(db, connection_id, current_user):
        raise HTTPException(403, "You don't have access to this connection")
    session = ChatSession(user_id=current_user.id, connection_id=connection_id, title="New chat")
    db.add(session)
    db.commit()
    db.refresh(session)
    return {"id": session.id, "title": session.title}


@app.get("/chat/sessions")
def list_sessions(connection_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Past conversations for the logged-in user on this connection, most recent first."""
    sessions = db.query(ChatSession).filter(
        ChatSession.user_id == current_user.id,
        ChatSession.connection_id == connection_id,
        ChatSession.title != DELETED_CHAT_TITLE,
    ).order_by(ChatSession.created_at.desc()).all()
    return [{"id": s.id, "title": s.title, "created_at": s.created_at.isoformat()} for s in sessions]


@app.delete("/chat/sessions/{session_id}")
def delete_session(session_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    session = db.query(ChatSession).filter(
        ChatSession.id == session_id,
        ChatSession.user_id == current_user.id,
    ).first()
    if not session:
        raise HTTPException(404, "Chat session not found")

    # Keep QueryLog rows for audit history; deleting a chat only hides it from
    # the user's recent chat list.
    session.title = DELETED_CHAT_TITLE
    db.commit()
    return {"deleted": True}


# ---------- Schemas (request/response bodies) ----------

# Cloud-warehouse provider fields shared by ConnectionIn/ConnectionUpdateIn.
# NOTE: the Snowflake schema field is named `db_schema` NOT `schema` — `schema`
# collides with Pydantic BaseModel.schema(); it's mapped into extra_params["schema"].
class ConnectionIn(BaseModel):
    name: str
    db_type: str  # postgresql | mysql | sqlite | mssql | snowflake | bigquery
    host: str = ""
    port: int = 0
    database: str = ""
    username: str = ""
    password: str = ""
    # Snowflake provider fields (non-secret) -> Connection.extra_params.
    account: str | None = None
    warehouse: str | None = None
    role: str | None = None
    db_schema: str | None = None
    # BigQuery provider fields (non-secret) -> Connection.extra_params.
    project: str | None = None
    dataset: str | None = None
    # BigQuery service-account JSON (SECRET) -> Connection.encrypted_extra_secret.
    service_account_json: str | None = None
    # Privacy control — see models.py:Connection.send_result_rows_to_llm.
    send_result_rows_to_llm: bool = True
    # Only honored for a super_admin caller (see org_scope.stamp_organization_id)
    # — lets the platform owner create a connection directly inside a specific
    # company's org. Ignored for org_admin/member, who always get their own org.
    organization_id: int | None = None


class ConnectionUpdateIn(BaseModel):
    """Every field optional — only the ones supplied are changed (PATCH
    semantics). `password` is special: omitted or blank means keep the current
    encrypted password (an admin editing host/port shouldn't have to re-enter
    credentials, and we never send the plaintext back to prefill the form).
    `service_account_json` follows the same blank=keep-current rule."""
    name: str | None = None
    db_type: str | None = None
    host: str | None = None
    port: int | None = None
    database: str | None = None
    username: str | None = None
    password: str | None = None
    # Cloud-warehouse provider fields (see ConnectionIn).
    account: str | None = None
    warehouse: str | None = None
    role: str | None = None
    db_schema: str | None = None
    project: str | None = None
    dataset: str | None = None
    service_account_json: str | None = None
    send_result_rows_to_llm: bool | None = None


class ChatQueryIn(BaseModel):
    connection_id: int
    session_id: int
    # Bounded well above any legitimate question, but far below a prompt-injection
    # / cost-abuse payload — also protects the LLM call's own token budget.
    question: str = Field(min_length=1, max_length=2000)
    model: str | None = None
    # "web" (default) gets a short summary sentence — the table already shows
    # every row. "whatsapp" (set internally by whatsapp_webhook) gets the
    # verbose row-by-row dump instead, since plain text is its only UI.
    channel: str = "web"

    @field_validator("question")
    @classmethod
    def _clean_question(cls, v):
        cleaned = sanitize_free_text(v)
        if not cleaned:
            raise ValueError("question cannot be empty or only control characters")
        return cleaned


def _transcribe_whatsapp_audio(media_url: str) -> str:
    """Best-effort transcription for WhatsApp audio messages.

    Twilio sends media URLs for voice notes. If the app has Groq credentials and
    the media is reachable, we transcribe it; otherwise we fall back to an
    empty string and let the caller return a helpful message.
    """
    if not media_url:
        return ""
    if not settings.GROQ_API_KEY:
        logger.warning(
            "WhatsApp audio transcription skipped — GROQ_API_KEY not set",
            extra={"event": "whatsapp_audio_no_groq_key", "media_url": media_url},
        )
        return ""
    if not settings.TWILIO_ACCOUNT_SID or not settings.TWILIO_AUTH_TOKEN:
        logger.warning(
            "WhatsApp audio transcription attempting unauthenticated media fetch — "
            "TWILIO_ACCOUNT_SID/TWILIO_AUTH_TOKEN not set, Twilio will likely reject with 401",
            extra={"event": "whatsapp_audio_no_twilio_creds", "media_url": media_url},
        )

    try:
        import httpx
        from groq import Groq

        # Twilio media URLs are auth-protected — a plain unauthenticated GET
        # gets a 401, not the audio bytes. They also 307-redirect to the
        # actual CDN content, which httpx does not follow by default.
        auth = (settings.TWILIO_ACCOUNT_SID, settings.TWILIO_AUTH_TOKEN) if settings.TWILIO_ACCOUNT_SID else None
        response = httpx.get(media_url, timeout=10, auth=auth, follow_redirects=True)
        response.raise_for_status()
        client = Groq(api_key=settings.GROQ_API_KEY, base_url=settings.GROQ_BASE_URL or None)
        audio_file = ("voice.ogg", response.content, "audio/ogg")
        transcription = client.audio.transcriptions.create(
            file=audio_file,
            model="whisper-large-v3",
            response_format="text",
        )
        result = str(transcription).strip()
        logger.info(
            "WhatsApp audio transcribed successfully",
            extra={"event": "whatsapp_audio_transcribed", "media_url": media_url, "transcript_length": len(result)},
        )
        return result
    except httpx.HTTPStatusError as exc:
        logger.warning(
            "WhatsApp audio media fetch failed",
            extra={
                "event": "whatsapp_audio_fetch_failed",
                "media_url": media_url,
                "status_code": exc.response.status_code,
                "response_body": exc.response.text[:300],
            },
        )
        return ""
    except Exception as exc:
        logger.warning(
            "WhatsApp audio transcription failed",
            extra={"event": "whatsapp_audio_transcription_failed", "media_url": media_url, "error": str(exc)},
        )
        return ""


@app.post("/whatsapp")
async def whatsapp_webhook(request: Request, db: Session = Depends(get_db)):
    """Bridge endpoint for Twilio WhatsApp messages — forwards the incoming
    question to the existing chat/query pipeline and returns a TwiML response."""
    start_time = time.time()
    form = await request.form()

    # SECURITY: prove this POST actually came from Twilio before doing anything
    # with it. /whatsapp is necessarily unauthenticated (Twilio can't send a
    # bearer token), so an X-Twilio-Signature check is the ONLY thing standing
    # between the open internet and running SQL on a customer's database.
    # Fail closed: reject if the signature is missing/wrong, or (in production)
    # if no auth token is configured to check against at all.
    signature = request.headers.get("X-Twilio-Signature", "")
    form_params = {k: v for k, v in form.items()}
    if settings.TWILIO_AUTH_TOKEN:
        url = reconstruct_url(request)
        if not verify_twilio_signature(settings.TWILIO_AUTH_TOKEN, signature, url, form_params):
            logger.warning(
                "WhatsApp webhook rejected: invalid Twilio signature",
                extra={"event": "whatsapp_bad_signature", "url": url},
            )
            return Response(status_code=403, content="Invalid signature")
    elif settings.ENV == "production":
        logger.error(
            "WhatsApp webhook rejected: TWILIO_AUTH_TOKEN not set (cannot verify sender in production)",
            extra={"event": "whatsapp_no_auth_token"},
        )
        return Response(status_code=403, content="Webhook not configured")
    # else: development without a token — allowed for local testing only.

    message_body = (form.get("Body") or form.get("body") or "").strip()
    sender = (form.get("From") or form.get("from") or "unknown").strip()
    connection_id_raw = form.get("connection_id") or request.query_params.get("connection_id")

    speech_result = (
        form.get("SpeechResult")
        or form.get("speechResult")
        or form.get("SpeechResultText")
        or form.get("speechResultText")
        or ""
    ).strip()

    media_url = ""
    for key in ["MediaUrl0", "mediaUrl0", "MediaUrl", "mediaUrl"]:
        value = form.get(key)
        if value:
            media_url = str(value).strip()
            break

    if not message_body and speech_result:
        message_body = speech_result
    if not message_body and media_url:
        message_body = _transcribe_whatsapp_audio(media_url)

    if not message_body:
        reply_text = "Sorry, I didn’t receive a message to process."
        logger.info(
            "WhatsApp webhook received an empty message",
            extra={"event": "whatsapp_empty", "sender": sender, "duration_ms": 0},
        )
        return _whatsapp_xml_response(reply_text)

    try:
        connection_id = int(connection_id_raw) if connection_id_raw else None
    except ValueError:
        connection_id = None

    to_number_raw = form.get("To") or form.get("to") or ""
    connection = _resolve_whatsapp_connection(db, to_number_raw, connection_id)

    if not connection:
        reply_text = "Sorry, no database connection is configured for this WhatsApp bridge."
        logger.error(
            "WhatsApp webhook could not find a connection",
            extra={"event": "whatsapp_missing_connection", "sender": sender, "to": to_number_raw},
        )
        return _whatsapp_xml_response(reply_text)

    bridge_user = _resolve_whatsapp_user(db, form, sender, connection.organization_id)

    session = db.query(ChatSession).filter(
        ChatSession.user_id == bridge_user.id,
        ChatSession.connection_id == connection.id,
        ChatSession.title != DELETED_CHAT_TITLE,
    ).order_by(ChatSession.created_at.desc()).first()
    if not session:
        session = ChatSession(user_id=bridge_user.id, connection_id=connection.id, title="New chat")
        db.add(session)
        db.commit()
        db.refresh(session)

    payload = ChatQueryIn(connection_id=connection.id, session_id=session.id, question=message_body, channel="whatsapp")

    try:
        response = chat_query(payload=payload, current_user=bridge_user, db=db)
        if response.get("needs_clarification"):
            reply_text = response.get("clarification_question") or "I need a bit more detail to answer that."
        else:
            # `summary` is always None now (no result rows are ever sent to the LLM),
            # so WhatsApp gets a deterministic, LLM-free sentence built locally from
            # the columns/rows already in hand — nothing leaves this backend.
            reply_text = (
                response.get("answer")
                or response.get("summary")
                or _deterministic_summary(response.get("columns"), response.get("rows"))
                or f"I found {response.get('row_count', 0)} result(s)."
            )
        logger.info(
            "WhatsApp webhook processed message successfully",
            extra={
                "event": "whatsapp_success",
                "sender": sender,
                "connection_id": connection.id,
                "duration_ms": round((time.time() - start_time) * 1000, 1),
            },
        )
    except HTTPException as exc:
        reply_text = "Sorry, I couldn’t process that request right now. Please try again later."
        logger.warning(
            "WhatsApp webhook returned an HTTP error",
            extra={
                "event": "whatsapp_http_error",
                "sender": sender,
                "connection_id": connection.id,
                "detail": str(exc.detail),
                "duration_ms": round((time.time() - start_time) * 1000, 1),
            },
        )
    except Exception as exc:
        reply_text = "Sorry, I couldn’t process that request right now. Please try again later."
        logger.exception(
            "WhatsApp webhook failed",
            extra={
                "event": "whatsapp_failure",
                "sender": sender,
                "connection_id": connection.id,
                "duration_ms": round((time.time() - start_time) * 1000, 1),
            },
        )

    return _whatsapp_xml_response(reply_text)


def _resolve_whatsapp_connection(db: Session, to_number_raw: str, explicit_connection_id: int | None) -> Optional[Connection]:
    """
    Picks which connection an inbound WhatsApp message routes to.

    Each organization gets its own dedicated Twilio number (see
    Organization.whatsapp_number) — the inbound Twilio "To" field is matched
    against it to find the right org, then that org's lowest-id connection is
    used. An explicit connection_id (form/query param) always wins if given.
    If no organization anywhere has a whatsapp_number configured yet (a
    single-tenant deployment that hasn't set up per-org routing), falls back
    to the legacy "lowest-id connection in the whole deployment" behavior.
    Once any org HAS a number configured, an unmatched "To" number is
    rejected outright rather than silently falling through to some other
    org's connection.
    """
    normalized_to = re.sub(r"(?i)^whatsapp:", "", (to_number_raw or "").strip()).strip()
    any_routing_configured = db.query(Organization).filter(Organization.whatsapp_number.isnot(None)).first() is not None

    if explicit_connection_id is not None:
        connection = db.get(Connection, explicit_connection_id)
        if connection is None:
            return None
        # Cross-org guard: once per-org routing is configured, an explicit
        # connection_id can't be used to reach a connection outside the org
        # the inbound "To" number belongs to. Preserves the legacy dev path
        # (no org has a whatsapp_number, or no "To" supplied): explicit id wins.
        if any_routing_configured and normalized_to:
            org = db.query(Organization).filter(Organization.whatsapp_number == normalized_to).first()
            if org is None or connection.organization_id != org.id:
                return None
        return connection

    if normalized_to:
        org = db.query(Organization).filter(Organization.whatsapp_number == normalized_to).first()
        if org:
            return db.query(Connection).filter(Connection.organization_id == org.id).order_by(Connection.id).first()

    if any_routing_configured:
        return None  # a number was expected to match an org and didn't — don't guess

    return db.query(Connection).order_by(Connection.id).first()


def _get_whatsapp_user_mapping(db: Session, organization_id: int | None) -> dict[str, int]:
    row = db.get(AppSetting, org_scoped_key(organization_id, "whatsapp_user_map"))
    if not row:
        return {}
    try:
        payload = json.loads(row.value or "{}")
    except Exception:
        return {}
    return {str(k).lower(): int(v) for k, v in payload.items() if str(v).isdigit()}


def _set_whatsapp_user_mapping(db: Session, organization_id: int | None, sender: str, user_id: int) -> None:
    mapping = _get_whatsapp_user_mapping(db, organization_id)
    mapping[sender.lower()] = user_id
    key = org_scoped_key(organization_id, "whatsapp_user_map")
    row = db.get(AppSetting, key)
    value = json.dumps(mapping)
    if row:
        row.value = value
    else:
        db.add(AppSetting(key=key, value=value))


def _resolve_whatsapp_user(db: Session, form, sender: str, organization_id: int | None) -> User:
    user_id_raw = (form.get("user_id") or form.get("userId") or "").strip()
    if user_id_raw:
        try:
            user_id = int(user_id_raw)
        except ValueError:
            user_id = None
        if user_id is not None:
            user = db.get(User, user_id)
            # Never bridge into a user outside the org this number/connection
            # resolved to — an explicit user_id can't be used to cross a
            # tenant boundary.
            if user and user.organization_id == organization_id:
                _set_whatsapp_user_mapping(db, organization_id, sender, user.id)
                return user

    mapping = _get_whatsapp_user_mapping(db, organization_id)
    if sender.lower() in mapping:
        user = db.get(User, mapping[sender.lower()])
        if user and user.organization_id == organization_id:
            return user

    bridge_email = f"whatsapp_{re.sub(r'[^a-zA-Z0-9]+', '_', sender.lower()).strip('_') or 'unknown'}@local.invalid"
    bridge_user = db.query(User).filter(User.email == bridge_email, User.organization_id == organization_id).first()
    if not bridge_user:
        bridge_user = User(
            email=bridge_email,
            name=f"WhatsApp {sender or 'user'}",
            password_hash=hash_password(secrets.token_hex(32)),
            # CRITICAL: this used to be group="admin" — any unknown WhatsApp
            # sender got auto-provisioned as a full, zero-authentication
            # admin account. Never grant more than the default unprivileged
            # role/group here; promote explicitly via the admin panel instead.
            group="user",
            role="member",
            organization_id=organization_id,
        )
        db.add(bridge_user)
        db.commit()
        db.refresh(bridge_user)
    return bridge_user


def _whatsapp_xml_response(message: str) -> Response:
    body = (
        "<?xml version='1.0' encoding='UTF-8'?>"
        "<Response><Message>"
        f"{escape(message)}"
        "</Message></Response>"
    )
    return Response(content=body, media_type="application/xml")


class AccessRuleIn(BaseModel):
    connection_id: int
    table_name: str
    column_name: str = "*"
    rule_type: str  # "block" | "own_row"
    owner_column: str | None = None
    applies_to_group: str = "user"

    @field_validator("table_name")
    @classmethod
    def _valid_table_name(cls, v):
        return validate_identifier(v, "table_name")

    @field_validator("column_name")
    @classmethod
    def _valid_column_name(cls, v):
        if v == "*":
            return v
        return validate_identifier(v, "column_name")

    @field_validator("owner_column")
    @classmethod
    def _valid_owner_column(cls, v):
        if v is None:
            return v
        return validate_identifier(v, "owner_column")


class IdentityMapIn(BaseModel):
    user_id: int
    connection_id: int
    table_name: str
    match_column: str
    match_value: str = Field(max_length=500)

    @field_validator("table_name")
    @classmethod
    def _valid_table_name(cls, v):
        return validate_identifier(v, "table_name")

    @field_validator("match_column")
    @classmethod
    def _valid_match_column(cls, v):
        return validate_identifier(v, "match_column")


# ---------- Connections ----------

def _restricted_connection_groups(db: Session) -> dict[int, set[str]]:
    """connection_id -> {groups allowed}, for every connection that has at least
    one ConnectionAccess row. A connection absent from this map is unrestricted
    (visible to everyone) — see models.ConnectionAccess."""
    out: dict[int, set[str]] = {}
    for row in db.query(ConnectionAccess).all():
        out.setdefault(row.connection_id, set()).add(row.group)
    return out


def user_can_access_connection(db: Session, connection_id: int, user: User) -> bool:
    """
    Gates actual DATA access — chat/query, dashboard tile refresh/edit-question,
    scheduled reports, saving a tile from a query result: every path that ends
    up running SQL against the customer's real database or reading its result
    rows. SECURITY: org-scoped with NO super_admin bypass here, deliberately —
    a customer's business data must never be reachable by the platform's own
    admin account just by virtue of being super_admin; only genuine membership
    in that organization grants it. This is intentionally stricter than
    get_owned_connection/org_scoped (org_scope.py), which still let super_admin
    see connection METADATA across orgs for account-level support (the
    connection list, its name/db_type/host — never a row of the customer's
    actual data) — no row of real customer data flows through those paths.
    Within their own org, org_admin sees everything; otherwise a connection is
    allowed if it has no access rows (unrestricted) or one matching the user's
    group.
    """
    conn = db.get(Connection, connection_id)
    if not conn:
        return False
    if conn.organization_id != user.organization_id:
        return False
    if user.role in {"org_admin", "super_admin"}:
        return True
    grants = [r.group for r in db.query(ConnectionAccess).filter(ConnectionAccess.connection_id == connection_id).all()]
    return (not grants) or (user.group in grants)


def _serialize_connection(conn, access_groups=None) -> dict:
    """Serialize a Connection for an admin response. SECURITY: only NON-secret
    fields ever leave this backend — encrypted_password, encrypted_extra_secret
    and the raw service-account JSON are NEVER included. For cloud connections,
    the parsed (non-secret) extra_params are returned for admin display, plus a
    boolean `service_account_configured` marker (never the secret itself)."""
    out = {
        "id": conn.id, "name": conn.name, "db_type": conn.db_type, "host": conn.host,
        "port": conn.port, "database": conn.database, "username": conn.username,
        "status": conn.status, "send_result_rows_to_llm": conn.send_result_rows_to_llm,
        "organization_id": conn.organization_id,
    }
    if conn.extra_params:
        try:
            out["extra_params"] = json.loads(conn.extra_params)
        except (ValueError, TypeError):
            out["extra_params"] = None
    if conn.db_type == "bigquery":
        out["service_account_configured"] = bool(conn.encrypted_extra_secret)
    if access_groups is not None:
        out["access_groups"] = access_groups
    return out


def _build_cloud_extra_params(payload) -> dict:
    """Assemble the NON-secret provider-metadata dict for a Snowflake/BigQuery
    connection from the flat request fields. Only non-None values are stored, and
    the request's `db_schema` maps to extra_params['schema']. Returns {} for the
    four original db_types (nothing to store)."""
    if payload.db_type == "snowflake":
        params = {"account": payload.account, "warehouse": payload.warehouse,
                  "role": payload.role, "schema": payload.db_schema}
    elif payload.db_type == "bigquery":
        params = {"project": payload.project, "dataset": payload.dataset}
    else:
        return {}
    return {k: v for k, v in params.items() if v is not None}


@app.post("/connections")
def create_connection(payload: ConnectionIn, current_user: User = Depends(require_org_admin), db: Session = Depends(get_db)):
    # Conditionally-required provider fields — a clean 400 (not a 404/500) when a
    # cloud connection is missing what it needs to connect at all.
    if payload.db_type == "snowflake" and not payload.account:
        raise HTTPException(status_code=400, detail="Snowflake connections require an 'account'.")
    if payload.db_type == "bigquery":
        if not payload.project:
            raise HTTPException(status_code=400, detail="BigQuery connections require a 'project'.")
        if not payload.service_account_json:
            raise HTTPException(status_code=400, detail="BigQuery connections require 'service_account_json' (the service-account key JSON).")

    extra = _build_cloud_extra_params(payload)
    # service_account_json is a SECRET — Fernet-encrypted at rest, same as the
    # password. Never stored/returned in plaintext.
    encrypted_extra_secret = encrypt(payload.service_account_json) if (payload.db_type == "bigquery" and payload.service_account_json) else None

    conn = Connection(
        name=payload.name,
        db_type=payload.db_type,
        host=payload.host,
        port=payload.port,
        database=payload.database,
        username=payload.username,
        encrypted_password=encrypt(payload.password),
        extra_params=json.dumps(extra) if extra else None,
        encrypted_extra_secret=encrypted_extra_secret,
        status="unknown",
        send_result_rows_to_llm=payload.send_result_rows_to_llm,
        organization_id=stamp_organization_id(payload.organization_id, current_user),
    )
    db.add(conn)
    db.commit()
    db.refresh(conn)
    return _serialize_connection(conn)


@app.get("/connections")
def list_connections(organization_id: int | None = None, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """
    For org_admin/member this always returns just their own organization's
    connections (org_scoped ignores organization_id for anyone but
    super_admin, same as stamp_organization_id elsewhere).

    For super_admin: with NO organization_id, returns only connections with
    NO organization (organization_id IS NULL) — the platform owner's own
    directly-created connections from a simple single-tenant bootstrap that
    never created a separate Organization (the classic "just signed up and
    added a connection" flow, still fully supported) — rather than eagerly
    loading every connection across every REAL CUSTOMER organization on the
    platform, which gets slow and returns an unusably huge list for no
    benefit. Pass organization_id (an org-switcher UI — see GET
    /organizations for the picker source) to load one specific
    organization's connections on demand instead.
    """
    if current_user.role == "super_admin" and organization_id is None:
        conns = db.query(Connection).filter(Connection.organization_id.is_(None)).all()
    else:
        conns = org_scoped(db.query(Connection), Connection, current_user, requested_org_id=organization_id).all()
    is_admin = current_user.role in {"org_admin", "super_admin"}
    restricted = _restricted_connection_groups(db)
    out = []
    for c in conns:
        # Non-admins only see unrestricted connections or ones granted to their group.
        if not is_admin and c.id in restricted and current_user.group not in restricted[c.id]:
            continue
        # Admins also get the allowed-group list so the UI can show/edit it.
        item = _serialize_connection(
            c, access_groups=sorted(restricted.get(c.id, set())) if is_admin else None)
        out.append(item)
    return out


class ConnectionPrivacySettingsIn(BaseModel):
    send_result_rows_to_llm: bool


@app.patch("/connections/{connection_id}/privacy-settings")
def update_connection_privacy_settings(connection_id: int, payload: ConnectionPrivacySettingsIn,
                                        current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    """Toggles whether /chat/query sends this connection's result rows to the
    LLM provider for summarization (see models.py:Connection.send_result_rows_to_llm
    and PRIVACY.md). Does not affect SQL generation, which never sends row data."""
    conn = get_owned_connection(connection_id, current_user, db)
    conn.send_result_rows_to_llm = payload.send_result_rows_to_llm
    db.commit()
    return {"id": conn.id, "send_result_rows_to_llm": conn.send_result_rows_to_llm}


@app.patch("/connections/{connection_id}")
def update_connection(connection_id: int, payload: ConnectionUpdateIn,
                      current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    """Edit a saved connection in place — preserves everything tied to it
    (glossary, relationships, access rules, chat history) instead of forcing a
    delete + recreate. Only supplied fields change; a blank/omitted password
    keeps the existing one."""
    conn = get_owned_connection(connection_id, current_user, db)

    if payload.name is not None:
        conn.name = payload.name
    if payload.db_type is not None:
        conn.db_type = payload.db_type
    if payload.host is not None:
        conn.host = payload.host
    if payload.port is not None:
        conn.port = payload.port
    if payload.database is not None:
        conn.database = payload.database
    if payload.username is not None:
        conn.username = payload.username
    if payload.password:  # blank/omitted = keep the current encrypted password
        conn.encrypted_password = encrypt(payload.password)

    # Cloud-warehouse provider metadata: merge any supplied NON-secret fields
    # into the stored extra_params dict (leaving unsupplied ones untouched).
    provider_fields = {
        "account": payload.account, "warehouse": payload.warehouse, "role": payload.role,
        "schema": payload.db_schema, "project": payload.project, "dataset": payload.dataset,
    }
    supplied_provider = {k: v for k, v in provider_fields.items() if v is not None}
    provider_changed = False
    if supplied_provider:
        existing = {}
        if conn.extra_params:
            try:
                existing = json.loads(conn.extra_params) or {}
            except (ValueError, TypeError):
                existing = {}
        existing.update(supplied_provider)
        conn.extra_params = json.dumps(existing) if existing else None
        provider_changed = True
    # service_account_json is a SECRET — re-encrypt ONLY if a non-blank value was
    # supplied (blank/omitted keeps the current one, mirroring the password rule).
    if payload.service_account_json:
        conn.encrypted_extra_secret = encrypt(payload.service_account_json)
        provider_changed = True

    if payload.send_result_rows_to_llm is not None:
        conn.send_result_rows_to_llm = payload.send_result_rows_to_llm

    # If anything about WHERE/HOW we connect changed, the pooled engine and the
    # cached schema now point at stale params — drop both and force a re-test.
    params_changed = (
        any(v is not None for v in (payload.db_type, payload.host, payload.port,
                                    payload.database, payload.username))
        or bool(payload.password)
        or provider_changed
    )
    if params_changed:
        conn.status = "unknown"
        metadata_store.invalidate(db, connection_id)  # commits the SchemaCache delete
    db.commit()
    if params_changed:
        invalidate_cached_engine(connection_id)
    db.refresh(conn)
    return _serialize_connection(conn)


class ConnectionAccessGroupsIn(BaseModel):
    groups: list[str]  # empty list = unrestricted (visible to every user)


@app.get("/connections/{connection_id}/access-groups")
def get_connection_access_groups(connection_id: int, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    conn = get_owned_connection(connection_id, current_user, db)
    groups = [r.group for r in db.query(ConnectionAccess).filter(ConnectionAccess.connection_id == connection_id).all()]
    return {"connection_id": connection_id, "groups": sorted(set(groups))}


@app.put("/connections/{connection_id}/access-groups")
def set_connection_access_groups(connection_id: int, payload: ConnectionAccessGroupsIn,
                                 current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    """Replace the set of groups allowed to see/use this connection. An empty
    list clears every restriction, making the connection visible to all users
    again (see models.ConnectionAccess)."""
    conn = get_owned_connection(connection_id, current_user, db)
    # De-dupe + drop blanks, "admin" is implicit (admins always see everything).
    wanted = sorted({g.strip() for g in payload.groups if g.strip() and g.strip() != "admin"})
    db.query(ConnectionAccess).filter(ConnectionAccess.connection_id == connection_id).delete(synchronize_session=False)
    for g in wanted:
        db.add(ConnectionAccess(connection_id=connection_id, group=g))
    db.commit()
    return {"connection_id": connection_id, "groups": wanted}


@app.post("/connections/{connection_id}/test")
def test_saved_connection(connection_id: int, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    conn = get_owned_connection(connection_id, current_user, db)

    extra_params = json.loads(conn.extra_params) if conn.extra_params else None
    ok, message = test_connection(conn.db_type, conn.host, conn.port, conn.database,
                                   conn.username, conn.encrypted_password,
                                   extra_params=extra_params,
                                   encrypted_extra_secret=conn.encrypted_extra_secret)
    conn.status = "connected" if ok else "error"
    db.commit()

    # Safety check: warn the admin if these credentials can write to the
    # customer's database (this app only ever needs SELECT). Best-effort and
    # never blocks the connection — see db_connector.probe_read_only.
    read_only = None
    if ok:
        try:
            engine = engine_for_connection(conn)
            verdict, ro_message = probe_read_only(engine, conn.db_type)
            read_only = verdict
            message = f"{message} · {ro_message}"
        except Exception as e:
            logger.warning(f"Read-only probe failed (non-fatal) for connection {conn.id}: {e}")

    return {"success": ok, "message": message, "read_only": read_only}


@app.delete("/connections/{connection_id}")
def delete_connection(connection_id: int, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    conn = get_owned_connection(connection_id, current_user, db)

    # Every row that references this connection must go first. Databases that
    # actually enforce foreign keys (Postgres/MySQL — i.e. a real deployment)
    # reject deleting the connection while dependents still point at it, which
    # is why the row appeared to "come back": the DELETE raised an IntegrityError
    # and rolled back. SQLite doesn't enforce FKs by default, so this stayed
    # invisible during local development.
    #
    # queries -> chat_sessions -> connection, so the queries of this connection's
    # sessions have to be cleared before the sessions themselves. LLMCallLog
    # references query_log_id, so it must go before QueryLog for the same reason.
    session_ids = [row.id for row in db.query(ChatSession.id).filter(ChatSession.connection_id == connection_id).all()]
    if session_ids:
        query_log_ids = [row.id for row in db.query(QueryLog.id).filter(QueryLog.session_id.in_(session_ids)).all()]
        if query_log_ids:
            db.query(LLMCallLog).filter(LLMCallLog.query_log_id.in_(query_log_ids)).delete(synchronize_session=False)
        db.query(QueryLog).filter(QueryLog.session_id.in_(session_ids)).delete(synchronize_session=False)
    db.query(ChatSession).filter(ChatSession.connection_id == connection_id).delete(synchronize_session=False)
    db.query(AccessRule).filter(AccessRule.connection_id == connection_id).delete(synchronize_session=False)
    db.query(UserIdentityMap).filter(UserIdentityMap.connection_id == connection_id).delete(synchronize_session=False)
    db.query(RoleCapability).filter(RoleCapability.connection_id == connection_id).delete(synchronize_session=False)
    db.query(UserCapabilityOverride).filter(UserCapabilityOverride.connection_id == connection_id).delete(synchronize_session=False)
    db.query(BusinessGlossaryTerm).filter(BusinessGlossaryTerm.connection_id == connection_id).delete(synchronize_session=False)
    db.query(BusinessMetric).filter(BusinessMetric.connection_id == connection_id).delete(synchronize_session=False)
    db.query(InferredRelationship).filter(InferredRelationship.connection_id == connection_id).delete(synchronize_session=False)
    db.query(TableDescription).filter(TableDescription.connection_id == connection_id).delete(synchronize_session=False)
    db.query(SchemaProfile).filter(SchemaProfile.connection_id == connection_id).delete(synchronize_session=False)
    db.query(QueryCache).filter(QueryCache.connection_id == connection_id).delete(synchronize_session=False)
    db.query(ConnectionAccess).filter(ConnectionAccess.connection_id == connection_id).delete(synchronize_session=False)
    # ScheduledReportRun references scheduled_report_id, so it must go before
    # ScheduledReport for the same reason as LLMCallLog/QueryLog above.
    report_ids = [row.id for row in db.query(ScheduledReport.id).filter(ScheduledReport.connection_id == connection_id).all()]
    if report_ids:
        db.query(ScheduledReportRun).filter(ScheduledReportRun.scheduled_report_id.in_(report_ids)).delete(synchronize_session=False)
    db.query(ScheduledReport).filter(ScheduledReport.connection_id == connection_id).delete(synchronize_session=False)
    # Refreshable dashboard tiles carry a nullable connection_id (see
    # DashboardTile docstring) — clear it so the tile survives as a frozen
    # snapshot (no longer refreshable) rather than blocking the delete.
    db.query(DashboardTile).filter(DashboardTile.connection_id == connection_id).update(
        {DashboardTile.connection_id: None, DashboardTile.sql_text: None}, synchronize_session=False
    )

    metadata_store.invalidate(db, connection_id)   # clears the SchemaCache row (also FK-bound)
    db.delete(conn)
    db.commit()
    invalidate_cached_engine(connection_id)
    return {"deleted": True}


@app.post("/connections/{connection_id}/refresh-schema")
def refresh_schema(connection_id: int, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    """Forces a fresh schema fetch, bypassing the Metadata Store's cache — use
    this after altering the customer's DB structure (new table/column added)
    rather than waiting for METADATA_CACHE_TTL_MINUTES to expire on its own.

    Also clears this connection's query cache — a cached SQL query was
    generated against the OLD schema shape, and letting it survive means a
    real fix here would silently do nothing until the cache's TTL happens to
    expire on its own."""
    conn = get_owned_connection(connection_id, current_user, db)
    engine = engine_for_connection(conn)
    schema = metadata_store.get_schema(db, connection_id, engine, force_refresh=True)
    clear_cache(db, connection_id)
    return {"refreshed": True, "table_count": len(schema)}


class ProfileSchemaIn(BaseModel):
    include_sample_values: bool = False


@app.post("/connections/{connection_id}/profile-schema")
def profile_schema_endpoint(connection_id: int, payload: ProfileSchemaIn = ProfileSchemaIn(),
                             current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    """
    Runs the Schema Profiler: reads a bounded sample of rows per table (not a
    full scan) to compute null%/distinct-value estimates and detect lookup
    tables. include_sample_values defaults to False — an admin has to
    explicitly opt in per run to include actual data values (sensitive-looking
    columns are redacted from samples regardless, see schema_profiler.py).

    SECURITY: get_owned_connection lets super_admin fetch a connection outside
    their own org (metadata-level access — see user_can_access_connection's
    docstring), but real sample VALUES are actual customer data, same category
    as a query result. A cross-org caller (in practice, only super_admin can
    reach this far) may profile structure only — no sample values.
    """
    conn = get_owned_connection(connection_id, current_user, db)
    if payload.include_sample_values and conn.organization_id != current_user.organization_id:
        raise HTTPException(403, "Sampling real data values across organizations isn't permitted.")
    engine = engine_for_connection(conn)
    schema = metadata_store.get_schema(db, connection_id, engine)

    profile = profile_schema(engine, schema, include_sample_values=payload.include_sample_values)

    existing = db.get(SchemaProfile, connection_id)
    profile_json = json.dumps(profile)
    if existing:
        existing.profile_json = profile_json
        existing.included_sample_values = payload.include_sample_values
        existing.profiled_at = datetime.datetime.utcnow()
    else:
        db.add(SchemaProfile(connection_id=connection_id, profile_json=profile_json,
                              included_sample_values=payload.include_sample_values))
    db.commit()
    return {"profiled": True, "table_count": len(profile), "lookup_tables": lookup_table_names(profile)}


@app.get("/connections/{connection_id}/schema-profile")
def get_schema_profile(connection_id: int, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    get_owned_connection(connection_id, current_user, db)  # 404 on cross-org / missing (super_admin bypasses)
    row = db.get(SchemaProfile, connection_id)
    if not row:
        return {"profiled": False}
    return {
        "profiled": True,
        "included_sample_values": row.included_sample_values,
        "profiled_at": row.profiled_at.isoformat(),
        "tables": json.loads(row.profile_json),
    }


@app.get("/connections/{connection_id}/schema")
def get_schema(connection_id: int, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    conn = get_owned_connection(connection_id, current_user, db)
    engine = engine_for_connection(conn)
    return fetch_schema(engine)


# ---------- Relationship Analyzer ----------

def _relationship_out(r: InferredRelationship) -> dict:
    return {
        "id": r.id, "connection_id": r.connection_id,
        "from_table": r.from_table, "from_column": r.from_column,
        "to_table": r.to_table, "to_column": r.to_column,
        "confidence": r.confidence, "reason": r.reason, "status": r.status,
    }


@app.post("/connections/{connection_id}/analyze-relationships")
def analyze_relationships_endpoint(connection_id: int, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    """
    Runs the naming-convention relationship analyzer against the live schema and
    upserts any newly-found suggestions as status="suggested". Existing
    confirmed/rejected rows are left untouched — re-running this after a schema
    change won't wipe out an admin's prior review decisions.
    """
    conn = get_owned_connection(connection_id, current_user, db)
    engine = engine_for_connection(conn)
    schema = fetch_schema(engine)
    candidates = analyze_relationships(schema)

    existing = db.query(InferredRelationship).filter(InferredRelationship.connection_id == connection_id).all()
    existing_keys = {(e.from_table, e.from_column, e.to_table, e.to_column) for e in existing}

    added = 0
    for c in candidates:
        key = (c["from_table"], c["from_column"], c["to_table"], c["to_column"])
        if key in existing_keys:
            continue
        db.add(InferredRelationship(connection_id=connection_id, **c))
        added += 1
    db.commit()
    return {"analyzed": True, "new_suggestions": added, "total_candidates_found": len(candidates)}


@app.get("/connections/{connection_id}/relationships")
def list_relationships(connection_id: int, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    get_owned_connection(connection_id, current_user, db)
    rows = db.query(InferredRelationship).filter(
        InferredRelationship.connection_id == connection_id
    ).order_by(InferredRelationship.status, InferredRelationship.from_table).all()
    return [_relationship_out(r) for r in rows]


class RelationshipReviewIn(BaseModel):
    status: str  # "confirmed" | "rejected"


@app.patch("/relationships/{relationship_id}")
def review_relationship(relationship_id: int, payload: RelationshipReviewIn, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    if payload.status not in ("confirmed", "rejected", "suggested"):
        raise HTTPException(400, "status must be confirmed, rejected, or suggested")
    r = db.get(InferredRelationship, relationship_id)
    if not r:
        raise HTTPException(404, "Relationship not found")
    get_owned_connection(r.connection_id, current_user, db)
    r.status = payload.status
    db.commit()
    # A confirmed/rejected relationship changes what the LLM is told about
    # this connection's joins — a cached SQL query predates that and must not
    # keep being served as if nothing changed.
    clear_cache(db, r.connection_id)
    return _relationship_out(r)


# ---------- Semantic Layer (table-level business-purpose descriptions) ----------

def _table_description_out(td: TableDescription) -> dict:
    return {
        "id": td.id, "connection_id": td.connection_id,
        "table_name": td.table_name, "description": td.description, "status": td.status,
    }


@app.post("/connections/{connection_id}/generate-table-descriptions")
def generate_table_descriptions_endpoint(connection_id: int, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    """
    Runs the LLM-assisted Semantic Layer generator: one short business-purpose
    sentence per table. Same review discipline as the glossary/relationship
    generators — everything lands as status="suggested" and is invisible to real
    queries until an admin confirms it.
    """
    conn = get_owned_connection(connection_id, current_user, db)
    engine = engine_for_connection(conn)
    schema = fetch_schema(engine)

    try:
        candidates = generate_table_descriptions(schema)
    except SemanticLayerError as e:
        raise HTTPException(502, str(e))

    existing = db.query(TableDescription).filter(TableDescription.connection_id == connection_id).all()
    existing_tables = {t.table_name for t in existing}

    added = 0
    for c in candidates:
        if c["table_name"] in existing_tables:
            continue  # a table already has a description (suggested/confirmed/rejected) — don't duplicate
        db.add(TableDescription(connection_id=connection_id, status="suggested", **c))
        added += 1
    db.commit()
    return {"generated": True, "new_suggestions": added, "total_candidates_found": len(candidates)}


@app.get("/connections/{connection_id}/table-descriptions")
def list_table_descriptions(connection_id: int, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    get_owned_connection(connection_id, current_user, db)
    rows = db.query(TableDescription).filter(TableDescription.connection_id == connection_id).order_by(TableDescription.status, TableDescription.table_name).all()
    return [_table_description_out(td) for td in rows]


class TableDescriptionReviewIn(BaseModel):
    status: str
    description: str | None = None  # allow light-touch edits during review


@app.patch("/table-descriptions/{description_id}")
def review_table_description(description_id: int, payload: TableDescriptionReviewIn, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    if payload.status not in ("confirmed", "rejected", "suggested"):
        raise HTTPException(400, "status must be confirmed, rejected, or suggested")
    td = db.get(TableDescription, description_id)
    if not td:
        raise HTTPException(404, "Table description not found")
    get_owned_connection(td.connection_id, current_user, db)
    td.status = payload.status
    if payload.description is not None and payload.description.strip():
        td.description = payload.description.strip()
    db.commit()
    # Confirmed table descriptions feed the LLM's semantic context — see the
    # relationship review endpoint's cache-clear for why a stale cache can't
    # be allowed to survive this.
    clear_cache(db, td.connection_id)
    return _table_description_out(td)


# ---------- Access rules ----------

@app.post("/access-rules")
def add_access_rule(payload: AccessRuleIn, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    get_owned_connection(payload.connection_id, current_user, db)
    rule = AccessRule(**payload.dict())
    db.add(rule)
    db.commit()
    db.refresh(rule)
    return {"id": rule.id}


@app.get("/access-rules/{connection_id}")
def list_access_rules(connection_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    get_owned_connection(connection_id, current_user, db)
    rules = db.query(AccessRule).filter(AccessRule.connection_id == connection_id).all()
    return [
        {"id": r.id, "table": r.table_name, "column": r.column_name,
         "rule_type": r.rule_type, "owner_column": r.owner_column, "group": r.applies_to_group}
        for r in rules
    ]


@app.patch("/access-rules/{rule_id}")
def update_access_rule(rule_id: int, payload: AccessRuleIn, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    rule = db.get(AccessRule, rule_id)
    if not rule:
        raise HTTPException(404, "Rule not found")
    get_owned_connection(rule.connection_id, current_user, db)
    rule.table_name = payload.table_name
    rule.column_name = payload.column_name
    rule.rule_type = payload.rule_type
    rule.owner_column = payload.owner_column
    rule.applies_to_group = payload.applies_to_group
    db.commit()
    return {"id": rule.id}


@app.delete("/access-rules/{rule_id}")
def delete_access_rule(rule_id: int, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    rule = db.get(AccessRule, rule_id)
    if not rule:
        raise HTTPException(404, "Rule not found")
    get_owned_connection(rule.connection_id, current_user, db)
    db.delete(rule)
    db.commit()
    return {"deleted": True}


# ---------- Users (for admin dropdowns) ----------

@app.get("/users")
def list_users(current_user: User = Depends(require_org_admin), db: Session = Depends(get_db)):
    users = org_scoped(db.query(User), User, current_user).all()
    return [{"id": u.id, "name": u.name, "email": u.email, "group": u.group, "role": u.role,
             "organization_id": u.organization_id, "is_active": u.is_active} for u in users]


class UpdateUserGroupIn(BaseModel):
    group: str  # any label — "admin", "user", "hr", "account", "finance", etc.


@app.patch("/users/{user_id}/group")
def update_user_group(user_id: int, payload: UpdateUserGroupIn, current_user: User = Depends(require_org_admin), db: Session = Depends(get_db)):
    user = get_owned_user(user_id, current_user, db)
    user.group = payload.group.strip()
    db.commit()
    return {"id": user.id, "name": user.name, "email": user.email, "group": user.group}


class UpdateUserRoleIn(BaseModel):
    role: str  # "member" | "org_admin" | "super_admin"


@app.patch("/users/{user_id}/role")
def update_user_role(user_id: int, payload: UpdateUserRoleIn, current_user: User = Depends(require_org_admin), db: Session = Depends(get_db)):
    """org_admin may promote/demote members within their own org between
    "member" and "org_admin" only — never grant super_admin, and never touch
    a user outside their org (enforced by get_owned_user). Only super_admin
    may grant super_admin itself."""
    new_role = payload.role.strip()
    if new_role not in {"member", "org_admin", "super_admin"}:
        raise HTTPException(400, "role must be one of: member, org_admin, super_admin")
    if new_role == "super_admin" and current_user.role != "super_admin":
        raise HTTPException(403, "Only a super_admin can grant super_admin")
    user = get_owned_user(user_id, current_user, db)
    if user.role == "super_admin" and current_user.role != "super_admin":
        raise HTTPException(403, "Only a super_admin can modify a super_admin")
    user.role = new_role
    db.commit()
    return {"id": user.id, "name": user.name, "email": user.email, "role": user.role}


class UpdateUserStatusIn(BaseModel):
    is_active: bool


@app.patch("/users/{user_id}/status")
def update_user_status(user_id: int, payload: UpdateUserStatusIn, current_user: User = Depends(require_org_admin), db: Session = Depends(get_db)):
    """Disable/re-enable a user account. A disabled user's existing JWTs and API
    keys are rejected immediately at auth time (see auth.get_current_user) —
    no need to wait for token expiry."""
    if user_id == current_user.id and not payload.is_active:
        raise HTTPException(400, "You cannot disable your own account")
    user = get_owned_user(user_id, current_user, db)
    if user.role == "super_admin" and current_user.role != "super_admin":
        raise HTTPException(403, "Only a super_admin can modify a super_admin")
    user.is_active = payload.is_active
    db.commit()
    return {"id": user.id, "name": user.name, "email": user.email, "group": user.group, "is_active": user.is_active}


class CreateUserIn(BaseModel):
    email: str
    name: str
    password: str = Field(min_length=8, max_length=128)
    group: str = "user"
    role: str = "member"  # org_admin may only set "member" or "org_admin" (never super_admin)
    # Only honored for a super_admin caller (see org_scope.stamp_organization_id)
    # — lets the platform owner create a user (incl. an org_admin) directly
    # inside a specific company's org. Ignored for org_admin/member, who
    # always get their own org regardless of what's sent here.
    organization_id: int | None = None


@app.post("/users")
def create_user(payload: CreateUserIn, current_user: User = Depends(require_org_admin), db: Session = Depends(get_db)):
    """org_admin creates an account directly in their own org (temp password,
    no invite-link flow — see the multi-org retrofit plan's locked-in
    decisions). super_admin may do the same for any org via organization_id
    — e.g. to add another org_admin to a company without needing that
    company's own org_admin to do it."""
    if db.query(User).filter(User.email == payload.email).first():
        raise HTTPException(400, "An account with this email already exists")
    if payload.role == "super_admin" and current_user.role != "super_admin":
        raise HTTPException(403, "Only a super_admin can grant super_admin")
    if payload.role not in {"member", "org_admin", "super_admin"}:
        raise HTTPException(400, "role must be one of: member, org_admin, super_admin")

    user = User(
        email=payload.email,
        name=payload.name,
        password_hash=hash_password(payload.password),
        group=payload.group,
        role=payload.role,
        organization_id=stamp_organization_id(payload.organization_id, current_user),
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return {"id": user.id, "name": user.name, "email": user.email, "group": user.group,
            "role": user.role, "organization_id": user.organization_id}


# ---------- Organizations (super_admin only) ----------

class OrganizationIn(BaseModel):
    name: str
    slug: str
    plan: str | None = None
    max_users: int | None = None
    max_connections: int | None = None
    whatsapp_number: str | None = None  # E.164, e.g. "+14155238886" — this org's dedicated Twilio number


class OrganizationUpdateIn(BaseModel):
    name: str | None = None
    is_active: bool | None = None
    plan: str | None = None
    max_users: int | None = None
    max_connections: int | None = None
    whatsapp_number: str | None = None
    # Per-organization LLM override (same three fields as OrganizationLlmConfigIn).
    # "Leave key unchanged" semantics rely on model_fields_set — see _apply_org_llm_config.
    llm_provider: str | None = None
    llm_model: str | None = None
    llm_api_key: str | None = None


# The five providers app/llm_provider.py knows how to call. Validation normalizes
# aliases (e.g. "anthropic"->"claude", "google"->"gemini") via _normalize_provider
# first, then checks membership here.
ALLOWED_LLM_PROVIDERS = {"groq", "openai", "claude", "gemini", "openrouter"}


def _apply_org_llm_config(org: Organization, payload) -> None:
    """Validate and apply the three optional per-org LLM-override fields
    (llm_provider / llm_model / llm_api_key) onto `org`, in place.

    Shared by PATCH /settings/llm-config (org_admin, own org only) and
    PATCH /organizations/{id} (super_admin, any org) so both enforce identical
    validation and "leave key unchanged" semantics.

    API-key semantics (uses payload.model_fields_set to tell omitted from empty):
      - llm_api_key OMITTED         -> stored ciphertext untouched.
      - llm_api_key "" (or null)    -> CLEAR the whole override (provider+model+key
                                       all -> None), so the pipeline reverts to the
                                       platform default and no half-configured
                                       override is ever left behind.
      - llm_api_key non-empty       -> stored as Fernet ciphertext (encrypt()).
    The key is NEVER echoed back and only ever stored encrypted.
    """
    fields_set = payload.model_fields_set

    if "llm_provider" in fields_set:
        raw_provider = payload.llm_provider
        if raw_provider in (None, ""):
            org.llm_provider = None
        else:
            if len(raw_provider) > 40:
                raise HTTPException(400, "llm_provider is too long")
            normalized = _normalize_provider(raw_provider)
            if normalized not in ALLOWED_LLM_PROVIDERS:
                raise HTTPException(400, f"Unknown LLM provider. Allowed: {', '.join(sorted(ALLOWED_LLM_PROVIDERS))}")
            org.llm_provider = normalized

    if "llm_model" in fields_set:
        raw_model = payload.llm_model
        if raw_model in (None, ""):
            org.llm_model = None
        else:
            if len(raw_model) > 120:
                raise HTTPException(400, "llm_model is too long")
            org.llm_model = sanitize_free_text(raw_model) or None

    if "llm_api_key" in fields_set:
        raw_key = payload.llm_api_key
        if raw_key in (None, ""):
            # Explicit clear -> revert the whole override to the platform default.
            org.llm_api_key_encrypted = None
            org.llm_provider = None
            org.llm_model = None
        else:
            if len(raw_key) > 512:
                raise HTTPException(400, "llm_api_key is too long")
            org.llm_api_key_encrypted = encrypt(raw_key.strip())

    # No half-configured override may persist: a provider set with no stored key
    # (neither incoming this request nor already stored) is rejected outright.
    if org.llm_provider and not org.llm_api_key_encrypted:
        raise HTTPException(400, "Set an API key for this provider — a provider override cannot be saved without a key.")


def _org_out(o: Organization) -> dict:
    return {"id": o.id, "name": o.name, "slug": o.slug, "is_active": o.is_active,
            "plan": o.plan, "max_users": o.max_users, "max_connections": o.max_connections,
            "whatsapp_number": o.whatsapp_number,
            # LLM override — provider/model are safe to expose; the key itself is
            # NEVER returned (only a boolean + masked hint). llm_api_key_encrypted
            # (the ciphertext) must never appear here.
            "llm_provider": o.llm_provider, "llm_model": o.llm_model,
            "llm_api_key_set": bool(o.llm_api_key_encrypted)}


@app.post("/organizations")
def create_organization(payload: OrganizationIn, current_user: User = Depends(require_super_admin), db: Session = Depends(get_db)):
    """The owner onboards each paying company here — org creation is never
    self-serve (see the multi-org retrofit plan's locked-in decisions)."""
    if db.query(Organization).filter(Organization.slug == payload.slug).first():
        raise HTTPException(400, "An organization with this slug already exists")
    if payload.whatsapp_number and db.query(Organization).filter(Organization.whatsapp_number == payload.whatsapp_number).first():
        raise HTTPException(400, "This WhatsApp number is already linked to another organization")
    org = Organization(
        name=payload.name, slug=payload.slug, plan=payload.plan,
        max_users=payload.max_users, max_connections=payload.max_connections,
        whatsapp_number=payload.whatsapp_number,
    )
    db.add(org)
    db.commit()
    db.refresh(org)
    return _org_out(org)


@app.get("/organizations")
def list_organizations(current_user: User = Depends(require_super_admin), db: Session = Depends(get_db)):
    return [_org_out(o) for o in db.query(Organization).all()]


@app.patch("/organizations/{organization_id}")
def update_organization(organization_id: int, payload: OrganizationUpdateIn,
                         current_user: User = Depends(require_super_admin), db: Session = Depends(get_db)):
    org = db.get(Organization, organization_id)
    if not org:
        raise HTTPException(404, "Organization not found")
    if payload.name is not None:
        org.name = payload.name
    if payload.is_active is not None:
        org.is_active = payload.is_active
    if payload.plan is not None:
        org.plan = payload.plan
    if payload.max_users is not None:
        org.max_users = payload.max_users
    if payload.max_connections is not None:
        org.max_connections = payload.max_connections
    if payload.whatsapp_number is not None:
        if db.query(Organization).filter(Organization.whatsapp_number == payload.whatsapp_number, Organization.id != org.id).first():
            raise HTTPException(400, "This WhatsApp number is already linked to another organization")
        org.whatsapp_number = payload.whatsapp_number
    # Same per-org LLM-override validation/semantics super_admin gets through the
    # dedicated /settings/llm-config route, applied here to any org by id.
    _apply_org_llm_config(org, payload)
    db.commit()
    return _org_out(org)


class CreateOrgAdminIn(BaseModel):
    email: str
    name: str
    password: str = Field(min_length=8, max_length=128)


@app.post("/organizations/{organization_id}/admin")
def create_org_admin(organization_id: int, payload: CreateOrgAdminIn,
                      current_user: User = Depends(require_super_admin), db: Session = Depends(get_db)):
    """Provision the first org_admin for a newly-created organization."""
    org = db.get(Organization, organization_id)
    if not org:
        raise HTTPException(404, "Organization not found")
    if db.query(User).filter(User.email == payload.email).first():
        raise HTTPException(400, "An account with this email already exists")
    user = User(
        email=payload.email, name=payload.name, password_hash=hash_password(payload.password),
        group="admin", role="org_admin", organization_id=org.id,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return {"id": user.id, "name": user.name, "email": user.email, "group": user.group,
            "role": user.role, "organization_id": user.organization_id}


@app.delete("/organizations/{organization_id}")
def delete_organization(organization_id: int, current_user: User = Depends(require_super_admin), db: Session = Depends(get_db)):
    """Hard delete, super_admin only. Organization has no cascade relationships
    (see its docstring in models.py), so this only proceeds once the org has
    zero users and zero connections left -- otherwise it would silently orphan
    rows pointing at a deleted organization_id. To suspend a company without
    losing its data, use PATCH /organizations/{id} with is_active=False
    instead."""
    org = db.get(Organization, organization_id)
    if not org:
        raise HTTPException(404, "Organization not found")
    user_count = db.query(User).filter(User.organization_id == organization_id).count()
    conn_count = db.query(Connection).filter(Connection.organization_id == organization_id).count()
    if user_count or conn_count:
        raise HTTPException(
            400,
            f"Cannot delete: this organization still has {user_count} user(s) and "
            f"{conn_count} connection(s). Remove or reassign them first.",
        )
    db.delete(org)
    db.commit()
    return {"deleted": True}


# ---------- Per-organization LLM configuration (org_admin, own org only) ----------

class OrganizationLlmConfigIn(BaseModel):
    """The three optional per-org LLM-override fields. All default to None so an
    OMITTED key (not in model_fields_set) is distinguishable from an explicit
    "" (clear) — see _apply_org_llm_config for the exact semantics."""
    llm_provider: str | None = None
    llm_model: str | None = None
    llm_api_key: str | None = None


def _llm_config_out(org: Organization | None) -> dict:
    """Client-facing view of an org's LLM config. NEVER returns the ciphertext or
    the plaintext key — only whether one is set and a masked hint."""
    if org is None:
        return {"llm_provider": None, "llm_model": None, "llm_api_key_set": False, "llm_api_key_masked": None}
    key_set = bool(org.llm_api_key_encrypted)
    masked = None
    if key_set:
        # Decrypt only to render a masked hint (last 4 chars) — never the real key.
        try:
            masked = mask(decrypt(org.llm_api_key_encrypted))
        except Exception:
            masked = mask("")
    return {"llm_provider": org.llm_provider, "llm_model": org.llm_model,
            "llm_api_key_set": key_set, "llm_api_key_masked": masked}


@app.get("/settings/llm-config")
def get_llm_config(current_user: User = Depends(require_org_admin), db: Session = Depends(get_db)):
    """Read the caller's OWN organization's LLM override. No org id in the path —
    structurally impossible to read another org's config (IDOR-safe by design).
    Never returns the API key (ciphertext or plaintext)."""
    if current_user.organization_id is None:
        # e.g. a super_admin with no org — an all-empty config, global default in use.
        return _llm_config_out(None)
    org = db.get(Organization, current_user.organization_id)
    return _llm_config_out(org)


@app.patch("/settings/llm-config")
def update_llm_config(payload: OrganizationLlmConfigIn,
                      current_user: User = Depends(require_org_admin), db: Session = Depends(get_db)):
    """Write ONLY the caller's own organization's LLM override — no org id in the
    path means an org_admin can never target another org (no IDOR surface). Same
    validation/semantics super_admin gets via PATCH /organizations/{id}."""
    if current_user.organization_id is None:
        raise HTTPException(400, "Your account is not attached to an organization")
    org = db.get(Organization, current_user.organization_id)
    if not org:
        raise HTTPException(404, "Organization not found")
    _apply_org_llm_config(org, payload)
    db.commit()
    db.refresh(org)
    return _llm_config_out(org)


@app.get("/admin/usage-stats")
def admin_usage_stats(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    page: int = 1,
    page_size: int = 50,
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Enterprise admin dashboard data: per-user query volume/token usage plus
    overall totals, drawn from the same QueryLog audit trail as /audit-log.

    `start_date`/`end_date` (ISO date or datetime strings, inclusive) scope
    every query-derived figure (total_queries, queries_by_status, per_user) to
    that window — user counts (total/active/disabled) are always account-wide,
    since they describe users, not query activity. `page`/`page_size` paginate
    the per_user list, which otherwise grows unbounded with the user base.
    """
    from sqlalchemy import func as sa_func

    if page < 1:
        raise HTTPException(422, "page must be >= 1")
    if page_size < 1 or page_size > 500:
        raise HTTPException(422, "page_size must be between 1 and 500")

    def _parse_date(value: str, field_name: str) -> datetime.datetime:
        try:
            return datetime.datetime.fromisoformat(value)
        except ValueError:
            raise HTTPException(422, f"Invalid {field_name}: expected ISO date/datetime string")

    org_users = org_scoped(db.query(User), User, current_user).all()
    total_users = len(org_users)
    active_users = sum(1 for u in org_users if u.is_active)

    query_filter = db.query(QueryLog)
    if current_user.role != "super_admin":
        query_filter = query_filter.filter(QueryLog.user_id.in_([u.id for u in org_users]))
    if start_date:
        query_filter = query_filter.filter(QueryLog.created_at >= _parse_date(start_date, "start_date"))
    if end_date:
        query_filter = query_filter.filter(QueryLog.created_at <= _parse_date(end_date, "end_date"))

    total_queries = query_filter.count()
    status_counts = dict(
        query_filter.with_entities(QueryLog.status, sa_func.count(QueryLog.id)).group_by(QueryLog.status).all()
    )

    per_user_rows = (
        query_filter.with_entities(
            QueryLog.user_id,
            sa_func.count(QueryLog.id).label("query_count"),
            sa_func.sum(QueryLog.input_tokens).label("input_tokens"),
            sa_func.sum(QueryLog.output_tokens).label("output_tokens"),
        )
        .group_by(QueryLog.user_id)
        .all()
    )
    users_by_id = {u.id: u for u in org_users} if current_user.role != "super_admin" else {u.id: u for u in db.query(User).all()}
    per_user = [
        {
            "user_id": row.user_id,
            "email": users_by_id[row.user_id].email if row.user_id in users_by_id else None,
            "query_count": row.query_count,
            "input_tokens": row.input_tokens or 0,
            "output_tokens": row.output_tokens or 0,
        }
        for row in per_user_rows
    ]
    per_user.sort(key=lambda r: r["query_count"], reverse=True)

    per_user_total = len(per_user)
    start_idx = (page - 1) * page_size
    per_user_page = per_user[start_idx: start_idx + page_size]

    return {
        "total_users": total_users,
        "active_users": active_users,
        "disabled_users": total_users - active_users,
        "total_queries": total_queries,
        "queries_by_status": status_counts,
        "per_user": per_user_page,
        "pagination": {
            "page": page,
            "page_size": page_size,
            "total_items": per_user_total,
            "total_pages": (per_user_total + page_size - 1) // page_size if per_user_total else 0,
        },
    }


# ---------- API keys (enterprise integration auth, alternative to JWT) ----------

class ApiKeyIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)


@app.post("/api-keys")
def create_api_key(payload: ApiKeyIn, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """
    Creates a new API key for the CURRENT user (whatever auth they used to call
    this — JWT or an existing API key both work). The plaintext key is returned
    ONLY in this response; only its hash is ever stored, so losing this
    response means generating a new key, same as GitHub/Stripe-style tokens.
    """
    raw_key = generate_api_key()
    key = ApiKey(
        user_id=current_user.id,
        name=payload.name.strip(),
        key_prefix=raw_key[:12],
        key_hash=hash_api_key(raw_key),
    )
    db.add(key)
    db.commit()
    db.refresh(key)
    return {"id": key.id, "name": key.name, "key": raw_key, "key_prefix": key.key_prefix}


@app.get("/api-keys")
def list_api_keys(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    keys = db.query(ApiKey).filter(ApiKey.user_id == current_user.id, ApiKey.revoked == False).all()  # noqa: E712
    return [
        {"id": k.id, "name": k.name, "key_prefix": k.key_prefix,
         "created_at": k.created_at.isoformat(),
         "last_used_at": k.last_used_at.isoformat() if k.last_used_at else None}
        for k in keys
    ]


@app.delete("/api-keys/{key_id}")
def revoke_api_key(key_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    key = db.query(ApiKey).filter(ApiKey.id == key_id, ApiKey.user_id == current_user.id).first()
    if not key:
        raise HTTPException(404, "API key not found")
    key.revoked = True
    db.commit()
    return {"revoked": True}


# ---------- Dashboards (private, per-user saved result tiles — charts Phase 2) ----------

class DashboardIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class DashboardTileIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    columns: list
    rows: list
    visualization: dict | None = None
    # The QueryLog this tile was saved from — REQUIRED. Dashboards never store
    # result data at rest (see DashboardTile docstring): a tile only ever holds
    # its connection + RAW SQL + question, fetched live on every view/refresh.
    # Without a valid, owned, successfully-executed query log there would be
    # nothing to ever (re)load, so tile creation requires one.
    query_log_id: int


class TileQuestionIn(BaseModel):
    question: str = Field(min_length=1, max_length=2000)


def _get_owned_dashboard(dashboard_id: int, current_user: User, db: Session) -> Dashboard:
    """
    The single isolation choke point for the Dashboards feature: a dashboard is
    only ever reachable by the user who owns it. Filters by BOTH id and
    user_id at the query level (never fetch-then-check), so a cross-user OR
    cross-org id returns 404 — the same IDOR posture as get_owned_connection /
    the chat-session checks in test_idor.py. Kept local to main.py deliberately
    (per the feature plan) rather than added to org_scope.py, since it's a
    per-user filter, not the org-scope pattern.
    """
    dash = db.query(Dashboard).filter(
        Dashboard.id == dashboard_id, Dashboard.user_id == current_user.id
    ).first()
    if not dash:
        raise HTTPException(404, "Dashboard not found")
    return dash


@app.post("/dashboards")
def create_dashboard(payload: DashboardIn, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Create a private dashboard owned by the current user. organization_id is
    STAMPED from current_user — any org in the request body is ignored."""
    name = sanitize_free_text(payload.name)[:200]
    if not name:
        raise HTTPException(422, "Dashboard name cannot be empty")
    dash = Dashboard(
        user_id=current_user.id,
        organization_id=current_user.organization_id,
        name=name,
    )
    db.add(dash)
    db.commit()
    db.refresh(dash)
    return {"id": dash.id, "name": dash.name, "created_at": dash.created_at.isoformat(), "tile_count": 0}


@app.get("/dashboards")
def list_dashboards(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """List the current user's own dashboards (newest first) with tile counts."""
    dashboards = db.query(Dashboard).filter(
        Dashboard.user_id == current_user.id
    ).order_by(Dashboard.created_at.desc(), Dashboard.id.desc()).all()
    result = []
    for d in dashboards:
        tile_count = db.query(DashboardTile).filter(DashboardTile.dashboard_id == d.id).count()
        result.append({
            "id": d.id, "name": d.name,
            "created_at": d.created_at.isoformat(), "tile_count": tile_count,
        })
    return result


@app.get("/dashboards/{dashboard_id}")
def get_dashboard(dashboard_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    dash = _get_owned_dashboard(dashboard_id, current_user, db)
    tiles = db.query(DashboardTile).filter(
        DashboardTile.dashboard_id == dash.id
    ).order_by(DashboardTile.created_at.asc(), DashboardTile.id.asc()).all()
    return {
        "id": dash.id,
        "name": dash.name,
        "created_at": dash.created_at.isoformat(),
        "tiles": [
            {
                "id": t.id,
                "title": t.title,
                "columns": json.loads(t.columns_json),
                "rows": json.loads(t.rows_json),
                "visualization": json.loads(t.visualization_json) if t.visualization_json else None,
                "created_at": t.created_at.isoformat(),
                "question": t.question,
                # A tile is refreshable only if we captured both the RAW SQL and the
                # connection it belongs to. sql_text itself is NEVER serialized to any
                # client (it's the un-redacted pre-filter SQL) — only this boolean.
                "refreshable": bool(t.sql_text and t.connection_id),
            }
            for t in tiles
        ],
    }


@app.delete("/dashboards/{dashboard_id}")
def delete_dashboard(dashboard_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Delete the current user's dashboard and its tiles. Tiles are deleted
    BEFORE the parent (FK cascade order — the delete_connection lesson: a
    real FK-enforcing DB rejects deleting a parent with children still pointing
    at it), in a single commit."""
    dash = _get_owned_dashboard(dashboard_id, current_user, db)
    db.query(DashboardTile).filter(DashboardTile.dashboard_id == dash.id).delete(synchronize_session=False)
    db.delete(dash)
    db.commit()
    return {"deleted": True}


@app.post("/dashboards/{dashboard_id}/tiles")
def add_dashboard_tile(dashboard_id: int, payload: DashboardTileIn, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Save a tile on a dashboard the current user owns. Dashboards never store
    RESULT DATA at rest — only the connection + the RAW pre-filter SQL + the
    question are persisted (columns_json/rows_json are always written as an
    empty placeholder). Every tile is therefore always refreshable, and the
    frontend fetches live data on demand (on dashboard open, and via the
    Refresh button) rather than displaying anything stored.

    We look up the given QueryLog (which must belong to the current user),
    derive its connection from the ChatSession, verify the caller can still
    access that connection, and capture connection_id + the RAW
    pre-row-level-filter SQL + the question SERVER-SIDE. The client never
    supplies the SQL — it only ever sees the redacted post-filter safe_sql.
    Only a successful query with a captured raw_generated_sql can be saved;
    anything else is rejected (there would be nothing to ever reload)."""
    dash = _get_owned_dashboard(dashboard_id, current_user, db)
    title = sanitize_free_text(payload.title)[:300]
    if not title:
        raise HTTPException(422, "Tile title cannot be empty")
    if len(payload.rows) > settings.MAX_ROWS:
        raise HTTPException(400, f"Too many rows to save ({len(payload.rows)} > {settings.MAX_ROWS})")

    qlog = db.query(QueryLog).filter(
        QueryLog.id == payload.query_log_id,
        QueryLog.user_id == current_user.id,   # IDOR: only the caller's own log
    ).first()
    if not qlog:
        raise HTTPException(404, "Query not found")
    session = db.get(ChatSession, qlog.session_id) if qlog.session_id else None
    source_conn_id = session.connection_id if session else None
    if source_conn_id is None:
        raise HTTPException(404, "Query not found")
    source_conn = db.get(Connection, source_conn_id)
    if not source_conn or not user_can_access_connection(db, source_conn_id, current_user):
        raise HTTPException(404, "Query not found")
    if not (qlog.status == "ok" and qlog.raw_generated_sql):
        raise HTTPException(400, "Only a successful query result can be saved to a dashboard.")

    tile = DashboardTile(
        dashboard_id=dash.id,
        connection_id=source_conn_id,
        sql_text=qlog.raw_generated_sql,
        question=qlog.question,
        title=title,
        # Never persist the actual result — this is the whole point: a tile
        # holds only what's needed to re-run the query, never its output.
        columns_json="[]",
        rows_json="[]",
        visualization_json=None,
    )
    db.add(tile)
    db.commit()
    db.refresh(tile)
    return {
        "id": tile.id,
        "title": tile.title,
        # Echo back what the client already has (the result it just saw in
        # chat) so the tile renders immediately — this is NOT persisted.
        "columns": payload.columns,
        "rows": payload.rows,
        "visualization": payload.visualization,
        "created_at": tile.created_at.isoformat(),
        "question": tile.question,
        "refreshable": True,
    }


@app.delete("/dashboards/{dashboard_id}/tiles/{tile_id}")
def delete_dashboard_tile(dashboard_id: int, tile_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Delete a tile. _get_owned_dashboard authorizes access to the parent, then
    the tile is matched by BOTH its id AND dashboard_id — so a tile that belongs
    to a different dashboard (even one the caller also owns) returns 404 rather
    than being deleted via the wrong parent's path."""
    dash = _get_owned_dashboard(dashboard_id, current_user, db)
    tile = db.query(DashboardTile).filter(
        DashboardTile.id == tile_id, DashboardTile.dashboard_id == dash.id
    ).first()
    if not tile:
        raise HTTPException(404, "Tile not found")
    db.delete(tile)
    db.commit()
    return {"deleted": True}


def _serialize_tile(tile: DashboardTile) -> dict:
    """Serialize a tile for a client response. NEVER includes sql_text (the raw,
    un-redacted pre-filter SQL) — only the `refreshable` boolean derived from it.
    columns/rows are read from the stored JSON, which is always empty ("[]") for
    any tile created after data-at-rest was removed — see DashboardTile
    docstring — so a caller must (re)fetch live data via refresh to see rows."""
    return {
        "id": tile.id,
        "title": tile.title,
        "columns": json.loads(tile.columns_json),
        "rows": json.loads(tile.rows_json),
        "visualization": json.loads(tile.visualization_json) if tile.visualization_json else None,
        "created_at": tile.created_at.isoformat(),
        "question": tile.question,
        "refreshable": bool(tile.sql_text and tile.connection_id),
    }


def _ephemeral_tile_response(tile: DashboardTile, columns: list, rows: list, viz: dict | None) -> dict:
    """Response shape for refresh/edit-question: the just-computed live result,
    NEVER written back to the tile row — dashboards don't store result data at
    rest, so every view/refresh re-executes the saved query fresh."""
    return {
        "id": tile.id,
        "title": tile.title,
        "columns": columns,
        "rows": rows,
        "visualization": viz,
        "created_at": tile.created_at.isoformat(),
        "question": tile.question,
        "refreshable": bool(tile.sql_text and tile.connection_id),
    }


@app.post("/dashboards/{dashboard_id}/tiles/{tile_id}/refresh")
def refresh_dashboard_tile(dashboard_id: int, tile_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """
    Re-run a refreshable tile's saved RAW query FROM SCRATCH for the CURRENT
    user and return the live result — NOTHING is written back to the tile.
    Dashboards never store result data at rest (see DashboardTile docstring):
    this re-runs the full authorize+execute security gate
    (_authorize_filter_execute) on the stored RAW pre-filter SQL every time —
    SELECT-only re-validated, blocked tables AND columns re-checked (a column
    blocked AFTER the tile was saved is now enforced), capabilities re-checked,
    and the CURRENT user's row-level ownership filters re-applied. No
    summarize_result, no repair.

    Any failure (validation/authorization/execution/risk, or the connection
    being gone/moved/revoked) leaves the tile completely untouched — there is
    no write at all on this path — and returns a clean 4xx.
    """
    dash = _get_owned_dashboard(dashboard_id, current_user, db)
    tile = db.query(DashboardTile).filter(
        DashboardTile.id == tile_id, DashboardTile.dashboard_id == dash.id
    ).first()
    if not tile:
        raise HTTPException(404, "Tile not found")
    if not tile.sql_text or not tile.connection_id:
        raise HTTPException(400, "This tile has no saved query to refresh.")

    # Connection must still exist, be in the caller's org (get_owned_connection:
    # 404 for cross-org/deleted), and still be accessible to the caller's group.
    conn = get_owned_connection(tile.connection_id, current_user, db)
    if not user_can_access_connection(db, tile.connection_id, current_user):
        raise HTTPException(403, "You don't have access to this connection")

    # A refresh hits the customer DB — same per-user rate limit as /chat/query.
    try:
        rate_limiter.check(current_user.id)
    except RateLimitExceeded as e:
        raise HTTPException(429, str(e), headers={"Retry-After": str(e.retry_after_seconds)})

    ctx = _load_access_context(db, conn, current_user)
    try:
        _safe_sql, result = _authorize_filter_execute(tile.sql_text, ctx, db, current_user)
    except SQLValidationError as e:
        raise HTTPException(400, f"Query blocked for safety: {e}")
    except MissingIdentityMappingError as e:
        raise HTTPException(403, str(e))
    except QueryRiskError as e:
        raise HTTPException(400, str(e))
    except QueryExecutionError as e:
        if _looks_like_permission_error(str(e)):
            raise HTTPException(403, f"Access denied by the database: {e}")
        raise HTTPException(400, f"Query refresh failed: {e}")

    # Success — return the live result directly. Nothing is written to the
    # tile: dashboards never persist result data at rest. jsonable_encoder
    # normalizes non-JSON-native DB types (Decimal, date/datetime, UUID —
    # common on Postgres) the same way the chat response already does, so the
    # response is consistent regardless of dialect.
    viz = plan_visualization(result["columns"], result["rows"])
    columns = jsonable_encoder(result["columns"])
    rows = jsonable_encoder(result["rows"])
    return _ephemeral_tile_response(tile, columns, rows, viz)


@app.patch("/dashboards/{dashboard_id}/tiles/{tile_id}/question")
def update_dashboard_tile_question(dashboard_id: int, tile_id: int, payload: TileQuestionIn, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """
    Change a refreshable tile's question: the LLM regenerates SQL for the new
    question, which is then run through the SAME authorize+execute gate as chat
    (_run_generation_and_execute -> _authorize_filter_execute) — no summarize. On
    success the tile's question and RAW sql_text (pre-filter) are updated — the
    result data itself is returned live and NEVER persisted (dashboards don't
    store result data at rest). Any failure leaves the tile completely unchanged.
    """
    dash = _get_owned_dashboard(dashboard_id, current_user, db)
    tile = db.query(DashboardTile).filter(
        DashboardTile.id == tile_id, DashboardTile.dashboard_id == dash.id
    ).first()
    if not tile:
        raise HTTPException(404, "Tile not found")
    if not tile.connection_id:
        raise HTTPException(400, "This tile has no connection to query against.")

    conn = get_owned_connection(tile.connection_id, current_user, db)
    if not user_can_access_connection(db, tile.connection_id, current_user):
        raise HTTPException(403, "You don't have access to this connection")

    question = sanitize_free_text(payload.question)[:2000]
    if not question:
        raise HTTPException(422, "Question cannot be empty")

    try:
        rate_limiter.check(current_user.id)
    except RateLimitExceeded as e:
        raise HTTPException(429, str(e), headers={"Retry-After": str(e.retry_after_seconds)})

    ctx = _load_access_context(db, conn, current_user)
    try:
        raw_sql, _safe_sql, result = _run_generation_and_execute(
            db, conn, current_user, question, ctx
        )
    except LLMGenerationError as e:
        raise HTTPException(502, f"AI service error: {e}")
    except MissingIdentityMappingError as e:
        raise HTTPException(403, str(e))
    except (SQLValidationError, QueryRiskError, QueryExecutionError) as e:
        raise HTTPException(400, f"Could not update the tile's question: {e}")

    viz = plan_visualization(result["columns"], result["rows"])
    tile.question = question
    tile.sql_text = raw_sql   # RAW pre-row-level-filter SQL, server-side only
    db.commit()
    db.refresh(tile)
    # The live result is returned but never persisted — same jsonable_encoder
    # normalization as refresh, for the same non-JSON-native-DB-type reason.
    columns = jsonable_encoder(result["columns"])
    rows = jsonable_encoder(result["rows"])
    return _ephemeral_tile_response(tile, columns, rows, viz)


class CapabilityIn(BaseModel):
    connection_id: int
    group: str
    table_name: str
    can_view_reports: bool = True
    can_bulk_list: bool = True
    can_export: bool = True
    max_rows: int | None = None  # None = use the connection-wide default


@app.post("/capabilities")
def set_capability(payload: CapabilityIn, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    """Upsert: one capability row per (connection, group, table)."""
    get_owned_connection(payload.connection_id, current_user, db)
    existing = db.query(RoleCapability).filter(
        RoleCapability.connection_id == payload.connection_id,
        RoleCapability.group == payload.group,
        RoleCapability.table_name == payload.table_name,
    ).first()
    if existing:
        existing.can_view_reports = payload.can_view_reports
        existing.can_bulk_list = payload.can_bulk_list
        existing.can_export = payload.can_export
        existing.max_rows = payload.max_rows
        db.commit()
        return {"id": existing.id}
    cap = RoleCapability(**payload.dict())
    db.add(cap)
    db.commit()
    db.refresh(cap)
    return {"id": cap.id}


@app.get("/capabilities/{connection_id}")
def list_capabilities(connection_id: int, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    get_owned_connection(connection_id, current_user, db)
    caps = db.query(RoleCapability).filter(RoleCapability.connection_id == connection_id).all()
    return [
        {"id": c.id, "group": c.group, "table_name": c.table_name,
         "can_view_reports": c.can_view_reports, "can_bulk_list": c.can_bulk_list,
         "can_export": c.can_export, "max_rows": c.max_rows}
        for c in caps
    ]


@app.get("/capabilities/{connection_id}/me")
def my_capabilities(connection_id: int, table_name: str, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Lets the frontend know what to show/hide for the logged-in user on a given table
    (UI convenience — the real enforcement happens server-side in /chat/query regardless)."""
    get_owned_connection(connection_id, current_user, db)
    cap = get_capability(db, connection_id, current_user.group, table_name)
    return {"can_view_reports": cap.can_view_reports, "can_bulk_list": cap.can_bulk_list, "can_export": cap.can_export}


@app.delete("/capabilities/{capability_id}")
def delete_capability(capability_id: int, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    cap = db.get(RoleCapability, capability_id)
    if not cap:
        raise HTTPException(404, "Capability rule not found")
    get_owned_connection(cap.connection_id, current_user, db)
    db.delete(cap)
    db.commit()
    return {"deleted": True}


class UserCapabilityOverrideIn(BaseModel):
    user_id: int
    connection_id: int
    table_name: str
    can_view_reports: bool | None = None  # None = inherit from role
    can_bulk_list: bool | None = None
    can_export: bool | None = None


@app.post("/capability-overrides")
def set_capability_override(payload: UserCapabilityOverrideIn, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    """Upsert: one override row per (user, connection, table)."""
    get_owned_connection(payload.connection_id, current_user, db)
    get_owned_user(payload.user_id, current_user, db)  # forged cross-org user_id -> 404
    existing = db.query(UserCapabilityOverride).filter(
        UserCapabilityOverride.user_id == payload.user_id,
        UserCapabilityOverride.connection_id == payload.connection_id,
        UserCapabilityOverride.table_name == payload.table_name,
    ).first()
    if existing:
        existing.can_view_reports = payload.can_view_reports
        existing.can_bulk_list = payload.can_bulk_list
        existing.can_export = payload.can_export
        db.commit()
        return {"id": existing.id}
    override = UserCapabilityOverride(**payload.dict())
    db.add(override)
    db.commit()
    db.refresh(override)
    return {"id": override.id}


@app.get("/capability-overrides/{connection_id}")
def list_capability_overrides(connection_id: int, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    get_owned_connection(connection_id, current_user, db)
    overrides = db.query(UserCapabilityOverride).filter(UserCapabilityOverride.connection_id == connection_id).all()
    result = []
    for o in overrides:
        user = db.get(User, o.user_id)
        result.append({
            "id": o.id, "user_id": o.user_id, "user_name": user.name if user else "?",
            "table_name": o.table_name, "can_view_reports": o.can_view_reports,
            "can_bulk_list": o.can_bulk_list, "can_export": o.can_export,
        })
    return result


@app.delete("/capability-overrides/{override_id}")
def delete_capability_override(override_id: int, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    override = db.get(UserCapabilityOverride, override_id)
    if not override:
        raise HTTPException(404, "Override not found")
    get_owned_connection(override.connection_id, current_user, db)
    db.delete(override)
    db.commit()
    return {"deleted": True}


# ---------- Identity mapping (links an app user to a row in the client DB) ----------

@app.post("/identity-map")
def add_identity_map(payload: IdentityMapIn, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    get_owned_connection(payload.connection_id, current_user, db)
    get_owned_user(payload.user_id, current_user, db)  # forged cross-org user_id -> 404
    mapping = UserIdentityMap(**payload.dict())
    db.add(mapping)
    db.commit()
    db.refresh(mapping)
    return {"id": mapping.id}


@app.get("/identity-map/{connection_id}")
def list_identity_maps(connection_id: int, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    get_owned_connection(connection_id, current_user, db)
    maps = db.query(UserIdentityMap).filter(UserIdentityMap.connection_id == connection_id).all()
    result = []
    for m in maps:
        user = db.get(User, m.user_id)
        result.append({
            "id": m.id, "user_id": m.user_id, "user_name": user.name if user else "?",
            "table_name": m.table_name, "match_column": m.match_column, "match_value": m.match_value,
        })
    return result


@app.patch("/identity-map/{map_id}")
def update_identity_map(map_id: int, payload: IdentityMapIn, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    mapping = db.get(UserIdentityMap, map_id)
    if not mapping:
        raise HTTPException(404, "Mapping not found")
    get_owned_connection(mapping.connection_id, current_user, db)
    get_owned_user(payload.user_id, current_user, db)  # repointing to a cross-org user -> 404
    mapping.user_id = payload.user_id
    mapping.table_name = payload.table_name
    mapping.match_column = payload.match_column
    mapping.match_value = payload.match_value
    db.commit()
    return {"id": mapping.id}


@app.delete("/identity-map/{map_id}")
def delete_identity_map(map_id: int, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    mapping = db.get(UserIdentityMap, map_id)
    if not mapping:
        raise HTTPException(404, "Mapping not found")
    get_owned_connection(mapping.connection_id, current_user, db)
    db.delete(mapping)
    db.commit()
    return {"deleted": True}


# ---------- Business Glossary ----------

class GlossaryTermIn(BaseModel):
    connection_id: int
    term: str
    synonyms: str | None = None
    table_name: str
    column_name: str | None = None
    description: str | None = None


def _glossary_out(gt: BusinessGlossaryTerm) -> dict:
    return {
        "id": gt.id, "connection_id": gt.connection_id, "term": gt.term,
        "synonyms": gt.synonyms, "table_name": gt.table_name,
        "column_name": gt.column_name, "description": gt.description,
        "status": gt.status,
    }


@app.get("/glossary/{connection_id}")
def get_glossary(connection_id: int, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    get_owned_connection(connection_id, current_user, db)
    return [_glossary_out(gt) for gt in list_terms(db, connection_id)]


@app.post("/connections/{connection_id}/generate-glossary")
def generate_glossary_endpoint(connection_id: int, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    """
    Runs the LLM-assisted Business Glossary Generator against the live schema.
    Every suggestion lands as status="suggested" — nothing here is ever used in a
    real query until an admin reviews and confirms it (same pattern as the
    Relationship Analyzer). Re-running skips terms already present for this
    connection so it won't duplicate or override a prior manual edit/rejection.

    If this connection already has a Schema Profile on file with sample values
    included (an admin's own prior opt-in via POST .../profile-schema — see
    schema_profiler.py), those samples are reused here to help disambiguate
    genuinely cryptic column names (e.g. "p1", "c1") that the name alone can't
    explain. No new data-exposure decision is made here — this only reuses
    values the admin already chose to expose, and never re-samples raw rows
    on its own.
    """
    conn = get_owned_connection(connection_id, current_user, db)
    engine = engine_for_connection(conn)
    schema = fetch_schema(engine)

    profile = None
    profile_row = db.get(SchemaProfile, connection_id)
    if profile_row and profile_row.included_sample_values:
        profile = json.loads(profile_row.profile_json)

    try:
        candidates = generate_glossary_suggestions(schema, profile=profile)
    except GlossaryGenerationError as e:
        raise HTTPException(502, str(e))

    existing = list_terms(db, connection_id)
    existing_keys = {(t.term.lower(), t.table_name, t.column_name) for t in existing}

    added = 0
    for c in candidates:
        key = (c["term"].lower(), c["table_name"], c["column_name"])
        if key in existing_keys:
            continue
        db.add(BusinessGlossaryTerm(connection_id=connection_id, status="suggested", **c))
        added += 1
    db.commit()
    return {"generated": True, "new_suggestions": added, "total_candidates_found": len(candidates)}


@app.post("/glossary")
def add_glossary_term(payload: GlossaryTermIn, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    get_owned_connection(payload.connection_id, current_user, db)
    if not payload.term.strip() or not payload.table_name.strip():
        raise HTTPException(400, "Term aur table_name dono zaroori hain.")
    gt = BusinessGlossaryTerm(
        connection_id=payload.connection_id, term=payload.term.strip(),
        synonyms=payload.synonyms, table_name=payload.table_name.strip(),
        column_name=payload.column_name, description=payload.description,
        status="confirmed",  # manually added via the admin UI = trusted immediately
    )
    db.add(gt)
    db.commit()
    # A new confirmed term changes what the LLM is told about this
    # connection's vocabulary — see review_relationship's cache-clear comment.
    clear_cache(db, payload.connection_id)
    return _glossary_out(gt)


@app.patch("/glossary/{term_id}")
def update_glossary_term(term_id: int, payload: GlossaryTermIn, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    gt = db.get(BusinessGlossaryTerm, term_id)
    if not gt:
        raise HTTPException(404, "Glossary term not found")
    get_owned_connection(gt.connection_id, current_user, db)
    gt.term = payload.term.strip()
    gt.synonyms = payload.synonyms
    gt.table_name = payload.table_name.strip()
    gt.column_name = payload.column_name
    gt.description = payload.description
    db.commit()
    clear_cache(db, gt.connection_id)
    return _glossary_out(gt)


class GlossaryReviewIn(BaseModel):
    status: str  # "confirmed" | "rejected" | "suggested"


@app.patch("/glossary/{term_id}/review")
def review_glossary_term(term_id: int, payload: GlossaryReviewIn, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    if payload.status not in ("confirmed", "rejected", "suggested"):
        raise HTTPException(400, "status must be confirmed, rejected, or suggested")
    gt = db.get(BusinessGlossaryTerm, term_id)
    if not gt:
        raise HTTPException(404, "Glossary term not found")
    get_owned_connection(gt.connection_id, current_user, db)
    gt.status = payload.status
    db.commit()
    clear_cache(db, gt.connection_id)
    return _glossary_out(gt)


@app.delete("/glossary/{term_id}")
def delete_glossary_term(term_id: int, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    gt = db.get(BusinessGlossaryTerm, term_id)
    if not gt:
        raise HTTPException(404, "Glossary term not found")
    get_owned_connection(gt.connection_id, current_user, db)
    connection_id = gt.connection_id
    db.delete(gt)
    db.commit()
    clear_cache(db, connection_id)
    return {"deleted": True}


# ---------- Business Metrics / KPI layer ----------
# Admins define canonical business metrics (name + SQL formula). When a user's
# question references one, the confirmed formula is injected into the LLM prompt
# so the model reuses the agreed definition instead of guessing an aggregate.
# IMPORTANT: sql_expression is PROMPT-ONLY text — it is never executed on its
# own. The final LLM-generated SQL still passes through sql_validator.py + the
# read-only executor exactly like any other query.

class MetricIn(BaseModel):
    connection_id: int
    name: str
    synonyms: str | None = None
    sql_expression: str
    table_name: str | None = None
    description: str | None = None

    @field_validator("table_name")
    @classmethod
    def _valid_table_name(cls, v):
        if v is None or v == "":
            return None
        # table_name is the metric's anchor table; it can be surfaced in the
        # blocked-table guard, so keep it to a safe identifier charset.
        return validate_identifier(v, "table_name")


class MetricReviewIn(BaseModel):
    status: str  # "confirmed" | "rejected" | "suggested"


def _metric_out(m: BusinessMetric) -> dict:
    return {
        "id": m.id, "connection_id": m.connection_id, "name": m.name,
        "synonyms": m.synonyms, "sql_expression": m.sql_expression,
        "table_name": m.table_name, "description": m.description,
        "status": m.status,
    }


def _clean_metric_fields(name, synonyms, sql_expression, description):
    """Sanitize + length-bound the free-text metric fields (name, synonyms,
    sql_expression, description). Raises HTTPException(400) on empty required
    fields or over-cap length. sql_expression is prompt-only text, never
    executed — sanitize_free_text only strips control chars, it does NOT (and
    must not) parse SQL; sql_validator.py is what gates the generated query."""
    name = sanitize_free_text(name or "")
    sql_expression = sanitize_free_text(sql_expression or "")
    synonyms = sanitize_free_text(synonyms) if synonyms else None
    description = sanitize_free_text(description) if description else None
    if not name or not sql_expression:
        raise HTTPException(400, "name and sql_expression are both required.")
    if len(name) > 200:
        raise HTTPException(400, "name must be 200 characters or fewer.")
    if len(sql_expression) > 2000:
        raise HTTPException(400, "sql_expression must be 2000 characters or fewer.")
    if synonyms is not None and len(synonyms) > 2000:
        raise HTTPException(400, "synonyms must be 2000 characters or fewer.")
    if description is not None and len(description) > 2000:
        raise HTTPException(400, "description must be 2000 characters or fewer.")
    return name, synonyms, sql_expression, description


@app.post("/metrics")
def add_metric(payload: MetricIn, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    get_owned_connection(payload.connection_id, current_user, db)
    name, synonyms, sql_expression, description = _clean_metric_fields(
        payload.name, payload.synonyms, payload.sql_expression, payload.description)
    m = BusinessMetric(
        connection_id=payload.connection_id, name=name, synonyms=synonyms,
        sql_expression=sql_expression, table_name=payload.table_name,
        description=description,
        status="confirmed",  # manually authored via the admin UI = trusted immediately
    )
    db.add(m)
    db.commit()
    # A new confirmed metric changes what canonical formula the LLM is told to
    # reuse — see review_relationship's cache-clear comment.
    clear_cache(db, payload.connection_id)
    return _metric_out(m)


@app.get("/metrics/{connection_id}")
def list_metrics(connection_id: int, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    get_owned_connection(connection_id, current_user, db)
    rows = db.query(BusinessMetric).filter(
        BusinessMetric.connection_id == connection_id
    ).order_by(BusinessMetric.status, BusinessMetric.name).all()
    return [_metric_out(m) for m in rows]


@app.patch("/metrics/{metric_id}")
def update_metric(metric_id: int, payload: MetricIn, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    m = db.get(BusinessMetric, metric_id)
    if not m:
        raise HTTPException(404, "Metric not found")
    get_owned_connection(m.connection_id, current_user, db)  # fetch-then-ownership: never trust a bare metric_id
    name, synonyms, sql_expression, description = _clean_metric_fields(
        payload.name, payload.synonyms, payload.sql_expression, payload.description)
    m.name = name
    m.synonyms = synonyms
    m.sql_expression = sql_expression
    m.table_name = payload.table_name
    m.description = description
    db.commit()
    clear_cache(db, m.connection_id)
    return _metric_out(m)


@app.patch("/metrics/{metric_id}/review")
def review_metric(metric_id: int, payload: MetricReviewIn, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    if payload.status not in ("confirmed", "rejected", "suggested"):
        raise HTTPException(400, "status must be confirmed, rejected, or suggested")
    m = db.get(BusinessMetric, metric_id)
    if not m:
        raise HTTPException(404, "Metric not found")
    get_owned_connection(m.connection_id, current_user, db)  # fetch-then-ownership
    m.status = payload.status
    db.commit()
    clear_cache(db, m.connection_id)
    return _metric_out(m)


@app.delete("/metrics/{metric_id}")
def delete_metric(metric_id: int, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    m = db.get(BusinessMetric, metric_id)
    if not m:
        raise HTTPException(404, "Metric not found")
    get_owned_connection(m.connection_id, current_user, db)  # fetch-then-ownership
    connection_id = m.connection_id
    db.delete(m)
    db.commit()
    clear_cache(db, connection_id)
    return {"deleted": True}


# ---------- Chat / core text-to-SQL flow ----------

PERMISSION_ERROR_PATTERNS = (
    "permission denied", "access denied", "insufficient privilege",
    "not authorized", "access is denied", "denied to user",
)


def _looks_like_permission_error(error_message: str) -> bool:
    """
    A genuine DB-level permission error (the read-only role isn't granted
    access to some table/view) is NOT a "fix the SQL" situation — no amount of
    SQL rewriting changes what the DB role is allowed to touch. Repair must
    never retry these; retrying would just waste an LLM call and (worse) could
    look like the system is trying to work around an access restriction.
    """
    lowered = error_message.lower()
    return any(pattern in lowered for pattern in PERMISSION_ERROR_PATTERNS)


def _persist_llm_calls(db: Session, log: QueryLog, llm_calls: list, current_user: User) -> None:
    """
    Persist one LLMCallLog row per LLM call captured during a /chat/query
    request. Called from chat_query's finally block, so it MUST be defensive —
    it can never raise and mask the real response/error.

    organization_id is STAMPED from the authenticated user, never taken from
    request input — same tenant-isolation model as every other org-scoped write.
    All lightweight fields (call_type/provider/model/tokens/latency) are always
    populated; under Implementation 1, prompt_text/response_text are written as
    captured here and only scrubbed later by _sweep_llm_call_logs per retention
    policy. No-op when nothing was captured or the parent QueryLog was never
    committed (no id yet — every terminal branch commits `log`, so normally it
    has one).
    """
    if not llm_calls or log is None or log.id is None:
        return
    try:
        for meta in llm_calls:
            db.add(LLMCallLog(
                query_log_id=log.id,
                organization_id=current_user.organization_id,
                call_type=meta.get("call_type", "unknown"),
                provider=meta.get("provider"),
                model=meta.get("model"),
                prompt_text=meta.get("prompt_text"),
                response_text=meta.get("response_text"),
                input_tokens=meta.get("input_tokens", 0) or 0,
                output_tokens=meta.get("output_tokens", 0) or 0,
                latency_ms=meta.get("latency_ms", 0) or 0,
            ))
        db.commit()
    except Exception as e:
        logger.warning(f"Failed to persist LLM call logs (non-fatal): {e}")
        db.rollback()


def _deterministic_summary(columns: list, rows: list) -> str:
    """
    A short, LLM-FREE one-line summary (row count + first few column names).
    Used only for the WhatsApp reply-text fallback now that no code path sends
    result rows to the LLM for summarization (the web UI computes the same thing
    client-side in summarizeResultClientSide). Never sends any row data anywhere.
    """
    n = len(rows or [])
    cols = list(columns or [])
    if not cols:
        return f"{n} row(s) returned."
    shown = ", ".join(str(c) for c in cols[:4])
    more = "…" if len(cols) > 4 else ""
    return f"{n} row(s) returned across {len(cols)} column(s): {shown}{more}."


class _AccessContext:
    """
    Everything the shared authorize+execute pipeline needs for one connection +
    one user, loaded once. Bundled so chat_query, tile refresh, and edit-question
    all run through the IDENTICAL security path (_validate_and_authorize /
    _authorize_filter_execute) instead of each re-deriving blocked tables/columns
    and row rules independently.

    full_schema already has blocked tables stripped out; blocked_tables /
    blocked_columns / row_rules are for the caller's own group.
    """
    __slots__ = ("conn", "engine", "full_schema", "table_row_counts",
                 "blocked_tables", "blocked_columns", "row_rules", "own_row_tables")

    def __init__(self, conn, engine, full_schema, table_row_counts,
                 blocked_tables, blocked_columns, row_rules, own_row_tables):
        self.conn = conn
        self.engine = engine
        self.full_schema = full_schema
        self.table_row_counts = table_row_counts
        self.blocked_tables = blocked_tables
        self.blocked_columns = blocked_columns
        self.row_rules = row_rules
        self.own_row_tables = own_row_tables


def _load_access_context(db: Session, conn: Connection, current_user: User) -> _AccessContext:
    """Load schema + row-count + access-rule context for (conn, current_user).
    Blocked tables are stripped from full_schema here so nothing downstream ever
    sees them. Shared by chat/refresh/edit so all three see the same view."""
    user_group = current_user.group
    engine = engine_for_connection(conn)
    full_schema = metadata_store.get_schema(db, conn.id, engine)
    table_row_counts = metadata_store.get_row_counts(db, conn.id, engine)
    blocked_tables = get_blocked_tables(db, conn.id, user_group)
    if blocked_tables:
        full_schema = {t: meta for t, meta in full_schema.items() if t not in blocked_tables}
    blocked_columns = get_blocked_columns(db, conn.id, user_group)
    row_rules = get_row_level_rules(db, conn.id, user_group)
    own_row_tables = {r.table_name.lower() for r in row_rules}
    return _AccessContext(conn, engine, full_schema, table_row_counts,
                          blocked_tables, blocked_columns, row_rules, own_row_tables)


def _validate_and_authorize(sql_to_check: str, ctx: _AccessContext, db: Session, current_user: User) -> str:
    """
    The full safety+authorization gate — SELECT-only, no blocked tables, no
    blocked COLUMNS (SQL-level, the new gate), no hallucinated tables,
    capability/row-limit checks, LIMIT enforcement. Module-level so the ORIGINAL
    LLM SQL, a SQL Repair attempt, a tile refresh, and an edit-question all go
    through the EXACT same checks — nothing gets a shortcut around security.
    """
    checked_sql = validate_select_only(sql_to_check)
    check_no_blocked_tables(checked_sql, ctx.blocked_tables)
    # SQL-level column-block enforcement (blocked columns were previously only
    # stripped from the schema before the LLM — never enforced on the SQL itself).
    _enforce_blocked_columns(checked_sql, ctx.blocked_columns, ctx.full_schema)

    # Anti-hallucination guard: if the LLM referenced a table that doesn't exist
    # in the real schema, don't execute it. Raised as QueryExecutionError so it
    # flows into the SAME one-shot SQL Repair path as a real execution mistake.
    unknown = find_unknown_tables(checked_sql, ctx.full_schema.keys())
    if unknown:
        raise QueryExecutionError(
            f"Query references table(s) not in the schema: {', '.join(sorted(unknown))}. "
            f"Use only tables that exist in the provided schema."
        )

    # Capability checks are per-table AND per-user (role default + any override).
    effective_caps = get_effective_capabilities(db, ctx.conn.id, current_user)
    wildcard_cap = effective_caps.get("*")
    effective_max_rows = settings.MAX_ROWS

    for table_name in ctx.full_schema.keys():
        if not re.search(rf"\b{re.escape(table_name)}\b", checked_sql, re.IGNORECASE):
            continue
        cap = effective_caps.get(table_name, wildcard_cap)
        if not cap:
            continue  # no rule configured at all for this table -> unrestricted

        # A table under an "own row only" rule is guaranteed scoped to the user's
        # own data by row-level filtering below, so a no-WHERE / aggregate query
        # on it isn't a bulk-list or cross-person risk and shouldn't be rejected.
        skip_query_shape_checks = table_name.lower() in ctx.own_row_tables

        if not skip_query_shape_checks:
            if not cap["can_view_reports"] and contains_aggregate(checked_sql):
                raise SQLValidationError(
                    f"Report/summary-style queries (totals, averages, counts) aren't available "
                    f"for your account on '{table_name}'. Ask about a specific record instead."
                )
            if not cap["can_bulk_list"] and not has_where_clause(checked_sql):
                raise SQLValidationError(
                    f"Listing all records from '{table_name}' isn't available for your account. "
                    f"Ask about a specific person/record by name or ID instead."
                )
        if cap.get("max_rows") is not None:
            effective_max_rows = min(effective_max_rows, cap["max_rows"])

    # NULL-safe ranking (Layer 2 of a defense-in-depth fix — Layer 1 is the
    # prompt rule in app/sql_generator.py). Runs BEFORE enforce_row_limit
    # deliberately: enforce_row_limit's job is capping an otherwise-unbounded
    # result set (it adds a generic LIMIT even where the LLM wrote none) —
    # that's a different concern from "isolate the single extreme row",
    # which only applies when the LLM's own SQL already asked for one.
    # Running this first means enforce_row_limit's safety cap is never
    # mistaken for a ranking query's row cap.
    try:
        checked_sql = enforce_null_safe_ranking(checked_sql, ctx.full_schema)
    except SQLValidationError as e:
        # Unlike every OTHER SQLValidationError raised in this function, this
        # one is not a security block — it's "this ranking shape is too
        # structurally complex to safely auto-correct" (see
        # enforce_null_safe_ranking's docstring). Re-raised as
        # QueryExecutionError, the same "treat this as a retryable mistake"
        # convention find_unknown_tables already uses above for a
        # hallucinated table, so it reaches SQL Repair (chat_query's
        # `except QueryExecutionError` branch) instead of being surfaced as
        # an unretryable 400 the way a blocked keyword/table/column is.
        raise QueryExecutionError(str(e))

    return enforce_row_limit(checked_sql, effective_max_rows)


def _authorize_filter_execute(sql_text: str, ctx: _AccessContext, db: Session, current_user: User):
    """
    Full pipeline from raw SQL to executed result: safety/authorization checks,
    row-level ownership filtering, a defense-in-depth re-validation, cost check,
    then execution. Reused by chat (original + repaired SQL), tile refresh, and
    edit-question — every caller goes through every gate again, no shortcuts.
    Returns (safe_sql, result).
    """
    checked_sql = _validate_and_authorize(sql_text, ctx, db, current_user)
    relevant_row_rules = [
        r for r in ctx.row_rules
        if re.search(rf"\b{re.escape(r.table_name)}\b", checked_sql, re.IGNORECASE)
    ]
    checked_sql = apply_row_level_filters(checked_sql, relevant_row_rules, db, current_user.id, ctx.conn.id)
    # Defense-in-depth: apply_row_level_filters string-interpolates admin-supplied
    # Identity Mapping values into the SQL — re-run the SELECT-only gate on the
    # FINAL text rather than trusting the rewrite.
    checked_sql = validate_select_only(checked_sql)

    # SQL Cost Estimator — AFTER row-level filtering (an ownership WHERE can turn a
    # full-table scan into a single-row lookup; checking pre-filter would false-alarm).
    risk = estimate_risk(checked_sql, list(ctx.full_schema.keys()), ctx.table_row_counts)
    if risk["risk"] == "high":
        raise QueryRiskError("; ".join(risk["warnings"]) + " Please refine your request (add filters or a smaller date range).")

    result = execute_query(ctx.engine, checked_sql)
    return checked_sql, result


def _resolve_llm_for_user(db: Session, current_user: User, requested_model=None):
    """Resolve (provider, model, api_key) for this user's org — an active
    per-organization LLM override wins over any caller-requested model. Shared by
    chat and edit-question so both bill the org's own account identically."""
    org = db.get(Organization, current_user.organization_id) if current_user.organization_id else None
    org_provider, org_model, org_api_key = resolve_org_llm(org)
    if org_api_key:
        provider_name, resolved_model = resolve_provider_and_model(org_provider, org_model)
        logger.info("Using per-organization LLM override (org_id=%s, provider=%s) — global default bypassed",
                    current_user.organization_id, provider_name)
    else:
        provider_name, resolved_model = resolve_provider_and_model(requested_model)
    return provider_name, resolved_model, org_api_key


def _build_generation_context(db: Session, conn: Connection, current_user: User,
                              question: str, ctx: _AccessContext, session_id=None) -> str:
    """
    Schema linking + Semantic Layer assembly for a single question — the whole
    "turn a question + this connection's schema/glossary/relationships/metrics
    into an LLM context block" step. Factored out of chat_query so edit-question
    (_run_generation_and_execute) builds the context exactly the same way.

    Operates on ctx.full_schema (blocked tables already stripped) and passes
    ctx.blocked_columns to schema_to_prompt_string so blocked columns never reach
    the LLM. When session_id is given, prior successful turns are prepended for
    follow-up resolution (chat uses this; edit-question passes None).
    """
    full_schema = ctx.full_schema
    blocked_columns = ctx.blocked_columns
    blocked_tables = ctx.blocked_tables

    glossary_terms = [gt for gt in list_terms(db, conn.id) if gt.status == "confirmed"]
    glossary_terms_by_table: dict[str, list[str]] = {}
    for gt in glossary_terms:
        entry = gt.term + (f" {gt.synonyms}" if gt.synonyms else "")
        glossary_terms_by_table.setdefault(gt.table_name, []).append(entry)

    all_confirmed_descriptions = db.query(TableDescription).filter(
        TableDescription.connection_id == conn.id,
        TableDescription.status == "confirmed",
    ).all()
    description_by_table = {d.table_name: d.description for d in all_confirmed_descriptions}

    matched_terms = match_glossary_terms(question, glossary_terms)
    glossary_text = glossary_to_prompt_string(matched_terms)
    glossary_tables = [t for t in matched_table_names(matched_terms) if t in full_schema]

    relevant_tables = retrieve_relevant_tables(
        question, full_schema,
        table_descriptions=description_by_table,
        glossary_terms_by_table=glossary_terms_by_table,
        max_tables=8,
    )
    for t in glossary_tables:
        if t not in relevant_tables:
            relevant_tables.append(t)

    confirmed_rels = db.query(InferredRelationship).filter(
        InferredRelationship.connection_id == conn.id,
        InferredRelationship.status == "confirmed",
    ).all()
    relationship_lines = []
    for r in confirmed_rels:
        if r.from_table not in full_schema or r.to_table not in full_schema:
            continue
        if r.from_table in relevant_tables or r.to_table in relevant_tables:
            relationship_lines.append(f"  RELATIONSHIP: {r.from_table}.{r.from_column} -> {r.to_table}.{r.to_column}")
            for t in (r.from_table, r.to_table):
                if t not in relevant_tables:
                    relevant_tables.append(t)

    schema_text = schema_to_prompt_string(full_schema, relevant_tables, blocked_columns)

    table_description_lines = [f"- {t}: {description_by_table[t]}" for t in relevant_tables if t in description_by_table]

    profile_row = db.get(SchemaProfile, conn.id)
    if profile_row:
        lookup_tables = set(lookup_table_names(json.loads(profile_row.profile_json)))
        for t in relevant_tables:
            if t in lookup_tables and t not in description_by_table:
                table_description_lines.append(f"- {t}: (appears to be a small lookup/reference table)")

    confirmed_metrics = db.query(BusinessMetric).filter(
        BusinessMetric.connection_id == conn.id,
        BusinessMetric.status == "confirmed",
    ).all()
    blocked_col_names = {c.lower() for cols in blocked_columns.values() for c in cols}
    blocked_table_names = {t.lower() for t in blocked_tables} if blocked_tables else set()
    blocked_terms = blocked_col_names | blocked_table_names
    metric_lines = []
    for m in confirmed_metrics:
        if m.table_name and m.table_name.lower() not in {k.lower() for k in full_schema}:
            continue
        expr = m.sql_expression or ""
        if any(re.search(rf"\b{re.escape(term)}\b", expr, re.IGNORECASE) for term in blocked_terms):
            continue
        line = f"- {m.name}" + (f" ({m.synonyms})" if m.synonyms else "") + f": {m.sql_expression}"
        if m.description:
            line += f" — {m.description}"
        metric_lines.append(line)

    semantic_context = build_semantic_context(schema_text, relationship_lines, glossary_text, table_description_lines, metric_lines=metric_lines)

    if session_id is not None:
        recent_turns = get_recent_successful_turns(db, session_id, limit=3)
        context_block = build_context_block(recent_turns)
        if context_block:
            semantic_context = f"{context_block}\n\n{semantic_context}"

    return semantic_context


def _run_generation_and_execute(db: Session, conn: Connection, current_user: User,
                                question: str, ctx: _AccessContext, *,
                                requested_model=None, session_id=None, call_sink=None):
    """
    The full generate path (schema linking, semantic context, generate_sql) +
    _authorize_filter_execute for ONE question. Used by edit-question (PATCH
    tile). Deliberately does NOT summarize, does NOT auto-suggest glossary terms,
    and does NOT run the interactive one-shot SQL Repair loop — an edit-question
    is a direct admin action, not the interactive chat flow. Returns
    (raw_sql, safe_sql, result). Raises on clarification / generation / auth /
    execution failure so the caller can surface a clean error and leave the tile
    unchanged. Shares the SAME security gate (_authorize_filter_execute) as chat.
    """
    semantic_context = _build_generation_context(db, conn, current_user, question, ctx, session_id=session_id)
    active_prompt = get_active_sql_prompt(db, current_user.organization_id)
    provider_name, resolved_model, org_api_key = _resolve_llm_for_user(db, current_user, requested_model)
    generation = generate_sql(question, semantic_context, model=resolved_model, provider=provider_name,
                              system_prompt=active_prompt, call_sink=call_sink, api_key=org_api_key)
    if generation["needs_clarification"]:
        raise SQLValidationError(
            generation.get("clarification_question") or "Could not generate a query for that question."
        )
    raw_sql = generation["sql"]
    safe_sql, result = _authorize_filter_execute(raw_sql, ctx, db, current_user)
    return raw_sql, safe_sql, result


@app.post("/chat/query")
def chat_query(payload: ChatQueryIn, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    try:
        rate_limiter.check(current_user.id)
    except RateLimitExceeded as e:
        raise HTTPException(429, str(e), headers={"Retry-After": str(e.retry_after_seconds)})

    conn = db.get(Connection, payload.connection_id)
    if not conn:
        raise HTTPException(404, "Connection not found")
    if not user_can_access_connection(db, payload.connection_id, current_user):
        raise HTTPException(403, "You don't have access to this connection")

    session = db.query(ChatSession).filter(
        ChatSession.id == payload.session_id,
        ChatSession.user_id == current_user.id,
        ChatSession.connection_id == payload.connection_id,
        ChatSession.title != DELETED_CHAT_TITLE,
    ).first()
    if not session:
        raise HTTPException(404, "Chat session not found")
    if session and session.title == "New chat":
        session.title = payload.question[:60]
        db.commit()

    log = QueryLog(session_id=payload.session_id, user_id=current_user.id, question=payload.question)
    # Per-LLM-call capture sink (super_admin observability, see LLMCallLog /
    # _persist_llm_calls). generate_sql and (on failure) repair_sql append one
    # meta dict per LLM call; the finally below persists them regardless of how
    # this request exits (success, block, error, or exception). No summary call
    # is ever made anymore (result rows are never sent to the LLM).
    llm_calls: list = []

    try:
        # 1. Load the shared access context ONCE (schema with blocked tables
        # stripped, row counts, blocked tables/columns, row-level rules) — the SAME
        # context object the tile-refresh and edit-question paths use, so every path
        # (cache re-run AND fresh generation below) runs the identical
        # authorize+execute gate. Loaded before the cache attempt so the cache
        # re-run and the generation fallthrough REUSE this one ctx (no double load).
        ctx = _load_access_context(db, conn, current_user)
        engine = ctx.engine
        full_schema = ctx.full_schema  # reused for the clarification auto-glossary suggestion
        row_rules = ctx.row_rules

        # 2. Cache check — ALWAYS-FRESH. A hit does NOT replay stored rows; it
        # re-runs the cached RAW SQL through _authorize_filter_execute for THIS
        # user, skipping only the LLM (generate_sql). The upfront connection-404 /
        # access-403 / rate-limit checks above already ran, so a hit here means the
        # user still has access. If the cached SQL no longer validates/executes
        # cleanly (e.g. a column got blocked, schema changed), we fall through to
        # the normal generation path below — reusing this same ctx.
        cached = get_cached(db, conn.id, current_user.id, payload.question)
        if cached and cached["raw_sql"]:
            try:
                safe_sql, result = _authorize_filter_execute(cached["raw_sql"], ctx, db, current_user)
            except (SQLValidationError, MissingIdentityMappingError, QueryRiskError, QueryExecutionError):
                # Cached SQL is no longer usable for this user (column now blocked,
                # schema drift, ownership rule change, cost limit, etc.) — do NOT
                # raise and do NOT leave a half-populated committed log; simply fall
                # through to fresh generation below, reusing the already-loaded ctx.
                logger.info("Cached SQL no longer valid for user %s (conn %s) — regenerating", current_user.id, conn.id)
            else:
                # Re-run succeeded → fresh rows for THIS user. TTL is measured from
                # the ORIGINAL generation, so we deliberately do NOT reset the cache
                # row's created_at here.
                log.status = "ok"
                log.generated_sql = safe_sql
                log.raw_generated_sql = cached["raw_sql"]
                log.row_count = result["row_count"]
                db.add(log)
                db.commit()
                db.refresh(log)
                return {
                    "needs_clarification": False,
                    "sql": safe_sql if current_user.role in {"org_admin", "super_admin"} else None,
                    "columns": result["columns"],
                    "rows": result["rows"],
                    "row_count": result["row_count"],
                    "summary": None,
                    "from_cache": True,
                    "query_log_id": log.id,
                    "visualization": plan_visualization(result["columns"], result["rows"]),
                }

        # 2a-2e. Schema linking + Semantic Layer + Conversation Context — factored
        # into _build_generation_context (shared verbatim with edit-question).
        semantic_context = _build_generation_context(
            db, conn, current_user, payload.question, ctx, session_id=payload.session_id
        )

        # 3. Ask the LLM for SQL (or a clarifying question). Provider/model/api_key
        # resolution (incl. any per-organization LLM override) is shared via
        # _resolve_llm_for_user.
        active_prompt = get_active_sql_prompt(db, current_user.organization_id)
        provider_name, resolved_model, org_api_key = _resolve_llm_for_user(db, current_user, payload.model)
        try:
            generation = generate_sql(payload.question, semantic_context, model=resolved_model, provider=provider_name, system_prompt=active_prompt, call_sink=llm_calls, api_key=org_api_key)
        except LLMGenerationError as e:
            log.status = "error"
            log.error_message = str(e)
            db.add(log)
            db.commit()
            raise HTTPException(502, f"AI service error: {e}")

        log.model_used = generation["model"]
        log.input_tokens = generation["input_tokens"]
        log.output_tokens = generation["output_tokens"]

        if generation["needs_clarification"]:
            log.status = "clarification_needed"
            db.add(log)
            db.commit()

            # Auto-draft a glossary candidate for the admin to review — closes the
            # loop so a recurring "the LLM couldn't map this word" case doesn't
            # require an admin to notice it happened AND hand-author the fix from
            # scratch. Still lands as status="suggested" — never auto-confirmed,
            # never used in a real query until reviewed, same as every other
            # AI-assisted suggestion in this system. Best-effort: any failure here
            # must never break the clarification response itself.
            try:
                candidate = suggest_term_from_unresolved_question(payload.question, full_schema)
                if candidate:
                    already_exists = db.query(BusinessGlossaryTerm).filter(
                        BusinessGlossaryTerm.connection_id == conn.id,
                        BusinessGlossaryTerm.term == candidate["term"],
                        BusinessGlossaryTerm.table_name == candidate["table_name"],
                    ).first()
                    if not already_exists:
                        db.add(BusinessGlossaryTerm(connection_id=conn.id, status="suggested", **candidate))
                        db.commit()
            except Exception as e:
                logger.warning(f"Auto glossary suggestion from clarification failed (non-fatal): {e}")

            return {"needs_clarification": True, "clarification_question": generation["clarification_question"]}

        # 4. Validate + authorize + row-filter + execute — SELECT-only, no blocked
        # tables, no blocked COLUMNS, no hallucinated tables, capability/row-limit
        # checks, row-level ownership filtering, cost check. This is the SHARED,
        # module-level pipeline (_authorize_filter_execute) that the tile-refresh
        # and edit-question paths also run through — one security path for all.
        # `executed_raw_sql` tracks the RAW pre-row-level-filter SQL that actually
        # ran (the original LLM SQL, or the repaired SQL on a successful repair) so
        # it can be persisted as QueryLog.raw_generated_sql for refreshable tiles.
        executed_raw_sql = generation["sql"]
        try:
            safe_sql, result = _authorize_filter_execute(generation["sql"], ctx, db, current_user)
        except SQLValidationError as e:
            log.status = "blocked"
            log.generated_sql = generation["sql"]
            log.error_message = str(e)
            db.add(log)
            db.commit()
            raise HTTPException(400, f"Query blocked for safety: {e}")
        except MissingIdentityMappingError as e:
            log.status = "blocked"
            log.generated_sql = generation["sql"]
            log.error_message = str(e)
            db.add(log)
            db.commit()
            raise HTTPException(403, str(e))
        except QueryRiskError as e:
            # SQL Cost Estimator flagged this as too risky to run (missing WHERE on
            # a huge table, cartesian join risk) — this is a pre-execution warning,
            # NOT an execution failure, so SQL Repair never sees this at all.
            log.status = "blocked"
            log.generated_sql = generation["sql"]
            log.error_message = str(e)
            db.add(log)
            db.commit()
            raise HTTPException(400, str(e))
        except QueryExecutionError as e:
            # 6b. SQL Repair — this is a genuine execution-time mistake (e.g. a typo'd
            # column name), NOT a security block, so ONE guided repair attempt is safe:
            # the repaired SQL still goes through the exact same _authorize_filter_execute
            # gate above before anything runs. If repair fails or produces SQL that
            # itself gets blocked, we give up and surface the ORIGINAL error — a repair
            # attempt should never mask a real problem behind a more confusing one.
            #
            # EXCEPTION: a genuine DB-level permission error (the read-only role itself
            # lacks access to some table/view) must NEVER trigger repair — no SQL rewrite
            # fixes a permissions problem, and retrying would be pointless at best and
            # look like an access-restriction workaround attempt at worst.
            if _looks_like_permission_error(str(e)):
                log.status = "error"
                log.generated_sql = generation["sql"]
                log.error_message = str(e)
                db.add(log)
                db.commit()
                raise HTTPException(403, f"Access denied by the database: {e}")

            try:
                repair_result = repair_sql(payload.question, generation["sql"], str(e), semantic_context, model=resolved_model, provider=provider_name, call_sink=llm_calls, api_key=org_api_key)
            except SqlRepairError:
                repair_result = {"repaired": False, "sql": ""}

            if not repair_result.get("repaired") or not repair_result.get("sql"):
                log.status = "error"
                log.generated_sql = generation["sql"]
                log.error_message = str(e)
                db.add(log)
                db.commit()
                raise HTTPException(400, f"Query execution failed: {e}")

            try:
                safe_sql, result = _authorize_filter_execute(repair_result["sql"], ctx, db, current_user)
                # The REPAIRED SQL is what actually ran — capture it as the raw SQL
                # for a refreshable tile, NOT the broken original.
                executed_raw_sql = repair_result["sql"]
                log.error_message = f"Auto-repaired: {repair_result.get('reason', '')}"
            except (SQLValidationError, MissingIdentityMappingError, QueryExecutionError, QueryRiskError):
                # Repair's fix didn't actually work either — surface the ORIGINAL
                # execution error to the user, not the repair attempt's own failure,
                # since the original error is what actually describes the real problem.
                log.status = "error"
                log.generated_sql = generation["sql"]
                log.error_message = str(e)
                db.add(log)
                db.commit()
                raise HTTPException(400, f"Query execution failed: {e}")

        # 7. Cache + log. No LLM summary is ever produced anymore — result rows are
        # never sent to the LLM provider (the web UI computes a summary client-side
        # from the already-returned columns/rows; WhatsApp uses _deterministic_summary).
        # `summary` is always None. Connection.send_result_rows_to_llm is retained
        # but now moot — see its docstring and PRIVACY.md.
        summary = None
        viz = plan_visualization(result["columns"], result["rows"])
        set_cache(db, conn.id, current_user.id, payload.question, safe_sql, raw_sql=executed_raw_sql, summary=summary)

        log.status = "ok"
        log.generated_sql = safe_sql
        # RAW pre-row-level-filter SQL captured server-side for refreshable tiles.
        log.raw_generated_sql = executed_raw_sql
        log.row_count = result["row_count"]
        db.add(log)
        db.commit()
        db.refresh(log)

        return {
            "needs_clarification": False,
            "sql": safe_sql if current_user.role in {"org_admin", "super_admin"} else None,
            "columns": result["columns"],
            "rows": result["rows"],
            "row_count": result["row_count"],
            "summary": summary,
            "from_cache": False,
            "query_log_id": log.id,
            "visualization": viz,
        }
    finally:
        _persist_llm_calls(db, log, llm_calls, current_user)


class FeedbackIn(BaseModel):
    feedback: str  # "up" | "down"
    corrected_sql: str | None = None


class WhatsAppMappingIn(BaseModel):
    sender: str
    user_id: int


@app.get("/admin/whatsapp-mappings")
def list_whatsapp_mappings(current_user: User = Depends(require_org_admin), db: Session = Depends(get_db)):
    mapping = _get_whatsapp_user_mapping(db, current_user.organization_id)
    rows = []
    for sender, user_id in sorted(mapping.items()):
        user = db.get(User, user_id)
        rows.append({"sender": sender, "user_id": user_id, "user_name": user.name if user else None, "user_email": user.email if user else None})
    return rows


@app.post("/admin/whatsapp-mappings")
def create_whatsapp_mapping(payload: WhatsAppMappingIn, current_user: User = Depends(require_org_admin), db: Session = Depends(get_db)):
    user = get_owned_user(payload.user_id, current_user, db)
    _set_whatsapp_user_mapping(db, current_user.organization_id, payload.sender, user.id)
    db.commit()
    return {"sender": payload.sender.lower(), "user_id": user.id, "user_name": user.name, "user_email": user.email}


@app.delete("/admin/whatsapp-mappings/{sender}")
def delete_whatsapp_mapping(sender: str, current_user: User = Depends(require_org_admin), db: Session = Depends(get_db)):
    mapping = _get_whatsapp_user_mapping(db, current_user.organization_id)
    if sender.lower() not in mapping:
        raise HTTPException(404, "Mapping not found")
    mapping.pop(sender.lower(), None)
    key = org_scoped_key(current_user.organization_id, "whatsapp_user_map")
    row = db.get(AppSetting, key)
    value = json.dumps(mapping)
    if row:
        row.value = value
    else:
        db.add(AppSetting(key=key, value=value))
    db.commit()
    return {"deleted": True}


@app.post("/chat/feedback/{query_log_id}")
def submit_feedback(query_log_id: int, payload: FeedbackIn, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """
    Feedback Loop: a user marks a response as correct/wrong, optionally supplying
    the SQL that would have actually answered their question. This is stored
    against the QueryLog row for later review — it's the raw material for
    improving the system prompt, glossary, or relationship confirmations based
    on real failures rather than guessing. Nothing here automatically changes
    system behavior; a human still reviews and acts on this signal.
    """
    if payload.feedback not in ("up", "down"):
        raise HTTPException(400, "feedback must be 'up' or 'down'")
    log = db.get(QueryLog, query_log_id)
    if not log:
        raise HTTPException(404, "Query not found")
    if log.user_id != current_user.id:
        log_owner = db.get(User, log.user_id)
        same_org = log_owner is not None and log_owner.organization_id == current_user.organization_id
        is_admin_over_it = current_user.role == "super_admin" or (current_user.role == "org_admin" and same_org)
        if not is_admin_over_it:
            raise HTTPException(403, "Cannot leave feedback on another user's query")
    log.feedback = payload.feedback
    if payload.feedback == "down" and payload.corrected_sql:
        log.corrected_sql = payload.corrected_sql
    db.commit()
    return {"saved": True}


def _require_owned_or_org_wide_connection(connection_id: int | None, current_user: User, db: Session) -> None:
    """learning-store endpoints take an optional connection_id ('all
    connections' when omitted) — verify ownership when given; when omitted,
    only super_admin may see across every connection at once."""
    if connection_id is not None:
        get_owned_connection(connection_id, current_user, db)
    elif current_user.role != "super_admin":
        raise HTTPException(403, "Only a super_admin can view learning-store data across every connection at once")


@app.get("/learning-store/stats")
def learning_store_stats(connection_id: int = None, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    _require_owned_or_org_wide_connection(connection_id, current_user, db)
    return get_learning_stats(db, connection_id)


@app.get("/learning-store/negative")
def learning_store_negative(connection_id: int = None, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    """Admin worklist: everything marked 👎, corrections shown where the user provided one."""
    _require_owned_or_org_wide_connection(connection_id, current_user, db)
    return get_negative_examples(db, connection_id)


@app.get("/learning-store/positive")
def learning_store_positive(connection_id: int = None, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    _require_owned_or_org_wide_connection(connection_id, current_user, db)
    return get_positive_examples(db, connection_id)


@app.get("/learning-store/export")
def learning_store_export(connection_id: int = None, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    """
    Consolidated {question, sql, source} pairs — 👍 examples plus 👎 examples
    that got a user-supplied correction. Ready to use as few-shot prompt
    examples or fine-tuning data. Nothing here is applied automatically —
    a human reviews and decides what to actually do with it.
    """
    _require_owned_or_org_wide_connection(connection_id, current_user, db)
    return export_training_data(db, connection_id)


@app.get("/chat/history/{session_id}")
def chat_history(session_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    session = db.query(ChatSession).filter(
        ChatSession.id == session_id,
        ChatSession.user_id == current_user.id,
        ChatSession.title != DELETED_CHAT_TITLE,
    ).first()
    if not session:
        raise HTTPException(404, "Chat session not found")

    logs = db.query(QueryLog).filter(QueryLog.session_id == session_id).order_by(QueryLog.created_at).all()
    return [
        {"question": l.question, "sql": l.generated_sql, "status": l.status,
         "row_count": l.row_count, "created_at": l.created_at.isoformat()}
        for l in logs
    ]


# ---------- Settings ----------

VOICE_SETTING_KEY = "voice_input_enabled"


def get_voice_enabled(db: Session) -> bool:
    """Whether the mic / speech-to-text button shows in the chat input. Admin-
    controlled global toggle, defaults to enabled. Stored in app_settings as the
    string "true"/"false" (AppSetting.value is text)."""
    row = db.get(AppSetting, VOICE_SETTING_KEY)
    return row.value != "false" if row else True


class VoiceSettingIn(BaseModel):
    enabled: bool


@app.patch("/settings/voice")
def update_voice_setting(payload: VoiceSettingIn, current_user: User = Depends(require_super_admin), db: Session = Depends(get_db)):
    # Voice is an intentional platform-global cosmetic toggle (single app_settings
    # key, read globally incl. by the unauthenticated /auth/config) — so the WRITE
    # is restricted to the platform owner (super_admin), not per-org admins.
    row = db.get(AppSetting, VOICE_SETTING_KEY)
    if row:
        row.value = "true" if payload.enabled else "false"
    else:
        db.add(AppSetting(key=VOICE_SETTING_KEY, value="true" if payload.enabled else "false"))
    db.commit()
    return {"voice_input_enabled": payload.enabled}


SQL_PROMPT_SETTING_KEY = "sql_generation_system_prompt"


def get_active_sql_prompt(db: Session, organization_id: int | None) -> str:
    row = db.get(AppSetting, org_scoped_key(organization_id, SQL_PROMPT_SETTING_KEY))
    return row.value if row else DEFAULT_SYSTEM_PROMPT


@app.get("/settings/sql-prompt")
def get_sql_prompt(current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    row = db.get(AppSetting, org_scoped_key(current_user.organization_id, SQL_PROMPT_SETTING_KEY))
    return {
        "prompt": row.value if row else DEFAULT_SYSTEM_PROMPT,
        "is_default": row is None,
        "default_prompt": DEFAULT_SYSTEM_PROMPT,
        "updated_at": row.updated_at.isoformat() if row else None,
    }


class SqlPromptIn(BaseModel):
    prompt: str


@app.patch("/settings/sql-prompt")
def update_sql_prompt(payload: SqlPromptIn, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    if not payload.prompt.strip():
        raise HTTPException(400, "Prompt can't be empty.")
    key = org_scoped_key(current_user.organization_id, SQL_PROMPT_SETTING_KEY)
    row = db.get(AppSetting, key)
    if row:
        row.value = payload.prompt
    else:
        row = AppSetting(key=key, value=payload.prompt)
        db.add(row)
    db.commit()
    return {"saved": True}


@app.post("/settings/sql-prompt/reset")
def reset_sql_prompt(current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    row = db.get(AppSetting, org_scoped_key(current_user.organization_id, SQL_PROMPT_SETTING_KEY))
    if row:
        db.delete(row)
        db.commit()
    return {"reset": True, "default_prompt": DEFAULT_SYSTEM_PROMPT}


@app.post("/settings/clear-cache")
def clear_cache_endpoint(connection_id: int | None = None, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    if connection_id is not None:
        get_owned_connection(connection_id, current_user, db)
    elif current_user.role != "super_admin":
        raise HTTPException(403, "Only a super_admin can clear the cache for every connection at once")
    clear_cache(db, connection_id)
    return {"cleared": True}


CAPTURE_ALL_LLM_CALLS_KEY = "capture_all_llm_calls"


def get_capture_all_llm_calls(db: Session) -> bool:
    """Global (platform-wide) toggle: when on, per-LLM-call text is retained
    globally rather than scrubbed after the grace window (see
    _sweep_llm_call_logs). Plain AppSetting key — NOT org-scoped — since it's a
    platform-owner decision, read/written only by super_admin."""
    row = db.get(AppSetting, CAPTURE_ALL_LLM_CALLS_KEY)
    return row is not None and row.value == "true"


class CaptureAllLlmCallsIn(BaseModel):
    enabled: bool


@app.get("/settings/capture-all-llm-calls")
def get_capture_all_llm_calls_setting(current_user: User = Depends(require_super_admin), db: Session = Depends(get_db)):
    return {"enabled": get_capture_all_llm_calls(db)}


@app.patch("/settings/capture-all-llm-calls")
def update_capture_all_llm_calls_setting(payload: CaptureAllLlmCallsIn, current_user: User = Depends(require_super_admin), db: Session = Depends(get_db)):
    value = "true" if payload.enabled else "false"
    row = db.get(AppSetting, CAPTURE_ALL_LLM_CALLS_KEY)
    if row:
        row.value = value
    else:
        db.add(AppSetting(key=CAPTURE_ALL_LLM_CALLS_KEY, value=value))
    db.commit()
    return {"enabled": payload.enabled}


@app.get("/audit-log")
def audit_log(
    organization_id: int | None = None,
    page: int = 1,
    page_size: int = 100,
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Audit trail of every logged /chat/query. Kept intentionally LIGHT — no raw
    LLM prompt/response text here (that's super_admin-only, via
    /audit-log/{id}/llm-calls).

    Org scoping:
    - super_admin: sees all orgs by default; pass organization_id to narrow to
      one org's users.
    - org_admin: always scoped to their own organization; the organization_id
      param is IGNORED (can never widen or cross-org).
    """
    from sqlalchemy import func as sa_func

    if page < 1:
        raise HTTPException(422, "page must be >= 1")
    if page_size < 1 or page_size > 500:
        raise HTTPException(422, "page_size must be between 1 and 500")

    logs_query = db.query(QueryLog).order_by(QueryLog.created_at.desc())
    if current_user.role == "super_admin":
        if organization_id is not None:
            org_user_ids = [u.id for u in db.query(User.id).filter(User.organization_id == organization_id).all()]
            logs_query = logs_query.filter(QueryLog.user_id.in_(org_user_ids))
    else:
        # org_admin — always own org, param ignored (tenant isolation).
        org_user_ids = [u.id for u in db.query(User.id).filter(User.organization_id == current_user.organization_id).all()]
        logs_query = logs_query.filter(QueryLog.user_id.in_(org_user_ids))

    total_items = logs_query.count()
    logs = logs_query.offset((page - 1) * page_size).limit(page_size).all()

    log_ids = [l.id for l in logs]
    call_counts: dict[int, int] = {}
    if log_ids:
        for lid, cnt in (
            db.query(LLMCallLog.query_log_id, sa_func.count(LLMCallLog.id))
            .filter(LLMCallLog.query_log_id.in_(log_ids))
            .group_by(LLMCallLog.query_log_id)
            .all()
        ):
            call_counts[lid] = cnt

    return {
        "items": [
            {"query_log_id": l.id, "user_id": l.user_id, "question": l.question, "status": l.status,
             "row_count": l.row_count, "created_at": l.created_at.isoformat(),
             "sql": l.generated_sql, "model_used": l.model_used,
             "input_tokens": l.input_tokens, "output_tokens": l.output_tokens,
             "error_message": l.error_message,
             "llm_call_count": call_counts.get(l.id, 0)}
            for l in logs
        ],
        "pagination": {
            "page": page,
            "page_size": page_size,
            "total_items": total_items,
            "total_pages": (total_items + page_size - 1) // page_size if total_items else 0,
        },
    }


@app.get("/audit-log/{query_log_id}/llm-calls")
def audit_log_llm_calls(query_log_id: int, current_user: User = Depends(require_super_admin), db: Session = Depends(get_db)):
    """
    super_admin-ONLY: the raw per-LLM-call capture for one query — actual
    prompt/response text plus token counts and latency. org_admins and members
    get 403 (require_super_admin); this is the only endpoint that exposes the
    raw prompt/response text at all. prompt_text may contain schema and, for the
    summary call, sample result rows — see PRIVACY.md.
    """
    log = db.get(QueryLog, query_log_id)
    if not log:
        raise HTTPException(404, "Query not found")
    calls = (
        db.query(LLMCallLog)
        .filter(LLMCallLog.query_log_id == query_log_id)
        .order_by(LLMCallLog.created_at.asc(), LLMCallLog.id.asc())
        .all()
    )
    return {
        "count": len(calls),
        "calls": [
            {
                "call_type": c.call_type,
                "provider": c.provider,
                "model": c.model,
                "prompt_text": c.prompt_text,
                "response_text": c.response_text,
                "input_tokens": c.input_tokens,
                "output_tokens": c.output_tokens,
                "latency_ms": c.latency_ms,
                "created_at": c.created_at.isoformat() if c.created_at else None,
            }
            for c in calls
        ],
    }


# ---------------------------------------------------------------------------
# Scheduled Reports (see app/scheduler.py for the fire-time execution model)
# ---------------------------------------------------------------------------

_SCHED_FREQUENCIES = ("daily", "weekly")
_SCHED_CHANNELS = ("email", "whatsapp", "both")
# A scheduled report sends the owner's own data OUT to these recipients via the
# deployment's SMTP domain / Twilio number. Validate strictly so the feature
# can't be abused as an arbitrary-recipient spam/phishing relay, and so a
# newline can't be smuggled into an email header. Email: a conservative single-
# address pattern (rejects whitespace/newlines by construction). WhatsApp:
# strict E.164 (leading +, 8–15 digits).
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_E164_RE = re.compile(r"^\+[1-9]\d{7,14}$")


def _validate_recipient_email(v):
    if v is None:
        return None
    v = v.strip()
    if not v:
        return None
    if len(v) > 254 or not _EMAIL_RE.match(v):
        raise ValueError("recipient_email must be a single valid email address")
    return v


def _validate_recipient_whatsapp(v):
    if v is None:
        return None
    v = v.strip()
    if not v:
        return None
    if not _E164_RE.match(v):
        raise ValueError("recipient_whatsapp must be an E.164 number, e.g. +14155238886")
    return v


def _strip_newlines_title(v: str) -> str:
    # sanitize_free_text keeps \t\n\r; a newline in the title would break the
    # email Subject header (EmailMessage raises), so drop them here.
    return " ".join(sanitize_free_text(v).split())


class ScheduledReportIn(BaseModel):
    connection_id: int
    question: str = Field(min_length=1, max_length=2000)
    title: str = Field(min_length=1, max_length=200)
    frequency: str
    hour: int = Field(ge=0, le=23)
    minute: int = Field(ge=0, le=59)
    # Python weekday() convention: 0=Monday .. 6=Sunday. Required for weekly.
    day_of_week: int | None = None
    channel: str
    recipient_email: str | None = None
    recipient_whatsapp: str | None = None

    @field_validator("question")
    @classmethod
    def _clean_question(cls, v):
        cleaned = sanitize_free_text(v)
        if not cleaned:
            raise ValueError("question cannot be empty or only control characters")
        return cleaned

    @field_validator("title")
    @classmethod
    def _clean_title(cls, v):
        cleaned = _strip_newlines_title(v)
        if not cleaned:
            raise ValueError("title cannot be empty")
        return cleaned

    @field_validator("frequency")
    @classmethod
    def _v_frequency(cls, v):
        if v not in _SCHED_FREQUENCIES:
            raise ValueError("frequency must be 'daily' or 'weekly'")
        return v

    @field_validator("channel")
    @classmethod
    def _v_channel(cls, v):
        if v not in _SCHED_CHANNELS:
            raise ValueError("channel must be 'email', 'whatsapp', or 'both'")
        return v

    @field_validator("recipient_email")
    @classmethod
    def _v_recipient_email(cls, v):
        return _validate_recipient_email(v)

    @field_validator("recipient_whatsapp")
    @classmethod
    def _v_recipient_whatsapp(cls, v):
        return _validate_recipient_whatsapp(v)

    @field_validator("day_of_week")
    @classmethod
    def _v_day_of_week(cls, v):
        if v is not None and not (0 <= v <= 6):
            raise ValueError("day_of_week must be between 0 (Monday) and 6 (Sunday)")
        return v

    @model_validator(mode="after")
    def _cross_field(self):
        if self.frequency == "weekly" and self.day_of_week is None:
            raise ValueError("day_of_week is required for a weekly schedule")
        if self.channel in ("whatsapp", "both") and not (self.recipient_whatsapp and self.recipient_whatsapp.strip()):
            raise ValueError("recipient_whatsapp is required when channel includes whatsapp")
        if self.channel == "email" and not (self.recipient_email and self.recipient_email.strip()):
            # email channel with no explicit recipient falls back to the owner's
            # account email at send time — allowed, so nothing to reject here.
            pass
        return self


class ScheduledReportUpdateIn(BaseModel):
    """Partial update — every field optional. Cross-field consistency (weekly
    needs a day, whatsapp needs a number) is re-checked against the MERGED state
    in the endpoint, since a PATCH may set only one side of a pair."""
    connection_id: int | None = None
    question: str | None = Field(default=None, max_length=2000)
    title: str | None = Field(default=None, max_length=200)
    frequency: str | None = None
    hour: int | None = Field(default=None, ge=0, le=23)
    minute: int | None = Field(default=None, ge=0, le=59)
    day_of_week: int | None = None
    channel: str | None = None
    recipient_email: str | None = None
    recipient_whatsapp: str | None = None
    is_active: bool | None = None

    @field_validator("frequency")
    @classmethod
    def _v_frequency(cls, v):
        if v is not None and v not in _SCHED_FREQUENCIES:
            raise ValueError("frequency must be 'daily' or 'weekly'")
        return v

    @field_validator("channel")
    @classmethod
    def _v_channel(cls, v):
        if v is not None and v not in _SCHED_CHANNELS:
            raise ValueError("channel must be 'email', 'whatsapp', or 'both'")
        return v

    @field_validator("title")
    @classmethod
    def _clean_title(cls, v):
        if v is None:
            return None
        cleaned = _strip_newlines_title(v)
        if not cleaned:
            raise ValueError("title cannot be empty")
        return cleaned

    @field_validator("recipient_email")
    @classmethod
    def _v_recipient_email(cls, v):
        return _validate_recipient_email(v)

    @field_validator("recipient_whatsapp")
    @classmethod
    def _v_recipient_whatsapp(cls, v):
        return _validate_recipient_whatsapp(v)

    @field_validator("day_of_week")
    @classmethod
    def _v_day_of_week(cls, v):
        if v is not None and not (0 <= v <= 6):
            raise ValueError("day_of_week must be between 0 (Monday) and 6 (Sunday)")
        return v


def _serialize_scheduled_report(r: ScheduledReport) -> dict:
    return {
        "id": r.id,
        "connection_id": r.connection_id,
        "title": r.title,
        "question": r.question,
        "frequency": r.frequency,
        "hour": r.hour,
        "minute": r.minute,
        "day_of_week": r.day_of_week,
        "channel": r.channel,
        "recipient_email": r.recipient_email,
        "recipient_whatsapp": r.recipient_whatsapp,
        "is_active": r.is_active,
        "next_run_at": r.next_run_at.isoformat() if r.next_run_at else None,
        "last_run_at": r.last_run_at.isoformat() if r.last_run_at else None,
        "last_status": r.last_status,
        "last_error": r.last_error,
        "created_at": r.created_at.isoformat() if r.created_at else None,
    }


def _get_owned_scheduled_report(report_id: int, current_user: User, db: Session) -> ScheduledReport:
    """Isolation choke point for Scheduled Reports: a report is only ever
    reachable by its OWNER — filters by BOTH id and user_id at the query level
    (never fetch-then-check), so a cross-user OR cross-org id returns 404, same
    IDOR posture as _get_owned_dashboard / get_owned_connection."""
    r = db.query(ScheduledReport).filter(
        ScheduledReport.id == report_id,
        ScheduledReport.user_id == current_user.id,
    ).first()
    if not r:
        raise HTTPException(404, "Scheduled report not found")
    return r


@app.post("/scheduled-reports")
def create_scheduled_report(payload: ScheduledReportIn, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Create a scheduled report owned by the current user. The connection must
    be owned by AND accessible to the caller (404 otherwise — IDOR posture).
    user_id and organization_id are STAMPED from current_user; anything in the
    request body claiming otherwise is ignored (there are no such body fields)."""
    # Ownership + org check (404 for missing/cross-org) then group-access check.
    get_owned_connection(payload.connection_id, current_user, db)
    if not user_can_access_connection(db, payload.connection_id, current_user):
        raise HTTPException(404, "Scheduled report not found")

    next_run = scheduler._compute_next_run_at(
        payload.frequency, payload.hour, payload.minute, payload.day_of_week,
        datetime.datetime.utcnow(),
    )
    report = ScheduledReport(
        user_id=current_user.id,
        organization_id=current_user.organization_id,
        connection_id=payload.connection_id,
        source_type="question",
        question=payload.question,
        title=payload.title,
        frequency=payload.frequency,
        hour=payload.hour,
        minute=payload.minute,
        day_of_week=payload.day_of_week,
        channel=payload.channel,
        recipient_email=(payload.recipient_email or current_user.email) if payload.channel in ("email", "both") else payload.recipient_email,
        recipient_whatsapp=payload.recipient_whatsapp,
        is_active=True,
        next_run_at=next_run,
    )
    db.add(report)
    db.commit()
    db.refresh(report)
    return _serialize_scheduled_report(report)


@app.get("/scheduled-reports")
def list_scheduled_reports(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """List the current user's OWN scheduled reports (newest first)."""
    reports = db.query(ScheduledReport).filter(
        ScheduledReport.user_id == current_user.id
    ).order_by(ScheduledReport.created_at.desc(), ScheduledReport.id.desc()).all()
    return [_serialize_scheduled_report(r) for r in reports]


@app.get("/scheduled-reports/{report_id}")
def get_scheduled_report(report_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    report = _get_owned_scheduled_report(report_id, current_user, db)
    return _serialize_scheduled_report(report)


@app.patch("/scheduled-reports/{report_id}")
def update_scheduled_report(report_id: int, payload: ScheduledReportUpdateIn, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    report = _get_owned_scheduled_report(report_id, current_user, db)

    # If the connection changes, re-validate ownership + access for the caller.
    if payload.connection_id is not None and payload.connection_id != report.connection_id:
        get_owned_connection(payload.connection_id, current_user, db)
        if not user_can_access_connection(db, payload.connection_id, current_user):
            raise HTTPException(404, "Scheduled report not found")
        report.connection_id = payload.connection_id

    if payload.question is not None:
        cleaned = sanitize_free_text(payload.question)
        if not cleaned:
            raise HTTPException(422, "question cannot be empty")
        report.question = cleaned
    if payload.title is not None:
        cleaned = sanitize_free_text(payload.title)[:200]
        if not cleaned:
            raise HTTPException(422, "title cannot be empty")
        report.title = cleaned
    if payload.frequency is not None:
        report.frequency = payload.frequency
    if payload.hour is not None:
        report.hour = payload.hour
    if payload.minute is not None:
        report.minute = payload.minute
    if payload.day_of_week is not None:
        report.day_of_week = payload.day_of_week
    if payload.channel is not None:
        report.channel = payload.channel
    if payload.recipient_email is not None:
        report.recipient_email = payload.recipient_email
    if payload.recipient_whatsapp is not None:
        report.recipient_whatsapp = payload.recipient_whatsapp
    if payload.is_active is not None:
        report.is_active = payload.is_active

    # Re-check consistency against the MERGED state.
    if report.frequency == "weekly" and report.day_of_week is None:
        raise HTTPException(422, "day_of_week is required for a weekly schedule")
    if report.channel in ("whatsapp", "both") and not (report.recipient_whatsapp and report.recipient_whatsapp.strip()):
        raise HTTPException(422, "recipient_whatsapp is required when channel includes whatsapp")
    if report.channel in ("email", "both") and not report.recipient_email:
        report.recipient_email = current_user.email

    # Recompute the next fire time from the (possibly changed) schedule.
    report.next_run_at = scheduler._compute_next_run_at(
        report.frequency, report.hour, report.minute, report.day_of_week,
        datetime.datetime.utcnow(),
    )
    db.commit()
    db.refresh(report)
    return _serialize_scheduled_report(report)


@app.delete("/scheduled-reports/{report_id}")
def delete_scheduled_report(report_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    report = _get_owned_scheduled_report(report_id, current_user, db)
    db.query(ScheduledReportRun).filter(ScheduledReportRun.scheduled_report_id == report.id).delete(synchronize_session=False)
    db.delete(report)
    db.commit()
    return {"deleted": True}


@app.post("/scheduled-reports/{report_id}/run-now")
def run_scheduled_report_now(report_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Fire the caller's OWN report immediately (useful to test delivery). Runs
    through the SAME _run_one_report path — including the fire-time owner/org/
    connection re-checks — so it can never fire a report the owner isn't allowed
    to run right now."""
    report = _get_owned_scheduled_report(report_id, current_user, db)
    status = scheduler._run_one_report(db, report, datetime.datetime.utcnow())
    db.refresh(report)
    return {"status": status, "report": _serialize_scheduled_report(report)}


@app.post("/internal/run-scheduled")
def internal_run_scheduled(request: Request, db: Session = Depends(get_db)):
    """Tick endpoint an external cron hits to fire due reports. NOT
    get_current_user — authenticated by a shared secret in the X-Scheduler-Secret
    header, compared with hmac.compare_digest (constant time). A missing/wrong
    secret is a 403 (same convention as the whatsapp bad-signature reject); an
    unset secret fails CLOSED (503) so a misconfigured deployment can't leave
    this open."""
    secret = settings.SCHEDULER_TICK_SECRET
    if not secret:
        # Fail closed — never run an unauthenticated tick. Explicit in prod.
        raise HTTPException(503, "scheduler not configured")
    provided = request.headers.get("X-Scheduler-Secret", "")
    if not hmac.compare_digest(provided, secret):
        raise HTTPException(403, "Invalid scheduler secret")
    summary = scheduler.run_due_reports(db, datetime.datetime.utcnow())
    return summary
