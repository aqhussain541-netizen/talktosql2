"""
Cross-organization isolation regression tests — the core guarantee of the
multi-tenancy retrofit: an org_admin in one organization must never be able
to see or touch another organization's connections, users, or the data
hanging off them (access rules, capabilities, identity maps, glossary,
relationships, table descriptions). Every case here asserts 404 (not a
filtered-empty 200), matching the IDOR posture used elsewhere in this
codebase (see test_idor.py) — a cross-org ID must not even be confirmed to
exist.
"""
import random


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _create_connection(client, token, name="db"):
    r = client.post("/connections", json={
        "name": name, "db_type": "sqlite", "database": f"{name}_{random.randint(100000,999999)}.db",
    }, headers=_auth(token))
    assert r.status_code == 200, r.text
    return r.json()["id"]


# ---------- Connections ----------

def test_org_admin_cannot_see_other_orgs_connection_in_list(client, org_admin_a, org_admin_b):
    conn_b = _create_connection(client, org_admin_b["token"], "b_conn")
    r = client.get("/connections", headers=_auth(org_admin_a["token"]))
    assert r.status_code == 200
    assert conn_b not in [c["id"] for c in r.json()]


def test_org_admin_cannot_fetch_other_orgs_connection_schema(client, org_admin_a, org_admin_b):
    conn_b = _create_connection(client, org_admin_b["token"], "b_conn2")
    r = client.get(f"/connections/{conn_b}/schema", headers=_auth(org_admin_a["token"]))
    assert r.status_code == 404


def test_org_admin_cannot_update_other_orgs_connection(client, org_admin_a, org_admin_b):
    conn_b = _create_connection(client, org_admin_b["token"], "b_conn3")
    r = client.patch(f"/connections/{conn_b}", json={"name": "hijacked"}, headers=_auth(org_admin_a["token"]))
    assert r.status_code == 404


def test_org_admin_cannot_delete_other_orgs_connection(client, org_admin_a, org_admin_b):
    conn_b = _create_connection(client, org_admin_b["token"], "b_conn4")
    r = client.delete(f"/connections/{conn_b}", headers=_auth(org_admin_a["token"]))
    assert r.status_code == 404
    # still there for its actual owner
    r2 = client.get("/connections", headers=_auth(org_admin_b["token"]))
    assert conn_b in [c["id"] for c in r2.json()]


def test_org_admin_created_connection_is_stamped_to_their_own_org(client, org_admin_a):
    conn_id = _create_connection(client, org_admin_a["token"], "a_conn")
    r = client.get("/connections", headers=_auth(org_admin_a["token"]))
    match = [c for c in r.json() if c["id"] == conn_id][0]
    assert match["organization_id"] == org_admin_a["org_id"]


def test_org_admin_cannot_override_organization_id_on_create(client, org_admin_a, org_admin_b):
    """Even if org_admin A's request body claims organization_id=B, the
    connection must land in A's own org — never trust a client-supplied org."""
    r = client.post("/connections", json={
        "name": "sneaky", "db_type": "sqlite", "database": "sneaky.db",
        "organization_id": org_admin_b["org_id"],
    }, headers=_auth(org_admin_a["token"]))
    assert r.status_code == 200
    assert r.json()["organization_id"] == org_admin_a["org_id"]


# ---------- Users ----------

def test_org_admin_cannot_see_other_orgs_users(client, org_admin_a, org_admin_b):
    r = client.get("/users", headers=_auth(org_admin_a["token"]))
    assert r.status_code == 200
    assert org_admin_b["user_id"] not in [u["id"] for u in r.json()]


def test_org_admin_cannot_change_other_orgs_user_role(client, org_admin_a, org_admin_b):
    r = client.patch(f"/users/{org_admin_b['user_id']}/role", json={"role": "member"}, headers=_auth(org_admin_a["token"]))
    assert r.status_code == 404


def test_org_admin_cannot_disable_other_orgs_user(client, org_admin_a, org_admin_b):
    r = client.patch(f"/users/{org_admin_b['user_id']}/status", json={"is_active": False}, headers=_auth(org_admin_a["token"]))
    assert r.status_code == 404


def test_org_admin_cannot_grant_super_admin(client, org_admin_a):
    r = client.patch(f"/users/{org_admin_a['user_id']}/role", json={"role": "super_admin"}, headers=_auth(org_admin_a["token"]))
    assert r.status_code == 403


def test_org_admin_created_user_lands_in_their_own_org(client, org_admin_a):
    email = f"newmember_{random.randint(100000,999999)}@test.com"
    r = client.post("/users", json={
        "email": email, "name": "New Member", "password": "testpass123",
    }, headers=_auth(org_admin_a["token"]))
    assert r.status_code == 200, r.text
    assert r.json()["organization_id"] == org_admin_a["org_id"]
    assert r.json()["role"] == "member"


def test_org_admin_cannot_create_super_admin_user(client, org_admin_a):
    email = f"sneaky_super_{random.randint(100000,999999)}@test.com"
    r = client.post("/users", json={
        "email": email, "name": "Sneaky", "password": "testpass123", "role": "super_admin",
    }, headers=_auth(org_admin_a["token"]))
    assert r.status_code == 403


# ---------- Access rules / capabilities / identity map / glossary (all connection-keyed) ----------

def test_org_admin_cannot_add_access_rule_to_other_orgs_connection(client, org_admin_a, org_admin_b):
    conn_b = _create_connection(client, org_admin_b["token"], "b_ar")
    r = client.post("/access-rules", json={
        "connection_id": conn_b, "table_name": "t", "column_name": "*",
        "rule_type": "block", "applies_to_group": "user",
    }, headers=_auth(org_admin_a["token"]))
    assert r.status_code == 404


def test_org_admin_cannot_list_access_rules_of_other_orgs_connection(client, org_admin_a, org_admin_b):
    conn_b = _create_connection(client, org_admin_b["token"], "b_ar2")
    r = client.get(f"/access-rules/{conn_b}", headers=_auth(org_admin_a["token"]))
    assert r.status_code == 404


def test_org_admin_cannot_modify_other_orgs_access_rule_by_id(client, org_admin_a, org_admin_b):
    conn_b = _create_connection(client, org_admin_b["token"], "b_ar3")
    created = client.post("/access-rules", json={
        "connection_id": conn_b, "table_name": "t", "column_name": "*",
        "rule_type": "block", "applies_to_group": "user",
    }, headers=_auth(org_admin_b["token"]))
    assert created.status_code == 200
    rule_id = created.json()["id"]

    r = client.patch(f"/access-rules/{rule_id}", json={
        "connection_id": conn_b, "table_name": "t2", "column_name": "*",
        "rule_type": "block", "applies_to_group": "user",
    }, headers=_auth(org_admin_a["token"]))
    assert r.status_code == 404

    r2 = client.delete(f"/access-rules/{rule_id}", headers=_auth(org_admin_a["token"]))
    assert r2.status_code == 404


def test_org_admin_cannot_set_capability_on_other_orgs_connection(client, org_admin_a, org_admin_b):
    conn_b = _create_connection(client, org_admin_b["token"], "b_cap")
    r = client.post("/capabilities", json={
        "connection_id": conn_b, "group": "user", "table_name": "t",
        "can_view_reports": True, "can_bulk_list": True, "can_export": True,
    }, headers=_auth(org_admin_a["token"]))
    assert r.status_code == 404


def test_org_admin_cannot_add_glossary_term_to_other_orgs_connection(client, org_admin_a, org_admin_b):
    conn_b = _create_connection(client, org_admin_b["token"], "b_gloss")
    r = client.post("/glossary", json={
        "connection_id": conn_b, "term": "TPA", "table_name": "t",
    }, headers=_auth(org_admin_a["token"]))
    assert r.status_code == 404


def test_org_admin_cannot_add_identity_map_to_other_orgs_connection(client, org_admin_a, org_admin_b):
    conn_b = _create_connection(client, org_admin_b["token"], "b_idmap")
    r = client.post("/identity-map", json={
        "user_id": org_admin_b["user_id"], "connection_id": conn_b,
        "table_name": "t", "match_column": "email", "match_value": "x@example.com",
    }, headers=_auth(org_admin_a["token"]))
    assert r.status_code == 404


# ---------- Organizations (super_admin only) ----------

def test_org_admin_cannot_create_organization(client, org_admin_a):
    r = client.post("/organizations", json={"name": "New Co", "slug": f"newco{random.randint(100000,999999)}"}, headers=_auth(org_admin_a["token"]))
    assert r.status_code == 403


def test_org_admin_cannot_list_organizations(client, org_admin_a):
    r = client.get("/organizations", headers=_auth(org_admin_a["token"]))
    assert r.status_code == 403


def test_super_admin_can_create_organization_and_org_admin(client, super_admin_token):
    slug = f"superorg{random.randint(100000,999999)}"
    r = client.post("/organizations", json={"name": "Super Org", "slug": slug}, headers=_auth(super_admin_token))
    assert r.status_code == 200, r.text
    org_id = r.json()["id"]

    email = f"neworgadmin_{random.randint(100000,999999)}@test.com"
    r2 = client.post(f"/organizations/{org_id}/admin", json={
        "email": email, "name": "New Org Admin", "password": "testpass123",
    }, headers=_auth(super_admin_token))
    assert r2.status_code == 200, r2.text
    assert r2.json()["role"] == "org_admin"
    assert r2.json()["organization_id"] == org_id


def test_super_admin_can_delete_an_empty_organization(client, super_admin_token):
    slug = f"emptyorg{random.randint(100000,999999)}"
    r = client.post("/organizations", json={"name": "Empty Org", "slug": slug}, headers=_auth(super_admin_token))
    org_id = r.json()["id"]

    r2 = client.delete(f"/organizations/{org_id}", headers=_auth(super_admin_token))
    assert r2.status_code == 200, r2.text

    r3 = client.get("/organizations", headers=_auth(super_admin_token))
    assert org_id not in [o["id"] for o in r3.json()]


def test_super_admin_cannot_delete_organization_that_still_has_users_and_connections(client, super_admin_token):
    slug = f"busyorg{random.randint(100000,999999)}"
    r = client.post("/organizations", json={"name": "Busy Org", "slug": slug}, headers=_auth(super_admin_token))
    org_id = r.json()["id"]
    email = f"busyorgadmin_{random.randint(100000,999999)}@test.com"
    r2 = client.post(f"/organizations/{org_id}/admin", json={
        "email": email, "name": "Busy Org Admin", "password": "testpass123",
    }, headers=_auth(super_admin_token))
    admin_login = client.post("/auth/login", json={"email": email, "password": "testpass123"})
    admin_token = admin_login.json()["token"]
    _create_connection(client, admin_token, "busy_org_db")

    r3 = client.delete(f"/organizations/{org_id}", headers=_auth(super_admin_token))
    assert r3.status_code == 400
    assert "1 user" in r3.json()["detail"] and "1 connection" in r3.json()["detail"]

    r4 = client.get("/organizations", headers=_auth(super_admin_token))
    assert org_id in [o["id"] for o in r4.json()]


def test_org_admin_cannot_delete_an_organization(client, org_admin_a):
    r = client.delete(f"/organizations/{org_admin_a['org_id']}", headers=_auth(org_admin_a["token"]))
    assert r.status_code == 403


def test_delete_nonexistent_organization_returns_404(client, super_admin_token):
    r = client.delete("/organizations/999999999", headers=_auth(super_admin_token))
    assert r.status_code == 404


def test_super_admin_gets_empty_list_by_default_not_every_connection(client, super_admin_token, org_admin_a, org_admin_b):
    """
    With many organizations/connections on the platform, an unconditional
    cross-org query on every page load doesn't scale and returns an unusably
    huge list for no benefit — so with no organization_id, super_admin's
    default view excludes every REAL organization's connections (an
    org-switcher UI picks a specific org on demand instead — see the test
    below). It's not literally always an empty list, though — see
    test_super_admin_sees_their_own_no_org_connections_by_default.
    """
    conn_a = _create_connection(client, org_admin_a["token"], "sees_a")
    conn_b = _create_connection(client, org_admin_b["token"], "sees_b")
    r = client.get("/connections", headers=_auth(super_admin_token))
    assert r.status_code == 200
    # Real per-org connections must not appear in the default (no
    # organization_id) view — not a blanket "list is empty" assertion, since
    # this test DB is shared across the suite and a NULL-org connection from
    # an unrelated test may legitimately also be in the response.
    ids = [c["id"] for c in r.json()]
    assert conn_a not in ids
    assert conn_b not in ids


def test_super_admin_sees_their_own_no_org_connections_by_default(client, super_admin_token):
    """
    Regression: the simple single-tenant bootstrap flow (sign up as the
    first account -> add a connection directly, no separate Organization
    ever created) must keep working — a connection with organization_id
    NULL (created directly by super_admin, not stamped to a real customer
    org) must still show up in the default view, or it becomes permanently
    unreachable through the normal list endpoint the moment it's created.
    """
    conn_id = _create_connection(client, super_admin_token, "bootstrap_conn")
    r = client.get("/connections", headers=_auth(super_admin_token))
    assert r.status_code == 200
    assert conn_id in [c["id"] for c in r.json()]


def test_super_admin_can_load_one_organizations_connections_on_demand(client, super_admin_token, org_admin_a, org_admin_b):
    conn_a = _create_connection(client, org_admin_a["token"], "sees_a2")
    conn_b = _create_connection(client, org_admin_b["token"], "sees_b2")

    r = client.get(f"/connections?organization_id={org_admin_a['org_id']}", headers=_auth(super_admin_token))
    assert r.status_code == 200
    ids = [c["id"] for c in r.json()]
    assert conn_a in ids
    assert conn_b not in ids


# ---------- super_admin must NOT be able to reach a customer's actual DATA ----------
# Seeing connection METADATA across every org (the test above) is intentional —
# it's what a platform-level support/account view needs. But a customer's real
# business data (query results, sampled row values) is a different category
# entirely, and must stay reachable only to genuine members of that org, not
# the platform's own admin account by default. See user_can_access_connection's
# docstring in main.py for the reasoning.

def test_super_admin_cannot_open_a_chat_session_on_another_orgs_connection(client, super_admin_token, org_admin_a):
    conn_a = _create_connection(client, org_admin_a["token"], "data_conn_a")
    r = client.post(f"/chat/sessions?connection_id={conn_a}", headers=_auth(super_admin_token))
    assert r.status_code == 403


def test_super_admin_cannot_sample_real_data_values_on_another_orgs_connection(client, super_admin_token, org_admin_a):
    conn_a = _create_connection(client, org_admin_a["token"], "data_conn_b")
    r = client.post(
        f"/connections/{conn_a}/profile-schema", json={"include_sample_values": True},
        headers=_auth(super_admin_token),
    )
    assert r.status_code == 403


def test_super_admin_can_still_profile_structure_only_across_orgs(client, super_admin_token, org_admin_a):
    """No real data values requested — this stays metadata-level (null%/distinct
    counts, no actual row content), so the existing cross-org visibility applies."""
    conn_a = _create_connection(client, org_admin_a["token"], "data_conn_c")
    r = client.post(
        f"/connections/{conn_a}/profile-schema", json={"include_sample_values": False},
        headers=_auth(super_admin_token),
    )
    assert r.status_code == 200


def test_org_admin_can_still_open_a_chat_session_on_their_own_connection(client, org_admin_a):
    """Regression guard: the fix must not have collaterally broken the normal,
    same-org path this whole function exists to allow."""
    conn_a = _create_connection(client, org_admin_a["token"], "own_org_conn")
    r = client.post(f"/chat/sessions?connection_id={conn_a}", headers=_auth(org_admin_a["token"]))
    assert r.status_code == 200
