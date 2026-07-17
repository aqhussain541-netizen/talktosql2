"""
Shared pytest fixtures. Every test run gets a fresh, isolated SQLite DB and
fresh env vars — nothing here touches a real app_data.db or a real customer
connection. Run with: cd backend && pytest
"""
import os
import tempfile
import pytest

# Set required env vars BEFORE any app module is imported, since config.py
# reads them at import time.
from cryptography.fernet import Fernet

_tmp_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
os.environ["APP_DB_URL"] = f"sqlite:///{_tmp_db.name}"
os.environ["JWT_SECRET_KEY"] = "test-jwt-secret-not-for-production"
os.environ["ENCRYPTION_KEY"] = Fernet.generate_key().decode()
os.environ["GROQ_API_KEY"] = "test-dummy-key"
os.environ["ENV"] = "development"
os.environ["REDIS_URL"] = ""  # force in-memory rate limiter for deterministic tests


@pytest.fixture(scope="session")
def client():
    from fastapi.testclient import TestClient
    from app.main import app
    return TestClient(app)


@pytest.fixture
def db_session(client):
    """A raw SQLAlchemy session against the same test app_data.db — for tests
    that call a module function directly (e.g. metadata_store.get_schema)
    rather than going through the API. Depends on the `client` fixture (not
    used directly) purely to guarantee app.main has been imported and
    init_db() has already run — without that dependency, a test using
    db_session that happens to run before any test using `client` would hit
    "no such table" errors, since nothing would have created the tables yet."""
    from app.models import SessionLocal
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture(autouse=True)
def _reset_rate_limiters():
    """
    Runs before every single test. Without this, all tests share one
    process-wide rate-limiter counter (same as production, where that sharing
    is exactly the point) — but in a test suite that means test order start
    affecting results: a rate-limit test run earlier could cause an unrelated
    login test run later to unexpectedly get 429'd. This keeps each test's
    rate-limit state isolated, the same way a fresh DB per session isolates data.
    """
    from app.rate_limiter import rate_limiter, login_rate_limiter
    if hasattr(rate_limiter, "reset"):
        rate_limiter.reset()
    if hasattr(login_rate_limiter, "reset"):
        login_rate_limiter.reset()
    yield


def create_test_user(email=None, name="Test User", password="testpass123",
                      group="user", role="member", organization_id=None, is_active=True):
    """
    Creates a User directly via the ORM and returns (user_id, token, email).

    Public self-serve signup is disabled after the very first account (see
    main.py's /auth/signup — it now 403s for everyone except a genuinely
    empty users table), so it can no longer be used as a general-purpose
    test user factory the way it used to be. This is the replacement: same
    end result (a real row + a valid JWT), without depending on an endpoint
    that only ever succeeds once per test session.
    """
    import random
    from app.auth import hash_password, create_access_token
    from app.models import SessionLocal, User

    if email is None:
        email = f"testuser_{random.randint(1000000, 9999999)}@test.com"

    db = SessionLocal()
    try:
        user = User(
            email=email, name=name, password_hash=hash_password(password),
            group=group, role=role, organization_id=organization_id, is_active=is_active,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        user_id = user.id
    finally:
        db.close()

    token = create_access_token(user_id, group, role, organization_id)
    return user_id, token, email


@pytest.fixture
def admin_token(client):
    """org_admin, no organization (matches historical behavior of this
    fixture — tests using it don't exercise org-scoping specifically)."""
    _, token, _ = create_test_user(name="Test Admin", group="admin", role="org_admin")
    return token


@pytest.fixture
def super_admin_token(client):
    _, token, _ = create_test_user(name="Test Super Admin", group="admin", role="super_admin")
    return token


def _make_org_admin(client, org_label):
    """Creates a brand-new Organization plus an org_admin user scoped to it.
    Returns a dict {token, org_id, user_id, email} — the building block every
    cross-org isolation test needs (two calls to this = two orgs that must
    never see each other's data)."""
    import random
    from app.models import SessionLocal, Organization

    suffix = random.randint(100000, 999999)
    db = SessionLocal()
    try:
        org = Organization(name=f"Test Org {org_label} {suffix}", slug=f"test-org-{org_label.lower()}-{suffix}")
        db.add(org)
        db.commit()
        db.refresh(org)
        org_id = org.id
    finally:
        db.close()

    user_id, token, email = create_test_user(
        email=f"orgadmin_{org_label.lower()}_{suffix}@test.com", name=f"{org_label} Admin",
        group="admin", role="org_admin", organization_id=org_id,
    )
    return {"token": token, "org_id": org_id, "user_id": user_id, "email": email}


@pytest.fixture
def org_admin_a(client):
    """org_admin for organization A — pair with org_admin_b in cross-org tests."""
    return _make_org_admin(client, "A")


@pytest.fixture
def org_admin_b(client):
    """org_admin for organization B — a second, independent organization from org_admin_a."""
    return _make_org_admin(client, "B")


# Backward/alternate name matching the multi-org retrofit plan's wording.
@pytest.fixture
def second_org_admin_token(org_admin_b):
    return org_admin_b["token"]
