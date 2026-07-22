"""
Scheduled Reports fire-time core (app/scheduler.py). Clock is injected; the LLM
(generate_sql) and the senders are mocked; execute_query runs for real against a
throwaway SQLite customer DB so the REAL authorize+execute pipeline (blocked
columns, own_row row-level filtering) is exercised at fire time under the owner.
"""
import csv
import io
import datetime
import random
import sqlite3

from app.models import (
    SessionLocal, User, Connection, Organization, ScheduledReport, ScheduledReportRun,
    AccessRule, UserIdentityMap, ConnectionAccess,
)
from app.auth import hash_password
from app import scheduler


# --- fixtures / helpers -----------------------------------------------------

def _mk_customer_db(tmp_path, name=None):
    name = name or f"cust_{random.randint(1, 10**9)}.db"
    path = tmp_path / name
    c = sqlite3.connect(str(path))
    c.execute("CREATE TABLE sales (id INTEGER PRIMARY KEY, amount INTEGER, owner_email TEXT, secret TEXT)")
    c.executemany(
        "INSERT INTO sales (amount, owner_email, secret) VALUES (?,?,?)",
        [(100, "a@x.com", "s1"), (200, "b@x.com", "s2"), (300, "a@x.com", "s3")],
    )
    c.commit()
    c.close()
    return str(path)


def _mk_user(is_active=True, org_id=None, group="user"):
    db = SessionLocal()
    try:
        u = User(
            email=f"sched_{random.randint(1, 10**9)}@t.com", name="U",
            password_hash=hash_password("x"), group=group, role="member",
            organization_id=org_id, is_active=is_active,
        )
        db.add(u)
        db.commit()
        db.refresh(u)
        return u.id, u.email
    finally:
        db.close()


def _mk_connection(owner_id, path, org_id=None):
    db = SessionLocal()
    try:
        conn = Connection(
            owner_id=owner_id, organization_id=org_id, name="c",
            db_type="sqlite", database=path, status="connected",
        )
        db.add(conn)
        db.commit()
        db.refresh(conn)
        return conn.id
    finally:
        db.close()


def _mk_report(user_id, conn_id, org_id=None, next_run_at=None, channel="email",
               recipient_email="dest@x.com", recipient_whatsapp="+15550001111",
               question="list sales", frequency="daily", hour=8, minute=0, day_of_week=None,
               is_active=True):
    db = SessionLocal()
    try:
        r = ScheduledReport(
            user_id=user_id, organization_id=org_id, connection_id=conn_id,
            source_type="question", question=question, title="My report",
            frequency=frequency, hour=hour, minute=minute, day_of_week=day_of_week,
            channel=channel, recipient_email=recipient_email,
            recipient_whatsapp=recipient_whatsapp, is_active=is_active,
            next_run_at=next_run_at,
        )
        db.add(r)
        db.commit()
        db.refresh(r)
        return r.id
    finally:
        db.close()


def _fake_generate_sql_factory(sql):
    def _fake(question, semantic_context, model=None, system_prompt=None, provider=None, **kwargs):
        return {"sql": sql, "needs_clarification": False, "clarification_question": "",
                "input_tokens": 10, "output_tokens": 5, "model": "fake"}
    return _fake


def _report_row(report_id):
    db = SessionLocal()
    try:
        return db.query(ScheduledReport).get(report_id)
    finally:
        db.close()


def _runs_for(report_id):
    db = SessionLocal()
    try:
        return db.query(ScheduledReportRun).filter(
            ScheduledReportRun.scheduled_report_id == report_id
        ).all()
    finally:
        db.close()


# --- tests ------------------------------------------------------------------

def test_compute_next_run_at_daily_utc():
    after = datetime.datetime(2026, 7, 21, 9, 0, 0)
    # 08:00 already passed today -> tomorrow 08:00
    nxt = scheduler._compute_next_run_at("daily", 8, 0, None, after)
    assert nxt == datetime.datetime(2026, 7, 22, 8, 0, 0)
    # 10:30 still ahead today
    nxt2 = scheduler._compute_next_run_at("daily", 10, 30, None, after)
    assert nxt2 == datetime.datetime(2026, 7, 21, 10, 30, 0)


def test_compute_next_run_at_weekly_utc():
    # 2026-07-21 is a Tuesday (weekday()==1). Next Monday (0) at 09:00.
    after = datetime.datetime(2026, 7, 21, 12, 0, 0)
    nxt = scheduler._compute_next_run_at("weekly", 9, 0, 0, after)
    assert nxt.weekday() == 0
    assert nxt == datetime.datetime(2026, 7, 27, 9, 0, 0)
    # Same weekday later today -> still today.
    nxt2 = scheduler._compute_next_run_at("weekly", 15, 0, 1, after)
    assert nxt2 == datetime.datetime(2026, 7, 21, 15, 0, 0)


def test_due_report_runs_and_delivers(client, tmp_path, monkeypatch):
    path = _mk_customer_db(tmp_path)
    uid, _ = _mk_user()
    cid = _mk_connection(uid, path)
    now = datetime.datetime.utcnow()
    rid = _mk_report(uid, cid, next_run_at=now - datetime.timedelta(minutes=5), channel="email")

    monkeypatch.setattr("app.main.generate_sql", _fake_generate_sql_factory("SELECT id, amount FROM sales"))
    sent = []
    monkeypatch.setattr("app.email_sender.send_email",
                        lambda to, subject, html_body, csv_attachment=None, csv_filename="report.csv":
                        sent.append({"to": to, "csv": csv_attachment}))

    db = SessionLocal()
    try:
        summary = scheduler.run_due_reports(db, now)
    finally:
        db.close()

    assert summary["claimed"] == 1
    assert summary["delivered"] == 1
    assert len(sent) == 1
    assert sent[0]["to"] == "dest@x.com"

    r = _report_row(rid)
    assert r.last_status == "ok"
    assert r.next_run_at > now  # advanced
    runs = _runs_for(rid)
    assert len(runs) == 1 and runs[0].status == "ok"


def test_not_yet_due_skipped(client, tmp_path, monkeypatch):
    path = _mk_customer_db(tmp_path)
    uid, _ = _mk_user()
    cid = _mk_connection(uid, path)
    now = datetime.datetime.utcnow()
    rid = _mk_report(uid, cid, next_run_at=now + datetime.timedelta(hours=1))

    called = []
    monkeypatch.setattr("app.main.generate_sql",
                        lambda *a, **k: called.append(1) or _fake_generate_sql_factory("SELECT 1")(*a, **k))
    monkeypatch.setattr("app.email_sender.send_email",
                        lambda **k: called.append("email"))

    db = SessionLocal()
    try:
        summary = scheduler.run_due_reports(db, now)
    finally:
        db.close()

    assert summary["claimed"] == 0
    assert called == []
    assert _report_row(rid).last_status is None


def test_runs_under_owner_own_row_scope(client, tmp_path, monkeypatch):
    path = _mk_customer_db(tmp_path)
    uid, email = _mk_user(group="user")
    cid = _mk_connection(uid, path)

    # own_row rule on sales + an identity mapping tying this user to a@x.com.
    db = SessionLocal()
    try:
        db.add(AccessRule(connection_id=cid, table_name="sales", column_name="*",
                          rule_type="own_row", owner_column="owner_email", applies_to_group="user"))
        db.add(UserIdentityMap(user_id=uid, connection_id=cid, table_name="sales",
                               match_column="owner_email", match_value="a@x.com"))
        db.commit()
    finally:
        db.close()

    now = datetime.datetime.utcnow()
    rid = _mk_report(uid, cid, next_run_at=now - datetime.timedelta(minutes=1), channel="email")

    monkeypatch.setattr("app.main.generate_sql",
                        _fake_generate_sql_factory("SELECT id, amount, owner_email FROM sales"))
    captured = {}
    monkeypatch.setattr("app.email_sender.send_email",
                        lambda to, subject, html_body, csv_attachment=None, csv_filename="report.csv":
                        captured.update({"csv": csv_attachment}))

    db = SessionLocal()
    try:
        scheduler.run_due_reports(db, now)
    finally:
        db.close()

    assert _report_row(rid).last_status == "ok"
    parsed = list(csv.reader(io.StringIO(captured["csv"])))
    data_rows = parsed[1:]
    # Only the two a@x.com rows survive the row-level filter — b@x.com is excluded.
    assert len(data_rows) == 2
    assert all("a@x.com" in row for row in data_rows)


def test_blocked_column_enforced_at_fire_time(client, tmp_path, monkeypatch):
    path = _mk_customer_db(tmp_path)
    uid, _ = _mk_user(group="user")
    cid = _mk_connection(uid, path)

    db = SessionLocal()
    try:
        db.add(AccessRule(connection_id=cid, table_name="sales", column_name="secret",
                          rule_type="block", applies_to_group="user"))
        db.commit()
    finally:
        db.close()

    now = datetime.datetime.utcnow()
    rid = _mk_report(uid, cid, next_run_at=now - datetime.timedelta(minutes=1), channel="email")

    # The LLM (mocked) tries to select the blocked column — the fire-time gate
    # must reject it, so nothing is delivered.
    monkeypatch.setattr("app.main.generate_sql",
                        _fake_generate_sql_factory("SELECT id, amount, secret FROM sales"))
    sent = []
    monkeypatch.setattr("app.email_sender.send_email", lambda **k: sent.append(1))

    db = SessionLocal()
    try:
        summary = scheduler.run_due_reports(db, now)
    finally:
        db.close()

    assert summary["failed"] == 1
    assert sent == []
    assert _report_row(rid).last_status == "query_failed"


def test_disabled_owner_skipped_query_never_executed(client, tmp_path, monkeypatch):
    path = _mk_customer_db(tmp_path)
    uid, _ = _mk_user(is_active=False)
    cid = _mk_connection(uid, path)
    now = datetime.datetime.utcnow()
    rid = _mk_report(uid, cid, next_run_at=now - datetime.timedelta(minutes=1))

    gen_calls = []
    monkeypatch.setattr("app.main.generate_sql", lambda *a, **k: gen_calls.append(1))
    sent = []
    monkeypatch.setattr("app.email_sender.send_email", lambda **k: sent.append(1))

    db = SessionLocal()
    try:
        summary = scheduler.run_due_reports(db, now)
    finally:
        db.close()

    assert summary["skipped"] == 1
    assert gen_calls == []  # query NEVER executed for a disabled owner
    assert sent == []
    assert _report_row(rid).last_status == "skipped_disabled_owner"


def test_owner_lost_connection_access_skipped(client, tmp_path, monkeypatch):
    path = _mk_customer_db(tmp_path)
    uid, _ = _mk_user(group="user")
    cid = _mk_connection(uid, path)
    # Restrict the connection to a group the owner is NOT in.
    db = SessionLocal()
    try:
        db.add(ConnectionAccess(connection_id=cid, group="finance"))
        db.commit()
    finally:
        db.close()

    now = datetime.datetime.utcnow()
    rid = _mk_report(uid, cid, next_run_at=now - datetime.timedelta(minutes=1))

    gen_calls = []
    monkeypatch.setattr("app.main.generate_sql", lambda *a, **k: gen_calls.append(1))
    sent = []
    monkeypatch.setattr("app.email_sender.send_email", lambda **k: sent.append(1))

    db = SessionLocal()
    try:
        summary = scheduler.run_due_reports(db, now)
    finally:
        db.close()

    assert summary["skipped"] == 1
    assert gen_calls == []
    assert sent == []
    assert _report_row(rid).last_status == "skipped_no_access"


def test_double_fire_prevented(client, tmp_path, monkeypatch):
    path = _mk_customer_db(tmp_path)
    uid, _ = _mk_user()
    cid = _mk_connection(uid, path)
    now = datetime.datetime.utcnow()
    rid = _mk_report(uid, cid, next_run_at=now - datetime.timedelta(minutes=1), channel="email")

    monkeypatch.setattr("app.main.generate_sql", _fake_generate_sql_factory("SELECT id, amount FROM sales"))
    sent = []
    monkeypatch.setattr("app.email_sender.send_email", lambda **k: sent.append(1))

    db = SessionLocal()
    try:
        s1 = scheduler.run_due_reports(db, now)
        s2 = scheduler.run_due_reports(db, now)  # same clock -> already advanced past `now`
    finally:
        db.close()

    assert s1["claimed"] == 1
    assert s2["claimed"] == 0
    assert len(sent) == 1  # delivered exactly once


def test_delivery_failure_marked_not_crashed_second_still_delivers(client, tmp_path, monkeypatch):
    path = _mk_customer_db(tmp_path)
    uid, _ = _mk_user()
    cid = _mk_connection(uid, path)
    now = datetime.datetime.utcnow()
    rid_bad = _mk_report(uid, cid, next_run_at=now - datetime.timedelta(minutes=2),
                         channel="email", recipient_email="fail@x.com")
    rid_ok = _mk_report(uid, cid, next_run_at=now - datetime.timedelta(minutes=1),
                        channel="email", recipient_email="ok@x.com")

    monkeypatch.setattr("app.main.generate_sql", _fake_generate_sql_factory("SELECT id, amount FROM sales"))

    from app.email_sender import EmailDeliveryError

    def _send(to, subject, html_body, csv_attachment=None, csv_filename="report.csv"):
        if to == "fail@x.com":
            raise EmailDeliveryError("smtp exploded")

    monkeypatch.setattr("app.email_sender.send_email", _send)

    db = SessionLocal()
    try:
        summary = scheduler.run_due_reports(db, now)
    finally:
        db.close()

    assert summary["claimed"] == 2
    assert summary["failed"] == 1
    assert summary["delivered"] == 1
    assert _report_row(rid_bad).last_status == "delivery_failed"
    assert _report_row(rid_ok).last_status == "ok"


def test_channel_both_partial_failure(client, tmp_path, monkeypatch):
    path = _mk_customer_db(tmp_path)
    uid, _ = _mk_user()
    cid = _mk_connection(uid, path)
    now = datetime.datetime.utcnow()
    rid = _mk_report(uid, cid, next_run_at=now - datetime.timedelta(minutes=1),
                     channel="both", recipient_email="ok@x.com", recipient_whatsapp="+15550009999")

    monkeypatch.setattr("app.main.generate_sql", _fake_generate_sql_factory("SELECT id, amount FROM sales"))
    email_sent = []
    monkeypatch.setattr("app.email_sender.send_email",
                        lambda to, subject, html_body, csv_attachment=None, csv_filename="report.csv":
                        email_sent.append(to))

    from app.whatsapp_sender import WhatsAppDeliveryError

    def _wa(to_number, body, from_number=None):
        raise WhatsAppDeliveryError("twilio down")

    monkeypatch.setattr("app.whatsapp_sender.send_whatsapp", _wa)

    db = SessionLocal()
    try:
        summary = scheduler.run_due_reports(db, now)
    finally:
        db.close()

    # Email succeeded independently even though WhatsApp failed.
    assert email_sent == ["ok@x.com"]
    assert summary["failed"] == 1
    assert _report_row(rid).last_status == "delivery_failed"


def test_whatsapp_delivery_uses_reports_own_org_number(client, tmp_path, monkeypatch):
    """
    Regression: an org that has registered its own dedicated Twilio number
    (Organization.whatsapp_number, used to route INBOUND messages to the right
    connection — see main._resolve_whatsapp_connection) must have its
    scheduled reports sent OUT from that same number, not the platform-wide
    default. Otherwise a customer who replies to the report gets fail-safe
    rejected instead of routed back to their own org.
    """
    db = SessionLocal()
    try:
        org = Organization(name="Acme", slug=f"acme-{random.randint(1, 10**9)}", whatsapp_number="+19998887777")
        db.add(org)
        db.commit()
        db.refresh(org)
        org_id = org.id
    finally:
        db.close()

    path = _mk_customer_db(tmp_path)
    uid, _ = _mk_user(org_id=org_id)
    cid = _mk_connection(uid, path, org_id=org_id)
    now = datetime.datetime.utcnow()
    rid = _mk_report(uid, cid, org_id=org_id, next_run_at=now - datetime.timedelta(minutes=1),
                     channel="whatsapp", recipient_whatsapp="+15550009999")

    monkeypatch.setattr("app.main.generate_sql", _fake_generate_sql_factory("SELECT id, amount FROM sales"))
    calls = []

    def _wa(to_number, body, from_number=None):
        calls.append((to_number, from_number))

    monkeypatch.setattr("app.whatsapp_sender.send_whatsapp", _wa)

    db = SessionLocal()
    try:
        summary = scheduler.run_due_reports(db, now)
    finally:
        db.close()

    try:
        assert summary["delivered"] == 1
        assert calls == [("+15550009999", "+19998887777")]
    finally:
        # This is the only test in the suite that gives an Organization a real
        # whatsapp_number — leaving it in the shared test DB would flip
        # _resolve_whatsapp_connection's any_routing_configured to True for
        # every test that runs after this one in the same pytest session
        # (including unrelated tests in test_whatsapp.py that assume no org
        # has configured routing yet), so clean it up rather than leak it.
        db = SessionLocal()
        try:
            db.query(ScheduledReportRun).filter(ScheduledReportRun.scheduled_report_id == rid).delete(synchronize_session=False)
            db.query(ScheduledReport).filter(ScheduledReport.id == rid).delete(synchronize_session=False)
            db.query(Connection).filter(Connection.id == cid).delete(synchronize_session=False)
            db.query(User).filter(User.id == uid).delete(synchronize_session=False)
            db.query(Organization).filter(Organization.id == org_id).delete(synchronize_session=False)
            db.commit()
        finally:
            db.close()
