"""Admin panel API: list/disable users, usage stats."""
import random
import datetime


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
    assert "pagination" in body
    assert body["pagination"]["page"] == 1


def test_usage_stats_pagination(client, admin_token):
    from app.models import SessionLocal, QueryLog

    # A distinct user_id per QueryLog row is enough to produce distinct
    # per_user groups — the user need not exist in the users table for
    # this grouping/pagination behavior (per_user["email"] is just None then).
    db = SessionLocal()
    try:
        base_id = random.randint(2000000, 2999999)
        for i in range(5):
            db.add(QueryLog(user_id=base_id + i, question="q", generated_sql="SELECT 1", status="ok"))
        db.commit()
    finally:
        db.close()

    r = client.get("/admin/usage-stats?page=1&page_size=2", headers=_auth(admin_token))
    assert r.status_code == 200
    body = r.json()
    assert len(body["per_user"]) == 2
    assert body["pagination"] == {
        "page": 1,
        "page_size": 2,
        "total_items": body["pagination"]["total_items"],
        "total_pages": body["pagination"]["total_pages"],
    }
    assert body["pagination"]["total_items"] >= 5
    assert body["pagination"]["total_pages"] >= 3

    r2 = client.get("/admin/usage-stats?page=2&page_size=2", headers=_auth(admin_token))
    assert r2.status_code == 200
    page1_ids = {u["user_id"] for u in body["per_user"]}
    page2_ids = {u["user_id"] for u in r2.json()["per_user"]}
    assert page1_ids.isdisjoint(page2_ids)


def test_usage_stats_rejects_invalid_pagination(client, admin_token):
    assert client.get("/admin/usage-stats?page=0", headers=_auth(admin_token)).status_code == 422
    assert client.get("/admin/usage-stats?page_size=0", headers=_auth(admin_token)).status_code == 422
    assert client.get("/admin/usage-stats?page_size=1000", headers=_auth(admin_token)).status_code == 422


def test_usage_stats_date_range_filter(client, admin_token):
    from app.models import SessionLocal, QueryLog

    db = SessionLocal()
    try:
        old_user_id = random.randint(3000000, 3999999)
        recent_user_id = random.randint(4000000, 4999999)
        old_log = QueryLog(
            user_id=old_user_id, question="old", generated_sql="SELECT 1", status="ok",
            created_at=datetime.datetime(2020, 1, 1),
        )
        recent_log = QueryLog(
            user_id=recent_user_id, question="recent", generated_sql="SELECT 1", status="ok",
            created_at=datetime.datetime.utcnow(),
        )
        db.add(old_log)
        db.add(recent_log)
        db.commit()
    finally:
        db.close()

    r = client.get("/admin/usage-stats?start_date=2020-01-01&end_date=2020-01-02&page_size=500", headers=_auth(admin_token))
    assert r.status_code == 200
    body = r.json()
    user_ids = {u["user_id"] for u in body["per_user"]}
    assert old_user_id in user_ids
    assert recent_user_id not in user_ids


def test_usage_stats_rejects_invalid_date(client, admin_token):
    r = client.get("/admin/usage-stats?start_date=not-a-date", headers=_auth(admin_token))
    assert r.status_code == 422
