import time
import random
import threading
from collections import defaultdict, deque
from app.config import settings


class RateLimitExceeded(Exception):
    def __init__(self, message: str, retry_after_seconds: int):
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


class InMemoryMultiWindowLimiter:
    """
    Per-key sliding-window rate limiter checked against one or more
    (window_seconds, max_count) rules simultaneously, e.g. [(60, 10), (86400, 300)]
    = "max 10 per minute AND max 300 per day".

    LIMITATION: in-process memory. Resets on restart and does NOT sync across
    multiple uvicorn workers/instances — each process keeps its own counters,
    which effectively multiplies your configured limit by however many workers
    you run. Fine for a single-process deployment. Set REDIS_URL in .env once
    you scale past one worker and this automatically switches to the Redis
    implementation below instead — no code change needed.
    """

    # How often (in check() calls) to sweep for fully-expired keys. Not every
    # call, to keep the common case cheap — see _prune_stale_keys.
    _PRUNE_EVERY_N_CHECKS = 500

    def __init__(self, windows: list[tuple[int, int]], label: str):
        self.windows = windows
        self.label = label
        self._lock = threading.Lock()
        self._hits: dict[str, dict[int, deque]] = defaultdict(lambda: defaultdict(deque))
        self._check_count = 0

    def check(self, key):
        now = time.time()
        with self._lock:
            for window_seconds, max_count in self.windows:
                q = self._hits[key][window_seconds]
                while q and now - q[0] > window_seconds:
                    q.popleft()
                if len(q) >= max_count:
                    retry_after = int(window_seconds - (now - q[0])) + 1
                    raise RateLimitExceeded(
                        f"{self.label}: max {max_count} per {window_seconds}s. Try again in {retry_after}s.",
                        retry_after,
                    )
            for window_seconds, _ in self.windows:
                self._hits[key][window_seconds].append(now)

            self._check_count += 1
            if self._check_count % self._PRUNE_EVERY_N_CHECKS == 0:
                self._prune_stale_keys(now)

    def _prune_stale_keys(self, now):
        """
        Evicts per-key entries whose every window has fully aged out. Without
        this, `_hits` grows by one permanent dict entry per distinct key
        (e.g. every IP that ever hit /auth/login, including one-off
        scanners/bots that never come back) on a long-running single-process
        deployment (the documented --workers 1 / no-Redis fallback path) —
        a slow, unbounded memory leak. Must be called with `_lock` already
        held; runs only every _PRUNE_EVERY_N_CHECKS calls to keep the common
        case (an active key well within its window) cheap.
        """
        stale_keys = [
            key for key, per_window in self._hits.items()
            if all(not q or now - q[-1] > window_seconds for window_seconds, q in per_window.items())
        ]
        for key in stale_keys:
            del self._hits[key]

    def reset(self):
        """Test-only helper: clears all tracked hits. Not used by the running
        app itself — just here so the test suite can isolate rate-limit state
        between tests instead of every test sharing one process-wide counter."""
        with self._lock:
            self._hits.clear()
            self._check_count = 0


class RedisMultiWindowLimiter:
    """
    Same interface/semantics as InMemoryMultiWindowLimiter, but backed by Redis
    sorted sets so the limit is correctly shared across every uvicorn worker and
    every app instance — this is what makes it safe to run `--workers 4` or
    multiple servers behind a load balancer. Each window gets its own sorted set
    key (member = a unique per-hit token, score = timestamp); old entries are
    trimmed on each check via ZREMRANGEBYSCORE.

    Not perfectly atomic across the multi-window check-then-record sequence (a
    tiny race is possible under very high concurrency), which is an acceptable
    trade-off for a rate limiter — worst case is a handful of extra requests
    slip through right at the boundary, not a correctness/security failure.
    """

    def __init__(self, redis_client, windows: list[tuple[int, int]], label: str, key_prefix: str):
        self.redis = redis_client
        self.windows = windows
        self.label = label
        self.key_prefix = key_prefix

    def _redis_key(self, key, window_seconds: int) -> str:
        return f"ratelimit:{self.key_prefix}:w{window_seconds}:{key}"

    def check(self, key):
        now = time.time()
        for window_seconds, max_count in self.windows:
            rkey = self._redis_key(key, window_seconds)
            self.redis.zremrangebyscore(rkey, 0, now - window_seconds)
            count = self.redis.zcard(rkey)
            if count >= max_count:
                oldest = self.redis.zrange(rkey, 0, 0, withscores=True)
                oldest_ts = oldest[0][1] if oldest else now
                retry_after = int(window_seconds - (now - oldest_ts)) + 1
                raise RateLimitExceeded(
                    f"{self.label}: max {max_count} per {window_seconds}s. Try again in {retry_after}s.",
                    retry_after,
                )
        for window_seconds, _ in self.windows:
            rkey = self._redis_key(key, window_seconds)
            member = f"{now}-{random.random()}"  # unique per hit so ZADD never collides/overwrites
            self.redis.zadd(rkey, {member: now})
            self.redis.expire(rkey, window_seconds + 5)


def _make_limiter(windows: list[tuple[int, int]], label: str, key_prefix: str):
    """Redis if REDIS_URL is configured (multi-worker-safe), else in-memory (single-process only)."""
    if settings.REDIS_URL:
        import redis
        client = redis.from_url(settings.REDIS_URL, decode_responses=True)
        client.ping()  # fail fast at startup if Redis is misconfigured, not on the first request
        return RedisMultiWindowLimiter(client, windows, label, key_prefix)
    return InMemoryMultiWindowLimiter(windows, label)


# Per-user limits on /chat/query — protects LLM cost and the customer's DB.
rate_limiter = _make_limiter(
    windows=[(60, settings.RATE_LIMIT_PER_MINUTE), (86400, settings.RATE_LIMIT_PER_DAY)],
    label="Query rate limit",
    key_prefix="query",
)

# Stricter, IP-keyed limits on /auth/login and /auth/signup — brute-force /
# credential-stuffing protection.
login_rate_limiter = _make_limiter(
    windows=[(60, settings.LOGIN_RATE_LIMIT_PER_MINUTE), (3600, settings.LOGIN_RATE_LIMIT_PER_HOUR)],
    label="Login rate limit",
    key_prefix="login",
)
