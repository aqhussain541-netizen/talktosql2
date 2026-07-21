import os
from dotenv import load_dotenv

load_dotenv()


def _normalize_db_url(url: str) -> str:
    """SQLAlchemy 2.x rejects the legacy ``postgres://`` scheme; some managed
    platforms (Railway, Heroku) still hand it out. Rewrite it to the
    ``postgresql://`` form SQLAlchemy expects, leaving every other URL as-is."""
    if url.startswith("postgres://"):
        return "postgresql://" + url[len("postgres://"):]
    return url


class Settings:
    # "development" -> missing secrets get an auto-generated throwaway key + warning.
    # "production"  -> missing secrets crash the app at startup. Set ENV=production
    # in the real deployment's .env before handing this to a paying customer.
    ENV: str = os.getenv("ENV", "development")

    # App's own metadata database (stores connections, users, cache, logs).
    # Falls back to DATABASE_URL — the standard var Railway/Heroku-style
    # platforms inject when you attach a managed Postgres — so no manual
    # wiring is needed there. `postgres://` (old scheme some platforms still
    # emit) is normalised to `postgresql://`, which SQLAlchemy requires.
    APP_DB_URL: str = _normalize_db_url(
        os.getenv("APP_DB_URL") or os.getenv("DATABASE_URL") or "sqlite:///./app_data.db"
    )

    # Fernet key used to encrypt saved client-DB credentials and API keys.
    # Generate one with: python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
    ENCRYPTION_KEY: str = os.getenv("ENCRYPTION_KEY", "")

    # Default LLM provider configuration (can be overridden per-request from the UI)
    DEFAULT_LLM_PROVIDER: str = os.getenv("DEFAULT_LLM_PROVIDER", "groq")
    LLM_FALLBACK_PROVIDER: str = os.getenv("LLM_FALLBACK_PROVIDER", "")
    GROQ_API_KEY: str = os.getenv("GROQ_API_KEY", "")
    GROK_API_KEY: str = os.getenv("GROK_API_KEY", "")
    OPENAI_API_KEY: str = os.getenv("OPENAI_API_KEY", "")
    CLAUDE_API_KEY: str = os.getenv("CLAUDE_API_KEY", "")
    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
    OPENROUTER_API_KEY: str = os.getenv("OPENROUTER_API_KEY", "")
    GROQ_MODEL: str = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")
    GROK_MODEL: str = os.getenv("GROK_MODEL", "llama-3.3-70b-versatile")
    OPENAI_MODEL: str = os.getenv("OPENAI_MODEL", "gpt-4.1-mini")
    CLAUDE_MODEL: str = os.getenv("CLAUDE_MODEL", "claude-3-5-sonnet-latest")
    GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
    OPENROUTER_MODEL: str = os.getenv("OPENROUTER_MODEL", "openai/gpt-4o-mini")

    # Optional Twilio WhatsApp bridge settings — used by /whatsapp webhook.
    TWILIO_ACCOUNT_SID: str = os.getenv("TWILIO_ACCOUNT_SID", "")
    TWILIO_AUTH_TOKEN: str = os.getenv("TWILIO_AUTH_TOKEN", "")
    TWILIO_WHATSAPP_NUMBER: str = os.getenv("TWILIO_WHATSAPP_NUMBER", "")
    # Empty = the Groq SDK's own default endpoint. Set this to point at a
    # region-specific or self-hosted/OpenAI-compatible-proxy endpoint instead —
    # nothing in this app assumes Groq's default US endpoint is reachable or
    # desired for every deployment/region.
    GROQ_BASE_URL: str = os.getenv("GROQ_BASE_URL", "")

    # Safety limits (also exposed/editable via the admin settings endpoint)
    MAX_ROWS: int = int(os.getenv("MAX_ROWS", "500"))
    # Clamped to 30s for the same reason as QUERY_HARD_TIMEOUT_SECONDS below.
    QUERY_TIMEOUT_SECONDS: int = min(int(os.getenv("QUERY_TIMEOUT_SECONDS", "10")), 30)
    CACHE_TTL_MINUTES: int = int(os.getenv("CACHE_TTL_MINUTES", "30"))

    # Per-LLM-call capture (see models.LLMCallLog): raw prompt/response text for
    # each LLM call is retained only for this many days after capture on a
    # successful, non-downvoted query, then scrubbed to NULL by the startup
    # sweep (_sweep_llm_call_logs) — the row itself (counts/latency) is kept.
    # Errored/downvoted rows keep their text until the 30-day hard-delete.
    LLM_TEXT_GRACE_DAYS: int = int(os.getenv("LLM_TEXT_GRACE_DAYS", "7"))

    # Hard cap on tokens the SQL-generation call can produce. A generated SELECT
    # (plus JSON wrapper) should never legitimately need more than this; caps
    # runaway cost/latency on large schemas or malformed LLM output.
    MAX_SQL_GEN_TOKENS: int = int(os.getenv("MAX_SQL_GEN_TOKENS", "600"))

    # Per-user rate limits on /chat/query — protects both LLM cost and the
    # customer's database from a single user (malicious or just a runaway script)
    # hammering the endpoint. In-process only, see app/rate_limiter.py.
    RATE_LIMIT_PER_MINUTE: int = int(os.getenv("RATE_LIMIT_PER_MINUTE", "10"))
    RATE_LIMIT_PER_DAY: int = int(os.getenv("RATE_LIMIT_PER_DAY", "300"))

    # Stricter, IP-keyed limits on /auth/login and /auth/signup — brute-force /
    # credential-stuffing protection. Tighter than the query limits above since
    # these are unauthenticated endpoints.
    LOGIN_RATE_LIMIT_PER_MINUTE: int = int(os.getenv("LOGIN_RATE_LIMIT_PER_MINUTE", "5"))
    LOGIN_RATE_LIMIT_PER_HOUR: int = int(os.getenv("LOGIN_RATE_LIMIT_PER_HOUR", "20"))

    # Hard wall-clock cap on query execution regardless of DB type (see
    # query_executor.py) — a last-resort safety net when the DB dialect doesn't
    # support a native statement timeout. Clamped to 30s no matter what .env
    # says: this is a hard enterprise SLA/resource-protection ceiling, not just
    # a tunable default — a misconfigured .env should never be able to let one
    # query hold a DB connection open indefinitely.
    QUERY_HARD_TIMEOUT_SECONDS: int = min(int(os.getenv("QUERY_HARD_TIMEOUT_SECONDS", "15")), 30)

    # Connection pool sizing for CUSTOMER database engines (see
    # db_connector.py, which caches one pooled engine per connection instead of
    # opening a fresh one per request).
    DB_POOL_SIZE: int = int(os.getenv("DB_POOL_SIZE", "5"))
    DB_MAX_OVERFLOW: int = int(os.getenv("DB_MAX_OVERFLOW", "10"))

    # Metadata Store — how long a cached schema fetch is trusted before
    # re-introspecting the customer's live DB. Admins can also force an
    # immediate refresh (bypasses this) after altering the customer's schema.
    METADATA_CACHE_TTL_MINUTES: int = int(os.getenv("METADATA_CACHE_TTL_MINUTES", "60"))

    # Observability (both optional — app runs fine without either set)
    LOG_LEVEL: str = os.getenv("LOG_LEVEL", "INFO")
    SENTRY_DSN: str = os.getenv("SENTRY_DSN", "")  # from sentry.io, if you want error alerting

    # Optional — if set, rate limiting works correctly across multiple uvicorn
    # workers/instances. If unset, falls back to the in-memory limiter (fine for
    # a single-process deployment, see rate_limiter.py).
    REDIS_URL: str = os.getenv("REDIS_URL", "")


    # Frontend URL(s) allowed to call this API — comma-separated in .env, e.g.
    # FRONTEND_URLS=https://app.yourcustomer.com,https://admin.yourcustomer.com
    # Defaults to localhost so local dev keeps working without any .env change.
    CORS_ORIGINS: list[str] = [
        url.strip() for url in os.getenv("FRONTEND_URLS", "http://localhost:5173").split(",") if url.strip()
    ]

    # Auth
    JWT_SECRET_KEY: str = os.getenv("JWT_SECRET_KEY", "")
    JWT_ALGORITHM: str = "HS256"
    JWT_EXPIRE_MINUTES: int = int(os.getenv("JWT_EXPIRE_MINUTES", "1440"))  # 24h

    # SSO (generic OIDC — works with Okta, Azure AD/Entra, Google Workspace, or
    # any provider that publishes a standard /.well-known/openid-configuration
    # discovery document). Entirely optional: unset any of these three and SSO
    # is simply disabled (see SSO_ENABLED below) — the app works exactly as
    # before with email/password + API keys. See app/sso.py.
    OIDC_ISSUER_URL: str = os.getenv("OIDC_ISSUER_URL", "").rstrip("/")
    OIDC_CLIENT_ID: str = os.getenv("OIDC_CLIENT_ID", "")
    OIDC_CLIENT_SECRET: str = os.getenv("OIDC_CLIENT_SECRET", "")
    # Must be this backend's own public /auth/sso/callback URL, registered with
    # the IdP as an allowed redirect URI — e.g. https://api.yourdomain.com/auth/sso/callback
    OIDC_REDIRECT_URI: str = os.getenv("OIDC_REDIRECT_URI", "")
    # Cosmetic label only (shown in the admin Users list to indicate how an
    # account was provisioned) — doesn't affect the OIDC flow itself.
    OIDC_PROVIDER_NAME: str = os.getenv("OIDC_PROVIDER_NAME", "sso")

    SSO_ENABLED: bool = bool(OIDC_ISSUER_URL and OIDC_CLIENT_ID and OIDC_CLIENT_SECRET and OIDC_REDIRECT_URI)

    # SSO (SAML 2.0, SP-initiated only) — a second, independent SSO mechanism
    # alongside OIDC above, for IdPs that only speak SAML (some older on-prem
    # ADFS setups). Entirely optional: unset any of the five required values
    # below and SAML stays disabled (see SAML_ENABLED). See app/saml.py.
    SAML_IDP_ENTITY_ID: str = os.getenv("SAML_IDP_ENTITY_ID", "")
    SAML_IDP_SSO_URL: str = os.getenv("SAML_IDP_SSO_URL", "")
    # The IdP's signing certificate (PEM body, BEGIN/END lines optional) — used
    # to verify the signature on every SAML Response this app receives.
    SAML_IDP_X509_CERT: str = os.getenv("SAML_IDP_X509_CERT", "")
    # This backend's own identifier as registered with the IdP, e.g.
    # https://api.yourdomain.com/auth/saml/metadata
    SAML_SP_ENTITY_ID: str = os.getenv("SAML_SP_ENTITY_ID", "")
    # This backend's own public /auth/saml/acs URL, registered with the IdP as
    # the Assertion Consumer Service — e.g. https://api.yourdomain.com/auth/saml/acs
    SAML_SP_ACS_URL: str = os.getenv("SAML_SP_ACS_URL", "")
    # Cosmetic label only (shown in the admin Users list), same role as
    # OIDC_PROVIDER_NAME.
    SAML_PROVIDER_NAME: str = os.getenv("SAML_PROVIDER_NAME", "saml")
    # SAML attribute names vary by IdP (e.g. Azure AD/ADFS use a long
    # schemas.xmlsoap.org URI for email, Okta's default is just "email") —
    # overridable per deployment instead of hardcoded.
    SAML_EMAIL_ATTRIBUTE: str = os.getenv("SAML_EMAIL_ATTRIBUTE", "email")
    SAML_NAME_ATTRIBUTE: str = os.getenv("SAML_NAME_ATTRIBUTE", "name")

    # Optional, off by default — SP-signed AuthnRequests. Most IdPs (Okta,
    # Azure AD) don't require this for a standard SP integration; the
    # security-critical direction is the IdP signing the *response*, which
    # SAML_IDP_X509_CERT above already covers. Opt in only if a specific IdP
    # mandates it.
    SAML_SP_SIGN_REQUESTS: bool = os.getenv("SAML_SP_SIGN_REQUESTS", "false").lower() == "true"
    SAML_SP_PRIVATE_KEY: str = os.getenv("SAML_SP_PRIVATE_KEY", "")
    SAML_SP_CERT: str = os.getenv("SAML_SP_CERT", "")

    SAML_ENABLED: bool = bool(
        SAML_IDP_ENTITY_ID and SAML_IDP_SSO_URL and SAML_IDP_X509_CERT
        and SAML_SP_ENTITY_ID and SAML_SP_ACS_URL
    )

    # Scheduled Reports — recurring, unattended delivery of a saved question's
    # result out via email/WhatsApp (see app/scheduler.py). Every piece is
    # optional and off by default; NO new production hard-fail.
    #
    # Outbound email via stdlib smtplib (no new dependency). Email delivery is
    # only attempted when EMAIL_ENABLED (both a host and a from-address set) —
    # otherwise an email-channel report records a delivery failure instead of
    # crashing. Mirrors the SSO/SAML *_ENABLED optional-config pattern above.
    SMTP_HOST: str = os.getenv("SMTP_HOST", "")
    SMTP_PORT: int = int(os.getenv("SMTP_PORT", "587"))
    SMTP_USER: str = os.getenv("SMTP_USER", "")
    SMTP_PASSWORD: str = os.getenv("SMTP_PASSWORD", "")
    SMTP_FROM: str = os.getenv("SMTP_FROM", "")
    SMTP_USE_TLS: bool = os.getenv("SMTP_USE_TLS", "true").lower() == "true"
    EMAIL_ENABLED: bool = bool(SMTP_HOST and SMTP_FROM)

    # WhatsApp delivery reuses the existing Twilio credentials (§ TWILIO_* above).
    WHATSAPP_ENABLED: bool = bool(TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN and TWILIO_WHATSAPP_NUMBER)

    # Shared secret the external scheduler/cron must present (X-Scheduler-Secret
    # header) to POST /internal/run-scheduled. Compared with hmac.compare_digest.
    # Unset => that endpoint fails closed under ENV=production (503).
    SCHEDULER_TICK_SECRET: str = os.getenv("SCHEDULER_TICK_SECRET", "")

    # Optional in-process scheduler loop. Left off by default and deliberately
    # NOT started during tests — the recommended operational path is an external
    # cron hitting /internal/run-scheduled, which needs no extra dependency.
    SCHEDULER_IN_PROCESS: bool = os.getenv("SCHEDULER_IN_PROCESS", "false").lower() == "true"


settings = Settings()

_is_prod = settings.ENV.lower() == "production"

if not settings.JWT_SECRET_KEY:
    if _is_prod:
        raise RuntimeError(
            "JWT_SECRET_KEY is not set and ENV=production. Refusing to start with a "
            "throwaway key — every restart would silently log out all users and, worse, "
            "a new random key on each deploy makes session invalidation unpredictable. "
            "Generate one with: python -c \"import secrets; print(secrets.token_hex(32))\" "
            "and set it in .env."
        )
    import secrets
    settings.JWT_SECRET_KEY = secrets.token_hex(32)
    print("[WARN] No JWT_SECRET_KEY set in .env — using a temporary key for this run only "
          "(ENV=development). Existing login sessions will be invalidated on every restart "
          "until you set one. This would refuse to start under ENV=production.")

if not settings.ENCRYPTION_KEY:
    if _is_prod:
        raise RuntimeError(
            "ENCRYPTION_KEY is not set and ENV=production. Refusing to start with a "
            "throwaway key — every saved client-DB connection's password is encrypted "
            "with this key, and a new random key each deploy makes ALL saved credentials "
            "permanently unreadable after a restart. Generate one with: "
            "python -c \"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())\" "
            "and set it in .env before onboarding any real customer."
        )
    # Fail loudly at import time in real deployments; for local dev we generate
    # a throwaway key so the app still boots (credentials won't survive a restart).
    from cryptography.fernet import Fernet
    settings.ENCRYPTION_KEY = Fernet.generate_key().decode()
    print("[WARN] No ENCRYPTION_KEY set in .env — using a temporary key for this run only "
          "(ENV=development). Set ENCRYPTION_KEY in .env before storing real connections. "
          "This would refuse to start under ENV=production.")

if settings.SAML_SP_SIGN_REQUESTS and not (settings.SAML_SP_PRIVATE_KEY and settings.SAML_SP_CERT):
    if _is_prod:
        raise RuntimeError(
            "SAML_SP_SIGN_REQUESTS=true but SAML_SP_PRIVATE_KEY/SAML_SP_CERT are not both "
            "set. Refusing to start with request signing half-configured in production."
        )
    print("[WARN] SAML_SP_SIGN_REQUESTS=true but SAML_SP_PRIVATE_KEY/SAML_SP_CERT are "
          "missing — SP-signed AuthnRequests will be disabled for this run (ENV=development).")

if _is_prod and any("localhost" in origin or "127.0.0.1" in origin for origin in settings.CORS_ORIGINS):
    print("[WARN] ENV=production but FRONTEND_URLS still points at localhost — your real "
          "frontend's domain will be blocked by CORS. Set FRONTEND_URLS in .env to your "
          "actual deployed frontend URL(s).")
