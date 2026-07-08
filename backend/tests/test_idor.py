"""
Regression guards for IDOR (Insecure Direct Object Reference): one user must
never be able to read/modify another user's chat sessions, history, or query
feedback just by guessing/incrementing an id. Uses the real FastAPI app via
TestClient, not mocks — these are the actual authorization checks in main.py.
"""
import random


def _unique_email():
    return f"idor_{random.randint(1000000, 9999999)}@test.com"


def _signup_and_login(client):
    # Seed one throwaway signup first so THIS user is never the very-first-user
    # bootstrap admin (see test_auth_security.py) — these tests specifically
    # need a plain "user" group account.
    client.post("/auth/signup", json={"email": _unique_email(), "name": "Seed", "password": "pass12345"})
    email = _unique_email()
    r = client.post("/auth/signup", json={"email": email, "name": "IDOR Test", "password": "pass12345"})
    assert r.status_code == 200, r.text
    assert r.json()["user"]["group"] == "user"
    return r.json()["token"]


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def test_user_cannot_read_another_users_chat_history(client):
    token_a = _signup_and_login(client)
    token_b = _signup_and_login(client)

    r = client.post("/chat/sessions?connection_id=1", headers=_auth(token_a))
    assert r.status_code == 200, r.text
    session_id = r.json()["id"]

    # User B tries to read User A's session history by guessing the id
    r = client.get(f"/chat/history/{session_id}", headers=_auth(token_b))
    assert r.status_code == 404


def test_user_cannot_delete_another_users_chat_session(client):
    token_a = _signup_and_login(client)
    token_b = _signup_and_login(client)

    r = client.post("/chat/sessions?connection_id=1", headers=_auth(token_a))
    session_id = r.json()["id"]

    r = client.delete(f"/chat/sessions/{session_id}", headers=_auth(token_b))
    assert r.status_code == 404

    # Confirm it's still there for the actual owner
    r = client.get("/chat/sessions?connection_id=1", headers=_auth(token_a))
    assert any(s["id"] == session_id for s in r.json())


def test_user_cannot_list_another_users_sessions(client):
    token_a = _signup_and_login(client)
    token_b = _signup_and_login(client)

    client.post("/chat/sessions?connection_id=2", headers=_auth(token_a))
    r = client.get("/chat/sessions?connection_id=2", headers=_auth(token_b))
    assert r.status_code == 200
    assert r.json() == []  # B sees none of A's sessions


def test_regular_user_cannot_access_admin_only_endpoints(client):
    token = _signup_and_login(client)  # not the first signup in the suite run overall -> "user" group
    r = client.get("/users", headers=_auth(token))
    assert r.status_code == 403
    r = client.get("/admin/usage-stats", headers=_auth(token))
    assert r.status_code == 403
    r = client.get("/audit-log", headers=_auth(token))
    assert r.status_code == 403
