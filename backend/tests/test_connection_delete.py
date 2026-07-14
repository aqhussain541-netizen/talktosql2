"""
Deleting a connection must also remove every row that references it.

On SQLite (local/dev) foreign keys aren't enforced, so a naive
`db.delete(conn)` "works" but silently leaves orphan rows behind. On a real
deployment DB (Postgres/MySQL) those same foreign keys ARE enforced, so the
naive delete raises an IntegrityError, rolls back, and the connection appears
to "come back" in the UI. This pins the cleanup so it can't regress.

The assertions here (zero dependent rows remain) hold on any dialect,
including the FK-not-enforced SQLite the test suite runs on.
"""
import random


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def test_delete_connection_removes_all_dependent_rows(client, admin_token, db_session):
    from app.models import (
        Connection, AccessRule, UserIdentityMap, RoleCapability,
        UserCapabilityOverride, ChatSession, QueryLog, BusinessGlossaryTerm,
        InferredRelationship, TableDescription, SchemaProfile, SchemaCache,
        QueryCache, ConnectionAccess,
    )

    create = client.post(
        "/connections",
        json={"name": f"del_{random.randint(1000000, 9999999)}", "db_type": "sqlite", "database": "x.db"},
        headers=_auth(admin_token),
    )
    assert create.status_code == 200, create.text
    cid = create.json()["id"]

    # Seed one row in every table that carries a connection_id FK, plus a
    # chat session with a query hanging off it (queries -> sessions -> conn).
    sess = ChatSession(connection_id=cid, user_id=1, title="t")
    db_session.add(sess)
    db_session.flush()  # get sess.id for the QueryLog below
    db_session.add_all([
        AccessRule(connection_id=cid, table_name="t", column_name="*", rule_type="block"),
        UserIdentityMap(connection_id=cid, table_name="t", match_column="e", match_value="v"),
        RoleCapability(connection_id=cid, group="user", table_name="t"),
        UserCapabilityOverride(connection_id=cid, table_name="t"),
        BusinessGlossaryTerm(connection_id=cid, term="x", table_name="t"),
        InferredRelationship(connection_id=cid, from_table="a", from_column="b", to_table="c", to_column="d"),
        TableDescription(connection_id=cid, table_name="t", description="d"),
        SchemaProfile(connection_id=cid, profile_json="{}"),
        SchemaCache(connection_id=cid, schema_json="{}"),
        QueryCache(connection_id=cid, question_hash="h"),
        ConnectionAccess(connection_id=cid, group="hr"),
        QueryLog(session_id=sess.id, user_id=1, question="q"),
    ])
    db_session.commit()
    session_id = sess.id

    r = client.delete(f"/connections/{cid}", headers=_auth(admin_token))
    assert r.status_code == 200, r.text
    assert r.json() == {"deleted": True}

    # The connection itself is gone...
    assert client.get("/connections", headers=_auth(admin_token)).status_code == 200
    assert all(c["id"] != cid for c in client.get("/connections", headers=_auth(admin_token)).json())

    # ...and so is every dependent row (no orphans left behind).
    db_session.expire_all()
    assert db_session.query(Connection).filter_by(id=cid).count() == 0
    for model in (AccessRule, UserIdentityMap, RoleCapability, UserCapabilityOverride,
                  ChatSession, BusinessGlossaryTerm, InferredRelationship,
                  TableDescription, SchemaProfile, SchemaCache, QueryCache, ConnectionAccess):
        assert db_session.query(model).filter_by(connection_id=cid).count() == 0, model.__name__
    assert db_session.query(QueryLog).filter_by(session_id=session_id).count() == 0


def test_delete_missing_connection_returns_404(client, admin_token):
    r = client.delete("/connections/99999999", headers=_auth(admin_token))
    assert r.status_code == 404
