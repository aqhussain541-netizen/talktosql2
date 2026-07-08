"""Input validation/sanitization on endpoints whose fields feed into SQL
construction (access_rules.py string-concatenates table/column identifiers
into raw SQL) or into the LLM prompt (the chat question)."""
import random


def _unique_email():
    return f"sanitize_{random.randint(1000000, 9999999)}@test.com"


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def test_access_rule_rejects_sql_injection_style_table_name(client, admin_token):
    r = client.post("/access-rules", json={
        "connection_id": 1,
        "table_name": "users; DROP TABLE users;--",
        "rule_type": "block",
        "applies_to_group": "user",
    }, headers=_auth(admin_token))
    assert r.status_code == 422


def test_access_rule_rejects_bad_owner_column(client, admin_token):
    r = client.post("/access-rules", json={
        "connection_id": 1,
        "table_name": "employees",
        "column_name": "*",
        "rule_type": "own_row",
        "owner_column": "id) OR (1=1",
        "applies_to_group": "user",
    }, headers=_auth(admin_token))
    assert r.status_code == 422


def test_access_rule_accepts_valid_identifiers(client, admin_token):
    r = client.post("/access-rules", json={
        "connection_id": 1,
        "table_name": "employees",
        "column_name": "salary",
        "rule_type": "block",
        "applies_to_group": "user",
    }, headers=_auth(admin_token))
    assert r.status_code == 200, r.text


def test_identity_map_rejects_bad_match_column(client, admin_token):
    r = client.post("/identity-map", json={
        "user_id": 1,
        "connection_id": 1,
        "table_name": "employees",
        "match_column": "email; --",
        "match_value": "a@b.com",
    }, headers=_auth(admin_token))
    assert r.status_code == 422


def test_chat_query_rejects_oversized_question(client):
    email = _unique_email()
    signup = client.post("/auth/signup", json={"email": email, "name": "Sanitize Test", "password": "pass12345"})
    token = signup.json()["token"]
    session = client.post("/chat/sessions?connection_id=1", headers=_auth(token))
    session_id = session.json()["id"]

    r = client.post("/chat/query", json={
        "connection_id": 1,
        "session_id": session_id,
        "question": "a" * 5000,
    }, headers=_auth(token))
    assert r.status_code == 422


def test_chat_query_rejects_empty_question(client):
    email = _unique_email()
    signup = client.post("/auth/signup", json={"email": email, "name": "Sanitize Test", "password": "pass12345"})
    token = signup.json()["token"]
    session = client.post("/chat/sessions?connection_id=1", headers=_auth(token))
    session_id = session.json()["id"]

    r = client.post("/chat/query", json={
        "connection_id": 1,
        "session_id": session_id,
        "question": "   ",
    }, headers=_auth(token))
    assert r.status_code == 422


def test_signup_rejects_short_password(client):
    r = client.post("/auth/signup", json={"email": _unique_email(), "name": "Short Pass", "password": "1234567"})
    assert r.status_code == 422
