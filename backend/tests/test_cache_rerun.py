"""
ALWAYS-FRESH chat cache re-run.

A repeat question (same connection+user+text, within TTL) is a cache HIT that
SKIPS the LLM (generate_sql) but RE-RUNS the cached RAW SQL through the SAME
authorize+execute security gate for the current user — so the returned rows are
always freshly fetched AND re-validated (blocked columns/tables, capabilities,
row-level ownership filters, row limit, cost check). Mirrors the dashboard
tile-refresh path.

Critical invariants under test:
- a hit returns FRESH rows (re-run), from_cache=True, and does NOT call generate_sql
- a hit whose cached SQL now selects a newly-blocked COLUMN is rejected on re-run,
  falls through to regeneration, and never leaks the blocked column
- a hit whose cached SQL now fails at execution falls through to regeneration
  (generate_sql IS called) and still succeeds
- a connection the user can no longer access -> 403 upfront, no rows
- cross-user isolation: user B's key never hits user A's cache entry; B gets B's
  own (row-filtered) rows, never A's
- the per-user query rate limit is still enforced on the repeat
- a tampered non-SELECT cached SQL is rejected on re-run and never executed
"""
import sqlite3

import pytest

from conftest import create_test_user
from app.models import (
    SessionLocal, Connection, AccessRule, UserIdentityMap, ConnectionAccess, QueryCache,
)
from app.query_executor import QueryExecutionError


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


def _boom_generate(*args, **kwargs):
    raise AssertionError("generate_sql (the LLM) must NOT be called on a pure cache hit")


def _admin():
    uid, token, _ = create_test_user(group="admin", role="org_admin")
    return uid, token


def _make_conn(client, admin_token, tmp_path, dbname="cust.db"):
    """Admin-created connection over a fresh sqlite customer DB (widgets: foo,bar)."""
    db_path = _make_customer_db(tmp_path, dbname)
    conn_id = client.post("/connections", json={"name": dbname, "db_type": "sqlite", "database": db_path},
                          headers=_auth(admin_token)).json()["id"]
    # Same test-isolation guard the tile-refresh suite uses: drop any stale
    # SchemaCache row a hardcoded-connection-id test may have left behind.
    _db = SessionLocal()
    try:
        from app import metadata_store
        metadata_store.invalidate(_db, conn_id)
    finally:
        _db.close()
    return conn_id


def _session(client, token, conn_id):
    return client.post(f"/chat/sessions?connection_id={conn_id}", headers=_auth(token)).json()["id"]


def _query(client, token, conn_id, session_id, question):
    return client.post("/chat/query",
                       json={"connection_id": conn_id, "session_id": session_id, "question": question},
                       headers=_auth(token))


# ---------- fresh rows + no LLM on a hit ----------

def test_cache_hit_reruns_sql_fresh_rows_no_llm(client, tmp_path, monkeypatch):
    _, token = _admin()
    conn_id = _make_conn(client, token, tmp_path)
    sid = _session(client, token, conn_id)

    v1 = {"columns": ["id", "name"], "rows": [[1, "foo"], [2, "bar"]], "row_count": 2, "truncated": False}
    v2 = {"columns": ["id", "name"], "rows": [[1, "FOO-NEW"], [2, "BAR-NEW"], [3, "baz"]], "row_count": 3, "truncated": False}

    # 1st call: generate SQL + execute -> v1 (populates the cache).
    monkeypatch.setattr("app.main.generate_sql", _gen("SELECT id, name FROM widgets"))
    monkeypatch.setattr("app.main.execute_query", lambda engine, sql: v1)
    r1 = _query(client, token, conn_id, sid, "show widgets")
    assert r1.status_code == 200, r1.text
    b1 = r1.json()
    assert b1["from_cache"] is False
    assert b1["rows"] == v1["rows"]

    # 2nd identical call: the DB now returns v2. generate_sql must NOT be called.
    monkeypatch.setattr("app.main.execute_query", lambda engine, sql: v2)
    monkeypatch.setattr("app.main.generate_sql", _boom_generate)
    r2 = _query(client, token, conn_id, sid, "show widgets")
    assert r2.status_code == 200, r2.text
    b2 = r2.json()
    assert b2["from_cache"] is True
    assert b2["rows"] == v2["rows"], "a cache hit must return FRESH re-run rows, not stale stored rows"
    assert b2["row_count"] == 3


# ---------- blocked column added after caching must not leak ----------

def test_cache_hit_reruns_and_enforces_newly_blocked_column(client, tmp_path, monkeypatch):
    _, token = _admin()
    conn_id = _make_conn(client, token, tmp_path)
    sid = _session(client, token, conn_id)

    # 1st call caches SQL that selects the "name" column (real execute vs sqlite).
    monkeypatch.setattr("app.main.generate_sql", _gen("SELECT id, name FROM widgets"))
    r1 = _query(client, token, conn_id, sid, "show widgets")
    assert r1.status_code == 200, r1.text
    assert "name" in r1.json()["columns"]

    # Block the "name" column for the admin group AFTER caching.
    db = SessionLocal()
    try:
        db.add(AccessRule(connection_id=conn_id, table_name="widgets", column_name="name",
                          rule_type="block", applies_to_group="admin"))
        db.commit()
    finally:
        db.close()

    # Repeat: re-run of the cached SQL is REJECTED (blocked column) -> falls
    # through to regeneration, which returns name-free SQL. No "name" values leak.
    regen_called = {"n": 0}

    def _regen(*a, **k):
        regen_called["n"] += 1
        return _gen("SELECT id FROM widgets")(*a, **k)

    monkeypatch.setattr("app.main.generate_sql", _regen)
    r2 = _query(client, token, conn_id, sid, "show widgets")
    assert r2.status_code == 200, r2.text
    b2 = r2.json()
    assert regen_called["n"] == 1, "a rejected cached SQL must fall through to regeneration"
    assert "name" not in b2["columns"]
    assert b2["columns"] == ["id"]


# ---------- stale cached SQL falls through to regeneration ----------

def test_cache_hit_stale_sql_falls_through_to_regeneration(client, tmp_path, monkeypatch):
    _, token = _admin()
    conn_id = _make_conn(client, token, tmp_path)
    sid = _session(client, token, conn_id)

    exec_calls = {"n": 0}

    def _exec(engine, sql):
        exec_calls["n"] += 1
        # call 1 = populate (ok); call 2 = cached re-run (fails); call 3 = regenerated (ok)
        if exec_calls["n"] == 2:
            raise QueryExecutionError("no such column: name")
        return {"columns": ["id"], "rows": [[1], [2]], "row_count": 2, "truncated": False}

    gen_calls = {"n": 0}

    def _gen_counting(*a, **k):
        gen_calls["n"] += 1
        # 1st gen: the SQL that gets cached; 2nd gen: the regenerated fallback.
        sql = "SELECT id, name FROM widgets" if gen_calls["n"] == 1 else "SELECT id FROM widgets"
        return _gen(sql)(*a, **k)

    monkeypatch.setattr("app.main.execute_query", _exec)
    monkeypatch.setattr("app.main.generate_sql", _gen_counting)

    r1 = _query(client, token, conn_id, sid, "show widgets")
    assert r1.status_code == 200, r1.text

    r2 = _query(client, token, conn_id, sid, "show widgets")
    assert r2.status_code == 200, r2.text
    assert gen_calls["n"] == 2, "a cached SQL that fails on re-run must trigger regeneration (LLM called)"
    assert r2.json()["from_cache"] is False


# ---------- connection no longer accessible -> 403 upfront ----------

def test_cache_hit_denied_when_connection_access_revoked(client, tmp_path, monkeypatch):
    _, admin_token = _admin()
    conn_id = _make_conn(client, admin_token, tmp_path)

    # A regular member in group "sales" — connection is unrestricted, so accessible.
    _, sales_token, _ = create_test_user(group="sales", role="member")
    sid = _session(client, sales_token, conn_id)

    monkeypatch.setattr("app.main.generate_sql", _gen("SELECT id, name FROM widgets"))
    r1 = _query(client, sales_token, conn_id, sid, "show widgets")
    assert r1.status_code == 200, r1.text

    # Restrict the connection to a DIFFERENT group -> the sales user loses access.
    db = SessionLocal()
    try:
        db.add(ConnectionAccess(connection_id=conn_id, group="hr"))
        db.commit()
    finally:
        db.close()

    # Repeat must be rejected UPFRONT (before the cache branch) with no rows.
    monkeypatch.setattr("app.main.generate_sql", _boom_generate)
    r2 = _query(client, sales_token, conn_id, sid, "show widgets")
    assert r2.status_code == 403
    assert "rows" not in r2.json()


# ---------- cross-user isolation ----------

def test_cross_user_cache_key_isolation(client, tmp_path, monkeypatch):
    _, admin_token = _admin()
    conn_id = _make_conn(client, admin_token, tmp_path)

    # User A (admin) caches "show widgets" and sees BOTH rows.
    sid_a = _session(client, admin_token, conn_id)
    monkeypatch.setattr("app.main.generate_sql", _gen("SELECT id, name FROM widgets"))
    r_a = _query(client, admin_token, conn_id, sid_a, "show widgets")
    assert r_a.status_code == 200, r_a.text
    names_a = {row[1] for row in r_a.json()["rows"]}
    assert names_a == {"foo", "bar"}

    # User B: a member in group "salesb" restricted to their OWN row (name == 'bar').
    uid_b, token_b, _ = create_test_user(group="salesb", role="member")
    db = SessionLocal()
    try:
        db.add(AccessRule(connection_id=conn_id, table_name="widgets", column_name="*",
                          rule_type="own_row", owner_column="name", applies_to_group="salesb"))
        db.add(UserIdentityMap(user_id=uid_b, connection_id=conn_id, table_name="widgets",
                               match_column="name", match_value="bar"))
        db.commit()
    finally:
        db.close()

    sid_b = _session(client, token_b, conn_id)
    # Same question text, but B's cache key (includes user_id) can't hit A's entry.
    monkeypatch.setattr("app.main.generate_sql", _gen("SELECT id, name FROM widgets"))
    r_b = _query(client, token_b, conn_id, sid_b, "show widgets")
    assert r_b.status_code == 200, r_b.text
    b_body = r_b.json()
    assert b_body["from_cache"] is False, "B must MISS A's cache entry (user_id is in the key)"
    names_b = {row[1] for row in b_body["rows"]}
    assert names_b == {"bar"}, "B must only ever see B's own row, never A's"
    assert "foo" not in names_b


# ---------- rate limit still enforced on a repeat ----------

def test_rate_limit_enforced_on_repeat(client, tmp_path, monkeypatch):
    from app.main import rate_limiter
    _, token = _admin()
    conn_id = _make_conn(client, token, tmp_path)
    sid = _session(client, token, conn_id)

    # Clamp to 1/min so the second (repeat) request trips the limiter.
    monkeypatch.setattr(rate_limiter, "windows", [(60, 1)])

    monkeypatch.setattr("app.main.generate_sql", _gen("SELECT id, name FROM widgets"))
    monkeypatch.setattr("app.main.execute_query",
                        lambda engine, sql: {"columns": ["id"], "rows": [[1]], "row_count": 1, "truncated": False})
    r1 = _query(client, token, conn_id, sid, "show widgets")
    assert r1.status_code == 200, r1.text

    r2 = _query(client, token, conn_id, sid, "show widgets")
    assert r2.status_code == 429
    assert "rows" not in r2.json()


# ---------- tampered non-SELECT cached SQL is never executed ----------

def test_tampered_non_select_cached_sql_rejected_on_rerun(client, tmp_path, monkeypatch):
    _, token = _admin()
    conn_id = _make_conn(client, token, tmp_path)
    sid = _session(client, token, conn_id)

    monkeypatch.setattr("app.main.generate_sql", _gen("SELECT id, name FROM widgets"))
    r1 = _query(client, token, conn_id, sid, "show widgets")
    assert r1.status_code == 200, r1.text

    # Tamper the stored RAW SQL to a destructive statement.
    db = SessionLocal()
    try:
        entry = db.query(QueryCache).filter(QueryCache.connection_id == conn_id).order_by(QueryCache.id.desc()).first()
        entry.raw_generated_sql = "DELETE FROM widgets"
        db.commit()
    finally:
        db.close()

    def _exec_guard(engine, sql):
        assert "delete" not in sql.lower(), "a non-SELECT cached SQL must never be executed"
        return {"columns": ["id"], "rows": [[1], [2]], "row_count": 2, "truncated": False}

    monkeypatch.setattr("app.main.execute_query", _exec_guard)
    # Re-run rejects the non-SELECT (SQLValidationError) -> falls through to regen.
    monkeypatch.setattr("app.main.generate_sql", _gen("SELECT id FROM widgets"))
    r2 = _query(client, token, conn_id, sid, "show widgets")
    assert r2.status_code == 200, r2.text
    # The regenerated (SELECT-only) SQL ran instead; the destructive statement
    # was rejected at re-run validation and never reached execute_query.
    assert r2.json()["columns"] == ["id"]
