"""
Scheduled Reports HTTP surface (main.py): owner-scoped CRUD + IDOR posture,
un-spoofable ownership stamping, validation 422s, and the shared-secret tick
endpoint (/internal/run-scheduled).
"""
import random

from conftest import create_test_user, _make_org_admin


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _mk_conn(client, token, name=None):
    name = name or f"conn_{random.randint(1, 10**9)}"
    r = client.post("/connections", json={"name": name, "db_type": "sqlite", "database": "x.db"},
                    headers=_auth(token))
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _valid_body(conn_id, **overrides):
    body = {
        "connection_id": conn_id,
        "question": "total sales this month",
        "title": "Monthly sales",
        "frequency": "daily",
        "hour": 8,
        "minute": 30,
        "channel": "email",
    }
    body.update(overrides)
    return body


def test_crud_happy_path(client, admin_token):
    conn_id = _mk_conn(client, admin_token)

    created = client.post("/scheduled-reports", json=_valid_body(conn_id), headers=_auth(admin_token))
    assert created.status_code == 200, created.text
    rid = created.json()["id"]
    assert created.json()["next_run_at"] is not None
    assert created.json()["is_active"] is True

    listed = client.get("/scheduled-reports", headers=_auth(admin_token))
    assert listed.status_code == 200
    assert any(r["id"] == rid for r in listed.json())

    got = client.get(f"/scheduled-reports/{rid}", headers=_auth(admin_token))
    assert got.status_code == 200
    assert got.json()["title"] == "Monthly sales"

    patched = client.patch(f"/scheduled-reports/{rid}", json={"is_active": False, "hour": 10},
                           headers=_auth(admin_token))
    assert patched.status_code == 200
    assert patched.json()["is_active"] is False
    assert patched.json()["hour"] == 10

    deleted = client.delete(f"/scheduled-reports/{rid}", headers=_auth(admin_token))
    assert deleted.status_code == 200
    assert client.get(f"/scheduled-reports/{rid}", headers=_auth(admin_token)).status_code == 404


def test_ownership_404_cross_user(client, admin_token):
    conn_id = _mk_conn(client, admin_token)
    created = client.post("/scheduled-reports", json=_valid_body(conn_id), headers=_auth(admin_token))
    rid = created.json()["id"]

    _, other_token, _ = create_test_user(name="Other")
    assert client.get(f"/scheduled-reports/{rid}", headers=_auth(other_token)).status_code == 404
    assert client.patch(f"/scheduled-reports/{rid}", json={"hour": 1}, headers=_auth(other_token)).status_code == 404
    assert client.delete(f"/scheduled-reports/{rid}", headers=_auth(other_token)).status_code == 404
    # Other user's list never shows it.
    assert all(r["id"] != rid for r in client.get("/scheduled-reports", headers=_auth(other_token)).json())


def test_create_against_cross_org_connection_404(client, org_admin_a, org_admin_b):
    # Connection owned by org A; org B admin must not be able to schedule against it.
    conn_a = _mk_conn(client, org_admin_a["token"])
    r = client.post("/scheduled-reports", json=_valid_body(conn_a), headers=_auth(org_admin_b["token"]))
    assert r.status_code == 404


def test_create_against_missing_connection_404(client, admin_token):
    r = client.post("/scheduled-reports", json=_valid_body(999999), headers=_auth(admin_token))
    assert r.status_code == 404


def test_ownership_not_spoofable_via_body(client, org_admin_a):
    conn_id = _mk_conn(client, org_admin_a["token"])
    # Attempt to inject user_id/organization_id — they're not model fields, so
    # they're ignored; the report is stamped from the authenticated caller.
    body = _valid_body(conn_id)
    body["user_id"] = 999999
    body["organization_id"] = 424242
    r = client.post("/scheduled-reports", json=body, headers=_auth(org_admin_a["token"]))
    assert r.status_code == 200
    rid = r.json()["id"]

    # A different org's admin cannot see it -> it was stamped to org A, not 424242.
    from app.models import SessionLocal, ScheduledReport
    db = SessionLocal()
    try:
        row = db.query(ScheduledReport).get(rid)
        assert row.user_id == org_admin_a["user_id"]
        assert row.organization_id == org_admin_a["org_id"]
    finally:
        db.close()


def test_validation_422s(client, admin_token):
    conn_id = _mk_conn(client, admin_token)

    # weekly without day_of_week
    r = client.post("/scheduled-reports", json=_valid_body(conn_id, frequency="weekly"),
                    headers=_auth(admin_token))
    assert r.status_code == 422

    # bad frequency
    r = client.post("/scheduled-reports", json=_valid_body(conn_id, frequency="hourly"),
                    headers=_auth(admin_token))
    assert r.status_code == 422

    # bad channel
    r = client.post("/scheduled-reports", json=_valid_body(conn_id, channel="carrier-pigeon"),
                    headers=_auth(admin_token))
    assert r.status_code == 422

    # whatsapp channel without a number
    r = client.post("/scheduled-reports", json=_valid_body(conn_id, channel="whatsapp", recipient_whatsapp=None),
                    headers=_auth(admin_token))
    assert r.status_code == 422

    # hour out of range
    r = client.post("/scheduled-reports", json=_valid_body(conn_id, hour=25),
                    headers=_auth(admin_token))
    assert r.status_code == 422


def test_whatsapp_channel_with_number_ok(client, admin_token):
    conn_id = _mk_conn(client, admin_token)
    r = client.post("/scheduled-reports",
                    json=_valid_body(conn_id, channel="whatsapp", recipient_whatsapp="+15551230000"),
                    headers=_auth(admin_token))
    assert r.status_code == 200


def test_tick_no_secret_403(client, monkeypatch):
    # A secret IS configured, but the caller sends none.
    monkeypatch.setattr("app.main.settings.SCHEDULER_TICK_SECRET", "s3cr3t")
    r = client.post("/internal/run-scheduled")
    assert r.status_code == 403


def test_tick_wrong_secret_403(client, monkeypatch):
    monkeypatch.setattr("app.main.settings.SCHEDULER_TICK_SECRET", "s3cr3t")
    r = client.post("/internal/run-scheduled", headers={"X-Scheduler-Secret": "nope"})
    assert r.status_code == 403


def test_tick_correct_secret_runs(client, monkeypatch):
    monkeypatch.setattr("app.main.settings.SCHEDULER_TICK_SECRET", "s3cr3t")
    called = {}

    def _fake_run(db, now):
        called["ran"] = True
        return {"claimed": 0, "delivered": 0, "skipped": 0, "failed": 0}

    monkeypatch.setattr("app.main.scheduler.run_due_reports", _fake_run)
    r = client.post("/internal/run-scheduled", headers={"X-Scheduler-Secret": "s3cr3t"})
    assert r.status_code == 200
    assert called.get("ran") is True
    assert r.json()["claimed"] == 0


def test_tick_unconfigured_in_prod_503(client, monkeypatch):
    monkeypatch.setattr("app.main.settings.SCHEDULER_TICK_SECRET", "")
    monkeypatch.setattr("app.main.settings.ENV", "production")
    r = client.post("/internal/run-scheduled", headers={"X-Scheduler-Secret": "anything"})
    assert r.status_code == 503


def test_run_now_owner_only(client, admin_token):
    conn_id = _mk_conn(client, admin_token)
    created = client.post("/scheduled-reports", json=_valid_body(conn_id), headers=_auth(admin_token))
    rid = created.json()["id"]

    # Owner can invoke run-now (delivery unconfigured => recorded as a
    # delivery_failed status, but the endpoint itself returns 200).
    r = client.post(f"/scheduled-reports/{rid}/run-now", headers=_auth(admin_token))
    assert r.status_code == 200
    assert "status" in r.json()

    # A different user gets 404 (IDOR).
    _, other_token, _ = create_test_user(name="Other2")
    assert client.post(f"/scheduled-reports/{rid}/run-now", headers=_auth(other_token)).status_code == 404


# --- recipient validation (spam/phishing-relay hardening) ---

def test_invalid_recipient_email_rejected(client, admin_token):
    conn_id = _mk_conn(client, admin_token)
    for bad in ["not-an-email", "a@b", "foo@bar", "x@y.z\nBcc: victim@evil.com", "a b@c.com"]:
        r = client.post("/scheduled-reports",
                        json=_valid_body(conn_id, channel="email", recipient_email=bad),
                        headers=_auth(admin_token))
        assert r.status_code == 422, f"expected 422 for {bad!r}, got {r.status_code}"


def test_valid_recipient_email_accepted(client, admin_token):
    conn_id = _mk_conn(client, admin_token)
    r = client.post("/scheduled-reports",
                    json=_valid_body(conn_id, channel="email", recipient_email="ops@example.com"),
                    headers=_auth(admin_token))
    assert r.status_code == 200, r.text


def test_invalid_recipient_whatsapp_rejected(client, admin_token):
    conn_id = _mk_conn(client, admin_token)
    for bad in ["12345", "+0123456789", "notanumber", "+1 415 555 1234", "555-1234"]:
        r = client.post("/scheduled-reports",
                        json=_valid_body(conn_id, channel="whatsapp", recipient_whatsapp=bad),
                        headers=_auth(admin_token))
        assert r.status_code == 422, f"expected 422 for {bad!r}, got {r.status_code}"


def test_valid_e164_whatsapp_accepted(client, admin_token):
    conn_id = _mk_conn(client, admin_token)
    r = client.post("/scheduled-reports",
                    json=_valid_body(conn_id, channel="whatsapp", recipient_whatsapp="+14155238886"),
                    headers=_auth(admin_token))
    assert r.status_code == 200, r.text


def test_newline_in_title_stripped(client, admin_token):
    conn_id = _mk_conn(client, admin_token)
    r = client.post("/scheduled-reports",
                    json=_valid_body(conn_id, title="Sales\nBcc: evil@x.com"),
                    headers=_auth(admin_token))
    assert r.status_code == 200, r.text
    assert "\n" not in r.json()["title"] and "\r" not in r.json()["title"]


def test_patch_invalid_recipient_email_rejected(client, admin_token):
    conn_id = _mk_conn(client, admin_token)
    rid = client.post("/scheduled-reports", json=_valid_body(conn_id), headers=_auth(admin_token)).json()["id"]
    r = client.patch(f"/scheduled-reports/{rid}", json={"recipient_email": "bad\nheader@x.com"},
                     headers=_auth(admin_token))
    assert r.status_code == 422
