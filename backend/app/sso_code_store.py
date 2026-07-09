"""
One-time login codes for the SSO callback -> frontend hand-off.

Why this exists: after the IdP redirects back to /auth/sso/callback, that
response has to redirect the BROWSER to the frontend (it's a top-level
navigation, not an API call the frontend controls) — but a real session JWT
should never appear in a URL (browser history, referrer headers, server access
logs all see it). So the callback mints a short-lived, single-use random code,
redirects the browser to the frontend with just that code, and the frontend
immediately POSTs it to /auth/sso/exchange to get the actual JWT back over a
normal API response body.

Same Redis-if-configured/in-memory-otherwise pattern as app/rate_limiter.py,
for the same reason: a single in-memory dict doesn't work correctly across
multiple uvicorn worker processes (the callback and the exchange call could
easily land on two different workers).
"""
import time
import secrets
import threading
from app.config import settings

_TTL_SECONDS = 60  # plenty of time for an immediate redirect + one POST; not a session lifetime


class InMemoryCodeStore:
    def __init__(self):
        self._codes: dict[str, tuple[int, float]] = {}
        self._lock = threading.Lock()

    def create(self, user_id: int) -> str:
        code = secrets.token_urlsafe(32)
        with self._lock:
            self._codes[code] = (user_id, time.time() + _TTL_SECONDS)
        return code

    def consume(self, code: str) -> int | None:
        """Returns the user_id and deletes the code, or None if invalid/expired/already used."""
        with self._lock:
            entry = self._codes.pop(code, None)
        if not entry:
            return None
        user_id, expires_at = entry
        if time.time() > expires_at:
            return None
        return user_id


class RedisCodeStore:
    def __init__(self, redis_client):
        self.redis = redis_client

    def _key(self, code: str) -> str:
        return f"sso_login_code:{code}"

    def create(self, user_id: int) -> str:
        code = secrets.token_urlsafe(32)
        self.redis.setex(self._key(code), _TTL_SECONDS, str(user_id))
        return code

    def consume(self, code: str) -> int | None:
        key = self._key(code)
        # GETDEL would be one round trip (Redis 6.2+); GET+DELETE is simpler
        # and portable, and the tiny race (two concurrent consumes) just means
        # both would need to see a value before either deletes — astronomically
        # unlikely for a random 32-byte one-time code nobody else could guess.
        value = self.redis.get(key)
        if value is None:
            return None
        self.redis.delete(key)
        return int(value)


def _make_store():
    if settings.REDIS_URL:
        import redis
        client = redis.from_url(settings.REDIS_URL, decode_responses=True)
        client.ping()
        return RedisCodeStore(client)
    return InMemoryCodeStore()


sso_code_store = _make_store()
