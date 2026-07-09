"""
Generic OIDC (OpenID Connect) client — the SSO integration point for
enterprise IdPs (Okta, Azure AD/Entra, Google Workspace, or anything else that
publishes a standard /.well-known/openid-configuration discovery document).

Deliberately NOT using a full OAuth/OIDC client library (e.g. authlib): the
whole flow needs only three things this app doesn't already have — fetching a
JSON discovery doc, a token-endpoint POST, and JWKS-verified ID token decoding
— and python-jose (already a dependency, used for this app's own JWTs) does
the last part natively. Keeping the dependency footprint small.

Flow (see the /auth/sso/* routes in main.py):
  1. GET /auth/sso/login       -> redirect to the IdP's authorize endpoint
  2. IdP redirects the user back to /auth/sso/callback with ?code&state
  3. /auth/sso/callback verifies `state`, exchanges `code` for tokens, verifies
     the ID token's signature/issuer/audience, finds-or-creates the local user,
     and redirects the BROWSER to the frontend with a short-lived one-time
     code (never the real JWT — that never touches a URL/browser history)
  4. Frontend POSTs that code to /auth/sso/exchange for the actual session JWT
"""
import datetime
import time
import secrets
from urllib.parse import urlencode
import httpx
from jose import jwt as jose_jwt, JWTError
from fastapi import HTTPException

from app.config import settings

_discovery_cache: dict = {}
_jwks_cache: dict = {}
_CACHE_TTL_SECONDS = 3600  # IdP metadata/keys change rarely; re-fetch hourly at most


class SsoError(Exception):
    """Any failure in the OIDC flow — always surfaced to the caller as a 400, never a 500:
    a misbehaving/misconfigured IdP or a forged callback is a client-side problem, not a bug in us."""
    pass


def _get_json(url: str) -> dict:
    try:
        resp = httpx.get(url, timeout=10)
        resp.raise_for_status()
        return resp.json()
    except httpx.HTTPError as e:
        raise SsoError(f"Could not reach identity provider ({url}): {e}")


def _discovery_document() -> dict:
    now = time.time()
    cached = _discovery_cache.get(settings.OIDC_ISSUER_URL)
    if cached and now - cached[1] < _CACHE_TTL_SECONDS:
        return cached[0]
    doc = _get_json(f"{settings.OIDC_ISSUER_URL}/.well-known/openid-configuration")
    _discovery_cache[settings.OIDC_ISSUER_URL] = (doc, now)
    return doc


def _jwks() -> dict:
    now = time.time()
    jwks_uri = _discovery_document()["jwks_uri"]
    cached = _jwks_cache.get(jwks_uri)
    if cached and now - cached[1] < _CACHE_TTL_SECONDS:
        return cached[0]
    keys = _get_json(jwks_uri)
    _jwks_cache[jwks_uri] = (keys, now)
    return keys


def build_authorize_url(state: str) -> str:
    doc = _discovery_document()
    params = {
        "response_type": "code",
        "client_id": settings.OIDC_CLIENT_ID,
        "redirect_uri": settings.OIDC_REDIRECT_URI,
        "scope": "openid email profile",
        "state": state,
    }
    return f"{doc['authorization_endpoint']}?{urlencode(params)}"


def exchange_code_for_tokens(code: str) -> dict:
    doc = _discovery_document()
    try:
        resp = httpx.post(
            doc["token_endpoint"],
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": settings.OIDC_REDIRECT_URI,
                "client_id": settings.OIDC_CLIENT_ID,
                "client_secret": settings.OIDC_CLIENT_SECRET,
            },
            timeout=10,
        )
        resp.raise_for_status()
        return resp.json()
    except httpx.HTTPError as e:
        raise SsoError(f"Token exchange with identity provider failed: {e}")


def verify_id_token(id_token: str) -> dict:
    """Verifies signature (against the IdP's published JWKS), issuer, audience,
    and expiry. Returns the decoded claims (sub, email, name, ...) on success."""
    try:
        return jose_jwt.decode(
            id_token,
            _jwks(),
            algorithms=["RS256"],
            audience=settings.OIDC_CLIENT_ID,
            issuer=settings.OIDC_ISSUER_URL,
        )
    except JWTError as e:
        raise SsoError(f"Identity provider's ID token failed verification: {e}")


def create_sso_state() -> str:
    """Signed, short-lived, single-purpose token carried through the redirect
    round-trip as the OAuth `state` param — this is what stops an attacker from
    forging a callback request (CSRF on the login flow). Reuses this app's own
    JWT_SECRET_KEY rather than requiring server-side session storage (cookies),
    consistent with the rest of this API being stateless."""
    payload = {
        "purpose": "sso_state",
        "nonce": secrets.token_urlsafe(16),
        "exp": datetime.datetime.utcnow() + datetime.timedelta(minutes=5),
    }
    return jose_jwt.encode(payload, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM)


def verify_sso_state(state: str) -> None:
    try:
        payload = jose_jwt.decode(state, settings.JWT_SECRET_KEY, algorithms=[settings.JWT_ALGORITHM])
    except JWTError:
        raise HTTPException(400, "Invalid or expired SSO login attempt — please try logging in again.")
    if payload.get("purpose") != "sso_state":
        raise HTTPException(400, "Invalid SSO state token.")
