"""
End-to-end auth security tests, using the real app via FastAPI's TestClient
(not mocks) — these guard several vulnerabilities found and fixed during
this project's security review: signup privilege escalation, unprotected
login brute-forcing, and (after the multi-org retrofit) public signup being
usable for anything beyond bootstrapping the very first account.
"""
import random

from conftest import create_test_user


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
    if user_count_before == 0:
        assert r.status_code == 200
        assert r.json()["user"]["group"] == "admin"
        assert r.json()["user"]["role"] == "super_admin"
    else:
        # Signup is disabled once ANY account exists — see
        # test_signup_disabled_after_first_account below for the dedicated
        # regression guard; this branch just keeps this test meaningful
        # regardless of suite ordering.
        assert r.status_code == 403


def test_signup_available_flag_matches_whether_signup_would_actually_succeed(client):
    """
    /auth/config's signup_available lets the frontend show/hide the "Sign
    up" link — it must always mirror /auth/signup's own is_first_user gate,
    never drift from it (a stale "available" flag would show a link that
    then 403s; a stale "unavailable" flag would hide the one legitimate use
    case, bootstrapping a fresh deployment's first account).
    """
    from app.models import SessionLocal, User
    db = SessionLocal()
    try:
        user_exists_already = db.query(User).count() > 0
    finally:
        db.close()

    config = client.get("/auth/config").json()
    assert config["signup_available"] is (not user_exists_already)

    if not user_exists_already:
        r = client.post("/auth/signup", json={"email": _unique_email(), "name": "First", "password": "pass12345"})
        assert r.status_code == 200
        assert client.get("/auth/config").json()["signup_available"] is False


def test_signup_disabled_after_first_account(client):
    """
    Public self-serve signup only ever bootstraps the very first account —
    every signup attempt after that must be rejected outright (403), not
    silently downgraded to a "user" account. Real accounts are created by an
    org_admin (POST /users) or super_admin (POST /organizations/{id}/admin)
    instead, scoped to the right org from the start.
    """
    create_test_user()  # guarantees at least one user already exists

    email = _unique_email()
    r = client.post("/auth/signup", json={"email": email, "name": "Attacker", "password": "pass12345", "group": "admin"})
    assert r.status_code == 403
    from app.models import SessionLocal, User
    db = SessionLocal()
    try:
        assert db.query(User).filter(User.email == email).first() is None
    finally:
        db.close()


def test_duplicate_signup_rejected(client):
    """Duplicate-email is checked before the "signup is disabled" gate, so
    it still correctly reports 400 (not 403) even once signup is otherwise
    closed — see main.py's /auth/signup ordering."""
    _, _, email = create_test_user()
    r = client.post("/auth/signup", json={"email": email, "name": "A2", "password": "pass12345"})
    assert r.status_code == 400


def test_login_with_correct_password_succeeds(client):
    _, _, email = create_test_user(password="correctpass")
    r = client.post("/auth/login", json={"email": email, "password": "correctpass"})
    assert r.status_code == 200
    assert "token" in r.json()


def test_login_with_wrong_password_fails(client):
    _, _, email = create_test_user(password="correctpass")
    r = client.post("/auth/login", json={"email": email, "password": "wrongpass"})
    assert r.status_code == 401


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def test_change_password_with_correct_current_password_succeeds(client):
    _, token, email = create_test_user(password="oldpass123")
    r = client.post("/auth/change-password", json={
        "current_password": "oldpass123", "new_password": "newpass456",
    }, headers=_auth(token))
    assert r.status_code == 200, r.text

    r2 = client.post("/auth/login", json={"email": email, "password": "newpass456"})
    assert r2.status_code == 200
    r3 = client.post("/auth/login", json={"email": email, "password": "oldpass123"})
    assert r3.status_code == 401


def test_change_password_with_wrong_current_password_rejected(client):
    _, token, email = create_test_user(password="oldpass123")
    r = client.post("/auth/change-password", json={
        "current_password": "wrongpass", "new_password": "newpass456",
    }, headers=_auth(token))
    assert r.status_code == 401

    r2 = client.post("/auth/login", json={"email": email, "password": "oldpass123"})
    assert r2.status_code == 200


def test_change_password_too_short_rejected(client):
    _, token, _ = create_test_user(password="oldpass123")
    r = client.post("/auth/change-password", json={
        "current_password": "oldpass123", "new_password": "short",
    }, headers=_auth(token))
    assert r.status_code == 422


def test_change_password_requires_auth(client):
    r = client.post("/auth/change-password", json={
        "current_password": "oldpass123", "new_password": "newpass456",
    })
    assert r.status_code == 401


def test_login_gets_rate_limited_after_repeated_attempts(client):
    """
    Regression guard for the brute-force fix: hammering /auth/login should get
    a 429 well before an attacker could realistically guess a password.
    Uses a custom client IP header (via httpx's transport) is unnecessary here —
    TestClient requests all share the same client IP, which is exactly the
    scenario being protected against.
    """
    _, _, email = create_test_user(password="correctpass")

    statuses = []
    for _ in range(10):
        r = client.post("/auth/login", json={"email": email, "password": "wrongpass"})
        statuses.append(r.status_code)

    assert 429 in statuses, f"Expected a 429 rate-limit response somewhere in {statuses}, got none"


def test_unauthenticated_request_to_protected_endpoint_is_rejected(client):
    r = client.get("/audit-log")
    assert r.status_code in (401, 403)
