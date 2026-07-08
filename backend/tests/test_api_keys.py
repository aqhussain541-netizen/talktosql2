"""API key authentication — the enterprise-integration alternative to a JWT."""
import random


def _unique_email():
    return f"apikey_{random.randint(1000000, 9999999)}@test.com"


def _signup(client):
    email = _unique_email()
    r = client.post("/auth/signup", json={"email": email, "name": "Api Key Test", "password": "pass12345"})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def test_create_and_use_api_key(client):
    token = _signup(client)
    r = client.post("/api-keys", json={"name": "integration-1"}, headers=_auth(token))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["key"].startswith("sk_live_")

    # The API key alone (no bearer token) should authenticate successfully
    r = client.get("/auth/me", headers={"X-API-Key": body["key"]})
    assert r.status_code == 200, r.text


def test_revoked_api_key_is_rejected(client):
    token = _signup(client)
    r = client.post("/api-keys", json={"name": "to-revoke"}, headers=_auth(token))
    key_id = r.json()["id"]
    raw_key = r.json()["key"]

    r = client.delete(f"/api-keys/{key_id}", headers=_auth(token))
    assert r.status_code == 200

    r = client.get("/auth/me", headers={"X-API-Key": raw_key})
    assert r.status_code == 401


def test_invalid_api_key_is_rejected(client):
    r = client.get("/auth/me", headers={"X-API-Key": "sk_live_not_a_real_key"})
    assert r.status_code == 401


def test_no_credentials_is_rejected(client):
    r = client.get("/auth/me")
    assert r.status_code == 401


def test_api_key_is_scoped_to_its_own_user(client):
    token_a = _signup(client)
    token_b = _signup(client)
    r = client.post("/api-keys", json={"name": "a-key"}, headers=_auth(token_a))
    raw_key = r.json()["key"]

    # Key belongs to user A; user B's key list must not see it
    r = client.get("/api-keys", headers=_auth(token_b))
    assert all(k["key_prefix"] != raw_key[:12] for k in r.json())
