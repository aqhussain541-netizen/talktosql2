"""
Real DB-side statement timeout + bounded result-size safeguard.

The customer-DB engine (db_connector.get_engine) now installs a per-dialect
statement timeout on every connection it opens, so a runaway query is aborted
by the database itself rather than merely by the API's wall-clock cutoff.
SQLite is the only dialect runnable in this environment, so its progress-handler
based cutoff is exercised end to end; the MSSQL branch is unit-tested against a
mock DBAPI connection (no live server). MySQL/Postgres branches can't be
integration-tested here (no live server / driver) — see the mock test below and
db_connector.get_engine for their SET statements.

Mirrors tests/test_read_only_probe.py's engine construction via get_engine.
"""
import sqlite3
import time
from unittest.mock import MagicMock

import pytest
from sqlalchemy import text

import app.db_connector as db_connector
from app.db_connector import get_engine
from app import query_executor
from app.config import settings


def _make_db(path, rows=1):
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE widgets (id INTEGER PRIMARY KEY, name TEXT)")
    conn.executemany(
        "INSERT INTO widgets (name) VALUES (?)",
        [(f"w{i}",) for i in range(rows)],
    )
    conn.commit()
    conn.close()


def test_expensive_query_aborted_db_side_well_under_hard_timeout(tmp_path, monkeypatch):
    # A 1s DB-side statement timeout must fire long before the 20s wall-clock
    # fallback — proving it's the database that aborts, not the thread cutoff.
    # The connect hook bakes the timeout in at connect time, so the engine MUST
    # be built AFTER the monkeypatched config value is in place.
    monkeypatch.setattr(settings, "QUERY_TIMEOUT_SECONDS", 1)
    monkeypatch.setattr(settings, "QUERY_HARD_TIMEOUT_SECONDS", 20)

    path = tmp_path / "cust.db"
    _make_db(path)
    engine = get_engine("sqlite", "", 0, str(path), "", "")

    # Infinite recursive CTE — runs forever until the progress handler aborts it.
    expensive_sql = (
        "WITH RECURSIVE r(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM r) "
        "SELECT count(*) FROM r"
    )

    start = time.monotonic()
    with pytest.raises(query_executor.QueryTimeoutError):
        query_executor.execute_query(engine, expensive_sql)
    elapsed = time.monotonic() - start

    # DB-side abort fires at ~1s; must be well under the 20s wall-clock cap.
    assert elapsed < 10, f"expected DB-side abort near 1s, took {elapsed:.1f}s"


def test_normal_fast_select_unaffected(tmp_path):
    path = tmp_path / "cust.db"
    _make_db(path, rows=3)
    engine = get_engine("sqlite", "", 0, str(path), "", "")

    result = query_executor.execute_query(engine, "SELECT id, name FROM widgets ORDER BY id")
    assert result["columns"] == ["id", "name"]
    assert result["row_count"] == 3
    assert result["truncated"] is False
    assert result["rows"][0][1] == "w0"


def test_result_size_is_bounded_and_flagged(tmp_path):
    path = tmp_path / "cust.db"
    total = settings.MAX_ROWS + 50
    _make_db(path, rows=total)
    engine = get_engine("sqlite", "", 0, str(path), "", "")

    # No LIMIT clause — the executor itself must cap the fetch.
    result = query_executor.execute_query(engine, "SELECT * FROM widgets")
    assert result["row_count"] <= settings.MAX_ROWS
    assert result["row_count"] == settings.MAX_ROWS
    assert result["truncated"] is True


def test_sqlite_read_only_still_enforced(tmp_path):
    # Regression: the new statement-timeout connect hook must coexist with the
    # PRAGMA query_only=ON read-only hook — a write must still be rejected.
    path = tmp_path / "cust.db"
    _make_db(path)
    engine = get_engine("sqlite", "", 0, str(path), "", "")

    with engine.connect() as c:
        with pytest.raises(Exception):
            c.execute(text("INSERT INTO widgets (name) VALUES ('x')"))
            c.commit()


def test_mssql_branch_sets_connection_timeout(monkeypatch):
    # The MSSQL branch can't be integration-tested (no ODBC driver / server),
    # so verify the connect hook sets `.timeout` on a mock DBAPI connection.
    fake_engine = MagicMock()
    monkeypatch.setattr(db_connector, "create_engine", lambda *a, **k: fake_engine)
    monkeypatch.setattr(db_connector, "decrypt", lambda x: "pw")

    captured = {}

    def fake_listens_for(target, identifier):
        def deco(fn):
            captured[identifier] = fn
            return fn
        return deco

    monkeypatch.setattr(db_connector.event, "listens_for", fake_listens_for)

    db_connector.get_engine("mssql", "host", 1433, "db", "user", "enc")

    assert "connect" in captured
    conn = MagicMock()
    captured["connect"](conn, None)

    expected = min(max(settings.QUERY_TIMEOUT_SECONDS, 1), 30)
    assert conn.timeout == expected
