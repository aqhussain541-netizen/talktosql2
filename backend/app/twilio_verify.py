"""
Twilio request-signature verification for the /whatsapp webhook.

Twilio signs every webhook request with HMAC-SHA1 over (exact URL + sorted POST
params), keyed by the account's AuthToken, and sends it as X-Twilio-Signature.
Verifying it is the ONLY thing that proves a POST to /whatsapp actually came
from Twilio — without it, /whatsapp is a public, unauthenticated endpoint that
runs SQL against a customer database for anyone who finds the URL.

Implemented directly (no `twilio` SDK dependency) — the algorithm is small and
stable, and it keeps the deploy image lean.
"""
import base64
import hashlib
import hmac


def compute_signature(auth_token: str, url: str, params: dict) -> str:
    """Twilio's scheme: the full request URL (incl. any query string) followed
    by each POST param appended as key+value in alphabetical key order, HMAC-
    SHA1'd with the auth token, base64-encoded."""
    data = url
    for key in sorted(params.keys()):
        data += key + str(params[key])
    digest = hmac.new(auth_token.encode("utf-8"), data.encode("utf-8"), hashlib.sha1).digest()
    return base64.b64encode(digest).decode("utf-8")


def verify_signature(auth_token: str, signature: str, url: str, params: dict) -> bool:
    """Constant-time check of an X-Twilio-Signature header. Returns False on any
    missing input rather than raising, so callers fail closed."""
    if not auth_token or not signature:
        return False
    expected = compute_signature(auth_token, url, params)
    return hmac.compare_digest(expected, signature)


def reconstruct_url(request) -> str:
    """Rebuild the public URL Twilio signed. Honors X-Forwarded-Proto/Host so it
    still matches behind a TLS-terminating proxy (Render/Railway/nginx), where
    request.url.scheme would otherwise be plain http."""
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    url = f"{proto}://{host}{request.url.path}"
    if request.url.query:
        url += f"?{request.url.query}"
    return url
