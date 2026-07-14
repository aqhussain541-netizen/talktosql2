"""
PATCH /connections/{id} — edit a saved connection in place.

Only supplied fields change; a blank/omitted password keeps the current
(encrypted) one, and the plaintext password is never returned. Editing must
NOT touch the connection's dependent data (that's the whole point vs.
delete + recreate).
"""
import random


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _create(client, token, **over):
    body = {"name": f"c_{random.randint(1000000, 9999999)}", "db_type": "postgresql",
            "host": "old-host", "port": 5432, "database": "olddb", "username": "olduser",
            "password": "oldpass"}
    body.update(over)
    r = client.post("/connections", json=body, headers=_auth(token))
    assert r.status_code == 200, r.text
    return r.json()["id"]


def test_update_changes_only_supplied_fields(client, admin_token):
    cid = _create(client, admin_token)
    r = client.patch(f"/connections/{cid}", json={"host": "new-host", "port": 6543},
                     headers=_auth(admin_token))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["host"] == "new-host"
    assert body["port"] == 6543
    assert body["database"] == "olddb"      # untouched
    assert body["username"] == "olduser"    # untouched
    # response never leaks the password
    assert "password" not in body and "encrypted_password" not in body


def test_update_keeps_password_when_blank(client, admin_token):
    from app.models import SessionLocal, Connection
    cid = _create(client, admin_token)
    before = SessionLocal().query(Connection).get(cid).encrypted_password

    # no password field at all -> unchanged
    client.patch(f"/connections/{cid}", json={"name": "renamed"}, headers=_auth(admin_token))
    after = SessionLocal().query(Connection).get(cid).encrypted_password
    assert after == before


def test_update_changes_password_when_supplied(client, admin_token):
    from app.models import SessionLocal, Connection
    from app.security import decrypt
    cid = _create(client, admin_token)
    r = client.patch(f"/connections/{cid}", json={"password": "brandnew"}, headers=_auth(admin_token))
    assert r.status_code == 200
    stored = SessionLocal().query(Connection).get(cid).encrypted_password
    assert decrypt(stored) == "brandnew"


def test_update_preserves_dependent_rows(client, admin_token, db_session):
    from app.models import BusinessGlossaryTerm, AccessRule
    cid = _create(client, admin_token)
    db_session.add_all([
        BusinessGlossaryTerm(connection_id=cid, term="TPA", table_name="claims"),
        AccessRule(connection_id=cid, table_name="t", column_name="*", rule_type="block"),
    ])
    db_session.commit()

    client.patch(f"/connections/{cid}", json={"host": "moved"}, headers=_auth(admin_token))

    db_session.expire_all()
    assert db_session.query(BusinessGlossaryTerm).filter_by(connection_id=cid).count() == 1
    assert db_session.query(AccessRule).filter_by(connection_id=cid).count() == 1


def test_update_missing_connection_returns_404(client, admin_token):
    r = client.patch("/connections/99999999", json={"host": "x"}, headers=_auth(admin_token))
    assert r.status_code == 404


def test_update_requires_admin(client, admin_token):
    import random as _r
    cid = _create(client, admin_token)
    # a plain (non-admin) user
    email = f"u_{_r.randint(1000000,9999999)}@test.com"
    client.post("/auth/signup", json={"email": email, "name": "U", "password": "testpass123"})
    tok = client.post("/auth/login", json={"email": email, "password": "testpass123"}).json()["token"]
    r = client.patch(f"/connections/{cid}", json={"host": "x"}, headers=_auth(tok))
    assert r.status_code == 403
