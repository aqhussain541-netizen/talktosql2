"""Input validation/sanitization on endpoints whose fields feed into SQL
construction (access_rules.py string-concatenates table/column identifiers
into raw SQL) or into the LLM prompt (the chat question)."""
import random

from conftest import create_test_user


def _unique_email():
    return f"sanitize_{random.randint(1000000, 9999999)}@test.com"


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _create_connection(organization_id=None):
    """A hardcoded connection_id=1 is fragile/order-dependent — create a real
    connection scoped to match the caller's org (None, same as admin_token/
    create_test_user's default)."""
    from app.models import SessionLocal, Connection
    db = SessionLocal()
    try:
        conn = Connection(
            name=f"sanitize_test_{random.randint(1000000, 9999999)}", db_type="sqlite",
            database="sanitize_test.db", username="", encrypted_password="",
            status="connected", organization_id=organization_id,
        )
        db.add(conn)
        db.commit()
        db.refresh(conn)
        return conn.id
    finally:
        db.close()


def test_access_rule_rejects_sql_injection_style_table_name(client, admin_token):
    conn_id = _create_connection()
    r = client.post("/access-rules", json={
        "connection_id": conn_id,
        "table_name": "users; DROP TABLE users;--",
        "rule_type": "block",
        "applies_to_group": "user",
    }, headers=_auth(admin_token))
    assert r.status_code == 422


def test_access_rule_rejects_bad_owner_column(client, admin_token):
    conn_id = _create_connection()
    r = client.post("/access-rules", json={
        "connection_id": conn_id,
        "table_name": "employees",
        "column_name": "*",
        "rule_type": "own_row",
        "owner_column": "id) OR (1=1",
        "applies_to_group": "user",
    }, headers=_auth(admin_token))
    assert r.status_code == 422


def test_access_rule_accepts_valid_identifiers(client, admin_token):
    conn_id = _create_connection()
    r = client.post("/access-rules", json={
        "connection_id": conn_id,
        "table_name": "employees",
        "column_name": "salary",
        "rule_type": "block",
        "applies_to_group": "user",
    }, headers=_auth(admin_token))
    assert r.status_code == 200, r.text


def test_identity_map_rejects_bad_match_column(client, admin_token):
    conn_id = _create_connection()
    r = client.post("/identity-map", json={
        "user_id": 1,
        "connection_id": conn_id,
        "table_name": "employees",
        "match_column": "email; --",
        "match_value": "a@b.com",
    }, headers=_auth(admin_token))
    assert r.status_code == 422


def test_chat_query_rejects_oversized_question(client):
    _, token, _ = create_test_user(name="Sanitize Test")
    conn_id = _create_connection()
    session = client.post(f"/chat/sessions?connection_id={conn_id}", headers=_auth(token))
    session_id = session.json()["id"]

    r = client.post("/chat/query", json={
        "connection_id": conn_id,
        "session_id": session_id,
        "question": "a" * 5000,
    }, headers=_auth(token))
    assert r.status_code == 422


def test_chat_query_rejects_empty_question(client):
    _, token, _ = create_test_user(name="Sanitize Test")
    conn_id = _create_connection()
    session = client.post(f"/chat/sessions?connection_id={conn_id}", headers=_auth(token))
    session_id = session.json()["id"]

    r = client.post("/chat/query", json={
        "connection_id": conn_id,
        "session_id": session_id,
        "question": "   ",
    }, headers=_auth(token))
    assert r.status_code == 422


def test_signup_rejects_short_password(client):
    # Pydantic's Field(min_length=8) rejects this before the route body even
    # runs, so this still 422s regardless of whether signup is otherwise open
    # (first account) or disabled (any account already exists) — see
    # main.py's SignupIn.
    r = client.post("/auth/signup", json={"email": _unique_email(), "name": "Short Pass", "password": "1234567"})
    assert r.status_code == 422
