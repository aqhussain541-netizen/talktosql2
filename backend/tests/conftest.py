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


@pytest.fixture
def admin_token(client):
    """
    Signs up a fresh user and promotes them to admin directly in the DB (same
    approach as promote_admin.py) — NOT by relying on the "first signup becomes
    admin" bootstrap rule, since this fixture can run anywhere in the suite
    after other tests have already created users. get_current_user re-reads
    `group` from the DB on every request, so the already-issued token's stale
    JWT "group" claim doesn't matter — only the DB row does.
    """
    import random
    from app.models import SessionLocal, User
    email = f"admin_{random.randint(100000,999999)}@test.com"
    r = client.post("/auth/signup", json={"email": email, "name": "Test Admin", "password": "testpass123"})
    assert r.status_code == 200, r.text
    token = r.json()["token"]
    user_id = r.json()["user"]["id"]

    db = SessionLocal()
    try:
        user = db.query(User).get(user_id)
        user.group = "admin"
        db.commit()
    finally:
        db.close()

    return token
