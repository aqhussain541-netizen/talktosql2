"""
End-to-end auth security tests, using the real app via FastAPI's TestClient
(not mocks) — these guard the two vulnerabilities found and fixed during this
project's security review: signup privilege escalation, and unprotected login
brute-forcing.
"""
import random


def _unique_email():
    return f"user_{random.randint(1000000,9999999)}@test.com"


def test_first_signup_becomes_admin(client):
    # NOTE: this only holds if no user exists yet in the test DB — since conftest
    # gives each test session a fresh DB and this is typically the earliest
    # signup-related test to run, but don't rely on ordering for this one
    # specifically; it documents the *rule*, exercised directly:
    from app.models import SessionLocal, User
    db = SessionLocal()
    user_count_before = db.query(User).count()
    db.close()

    email = _unique_email()
    r = client.post("/auth/signup", json={"email": email, "name": "First", "password": "pass12345", "group": "admin"})
    assert r.status_code == 200
    expected_group = "admin" if user_count_before == 0 else "user"
    assert r.json()["user"]["group"] == expected_group


def test_second_signup_cannot_self_grant_admin(client):
    # Ensure at least one user already exists (so this signup is NOT the first)
    client.post("/auth/signup", json={"email": _unique_email(), "name": "Seed", "password": "pass12345"})

    email = _unique_email()
    r = client.post("/auth/signup", json={"email": email, "name": "Attacker", "password": "pass12345", "group": "admin"})
    assert r.status_code == 200
    # This is the actual regression guard: request asked for "admin", must NOT get it.
    assert r.json()["user"]["group"] == "user"


def test_duplicate_signup_rejected(client):
    email = _unique_email()
    client.post("/auth/signup", json={"email": email, "name": "A", "password": "pass12345"})
    r = client.post("/auth/signup", json={"email": email, "name": "A2", "password": "pass12345"})
    assert r.status_code == 400


def test_login_with_correct_password_succeeds(client):
    email = _unique_email()
    client.post("/auth/signup", json={"email": email, "name": "A", "password": "correctpass"})
    r = client.post("/auth/login", json={"email": email, "password": "correctpass"})
    assert r.status_code == 200
    assert "token" in r.json()


def test_login_with_wrong_password_fails(client):
    email = _unique_email()
    client.post("/auth/signup", json={"email": email, "name": "A", "password": "correctpass"})
    r = client.post("/auth/login", json={"email": email, "password": "wrongpass"})
    assert r.status_code == 401


def test_login_gets_rate_limited_after_repeated_attempts(client):
    """
    Regression guard for the brute-force fix: hammering /auth/login should get
    a 429 well before an attacker could realistically guess a password.
    Uses a custom client IP header (via httpx's transport) is unnecessary here —
    TestClient requests all share the same client IP, which is exactly the
    scenario being protected against.
    """
    email = _unique_email()
    client.post("/auth/signup", json={"email": email, "name": "A", "password": "correctpass"})

    statuses = []
    for _ in range(10):
        r = client.post("/auth/login", json={"email": email, "password": "wrongpass"})
        statuses.append(r.status_code)

    assert 429 in statuses, f"Expected a 429 rate-limit response somewhere in {statuses}, got none"


def test_unauthenticated_request_to_protected_endpoint_is_rejected(client):
    r = client.get("/audit-log")
    assert r.status_code in (401, 403)
