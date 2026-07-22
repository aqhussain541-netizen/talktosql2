"""Tests for app/schema_fetcher.py -- in particular the per-column
`nullable` flag added to support app/sql_validator.py::enforce_null_safe_ranking
(Layer 2 of the NULL-ranking defense-in-depth fix). This flag comes straight
from SQLAlchemy's Inspector, which already normalizes nullability across
every dialect this app supports -- no per-database branching is introduced
here, and this test proves that against a real (SQLite) engine rather than
just asserting the dict shape.
"""
import sqlite3
from sqlalchemy import create_engine

from app.schema_fetcher import fetch_schema, schema_to_prompt_string


def _build_test_db(path):
    conn = sqlite3.connect(str(path))
    conn.executescript("""
        CREATE TABLE employees (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            salary REAL
        );
    """)
    conn.commit()
    conn.close()


def test_fetch_schema_reports_nullable_column(tmp_path):
    db_path = tmp_path / "test.db"
    _build_test_db(db_path)
    engine = create_engine(f"sqlite:///{db_path}")

    schema = fetch_schema(engine)

    cols = {c["name"]: c for c in schema["employees"]["columns"]}
    assert cols["salary"]["nullable"] is True


def test_fetch_schema_reports_not_null_column(tmp_path):
    db_path = tmp_path / "test.db"
    _build_test_db(db_path)
    engine = create_engine(f"sqlite:///{db_path}")

    schema = fetch_schema(engine)

    cols = {c["name"]: c for c in schema["employees"]["columns"]}
    assert cols["name"]["nullable"] is False


def test_fetch_schema_still_reports_name_and_type(tmp_path):
    # The pre-existing shape must survive the new "nullable" key unchanged.
    db_path = tmp_path / "test.db"
    _build_test_db(db_path)
    engine = create_engine(f"sqlite:///{db_path}")

    schema = fetch_schema(engine)

    cols = {c["name"]: c for c in schema["employees"]["columns"]}
    assert cols["id"]["type"]
    assert set(cols["salary"].keys()) == {"name", "type", "nullable"}


def test_schema_to_prompt_string_unaffected_by_nullable_key(tmp_path):
    # schema_to_prompt_string must not choke on or leak the new key into the
    # LLM-facing text -- it only ever used "name"/"type".
    db_path = tmp_path / "test.db"
    _build_test_db(db_path)
    engine = create_engine(f"sqlite:///{db_path}")

    schema = fetch_schema(engine)
    text = schema_to_prompt_string(schema)

    assert "nullable" not in text.lower()
    assert "TABLE employees" in text
