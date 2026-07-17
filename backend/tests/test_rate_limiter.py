"""Tests for app/rate_limiter.py — in-memory implementation (the Redis path is
covered separately/manually with fakeredis since it needs a running/fake Redis)."""
import time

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


def test_prune_evicts_keys_whose_window_has_fully_expired():
    """
    Regression test for a memory leak: _hits used to grow by one permanent
    dict entry per distinct key forever (e.g. one entry per IP that ever hit
    /auth/login on a long-running single-process/no-Redis deployment), even
    for a key that's never checked again. _prune_stale_keys must remove an
    entry once its single window has aged out completely.
    """
    limiter = InMemoryMultiWindowLimiter(windows=[(60, 5)], label="test")
    limiter.check("one-off-scanner-ip")
    assert "one-off-scanner-ip" in limiter._hits

    # Simulate real time passing well past the window, then force a prune
    # (normally triggered periodically inside check() for OTHER keys).
    far_future = time.time() + 120
    limiter._prune_stale_keys(far_future)

    assert "one-off-scanner-ip" not in limiter._hits


def test_prune_does_not_evict_a_key_still_within_its_window():
    limiter = InMemoryMultiWindowLimiter(windows=[(60, 5)], label="test")
    limiter.check("active-user")

    limiter._prune_stale_keys(time.time())

    assert "active-user" in limiter._hits


def test_prune_runs_automatically_after_enough_checks():
    limiter = InMemoryMultiWindowLimiter(windows=[(60, 100000)], label="test")
    limiter.check("stale-key")
    # Force this key's window to look expired, then drive enough other
    # checks to trigger the periodic sweep.
    limiter._hits["stale-key"][60][-1] -= 120
    for i in range(InMemoryMultiWindowLimiter._PRUNE_EVERY_N_CHECKS):
        limiter.check(f"other-key-{i}")

    assert "stale-key" not in limiter._hits
