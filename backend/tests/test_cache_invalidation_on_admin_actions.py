"""
A cached SQL query is only as good as the schema/glossary/relationship/metric
context it was generated under. Confirming or rejecting a relationship,
glossary term, table description, or metric — or refreshing the schema —
changes that context, so any cache entry for the connection predates the
change and must not keep being served as if nothing happened. Each of these
admin actions clears the connection's query cache (app.cache_manager.clear_cache)
rather than waiting for CACHE_TTL_MINUTES to expire on its own.
"""
import sqlite3

from conftest import create_test_user
from app.models import (
    SessionLocal, QueryCache, InferredRelationship, BusinessGlossaryTerm,
    TableDescription, BusinessMetric,
)


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _admin():
    _, token, _ = create_test_user(group="admin", role="org_admin")
    return token


def _make_conn(client, admin_token, tmp_path, dbname="cachetest.db"):
    db_path = tmp_path / dbname
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE widgets (id INTEGER PRIMARY KEY, name TEXT)")
    conn.commit()
    conn.close()
    r = client.post("/connections", json={"name": dbname, "db_type": "sqlite", "database": str(db_path)},
                    headers=_auth(admin_token))
    return r.json()["id"]


def _seed_cache_row(conn_id):
    db = SessionLocal()
    try:
        db.add(QueryCache(
            connection_id=conn_id, question_hash="hash123", question_text="how many widgets",
            generated_sql="SELECT COUNT(*) FROM widgets", raw_generated_sql="SELECT COUNT(*) FROM widgets",
            result_json="{}",
        ))
        db.commit()
    finally:
        db.close()


def _cache_row_count(conn_id):
    db = SessionLocal()
    try:
        return db.query(QueryCache).filter(QueryCache.connection_id == conn_id).count()
    finally:
        db.close()


def test_refresh_schema_clears_cache(client, tmp_path):
    token = _admin()
    conn_id = _make_conn(client, token, tmp_path, "refresh.db")
    _seed_cache_row(conn_id)
    assert _cache_row_count(conn_id) == 1

    r = client.post(f"/connections/{conn_id}/refresh-schema", headers=_auth(token))
    assert r.status_code == 200
    assert _cache_row_count(conn_id) == 0


def test_relationship_review_clears_cache(client, tmp_path):
    token = _admin()
    conn_id = _make_conn(client, token, tmp_path, "rel.db")
    _seed_cache_row(conn_id)

    db = SessionLocal()
    try:
        rel = InferredRelationship(connection_id=conn_id, from_table="a", from_column="b", to_table="c", to_column="d")
        db.add(rel)
        db.commit()
        rel_id = rel.id
    finally:
        db.close()

    r = client.patch(f"/relationships/{rel_id}", json={"status": "confirmed"}, headers=_auth(token))
    assert r.status_code == 200
    assert _cache_row_count(conn_id) == 0


def test_table_description_review_clears_cache(client, tmp_path):
    token = _admin()
    conn_id = _make_conn(client, token, tmp_path, "tabledesc.db")
    _seed_cache_row(conn_id)

    db = SessionLocal()
    try:
        td = TableDescription(connection_id=conn_id, table_name="widgets", description="a widget table")
        db.add(td)
        db.commit()
        td_id = td.id
    finally:
        db.close()

    r = client.patch(f"/table-descriptions/{td_id}", json={"status": "confirmed"}, headers=_auth(token))
    assert r.status_code == 200
    assert _cache_row_count(conn_id) == 0


def test_add_glossary_term_clears_cache(client, tmp_path):
    token = _admin()
    conn_id = _make_conn(client, token, tmp_path, "glossary_add.db")
    _seed_cache_row(conn_id)

    r = client.post("/glossary", json={
        "connection_id": conn_id, "term": "widget count", "table_name": "widgets", "column_name": None,
    }, headers=_auth(token))
    assert r.status_code == 200
    assert _cache_row_count(conn_id) == 0


def test_update_glossary_term_clears_cache(client, tmp_path):
    token = _admin()
    conn_id = _make_conn(client, token, tmp_path, "glossary_update.db")

    db = SessionLocal()
    try:
        gt = BusinessGlossaryTerm(connection_id=conn_id, term="x", table_name="widgets")
        db.add(gt)
        db.commit()
        gt_id = gt.id
    finally:
        db.close()

    _seed_cache_row(conn_id)
    r = client.patch(f"/glossary/{gt_id}", json={
        "connection_id": conn_id, "term": "y", "table_name": "widgets", "column_name": None,
    }, headers=_auth(token))
    assert r.status_code == 200
    assert _cache_row_count(conn_id) == 0


def test_review_glossary_term_clears_cache(client, tmp_path):
    token = _admin()
    conn_id = _make_conn(client, token, tmp_path, "glossary_review.db")

    db = SessionLocal()
    try:
        gt = BusinessGlossaryTerm(connection_id=conn_id, term="x", table_name="widgets", status="suggested")
        db.add(gt)
        db.commit()
        gt_id = gt.id
    finally:
        db.close()

    _seed_cache_row(conn_id)
    r = client.patch(f"/glossary/{gt_id}/review", json={"status": "confirmed"}, headers=_auth(token))
    assert r.status_code == 200
    assert _cache_row_count(conn_id) == 0


def test_delete_glossary_term_clears_cache(client, tmp_path):
    token = _admin()
    conn_id = _make_conn(client, token, tmp_path, "glossary_delete.db")

    db = SessionLocal()
    try:
        gt = BusinessGlossaryTerm(connection_id=conn_id, term="x", table_name="widgets")
        db.add(gt)
        db.commit()
        gt_id = gt.id
    finally:
        db.close()

    _seed_cache_row(conn_id)
    r = client.delete(f"/glossary/{gt_id}", headers=_auth(token))
    assert r.status_code == 200
    assert _cache_row_count(conn_id) == 0


def test_add_metric_clears_cache(client, tmp_path):
    token = _admin()
    conn_id = _make_conn(client, token, tmp_path, "metric_add.db")
    _seed_cache_row(conn_id)

    r = client.post("/metrics", json={
        "connection_id": conn_id, "name": "total widgets", "sql_expression": "COUNT(*)", "table_name": "widgets",
    }, headers=_auth(token))
    assert r.status_code == 200
    assert _cache_row_count(conn_id) == 0


def test_update_metric_clears_cache(client, tmp_path):
    token = _admin()
    conn_id = _make_conn(client, token, tmp_path, "metric_update.db")

    db = SessionLocal()
    try:
        m = BusinessMetric(connection_id=conn_id, name="x", sql_expression="COUNT(*)")
        db.add(m)
        db.commit()
        m_id = m.id
    finally:
        db.close()

    _seed_cache_row(conn_id)
    r = client.patch(f"/metrics/{m_id}", json={
        "connection_id": conn_id, "name": "y", "sql_expression": "COUNT(*)", "table_name": "widgets",
    }, headers=_auth(token))
    assert r.status_code == 200
    assert _cache_row_count(conn_id) == 0


def test_review_metric_clears_cache(client, tmp_path):
    token = _admin()
    conn_id = _make_conn(client, token, tmp_path, "metric_review.db")

    db = SessionLocal()
    try:
        m = BusinessMetric(connection_id=conn_id, name="x", sql_expression="COUNT(*)", status="suggested")
        db.add(m)
        db.commit()
        m_id = m.id
    finally:
        db.close()

    _seed_cache_row(conn_id)
    r = client.patch(f"/metrics/{m_id}/review", json={"status": "confirmed"}, headers=_auth(token))
    assert r.status_code == 200
    assert _cache_row_count(conn_id) == 0


def test_delete_metric_clears_cache(client, tmp_path):
    token = _admin()
    conn_id = _make_conn(client, token, tmp_path, "metric_delete.db")

    db = SessionLocal()
    try:
        m = BusinessMetric(connection_id=conn_id, name="x", sql_expression="COUNT(*)")
        db.add(m)
        db.commit()
        m_id = m.id
    finally:
        db.close()

    _seed_cache_row(conn_id)
    r = client.delete(f"/metrics/{m_id}", headers=_auth(token))
    assert r.status_code == 200
    assert _cache_row_count(conn_id) == 0


def test_unrelated_connections_cache_is_not_touched(client, tmp_path):
    """Sanity check: clear_cache is scoped to the connection being changed, not
    every connection in the system."""
    token = _admin()
    conn_a = _make_conn(client, token, tmp_path, "scope_a.db")
    conn_b = _make_conn(client, token, tmp_path, "scope_b.db")
    _seed_cache_row(conn_a)
    _seed_cache_row(conn_b)

    r = client.post(f"/connections/{conn_a}/refresh-schema", headers=_auth(token))
    assert r.status_code == 200
    assert _cache_row_count(conn_a) == 0
    assert _cache_row_count(conn_b) == 1
