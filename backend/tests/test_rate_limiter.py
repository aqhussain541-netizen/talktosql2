"""Tests for app/rate_limiter.py — in-memory implementation (the Redis path is
covered separately/manually with fakeredis since it needs a running/fake Redis)."""
import pytest
from app.rate_limiter import InMemoryMultiWindowLimiter, RateLimitExceeded


def test_allows_requests_under_the_limit():
    limiter = InMemoryMultiWindowLimiter(windows=[(60, 3)], label="test")
    limiter.check("user1")
    limiter.check("user1")
    limiter.check("user1")  # 3rd request, still within limit of 3


def test_blocks_requests_over_the_limit():
    limiter = InMemoryMultiWindowLimiter(windows=[(60, 3)], label="test")
    for _ in range(3):
        limiter.check("user1")
    with pytest.raises(RateLimitExceeded):
        limiter.check("user1")  # 4th request should be blocked


def test_different_keys_have_independent_limits():
    limiter = InMemoryMultiWindowLimiter(windows=[(60, 2)], label="test")
    limiter.check("user1")
    limiter.check("user1")
    # user2 should NOT be affected by user1 having hit their limit
    limiter.check("user2")
    limiter.check("user2")


def test_multiple_windows_enforced_simultaneously():
    # max 2 per minute AND max 3 per day — the tighter one should bind first
    limiter = InMemoryMultiWindowLimiter(windows=[(60, 2), (86400, 3)], label="test")
    limiter.check("user1")
    limiter.check("user1")
    with pytest.raises(RateLimitExceeded):
        limiter.check("user1")  # blocked by the per-minute window, not the daily one
