"""
Regression guards for IDOR (Insecure Direct Object Reference): one user must
never be able to read/modify another user's chat sessions, history, or query
feedback just by guessing/incrementing an id. Uses the real FastAPI app via
TestClient, not mocks — these are the actual authorization checks in main.py.
"""
import random

from conftest import create_test_user


def _signup_and_login(client):
    """Creates a plain "user" group account (not org_admin/super_admin — these
    tests specifically need a regular, non-admin account)."""
    _, token, _ = create_test_user(name="IDOR Test")
    return token


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _create_connection(organization_id=None):
    """A hardcoded connection_id=1 is fragile/order-dependent across the
    whole test session (it may not exist, or may belong to a different org,
    depending on what ran earlier) — create a real, unrestricted connection
    directly instead, scoped to match the test users' org (None, same as
    create_test_user's default)."""
    from app.models import SessionLocal, Connection
    db = SessionLocal()
    try:
        conn = Connection(
            name=f"idor_test_{random.randint(1000000, 9999999)}", db_type="sqlite",
            database="idor_test.db", username="", encrypted_password="",
            status="connected", organization_id=organization_id,
        )
        db.add(conn)
        db.commit()
        db.refresh(conn)
        return conn.id
    finally:
        db.close()


def test_user_cannot_read_another_users_chat_history(client):
    token_a = _signup_and_login(client)
    token_b = _signup_and_login(client)
    conn_id = _create_connection()

    r = client.post(f"/chat/sessions?connection_id={conn_id}", headers=_auth(token_a))
    assert r.status_code == 200, r.text
    session_id = r.json()["id"]

    # User B tries to read User A's session history by guessing the id
    r = client.get(f"/chat/history/{session_id}", headers=_auth(token_b))
    assert r.status_code == 404


def test_user_cannot_delete_another_users_chat_session(client):
    token_a = _signup_and_login(client)
    token_b = _signup_and_login(client)
    conn_id = _create_connection()

    r = client.post(f"/chat/sessions?connection_id={conn_id}", headers=_auth(token_a))
    session_id = r.json()["id"]

    r = client.delete(f"/chat/sessions/{session_id}", headers=_auth(token_b))
    assert r.status_code == 404

    # Confirm it's still there for the actual owner
    r = client.get(f"/chat/sessions?connection_id={conn_id}", headers=_auth(token_a))
    assert any(s["id"] == session_id for s in r.json())


def test_user_cannot_list_another_users_sessions(client):
    token_a = _signup_and_login(client)
    token_b = _signup_and_login(client)
    conn_id = _create_connection()

    client.post(f"/chat/sessions?connection_id={conn_id}", headers=_auth(token_a))
    r = client.get(f"/chat/sessions?connection_id={conn_id}", headers=_auth(token_b))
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
