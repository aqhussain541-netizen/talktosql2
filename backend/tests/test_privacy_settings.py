"""
Per-connection privacy control: Connection.send_result_rows_to_llm (default
True) is RETAINED but now MOOT — no code path sends result rows to the LLM at
all anymore. /chat/query must NEVER call summarize_result() regardless of the
flag, and body["summary"] is always None (the UI summarizes client-side). The
create-default / toggle / non-admin-403 behavior of the flag itself is
unchanged. See PRIVACY.md.
"""
import random
import sqlite3

from conftest import create_test_user


def _unique_email():
    return f"privacy_{random.randint(1000000, 9999999)}@test.com"


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _make_customer_db(tmp_path, name="customer.db"):
    path = tmp_path / name
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE widgets (id INTEGER PRIMARY KEY, name TEXT)")
    conn.executemany("INSERT INTO widgets (name) VALUES (?)", [("foo",), ("bar",)])
    conn.commit()
    conn.close()
    return str(path)


def _fake_generate_sql(question, semantic_context, model=None, system_prompt=None, provider=None, **kwargs):
    return {"sql": "SELECT id, name FROM widgets", "needs_clarification": False,
            "clarification_question": "", "input_tokens": 10, "output_tokens": 5, "model": "fake"}


def test_new_connection_defaults_send_result_rows_to_llm_true(client, admin_token):
    r = client.post("/connections", json={"name": "conn_default", "db_type": "sqlite", "database": "x.db"},
                     headers=_auth(admin_token))
    assert r.status_code == 200
    assert r.json()["send_result_rows_to_llm"] is True


def test_can_create_connection_with_flag_off(client, admin_token):
    r = client.post("/connections", json={
        "name": "conn_off_at_creation", "db_type": "sqlite", "database": "x.db",
        "send_result_rows_to_llm": False,
    }, headers=_auth(admin_token))
    assert r.json()["send_result_rows_to_llm"] is False


def test_admin_can_toggle_privacy_setting(client, admin_token):
    create = client.post("/connections", json={"name": "conn_toggle", "db_type": "sqlite", "database": "x.db"},
                          headers=_auth(admin_token))
    conn_id = create.json()["id"]

    r = client.patch(f"/connections/{conn_id}/privacy-settings", json={"send_result_rows_to_llm": False},
                      headers=_auth(admin_token))
    assert r.status_code == 200
    assert r.json()["send_result_rows_to_llm"] is False

    listed = client.get("/connections", headers=_auth(admin_token)).json()
    assert next(c for c in listed if c["id"] == conn_id)["send_result_rows_to_llm"] is False


def test_non_admin_cannot_toggle_privacy_setting(client, admin_token):
    create = client.post("/connections", json={"name": "conn_protected", "db_type": "sqlite", "database": "x.db"},
                          headers=_auth(admin_token))
    conn_id = create.json()["id"]

    _, user_token, _ = create_test_user(name="Reg")

    r = client.patch(f"/connections/{conn_id}/privacy-settings", json={"send_result_rows_to_llm": False},
                      headers=_auth(user_token))
    assert r.status_code == 403


def test_chat_query_never_calls_llm_summary_flag_off(client, admin_token, tmp_path, monkeypatch):
    db_path = _make_customer_db(tmp_path, "off.db")
    create = client.post("/connections", json={
        "name": "privacy_off_conn", "db_type": "sqlite", "database": db_path,
        "send_result_rows_to_llm": False,
    }, headers=_auth(admin_token))
    conn_id = create.json()["id"]

    def fail_if_called(*args, **kwargs):
        raise AssertionError("summarize_result must never be called — result rows are never sent to the LLM")

    monkeypatch.setattr("app.main.generate_sql", _fake_generate_sql)
    # Patch at the source module — main.py no longer imports summarize_result.
    monkeypatch.setattr("app.sql_generator.summarize_result", fail_if_called)

    session = client.post(f"/chat/sessions?connection_id={conn_id}", headers=_auth(admin_token))
    session_id = session.json()["id"]

    r = client.post("/chat/query", json={
        "connection_id": conn_id, "session_id": session_id, "question": "list all widgets",
    }, headers=_auth(admin_token))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["row_count"] == 2
    assert body["summary"] is None


def test_chat_query_never_calls_llm_summary_flag_on(client, admin_token, tmp_path, monkeypatch):
    # Even with the flag ON (the historical "send rows to LLM" state), the summary
    # LLM call must NOT happen anymore, and summary is None.
    db_path = _make_customer_db(tmp_path, "on.db")
    create = client.post("/connections", json={
        "name": "privacy_on_conn", "db_type": "sqlite", "database": db_path,
    }, headers=_auth(admin_token))
    conn_id = create.json()["id"]
    assert create.json()["send_result_rows_to_llm"] is True

    def fail_if_called(*args, **kwargs):
        raise AssertionError("summarize_result must never be called — result rows are never sent to the LLM")

    monkeypatch.setattr("app.main.generate_sql", _fake_generate_sql)
    monkeypatch.setattr("app.sql_generator.summarize_result", fail_if_called)

    session = client.post(f"/chat/sessions?connection_id={conn_id}", headers=_auth(admin_token))
    session_id = session.json()["id"]

    r = client.post("/chat/query", json={
        "connection_id": conn_id, "session_id": session_id, "question": "list all widgets please",
    }, headers=_auth(admin_token))
    assert r.status_code == 200, r.text
    assert r.json()["summary"] is None
