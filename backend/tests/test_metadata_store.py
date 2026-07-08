"""Tests for app/metadata_store.py — caches schema fetches so we don't
re-introspect the customer's live DB on every single chat message."""
from sqlalchemy import create_engine
from app import metadata_store


def _make_customer_db(tmp_path, tables_sql):
    db_path = tmp_path / "customer.db"
    engine = create_engine(f"sqlite:///{db_path}")
    with engine.connect() as conn:
        for stmt in tables_sql:
            conn.exec_driver_sql(stmt)
        conn.commit()
    return engine


def test_first_call_fetches_and_caches(db_session, tmp_path):
    engine = _make_customer_db(tmp_path, ["CREATE TABLE claims (id INTEGER)"])
    schema = metadata_store.get_schema(db_session, connection_id=101, engine=engine)
    assert "claims" in schema


def test_second_call_uses_cache_not_live_db(db_session, tmp_path):
    engine = _make_customer_db(tmp_path, ["CREATE TABLE claims (id INTEGER)"])
    metadata_store.get_schema(db_session, connection_id=102, engine=engine)  # populates cache

    # Add a table directly to the customer DB, bypassing the app entirely
    with engine.connect() as conn:
        conn.exec_driver_sql("CREATE TABLE new_table (id INTEGER)")
        conn.commit()

    schema = metadata_store.get_schema(db_session, connection_id=102, engine=engine)
    assert "new_table" not in schema  # still serving the stale cached version


def test_force_refresh_bypasses_cache(db_session, tmp_path):
    engine = _make_customer_db(tmp_path, ["CREATE TABLE claims (id INTEGER)"])
    metadata_store.get_schema(db_session, connection_id=103, engine=engine)

    with engine.connect() as conn:
        conn.exec_driver_sql("CREATE TABLE new_table (id INTEGER)")
        conn.commit()

    schema = metadata_store.get_schema(db_session, connection_id=103, engine=engine, force_refresh=True)
    assert "new_table" in schema


def test_invalidate_clears_cache(db_session, tmp_path):
    engine = _make_customer_db(tmp_path, ["CREATE TABLE claims (id INTEGER)"])
    metadata_store.get_schema(db_session, connection_id=104, engine=engine)
    metadata_store.invalidate(db_session, connection_id=104)

    with engine.connect() as conn:
        conn.exec_driver_sql("CREATE TABLE new_table (id INTEGER)")
        conn.commit()

    # Cache was cleared, so this should fetch fresh and see the new table
    schema = metadata_store.get_schema(db_session, connection_id=104, engine=engine)
    assert "new_table" in schema
