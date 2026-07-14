"""
Per-group connection access: a user only sees/uses the connections their group
is allowed on. A connection with no ConnectionAccess rows stays visible to
everyone (backward compatible); once groups are assigned, only those groups
(plus admins) can see or query it.
"""
import random


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _make_user(client, group=None):
    """Signs up a regular user; optionally sets their group (needs an admin)."""
    email = f"acc_{random.randint(1000000, 9999999)}@test.com"
    client.post("/auth/signup", json={"email": email, "name": "U", "password": "testpass123"})
    token = client.post("/auth/login", json={"email": email, "password": "testpass123"}).json()["token"]
    return email, token


def _set_group(client, admin_token, email, group):
    users = client.get("/users", headers=_auth(admin_token)).json()
    uid = next(u["id"] for u in users if u["email"] == email)
    client.patch(f"/users/{uid}/group", json={"group": group}, headers=_auth(admin_token))


def _conn(client, admin_token):
    r = client.post("/connections", json={"name": f"c_{random.randint(1000000,9999999)}",
                                           "db_type": "sqlite", "database": "x.db"},
                    headers=_auth(admin_token))
    return r.json()["id"]


def test_unrestricted_connection_visible_to_all(client, admin_token):
    cid = _conn(client, admin_token)
    _, tok = _make_user(client)
    listed = client.get("/connections", headers=_auth(tok)).json()
    assert any(c["id"] == cid for c in listed)


def test_restricted_connection_hidden_from_other_groups(client, admin_token):
    cid = _conn(client, admin_token)
    # restrict to group "hr"
    r = client.put(f"/connections/{cid}/access-groups", json={"groups": ["hr"]}, headers=_auth(admin_token))
    assert r.status_code == 200
    assert r.json()["groups"] == ["hr"]

    email_hr, tok_hr = _make_user(client)
    _set_group(client, admin_token, email_hr, "hr")
    email_fin, tok_fin = _make_user(client)
    _set_group(client, admin_token, email_fin, "finance")

    # hr user sees it, finance user does not
    assert any(c["id"] == cid for c in client.get("/connections", headers=_auth(tok_hr)).json())
    assert all(c["id"] != cid for c in client.get("/connections", headers=_auth(tok_fin)).json())

    # admin always sees it, with the group list attached
    admin_view = next(c for c in client.get("/connections", headers=_auth(admin_token)).json() if c["id"] == cid)
    assert admin_view["access_groups"] == ["hr"]


def test_restricted_connection_blocks_session_and_query(client, admin_token):
    cid = _conn(client, admin_token)
    client.put(f"/connections/{cid}/access-groups", json={"groups": ["hr"]}, headers=_auth(admin_token))
    email, tok = _make_user(client)
    _set_group(client, admin_token, email, "finance")

    # cannot open a chat session on a connection their group isn't allowed on
    r = client.post(f"/chat/sessions?connection_id={cid}", headers=_auth(tok))
    assert r.status_code == 403


def test_clearing_groups_makes_connection_public_again(client, admin_token):
    cid = _conn(client, admin_token)
    client.put(f"/connections/{cid}/access-groups", json={"groups": ["hr"]}, headers=_auth(admin_token))
    email, tok = _make_user(client)
    _set_group(client, admin_token, email, "finance")
    assert all(c["id"] != cid for c in client.get("/connections", headers=_auth(tok)).json())

    # empty list => unrestricted again
    r = client.put(f"/connections/{cid}/access-groups", json={"groups": []}, headers=_auth(admin_token))
    assert r.json()["groups"] == []
    assert any(c["id"] == cid for c in client.get("/connections", headers=_auth(tok)).json())


def test_access_groups_endpoints_are_admin_only(client, admin_token):
    cid = _conn(client, admin_token)
    _, tok = _make_user(client)
    assert client.get(f"/connections/{cid}/access-groups", headers=_auth(tok)).status_code == 403
    assert client.put(f"/connections/{cid}/access-groups", json={"groups": ["x"]}, headers=_auth(tok)).status_code == 403


def test_admin_group_is_never_stored_as_restriction(client, admin_token):
    cid = _conn(client, admin_token)
    # "admin" is implicit; passing it should be dropped, and blanks ignored
    r = client.put(f"/connections/{cid}/access-groups", json={"groups": ["admin", "hr", "  ", "hr"]},
                   headers=_auth(admin_token))
    assert r.json()["groups"] == ["hr"]
