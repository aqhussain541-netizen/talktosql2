"""
Multi-org data-isolation regression tests for the six hardening fixes:

1. GET /connections/{id}/schema-profile is org-scoped (cross-org -> 404).
2. Body user_id on /identity-map, /capability-overrides is validated (cross-org -> 404).
3. WhatsApp explicit connection_id can't cross an org boundary once per-org routing is on.
4. A suspended Organization blocks all its members at auth time (super_admin unaffected).
5. An org_admin cannot modify a super_admin (role/status -> 403; super_admin still can).
6. Voice toggle write is platform-owner-only (covered in test_voice_setting.py).

Every cross-org assertion here uses TWO real Organization rows with distinct ids
so the checks are not vacuous — a user/connection in org None on both sides would
make every "isolation" assertion trivially pass.
"""
import json
import random

from conftest import create_test_user


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _create_connection(client, token, name="db"):
    r = client.post("/connections", json={
        "name": name, "db_type": "sqlite", "database": f"{name}_{random.randint(100000,999999)}.db",
    }, headers=_auth(token))
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _build_org(client, label):
    """Create a real Organization plus an org_admin + a member scoped to it,
    and a connection owned by that org. Returns everything a cross-org test needs."""
    from app.models import SessionLocal, Organization

    suffix = random.randint(1000000, 9999999)
    db = SessionLocal()
    try:
        org = Organization(name=f"IsoOrg {label} {suffix}", slug=f"iso-org-{label.lower()}-{suffix}")
        db.add(org)
        db.commit()
        db.refresh(org)
        org_id = org.id
    finally:
        db.close()

    admin_id, admin_token, _ = create_test_user(
        email=f"iso_admin_{label.lower()}_{suffix}@test.com", name=f"{label} Admin",
        group="admin", role="org_admin", organization_id=org_id,
    )
    member_id, member_token, _ = create_test_user(
        email=f"iso_member_{label.lower()}_{suffix}@test.com", name=f"{label} Member",
        group="user", role="member", organization_id=org_id,
    )
    conn_id = _create_connection(client, admin_token, f"{label.lower()}_conn")
    return {
        "org_id": org_id, "admin_id": admin_id, "admin_token": admin_token,
        "member_id": member_id, "member_token": member_token, "conn_id": conn_id,
    }


# ---------- Finding 1: schema-profile is org-scoped ----------

def test_schema_profile_cross_org_is_404(client, super_admin_token):
    a = _build_org(client, "A")
    b = _build_org(client, "B")

    # Seed a real SchemaProfile row for org B's connection so the buggy code
    # (which ignored ownership) would have returned 200 with real data.
    from app.models import SessionLocal, SchemaProfile
    db = SessionLocal()
    try:
        db.add(SchemaProfile(
            connection_id=b["conn_id"],
            profile_json=json.dumps({"customers": {"row_estimate": 42}}),
            included_sample_values=False,
        ))
        db.commit()
    finally:
        db.close()

    # Org A admin must NOT see org B's profile — 404, not 200 and not {"profiled": false}.
    r = client.get(f"/connections/{b['conn_id']}/schema-profile", headers=_auth(a["admin_token"]))
    assert r.status_code == 404, r.text

    # super_admin bypasses org scoping -> 200 with the seeded data.
    r = client.get(f"/connections/{b['conn_id']}/schema-profile", headers=_auth(super_admin_token))
    assert r.status_code == 200, r.text
    assert r.json()["profiled"] is True

    # Org B's own admin sees it -> 200.
    r = client.get(f"/connections/{b['conn_id']}/schema-profile", headers=_auth(b["admin_token"]))
    assert r.status_code == 200, r.text
    assert r.json()["profiled"] is True


# ---------- Findings 2/3: body user_id validation ----------

def test_identity_map_create_rejects_cross_org_user(client):
    a = _build_org(client, "A")
    b = _build_org(client, "B")
    # connection in org A, but user_id forged from org B.
    r = client.post("/identity-map", json={
        "user_id": b["member_id"], "connection_id": a["conn_id"],
        "table_name": "employees", "match_column": "email", "match_value": "x@y.com",
    }, headers=_auth(a["admin_token"]))
    assert r.status_code == 404, r.text


def test_identity_map_patch_rejects_repoint_to_cross_org_user(client):
    a = _build_org(client, "A")
    b = _build_org(client, "B")
    # Create a legitimate mapping in org A.
    r = client.post("/identity-map", json={
        "user_id": a["member_id"], "connection_id": a["conn_id"],
        "table_name": "employees", "match_column": "email", "match_value": "a@y.com",
    }, headers=_auth(a["admin_token"]))
    assert r.status_code == 200, r.text
    map_id = r.json()["id"]

    # Repoint it at an org B user -> 404.
    r = client.patch(f"/identity-map/{map_id}", json={
        "user_id": b["member_id"], "connection_id": a["conn_id"],
        "table_name": "employees", "match_column": "email", "match_value": "a@y.com",
    }, headers=_auth(a["admin_token"]))
    assert r.status_code == 404, r.text


def test_capability_override_rejects_cross_org_user(client):
    a = _build_org(client, "A")
    b = _build_org(client, "B")
    r = client.post("/capability-overrides", json={
        "user_id": b["member_id"], "connection_id": a["conn_id"],
        "table_name": "orders", "can_export": False,
    }, headers=_auth(a["admin_token"]))
    assert r.status_code == 404, r.text


# ---------- Finding 4: suspended organization blocks members at auth ----------

def test_suspended_org_blocks_members_but_not_super_admin(client, super_admin_token):
    a = _build_org(client, "A")

    from app.models import SessionLocal, Organization
    db = SessionLocal()
    try:
        org = db.query(Organization).get(a["org_id"])
        org.is_active = False
        db.commit()
    finally:
        db.close()

    # Member of a suspended org is rejected on an authenticated request.
    r = client.get("/connections", headers=_auth(a["member_token"]))
    assert r.status_code in (401, 403), r.text
    # org_admin of a suspended org is also rejected.
    r = client.get("/connections", headers=_auth(a["admin_token"]))
    assert r.status_code in (401, 403), r.text
    # super_admin is never blocked by an org suspension.
    r = client.get("/connections", headers=_auth(super_admin_token))
    assert r.status_code == 200, r.text


# ---------- Finding 5: org_admin cannot modify a super_admin ----------

def test_org_admin_cannot_modify_super_admin(client, super_admin_token):
    a = _build_org(client, "A")
    # A super_admin that lives inside org A's org (so get_owned_user passes and
    # the role guard — not a 404 — is what does the rejecting).
    sa_id, _, _ = create_test_user(
        name="Embedded SA", group="admin", role="super_admin", organization_id=a["org_id"],
    )

    r = client.patch(f"/users/{sa_id}/role", json={"role": "member"}, headers=_auth(a["admin_token"]))
    assert r.status_code == 403, r.text
    r = client.patch(f"/users/{sa_id}/status", json={"is_active": False}, headers=_auth(a["admin_token"]))
    assert r.status_code == 403, r.text

    # A super_admin caller can still do both.
    r = client.patch(f"/users/{sa_id}/status", json={"is_active": False}, headers=_auth(super_admin_token))
    assert r.status_code == 200, r.text
    r = client.patch(f"/users/{sa_id}/role", json={"role": "member"}, headers=_auth(super_admin_token))
    assert r.status_code == 200, r.text


# ---------- Finding 3: WhatsApp explicit connection_id can't cross org ----------

def test_whatsapp_explicit_connection_id_cross_org_rejected(client, db_session):
    from app.main import _resolve_whatsapp_connection
    from app.models import Connection, Organization

    suffix = random.randint(1000000, 9999999)
    number = f"+1555{suffix}"
    org_a = Organization(name=f"WA Org A {suffix}", slug=f"wa-a-{suffix}", whatsapp_number=number)
    org_b = Organization(name=f"WA Org B {suffix}", slug=f"wa-b-{suffix}")
    db_session.add(org_a)
    db_session.add(org_b)
    db_session.commit()
    db_session.refresh(org_a)
    db_session.refresh(org_b)

    conn_a = Connection(name="wa a", db_type="sqlite", database="wa_a.db", username="",
                        encrypted_password="", status="connected", organization_id=org_a.id)
    conn_b = Connection(name="wa b", db_type="sqlite", database="wa_b.db", username="",
                        encrypted_password="", status="connected", organization_id=org_b.id)
    db_session.add(conn_a)
    db_session.add(conn_b)
    db_session.commit()
    db_session.refresh(conn_a)
    db_session.refresh(conn_b)

    try:
        # Per-org routing IS configured (org_a has a whatsapp_number). An inbound
        # message to org A's number that names org B's connection explicitly must
        # be rejected — the explicit id can't cross the tenant boundary.
        assert _resolve_whatsapp_connection(db_session, f"whatsapp:{number}", conn_b.id) is None
        # The matching org's own connection is fine.
        assert _resolve_whatsapp_connection(db_session, f"whatsapp:{number}", conn_a.id).id == conn_a.id
    finally:
        # Clean up so this test's whatsapp_number doesn't linger in the
        # session-shared DB and flip `any_routing_configured` on for the
        # existing test_whatsapp.py explicit-connection tests that run later.
        db_session.delete(conn_a)
        db_session.delete(conn_b)
        db_session.delete(org_a)
        db_session.delete(org_b)
        db_session.commit()


def test_whatsapp_explicit_connection_id_dev_path_unaffected(client, db_session):
    """With no per-org routing configured anywhere, an explicit connection_id
    still wins regardless of the To number (legacy single-tenant dev path)."""
    from app.main import _resolve_whatsapp_connection
    from app.models import Connection

    conn = Connection(name="dev", db_type="sqlite", database="dev.db", username="",
                      encrypted_password="", status="connected")
    db_session.add(conn)
    db_session.commit()
    db_session.refresh(conn)

    resolved = _resolve_whatsapp_connection(db_session, "whatsapp:+15557654321", conn.id)
    assert resolved is not None and resolved.id == conn.id


# ---------- Cloud connector adds no new IDOR surface ----------

def test_bigquery_connection_cross_org_get_is_404(client, super_admin_token):
    """A BigQuery connection created in org A is invisible (404) to org B — the
    new cloud db_type flows through get_owned_connection exactly like every other
    connection, so it adds no new cross-org read surface."""
    a = _build_org(client, "A")
    b = _build_org(client, "B")

    r = client.post("/connections", json={
        "name": "bq-orgA", "db_type": "bigquery", "project": "projA", "dataset": "ds",
        "service_account_json": '{"type": "service_account", "private_key": "SECRET-A"}',
    }, headers=_auth(a["admin_token"]))
    assert r.status_code == 200, r.text
    bq_id = r.json()["id"]

    # Org B admin fetching org A's connection -> 404, not the row.
    r = client.get(f"/connections/{bq_id}/access-groups", headers=_auth(b["admin_token"]))
    assert r.status_code == 404, r.text

    # super_admin bypasses org scoping.
    r = client.get(f"/connections/{bq_id}/access-groups", headers=_auth(super_admin_token))
    assert r.status_code == 200, r.text


# ---------- Per-route status discipline: create_session cross-org -> 403 ----------

def test_create_session_cross_org_is_403(client):
    a = _build_org(client, "A")
    b = _build_org(client, "B")
    # Org A member trying to open a session on org B's connection -> 403 (current posture).
    r = client.post(f"/chat/sessions?connection_id={b['conn_id']}", headers=_auth(a["member_token"]))
    assert r.status_code == 403, r.text
