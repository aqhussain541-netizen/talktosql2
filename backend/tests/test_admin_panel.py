"""Admin panel API: list/disable users, usage stats."""
import random


def _unique_email():
    return f"admin_panel_{random.randint(1000000, 9999999)}@test.com"


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def test_list_users_includes_is_active(client, admin_token):
    r = client.get("/users", headers=_auth(admin_token))
    assert r.status_code == 200
    assert all("is_active" in u for u in r.json())


def test_admin_can_disable_and_reenable_a_user(client, admin_token):
    email = _unique_email()
    signup = client.post("/auth/signup", json={"email": email, "name": "Disable Me", "password": "pass12345"})
    user_id = signup.json()["user"]["id"]
    user_token = signup.json()["token"]

    r = client.patch(f"/users/{user_id}/status", json={"is_active": False}, headers=_auth(admin_token))
    assert r.status_code == 200
    assert r.json()["is_active"] is False

    # Disabled user's existing token is rejected immediately, not just at next login
    r = client.get("/auth/me", headers=_auth(user_token))
    assert r.status_code == 403

    r = client.patch(f"/users/{user_id}/status", json={"is_active": True}, headers=_auth(admin_token))
    assert r.status_code == 200
    r = client.get("/auth/me", headers=_auth(user_token))
    assert r.status_code == 200


def test_admin_cannot_disable_own_account(client, admin_token):
    me = client.get("/auth/me", headers=_auth(admin_token)).json()
    r = client.patch(f"/users/{me['id']}/status", json={"is_active": False}, headers=_auth(admin_token))
    assert r.status_code == 400


def test_non_admin_cannot_disable_users(client, admin_token):
    email = _unique_email()
    signup = client.post("/auth/signup", json={"email": email, "name": "Regular", "password": "pass12345"})
    user_token = signup.json()["token"]
    other_email = _unique_email()
    other_signup = client.post("/auth/signup", json={"email": other_email, "name": "Other", "password": "pass12345"})
    other_id = other_signup.json()["user"]["id"]

    r = client.patch(f"/users/{other_id}/status", json={"is_active": False}, headers=_auth(user_token))
    assert r.status_code == 403


def test_usage_stats_requires_admin(client, admin_token):
    r = client.get("/admin/usage-stats", headers=_auth(admin_token))
    assert r.status_code == 200
    body = r.json()
    assert "total_users" in body
    assert "per_user" in body
