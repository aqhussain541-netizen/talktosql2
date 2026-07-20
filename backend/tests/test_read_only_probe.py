"""
Read-only safety for customer databases:
- SQLite customer connections are FORCED read-only (PRAGMA query_only) — a write
  is rejected at the engine level, not just warned about.
- probe_read_only() correctly classifies read_only / writable / unknown so the
  admin gets a clear warning when the credentials can modify the database.
"""
import sqlite3
import pytest
from sqlalchemy import create_engine, text

from app.db_connector import get_engine, probe_read_only, _is_permission_error


def _make_db(path, with_table=True):
    conn = sqlite3.connect(str(path))
    if with_table:
        conn.execute("CREATE TABLE widgets (id INTEGER PRIMARY KEY, name TEXT)")
        conn.execute("INSERT INTO widgets (name) VALUES ('a')")
        conn.commit()
    conn.close()


def test_sqlite_connection_is_forced_read_only(tmp_path):
    path = tmp_path / "cust.db"
    _make_db(path)
    engine = get_engine("sqlite", "", 0, str(path), "", "")

    # Reads still work.
    with engine.connect() as c:
        assert c.execute(text("SELECT COUNT(*) FROM widgets")).scalar() == 1

    # Writes are blocked by PRAGMA query_only — even though the file is writable.
    with engine.connect() as c:
        with pytest.raises(Exception):
            c.execute(text("INSERT INTO widgets (name) VALUES ('x')"))
            c.commit()


def test_probe_reports_sqlite_read_only(tmp_path):
    path = tmp_path / "cust.db"
    _make_db(path)
    engine = get_engine("sqlite", "", 0, str(path), "", "")
    verdict, msg = probe_read_only(engine, "sqlite")
    assert verdict == "read_only"
    assert "read-only" in msg.lower()


def test_probe_detects_writable_credentials(tmp_path):
    # Simulate a server DB whose creds CAN write: a plain (non-query_only) engine
    # with a table. probe runs its zero-row DELETE, which succeeds -> "writable".
    path = tmp_path / "writable.db"
    _make_db(path)
    engine = create_engine(f"sqlite:///{path}")
    verdict, msg = probe_read_only(engine, "postgresql")
    assert verdict == "writable"
    assert "recommend" in msg.lower() or "read-only" in msg.lower()

    # The probe rolls back — the row count is unchanged, nothing was deleted.
    with engine.connect() as c:
        assert c.execute(text("SELECT COUNT(*) FROM widgets")).scalar() == 1


def test_probe_returns_unknown_when_no_tables(tmp_path):
    path = tmp_path / "empty.db"
    _make_db(path, with_table=False)
    engine = create_engine(f"sqlite:///{path}")
    verdict, msg = probe_read_only(engine, "postgresql")
    assert verdict == "unknown"
    assert "select-only" in msg.lower() or "read-only" in msg.lower()


def test_permission_error_detection():
    assert _is_permission_error(Exception("permission denied for table widgets"))
    assert _is_permission_error(Exception("UPDATE command denied to user 'ro'@'%'"))
    assert not _is_permission_error(Exception("no such column: foo"))
