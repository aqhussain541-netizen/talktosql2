"""
SSO (OIDC) tests. There's no live IdP to test against in this environment, so
every test that would otherwise need one mocks out `sso.exchange_code_for_tokens`
and `sso.verify_id_token` — those two functions are the ONLY place this app
talks to a real identity provider over the network. Everything else (state
signing, the one-time code hand-off, user provisioning/linking, disabled-user
enforcement) is this app's own logic and is tested for real.
"""
import random
import pytest
from urllib.parse import urlparse, parse_qs

from app.config import settings
from app import sso
from app.sso_code_store import sso_code_store, InMemoryCodeStore


def _unique_email():
    return f"sso_{random.randint(1000000, 9999999)}@test.com"


@pytest.fixture
def sso_enabled(monkeypatch):
    """Turns SSO on for the duration of one test without touching the real .env."""
    monkeypatch.setattr(settings, "SSO_ENABLED", True)
    monkeypatch.setattr(settings, "OIDC_ISSUER_URL", "https://fake-idp.example.com")
    monkeypatch.setattr(settings, "OIDC_CLIENT_ID", "test-client-id")
    monkeypatch.setattr(settings, "OIDC_CLIENT_SECRET", "test-client-secret")
    monkeypatch.setattr(settings, "OIDC_REDIRECT_URI", "http://localhost:8000/auth/sso/callback")
    monkeypatch.setattr(settings, "OIDC_PROVIDER_NAME", "test-idp")
    yield


def _mock_idp(monkeypatch, *, sub, email, name="Test User"):
    monkeypatch.setattr(sso, "exchange_code_for_tokens", lambda code: {"id_token": "fake-id-token"})
    monkeypatch.setattr(sso, "verify_id_token", lambda token: {"sub": sub, "email": email, "name": name})


# ---------- SSO disabled by default ----------

def test_sso_disabled_by_default(client):
    r = client.get("/auth/config")
    assert r.status_code == 200
    assert r.json() == {"sso_enabled": False, "saml_enabled": False, "voice_input_enabled": True}


def test_sso_login_404_when_disabled(client):
    r = client.get("/auth/sso/login", follow_redirects=False)
    assert r.status_code == 404


def test_sso_callback_404_when_disabled(client):
    r = client.get("/auth/sso/callback?code=x&state=y", follow_redirects=False)
    assert r.status_code == 404


# ---------- State signing ----------

def test_sso_state_roundtrip():
    state = sso.create_sso_state()
    sso.verify_sso_state(state)  # must not raise


def test_sso_state_rejects_garbage():
    from fastapi import HTTPException
    with pytest.raises(HTTPException):
        sso.verify_sso_state("not-a-real-token")


def test_sso_state_rejects_wrong_purpose():
    import datetime
    from jose import jwt as jose_jwt
    from fastapi import HTTPException
    bad = jose_jwt.encode(
        {"purpose": "something_else", "exp": datetime.datetime.utcnow() + datetime.timedelta(minutes=5)},
        settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM,
    )
    with pytest.raises(HTTPException):
        sso.verify_sso_state(bad)


# ---------- One-time code store ----------

def test_code_store_consume_once():
    store = InMemoryCodeStore()
    code = store.create(user_id=42)
    assert store.consume(code) == 42
    assert store.consume(code) is None  # second consume fails


def test_code_store_unknown_code():
    store = InMemoryCodeStore()
    assert store.consume("never-issued") is None


# ---------- Full login flow (config + auth endpoints), IdP calls mocked ----------

def test_sso_login_redirects_with_state(client, sso_enabled, monkeypatch):
    monkeypatch.setattr(sso, "build_authorize_url", lambda state: f"https://fake-idp.example.com/authorize?state={state}")
    r = client.get("/auth/sso/login", follow_redirects=False)
    assert r.status_code in (302, 307)
    assert "state=" in r.headers["location"]


def test_sso_callback_provisions_new_user_as_non_admin(client, sso_enabled, monkeypatch):
    # Seed one throwaway signup first so the SSO-provisioned user below is
    # never the very-first-user bootstrap case (see test_auth_security.py) —
    # this test is specifically about the ordinary (non-first-user) path.
    client.post("/auth/signup", json={"email": _unique_email(), "name": "Seed", "password": "pass12345"})
    email = _unique_email()
    _mock_idp(monkeypatch, sub=f"idp-sub-{email}", email=email)
    state = sso.create_sso_state()

    r = client.get(f"/auth/sso/callback?code=fake-code&state={state}", follow_redirects=False)
    assert r.status_code in (302, 307)
    location = r.headers["location"]
    assert location.startswith("http://localhost:5173")
    login_code = parse_qs(urlparse(location).query)["sso_code"][0]

    exchange = client.post("/auth/sso/exchange", json={"code": login_code})
    assert exchange.status_code == 200, exchange.text
    body = exchange.json()
    assert body["user"]["email"] == email
    assert body["user"]["group"] == "user"

    # The one-time code is single-use.
    replay = client.post("/auth/sso/exchange", json={"code": login_code})
    assert replay.status_code == 400


def test_sso_callback_links_existing_account_by_email(client, sso_enabled, monkeypatch):
    email = _unique_email()
    signup = client.post("/auth/signup", json={"email": email, "name": "Existing User", "password": "pass12345"})
    assert signup.status_code == 200
    existing_user_id = signup.json()["user"]["id"]

    _mock_idp(monkeypatch, sub=f"idp-sub-link-{email}", email=email)
    state = sso.create_sso_state()
    r = client.get(f"/auth/sso/callback?code=fake-code&state={state}", follow_redirects=False)
    login_code = parse_qs(urlparse(r.headers["location"]).query)["sso_code"][0]

    exchange = client.post("/auth/sso/exchange", json={"code": login_code})
    assert exchange.status_code == 200
    assert exchange.json()["user"]["id"] == existing_user_id  # linked, not duplicated


def test_sso_callback_rejects_disabled_account(client, sso_enabled, monkeypatch, admin_token):
    email = _unique_email()
    signup = client.post("/auth/signup", json={"email": email, "name": "Disabled User", "password": "pass12345"})
    user_id = signup.json()["user"]["id"]
    client.patch(f"/users/{user_id}/status", json={"is_active": False},
                 headers={"Authorization": f"Bearer {admin_token}"})

    _mock_idp(monkeypatch, sub=f"idp-sub-disabled-{email}", email=email)
    state = sso.create_sso_state()
    r = client.get(f"/auth/sso/callback?code=fake-code&state={state}", follow_redirects=False)
    assert r.status_code == 403


def test_sso_callback_rejects_invalid_state(client, sso_enabled, monkeypatch):
    _mock_idp(monkeypatch, sub="whatever", email=_unique_email())
    r = client.get("/auth/sso/callback?code=fake-code&state=garbage", follow_redirects=False)
    assert r.status_code == 400


def test_sso_exchange_rejects_unknown_code(client, sso_enabled):
    r = client.post("/auth/sso/exchange", json={"code": "never-issued"})
    assert r.status_code == 400
