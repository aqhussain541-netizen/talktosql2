"""
Refreshable saved dashboard tiles.

A refreshable tile stores (server-side only) the RAW pre-row-level-filter LLM SQL
plus its connection, captured from a QueryLog the user owns. A refresh re-runs
that RAW SQL through the FULL authorize+execute security gate FROM SCRATCH for the
CURRENT user — re-validating SELECT-only, re-checking blocked tables AND columns
(a column blocked AFTER the tile was saved is now enforced at SQL level), and
re-applying the current user's row-level ownership filters — and overwrites the
snapshot. No LLM SQL generation, no summary, no repair on refresh.

Critical invariants under test:
- fresh rows replace the snapshot; generate_sql / summarize_result are NOT called
- a newly-added blocked-COLUMN rule rejects the refresh (400) and PRESERVES the
  old snapshot (the whole point of the new SQL-level column gate)
- a newly-added own_row rule scopes the refreshed rows to the current user
- deleted connection / legacy NULL tile / tampered non-SELECT sql_text all fail
  cleanly and leave the snapshot untouched
- cross-user and cross-org refresh/edit -> 404 (IDOR posture)
- edit-question regenerates SQL (LLM), never summarizes, updates raw sql + snapshot
- add-tile captures the query server-side only for the OWNER's query_log
"""
import json
import sqlite3

import pytest

from conftest import create_test_user
from app.models import (
    SessionLocal, DashboardTile, Connection, AccessRule, UserIdentityMap,
)


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _make_customer_db(tmp_path, name="cust.db"):
    path = tmp_path / name
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE widgets (id INTEGER PRIMARY KEY, name TEXT)")
    conn.executemany("INSERT INTO widgets (name) VALUES (?)", [("foo",), ("bar",)])
    conn.commit()
    conn.close()
    return str(path)


def _gen(sql):
    """A generate_sql stub that always returns `sql`."""
    def _fake_generate_sql(question, semantic_context, model=None, system_prompt=None,
                           provider=None, call_sink=None, **kwargs):
        return {"sql": sql, "needs_clarification": False, "clarification_question": "",
                "input_tokens": 1, "output_tokens": 1, "model": "fake"}
    return _fake_generate_sql


def _boom(*args, **kwargs):
    raise AssertionError("this LLM function must NOT be called on a refresh")


def _admin():
    """A fresh org_admin user (uid, token) — subject to access rules by group 'admin'."""
    uid, token, _ = create_test_user(group="admin", role="org_admin")
    return uid, token


def _setup_refreshable_tile(client, token, tmp_path, monkeypatch, dbname="cust.db",
                            sql="SELECT id, name FROM widgets", question="show widgets"):
    """Create a connection, run one chat query (real execute against sqlite) so a
    QueryLog with raw_generated_sql is captured, then save a refreshable tile from
    it. Returns (conn_id, dash_id, tile_id, query_log_id, res_body)."""
    db_path = _make_customer_db(tmp_path, dbname)
    conn_id = client.post("/connections", json={"name": dbname, "db_type": "sqlite", "database": db_path},
                          headers=_auth(token)).json()["id"]
    # Test-isolation guard: other tests (e.g. test_metadata_store.py) populate the
    # shared SchemaCache table for hardcoded connection_ids without a real
    # Connection, which can collide with the id our freshly-created connection is
    # assigned in the full suite. Drop any such stale cache row so this connection
    # fetches its own (widgets) schema, not another test's orphaned one.
    _db = SessionLocal()
    try:
        from app import metadata_store
        metadata_store.invalidate(_db, conn_id)
    finally:
        _db.close()
    session_id = client.post(f"/chat/sessions?connection_id={conn_id}", headers=_auth(token)).json()["id"]

    monkeypatch.setattr("app.main.generate_sql", _gen(sql))
    res = client.post("/chat/query", json={"connection_id": conn_id, "session_id": session_id, "question": question},
                      headers=_auth(token))
    assert res.status_code == 200, res.text
    body = res.json()
    query_log_id = body["query_log_id"]

    dash_id = client.post("/dashboards", json={"name": "Board"}, headers=_auth(token)).json()["id"]
    tile = client.post(f"/dashboards/{dash_id}/tiles", json={
        "title": "Widgets", "columns": body["columns"], "rows": body["rows"],
        "query_log_id": query_log_id,
    }, headers=_auth(token))
    assert tile.status_code == 200, tile.text
    return conn_id, dash_id, tile.json()["id"], query_log_id, body


def _tile(client, token, dash_id, tile_id):
    board = client.get(f"/dashboards/{dash_id}", headers=_auth(token)).json()
    return next(t for t in board["tiles"] if t["id"] == tile_id)


# ---------- capture (add-tile) ----------

def test_add_tile_with_owned_query_log_captures_query(client, tmp_path, monkeypatch):
    uid, token = _admin()
    conn_id, dash_id, tile_id, qid, _ = _setup_refreshable_tile(client, token, tmp_path, monkeypatch)

    t = _tile(client, token, dash_id, tile_id)
    assert t["refreshable"] is True
    assert t["question"] == "show widgets"
    # sql_text is NEVER serialized to any client.
    assert "sql_text" not in t

    db = SessionLocal()
    try:
        row = db.query(DashboardTile).get(tile_id)
        assert row.connection_id == conn_id
        assert row.sql_text == "SELECT id, name FROM widgets"
        assert row.question == "show widgets"
    finally:
        db.close()


def test_add_tile_with_someone_elses_query_log_is_404(client, tmp_path, monkeypatch):
    _, token_a = _admin()
    _, token_b = _admin()
    _, _, _, qid_a, body_a = _setup_refreshable_tile(client, token_a, tmp_path, monkeypatch)

    dash_b = client.post("/dashboards", json={"name": "B board"}, headers=_auth(token_b)).json()["id"]
    r = client.post(f"/dashboards/{dash_b}/tiles", json={
        "title": "steal", "columns": body_a["columns"], "rows": body_a["rows"],
        "query_log_id": qid_a,   # belongs to user A
    }, headers=_auth(token_b))
    assert r.status_code == 404


def test_add_tile_without_query_log_is_snapshot_only(client, tmp_path, monkeypatch):
    _, token = _admin()
    dash_id = client.post("/dashboards", json={"name": "Board"}, headers=_auth(token)).json()["id"]
    r = client.post(f"/dashboards/{dash_id}/tiles", json={
        "title": "plain", "columns": ["a"], "rows": [[1]],
    }, headers=_auth(token))
    assert r.status_code == 200
    assert r.json()["refreshable"] is False


# ---------- refresh: fresh rows, no LLM ----------

def test_refresh_returns_fresh_rows_without_llm(client, tmp_path, monkeypatch):
    _, token = _admin()
    conn_id, dash_id, tile_id, _, _ = _setup_refreshable_tile(client, token, tmp_path, monkeypatch)

    before = _tile(client, token, dash_id, tile_id)
    assert len(before["rows"]) == 2

    changed = {"columns": ["id", "name"], "rows": [[1, "foo"], [2, "bar"], [3, "baz"]],
               "row_count": 3, "truncated": False}
    monkeypatch.setattr("app.main.execute_query", lambda engine, sql: changed)
    # Neither of these may be touched on a refresh.
    monkeypatch.setattr("app.main.generate_sql", _boom)
    monkeypatch.setattr("app.sql_generator.summarize_result", _boom)

    r = client.post(f"/dashboards/{dash_id}/tiles/{tile_id}/refresh", headers=_auth(token))
    assert r.status_code == 200, r.text
    assert r.json()["rows"] == [[1, "foo"], [2, "bar"], [3, "baz"]]

    after = _tile(client, token, dash_id, tile_id)
    assert len(after["rows"]) == 3


def test_refresh_serializes_postgres_native_types(client, tmp_path, monkeypatch):
    """Regression: on Postgres, execute_query returns Decimal / date / datetime
    values that stdlib json.dumps can't serialize — the refresh endpoint used to
    500 on these (chat never did, since its response goes through FastAPI's
    encoder). Refresh must normalize them like the chat response does."""
    import datetime
    from decimal import Decimal

    _, token = _admin()
    conn_id, dash_id, tile_id, _, _ = _setup_refreshable_tile(client, token, tmp_path, monkeypatch)

    pg_like = {
        "columns": ["amount", "day", "created"],
        "rows": [[Decimal("123.45"), datetime.date(2024, 1, 2), datetime.datetime(2024, 1, 2, 3, 4, 5)]],
        "row_count": 1, "truncated": False,
    }
    monkeypatch.setattr("app.main.execute_query", lambda engine, sql: pg_like)
    monkeypatch.setattr("app.main.generate_sql", _boom)
    monkeypatch.setattr("app.sql_generator.summarize_result", _boom)

    r = client.post(f"/dashboards/{dash_id}/tiles/{tile_id}/refresh", headers=_auth(token))
    assert r.status_code == 200, r.text
    row = r.json()["rows"][0]
    assert row[0] == 123.45                 # Decimal -> number
    assert row[1] == "2024-01-02"            # date -> isoformat string
    assert row[2].startswith("2024-01-02")   # datetime -> isoformat string
    # And the stored snapshot is valid JSON that round-trips.
    after = _tile(client, token, dash_id, tile_id)
    assert after["rows"][0][0] == 123.45


# ---------- refresh re-applies newly-added column block ----------

def test_refresh_enforces_newly_added_blocked_column(client, tmp_path, monkeypatch):
    _, token = _admin()
    conn_id, dash_id, tile_id, _, _ = _setup_refreshable_tile(client, token, tmp_path, monkeypatch)

    # Block the "name" column for the admin group AFTER the tile was saved.
    db = SessionLocal()
    try:
        db.add(AccessRule(connection_id=conn_id, table_name="widgets", column_name="name",
                          rule_type="block", applies_to_group="admin"))
        db.commit()
    finally:
        db.close()

    # Guard: execution must never even be reached (rejected at validation).
    monkeypatch.setattr("app.main.execute_query", _boom)
    monkeypatch.setattr("app.main.generate_sql", _boom)

    r = client.post(f"/dashboards/{dash_id}/tiles/{tile_id}/refresh", headers=_auth(token))
    assert r.status_code == 400

    # OLD snapshot preserved intact.
    after = _tile(client, token, dash_id, tile_id)
    assert after["rows"] == [[1, "foo"], [2, "bar"]]


# ---------- refresh re-applies newly-added own_row rule ----------

def test_refresh_applies_newly_added_own_row_rule(client, tmp_path, monkeypatch):
    uid, token = _admin()
    conn_id, dash_id, tile_id, _, _ = _setup_refreshable_tile(client, token, tmp_path, monkeypatch)

    # Add an own_row rule + identity mapping AFTER the tile was saved.
    db = SessionLocal()
    try:
        db.add(AccessRule(connection_id=conn_id, table_name="widgets", column_name="*",
                          rule_type="own_row", owner_column="name", applies_to_group="admin"))
        db.add(UserIdentityMap(user_id=uid, connection_id=conn_id, table_name="widgets",
                               match_column="name", match_value="foo"))
        db.commit()
    finally:
        db.close()

    captured = {}

    def _spy_execute(engine, sql):
        captured["sql"] = sql
        return {"columns": ["id", "name"], "rows": [[1, "foo"]], "row_count": 1, "truncated": False}

    monkeypatch.setattr("app.main.execute_query", _spy_execute)
    monkeypatch.setattr("app.main.generate_sql", _boom)

    r = client.post(f"/dashboards/{dash_id}/tiles/{tile_id}/refresh", headers=_auth(token))
    assert r.status_code == 200, r.text
    # The SQL that actually ran must carry the ownership filter — proving the RAW
    # (pre-filter) SQL was re-filtered exactly once for the current user.
    assert "restricted_result" in captured["sql"]
    assert "foo" in captured["sql"].lower()


# ---------- refresh failure modes preserve the snapshot ----------

def test_refresh_on_deleted_connection_is_404_snapshot_preserved(client, tmp_path, monkeypatch):
    _, token = _admin()
    conn_id, dash_id, tile_id, _, _ = _setup_refreshable_tile(client, token, tmp_path, monkeypatch)

    # Simulate the connection being gone.
    db = SessionLocal()
    try:
        db.query(Connection).filter(Connection.id == conn_id).delete()
        db.commit()
    finally:
        db.close()

    r = client.post(f"/dashboards/{dash_id}/tiles/{tile_id}/refresh", headers=_auth(token))
    assert r.status_code == 404

    after = _tile(client, token, dash_id, tile_id)
    assert after["rows"] == [[1, "foo"], [2, "bar"]]


def test_refresh_legacy_tile_without_sql_is_400(client, tmp_path, monkeypatch):
    _, token = _admin()
    dash_id = client.post("/dashboards", json={"name": "Board"}, headers=_auth(token)).json()["id"]
    tile_id = client.post(f"/dashboards/{dash_id}/tiles", json={
        "title": "legacy", "columns": ["a"], "rows": [[1]],
    }, headers=_auth(token)).json()["id"]

    r = client.post(f"/dashboards/{dash_id}/tiles/{tile_id}/refresh", headers=_auth(token))
    assert r.status_code == 400
    # unchanged
    after = _tile(client, token, dash_id, tile_id)
    assert after["rows"] == [[1]]


def test_refresh_rejects_tampered_non_select_sql(client, tmp_path, monkeypatch):
    _, token = _admin()
    conn_id, dash_id, tile_id, _, _ = _setup_refreshable_tile(client, token, tmp_path, monkeypatch)

    # Tamper the stored SQL directly in the DB to a destructive statement.
    db = SessionLocal()
    try:
        row = db.query(DashboardTile).get(tile_id)
        row.sql_text = "DELETE FROM widgets"
        db.commit()
    finally:
        db.close()

    monkeypatch.setattr("app.main.execute_query", _boom)
    r = client.post(f"/dashboards/{dash_id}/tiles/{tile_id}/refresh", headers=_auth(token))
    assert r.status_code == 400

    after = _tile(client, token, dash_id, tile_id)
    assert after["rows"] == [[1, "foo"], [2, "bar"]]


# ---------- isolation ----------

def test_refresh_cross_user_is_404(client, tmp_path, monkeypatch):
    _, token_a = _admin()
    _, token_b = _admin()
    _, dash_id, tile_id, _, _ = _setup_refreshable_tile(client, token_a, tmp_path, monkeypatch)

    r = client.post(f"/dashboards/{dash_id}/tiles/{tile_id}/refresh", headers=_auth(token_b))
    assert r.status_code == 404


def test_refresh_cross_org_is_404(client, tmp_path, monkeypatch, org_admin_a, org_admin_b):
    _, dash_id, tile_id, _, _ = _setup_refreshable_tile(client, org_admin_a["token"], tmp_path, monkeypatch)
    r = client.post(f"/dashboards/{dash_id}/tiles/{tile_id}/refresh", headers=_auth(org_admin_b["token"]))
    assert r.status_code == 404


# ---------- edit question ----------

def test_edit_question_regenerates_sql_no_summary(client, tmp_path, monkeypatch):
    _, token = _admin()
    conn_id, dash_id, tile_id, _, _ = _setup_refreshable_tile(client, token, tmp_path, monkeypatch)

    # New question -> LLM regenerates a DIFFERENT sql. Real execute against sqlite.
    monkeypatch.setattr("app.main.generate_sql", _gen("SELECT id FROM widgets"))
    monkeypatch.setattr("app.sql_generator.summarize_result", _boom)

    r = client.patch(f"/dashboards/{dash_id}/tiles/{tile_id}/question",
                     json={"question": "just the ids"}, headers=_auth(token))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["question"] == "just the ids"
    assert body["columns"] == ["id"]

    db = SessionLocal()
    try:
        row = db.query(DashboardTile).get(tile_id)
        assert row.sql_text == "SELECT id FROM widgets"   # RAW regenerated sql captured
        assert row.question == "just the ids"
    finally:
        db.close()


def test_edit_question_cross_user_is_404(client, tmp_path, monkeypatch):
    _, token_a = _admin()
    _, token_b = _admin()
    _, dash_id, tile_id, _, _ = _setup_refreshable_tile(client, token_a, tmp_path, monkeypatch)

    r = client.patch(f"/dashboards/{dash_id}/tiles/{tile_id}/question",
                     json={"question": "steal"}, headers=_auth(token_b))
    assert r.status_code == 404


def test_edit_question_cross_org_is_404(client, tmp_path, monkeypatch, org_admin_a, org_admin_b):
    _, dash_id, tile_id, _, _ = _setup_refreshable_tile(client, org_admin_a["token"], tmp_path, monkeypatch)
    r = client.patch(f"/dashboards/{dash_id}/tiles/{tile_id}/question",
                     json={"question": "steal"}, headers=_auth(org_admin_b["token"]))
    assert r.status_code == 404
