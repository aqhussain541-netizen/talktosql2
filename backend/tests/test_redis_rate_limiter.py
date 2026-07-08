"""
Tests for RedisMultiWindowLimiter (app/rate_limiter.py) — the multi-worker-safe
path used when REDIS_URL is configured. Uses fakeredis so this runs without a
real Redis server, same semantics as InMemoryMultiWindowLimiter's tests.
"""
import pytest
import fakeredis
from app.rate_limiter import RedisMultiWindowLimiter, RateLimitExceeded


@pytest.fixture
def redis_client():
    return fakeredis.FakeStrictRedis(decode_responses=True)


def test_allows_requests_under_the_limit(redis_client):
    limiter = RedisMultiWindowLimiter(redis_client, windows=[(60, 3)], label="test", key_prefix="t1")
    limiter.check("user1")
    limiter.check("user1")
    limiter.check("user1")


def test_blocks_requests_over_the_limit(redis_client):
    limiter = RedisMultiWindowLimiter(redis_client, windows=[(60, 3)], label="test", key_prefix="t2")
    for _ in range(3):
        limiter.check("user1")
    with pytest.raises(RateLimitExceeded):
        limiter.check("user1")


def test_different_keys_have_independent_limits(redis_client):
    limiter = RedisMultiWindowLimiter(redis_client, windows=[(60, 2)], label="test", key_prefix="t3")
    limiter.check("user1")
    limiter.check("user1")
    limiter.check("user2")
    limiter.check("user2")


def test_different_key_prefixes_are_isolated(redis_client):
    """Query rate limiter and login rate limiter must not share counters even
    for the same key value (e.g. same user id used as both a query key and,
    hypothetically, a differently-scoped key elsewhere)."""
    limiter_a = RedisMultiWindowLimiter(redis_client, windows=[(60, 1)], label="a", key_prefix="scope-a")
    limiter_b = RedisMultiWindowLimiter(redis_client, windows=[(60, 1)], label="b", key_prefix="scope-b")
    limiter_a.check("shared-key")
    limiter_b.check("shared-key")  # must NOT raise — different key_prefix
