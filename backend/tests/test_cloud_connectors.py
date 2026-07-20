"""
Snowflake + BigQuery cloud-warehouse connector coverage — with NO real cloud
drivers installed.

The whole point of these tests is that the app (and this suite) run with neither
`snowflake-sqlalchemy` nor `sqlalchemy-bigquery` present. So every driver is
either injected as a fake module via sys.modules or forced to raise ImportError
via the sys.modules-is-None trick, and create_engine / event.listens_for are
monkeypatched so nothing ever opens a live connection.

Mirrors the mock-DBAPI approach in tests/test_statement_timeout.py.
"""
import json
import sys
import types
from unittest.mock import MagicMock

import pytest

import app.db_connector as db_connector


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


# ---------- 1. URL construction (mocked drivers) ----------

def test_snowflake_url_carries_account_warehouse_schema_role(monkeypatch):
    captured = {}

    def fake_url(**kwargs):
        captured.update(kwargs)
        return "snowflake://fake"

    snow_mod = types.ModuleType("snowflake")
    snow_sa = types.ModuleType("snowflake.sqlalchemy")
    snow_sa.URL = fake_url
    snow_mod.sqlalchemy = snow_sa
    monkeypatch.setitem(sys.modules, "snowflake", snow_mod)
    monkeypatch.setitem(sys.modules, "snowflake.sqlalchemy", snow_sa)
    monkeypatch.setattr(db_connector, "decrypt", lambda x: "pw")

    db_connector.build_connection_url(
        "snowflake", "", 0, "MYDB", "myuser", "enc",
        extra_params={"account": "acct1", "warehouse": "wh1", "schema": "sch1", "role": "ro1"},
    )
    assert captured["account"] == "acct1"
    assert captured["warehouse"] == "wh1"
    assert captured["schema"] == "sch1"
    assert captured["role"] == "ro1"
    assert captured["user"] == "myuser"
    assert captured["database"] == "MYDB"
    assert captured["password"] == "pw"


def test_bigquery_get_engine_passes_credentials_info(monkeypatch):
    creds_json = '{"type": "service_account", "project_id": "proj"}'
    monkeypatch.setitem(sys.modules, "sqlalchemy_bigquery", types.ModuleType("sqlalchemy_bigquery"))
    monkeypatch.setattr(db_connector, "decrypt", lambda x: creds_json)

    captured = {}

    def fake_create_engine(url, **kwargs):
        captured["url"] = url
        captured["kwargs"] = kwargs
        return MagicMock()

    monkeypatch.setattr(db_connector, "create_engine", fake_create_engine)
    # Don't attach real SQLAlchemy events onto a MagicMock engine.
    monkeypatch.setattr(db_connector.event, "listens_for", lambda *a, **k: (lambda fn: fn))

    db_connector.get_engine(
        "bigquery", "", 0, "", "", "",
        extra_params={"project": "proj", "dataset": "ds1"},
        encrypted_extra_secret="encsecret",
    )
    # Decrypted service-account JSON is handed to create_engine as a dict kwarg.
    assert captured["kwargs"]["credentials_info"] == {"type": "service_account", "project_id": "proj"}
    # Non-secret project/dataset ride in the URL (host=project, database=dataset).
    assert captured["url"].host == "proj"
    assert captured["url"].database == "ds1"


# ---------- 2. Missing-driver error ----------

def test_snowflake_missing_driver_raises_clear_error(monkeypatch):
    # sys.modules[...] = None forces `from snowflake.sqlalchemy import ...` to
    # raise ImportError even if the package happened to be installed.
    monkeypatch.setitem(sys.modules, "snowflake", None)
    monkeypatch.setitem(sys.modules, "snowflake.sqlalchemy", None)
    with pytest.raises(ValueError, match="snowflake-sqlalchemy"):
        db_connector.build_connection_url(
            "snowflake", "", 0, "db", "u", "e", extra_params={"account": "a"})


def test_bigquery_missing_driver_raises_clear_error(monkeypatch):
    monkeypatch.setitem(sys.modules, "sqlalchemy_bigquery", None)
    with pytest.raises(ValueError, match="sqlalchemy-bigquery"):
        db_connector.build_connection_url(
            "bigquery", "", 0, "", "", "", extra_params={"project": "p"})


# ---------- 3. Encryption at rest ----------

def test_bigquery_service_account_encrypted_at_rest(client, admin_token):
    sa_json = '{"type": "service_account", "project_id": "myproj", "private_key": "PRIVATE-SECRET"}'
    r = client.post("/connections", json={
        "name": "bq-enc", "db_type": "bigquery", "project": "myproj", "dataset": "ds",
        "service_account_json": sa_json,
    }, headers=_auth(admin_token))
    assert r.status_code == 200, r.text
    conn_id = r.json()["id"]

    from app.models import SessionLocal, Connection
    from app.security import decrypt
    db = SessionLocal()
    try:
        row = db.query(Connection).get(conn_id)
        # Secret stored as ciphertext, never plaintext, and round-trips.
        assert row.encrypted_extra_secret
        assert row.encrypted_extra_secret != sa_json
        assert "PRIVATE-SECRET" not in row.encrypted_extra_secret
        assert decrypt(row.encrypted_extra_secret) == sa_json
        # Non-secret provider metadata stored as JSON.
        assert json.loads(row.extra_params) == {"project": "myproj", "dataset": "ds"}
    finally:
        db.close()


# ---------- 4. Serialization never leaks secrets ----------

def test_serialization_never_leaks_secrets(client, admin_token):
    sa_json = '{"type": "service_account", "private_key": "TOPSECRET-KEY"}'
    r = client.post("/connections", json={
        "name": "bq-leak", "db_type": "bigquery", "project": "p", "dataset": "d",
        "service_account_json": sa_json,
    }, headers=_auth(admin_token))
    assert r.status_code == 200, r.text
    body = r.json()
    body_text = json.dumps(body)
    assert "TOPSECRET-KEY" not in body_text
    assert "encrypted_password" not in body
    assert "encrypted_extra_secret" not in body
    assert body.get("service_account_configured") is True

    # Snowflake password must not leak either.
    r2 = client.post("/connections", json={
        "name": "sf-leak", "db_type": "snowflake", "database": "DB", "username": "u",
        "password": "SNOWPASS-SECRET", "account": "acct", "warehouse": "wh",
    }, headers=_auth(admin_token))
    assert r2.status_code == 200, r2.text
    body2 = r2.json()
    assert "SNOWPASS-SECRET" not in json.dumps(body2)
    assert "encrypted_password" not in body2

    # The list endpoint must not leak any of it either.
    lr = client.get("/connections", headers=_auth(admin_token))
    assert lr.status_code == 200, lr.text
    list_text = json.dumps(lr.json())
    assert "TOPSECRET-KEY" not in list_text
    assert "SNOWPASS-SECRET" not in list_text
    assert "encrypted_password" not in list_text
    assert "encrypted_extra_secret" not in list_text


# ---------- 5. Migration (self-migrating ADD COLUMN) ----------

def test_migration_adds_cloud_columns_preserving_rows(tmp_path, monkeypatch):
    from sqlalchemy import create_engine as real_create_engine, inspect
    import app.models as models

    db_path = tmp_path / "premig.db"
    eng = real_create_engine(f"sqlite:///{db_path}")
    with eng.connect() as c:
        # A pre-migration connections table WITHOUT the two new columns.
        c.exec_driver_sql(
            "CREATE TABLE connections ("
            "id INTEGER PRIMARY KEY, owner_id INTEGER, organization_id INTEGER, "
            "name TEXT, db_type TEXT, host TEXT, port INTEGER, database TEXT, "
            "username TEXT, encrypted_password TEXT, status TEXT, created_at TEXT, "
            "send_result_rows_to_llm BOOLEAN)"
        )
        c.exec_driver_sql(
            "INSERT INTO connections (id, name, db_type, database, status) "
            "VALUES (1, 'legacy', 'sqlite', 'x.db', 'connected')"
        )
        c.commit()

    before = {col["name"] for col in inspect(eng).get_columns("connections")}
    assert "extra_params" not in before
    assert "encrypted_extra_secret" not in before

    monkeypatch.setattr(models, "engine", eng)
    models._run_lightweight_migrations()

    after = {col["name"] for col in inspect(eng).get_columns("connections")}
    assert "extra_params" in after
    assert "encrypted_extra_secret" in after

    with eng.connect() as c:
        row = c.exec_driver_sql(
            "SELECT name, extra_params, encrypted_extra_secret FROM connections WHERE id=1"
        ).fetchone()
    # Existing row preserved; new columns default to NULL for old rows.
    assert row[0] == "legacy"
    assert row[1] is None
    assert row[2] is None


# ---------- 6. probe_read_only bigquery ----------

def test_probe_read_only_bigquery_returns_unknown_without_touching_engine():
    engine = MagicMock()
    verdict, message = db_connector.probe_read_only(engine, "bigquery")
    assert verdict == "unknown"
    assert "Data Viewer" in message
    # The DELETE probe (billed on BQ, no rollback) must NOT run.
    engine.connect.assert_not_called()


# ---------- 7. Field validation ----------

def test_snowflake_missing_account_is_400(client, admin_token):
    r = client.post("/connections", json={
        "name": "sf", "db_type": "snowflake", "database": "DB", "username": "u", "password": "p",
    }, headers=_auth(admin_token))
    assert r.status_code == 400, r.text
    assert "account" in r.json()["detail"].lower()


def test_bigquery_missing_service_account_is_400(client, admin_token):
    r = client.post("/connections", json={
        "name": "bq", "db_type": "bigquery", "project": "p",
    }, headers=_auth(admin_token))
    assert r.status_code == 400, r.text
    assert "service_account_json" in r.json()["detail"].lower()


def test_bigquery_missing_project_is_400(client, admin_token):
    r = client.post("/connections", json={
        "name": "bq", "db_type": "bigquery", "service_account_json": "{}",
    }, headers=_auth(admin_token))
    assert r.status_code == 400, r.text
    assert "project" in r.json()["detail"].lower()
