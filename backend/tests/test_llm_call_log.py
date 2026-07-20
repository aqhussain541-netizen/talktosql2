"""
Per-LLM-call capture (models.LLMCallLog) + the super_admin-only viewing surface.

- Every LLM call in /chat/query is recorded (prompt/response/tokens/latency).
- GET /audit-log/{id}/llm-calls is super_admin ONLY (org_admin/member -> 403).
- super_admin can filter /audit-log by organization_id.
- The capture-all toggle is super_admin only.
- Retention sweep hard-deletes >30d rows and scrubs text on old ok/non-downvoted
  rows while keeping it for errored/downvoted ones.
- organization_id on each LLMCallLog is stamped from the querying user.
"""
import datetime
import random
import sqlite3

from conftest import create_test_user


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _make_customer_db(tmp_path, name):
    path = tmp_path / name
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE widgets (id INTEGER PRIMARY KEY, name TEXT)")
    conn.executemany("INSERT INTO widgets (name) VALUES (?)", [("foo",), ("bar",)])
    conn.commit()
    conn.close()
    return str(path)


def _fake_generate_sql(question, semantic_context, model=None, system_prompt=None,
                       provider=None, call_sink=None, **kwargs):
    if call_sink is not None:
        call_sink.append({"call_type": "sql_generation", "provider": "fake", "model": "fake",
                          "prompt_text": f"GENPROMPT::{question}", "response_text": '{"sql":"SELECT..."}',
                          "input_tokens": 10, "output_tokens": 5, "latency_ms": 11})
    return {"sql": "SELECT id, name FROM widgets", "needs_clarification": False,
            "clarification_question": "", "input_tokens": 10, "output_tokens": 5, "model": "fake"}


def _fake_generate_sql_blocked(question, semantic_context, model=None, system_prompt=None,
                               provider=None, call_sink=None, **kwargs):
    # Records a call, then returns a non-SELECT so the validator BLOCKS it (status="blocked").
    if call_sink is not None:
        call_sink.append({"call_type": "sql_generation", "provider": "fake", "model": "fake",
                          "prompt_text": f"GENPROMPT::{question}", "response_text": "DELETE FROM widgets",
                          "input_tokens": 7, "output_tokens": 3, "latency_ms": 9})
    return {"sql": "DELETE FROM widgets", "needs_clarification": False,
            "clarification_question": "", "input_tokens": 7, "output_tokens": 3, "model": "fake"}


def _fake_summarize(question, columns, rows, model=None, provider=None, channel="web",
                    call_sink=None, **kwargs):
    if call_sink is not None:
        call_sink.append({"call_type": "summary", "provider": "fake", "model": "fake",
                          "prompt_text": "SUMPROMPT", "response_text": "a short summary",
                          "input_tokens": 3, "output_tokens": 2, "latency_ms": 4})
    return "a short summary"


def _run_query(client, token, tmp_path, dbname="cust.db", question="show widgets"):
    dbpath = _make_customer_db(tmp_path, dbname)
    cid = client.post("/connections", json={"name": dbname, "db_type": "sqlite", "database": dbpath},
                      headers=_auth(token)).json()["id"]
    sid = client.post(f"/chat/sessions?connection_id={cid}", headers=_auth(token)).json()["id"]
    resp = client.post("/chat/query", json={"connection_id": cid, "session_id": sid, "question": question},
                       headers=_auth(token))
    return resp, cid


def test_records_two_calls_and_super_admin_can_read(client, super_admin_token, org_admin_a, tmp_path, monkeypatch):
    monkeypatch.setattr("app.main.generate_sql", _fake_generate_sql)
    monkeypatch.setattr("app.main.summarize_result", _fake_summarize)
    resp, _ = _run_query(client, org_admin_a["token"], tmp_path)
    assert resp.status_code == 200, resp.text
    qid = resp.json()["query_log_id"]

    r = client.get(f"/audit-log/{qid}/llm-calls", headers=_auth(super_admin_token))
    assert r.status_code == 200
    body = r.json()
    assert body["count"] == 2  # sql_generation + summary
    types = {c["call_type"] for c in body["calls"]}
    assert types == {"sql_generation", "summary"}
    gen = next(c for c in body["calls"] if c["call_type"] == "sql_generation")
    assert gen["prompt_text"].startswith("GENPROMPT::")
    assert gen["latency_ms"] == 11


def test_llm_calls_endpoint_is_super_admin_only(client, super_admin_token, org_admin_a, tmp_path, monkeypatch):
    monkeypatch.setattr("app.main.generate_sql", _fake_generate_sql)
    monkeypatch.setattr("app.main.summarize_result", _fake_summarize)
    resp, _ = _run_query(client, org_admin_a["token"], tmp_path)
    qid = resp.json()["query_log_id"]

    # super_admin: allowed
    assert client.get(f"/audit-log/{qid}/llm-calls", headers=_auth(super_admin_token)).status_code == 200
    # org_admin (even the one who ran the query!) : 403 — role-gated, not org-gated
    assert client.get(f"/audit-log/{qid}/llm-calls", headers=_auth(org_admin_a["token"])).status_code == 403
    # plain member: 403
    _, member_tok, _ = create_test_user(role="member")
    assert client.get(f"/audit-log/{qid}/llm-calls", headers=_auth(member_tok)).status_code == 403


def test_no_summary_call_when_rows_not_sent(client, super_admin_token, org_admin_a, tmp_path, monkeypatch):
    monkeypatch.setattr("app.main.generate_sql", _fake_generate_sql)
    monkeypatch.setattr("app.main.summarize_result", _fake_summarize)
    # connection with send_result_rows_to_llm off -> only the sql_generation call
    dbpath = _make_customer_db(tmp_path, "noflag.db")
    cid = client.post("/connections", json={"name": "noflag", "db_type": "sqlite", "database": dbpath,
                                            "send_result_rows_to_llm": False}, headers=_auth(org_admin_a["token"])).json()["id"]
    sid = client.post(f"/chat/sessions?connection_id={cid}", headers=_auth(org_admin_a["token"])).json()["id"]
    resp = client.post("/chat/query", json={"connection_id": cid, "session_id": sid, "question": "hi"},
                       headers=_auth(org_admin_a["token"]))
    qid = resp.json()["query_log_id"]
    body = client.get(f"/audit-log/{qid}/llm-calls", headers=_auth(super_admin_token)).json()
    assert body["count"] == 1
    assert body["calls"][0]["call_type"] == "sql_generation"


def test_capture_on_blocked_query_keeps_text(client, super_admin_token, org_admin_a, tmp_path, monkeypatch):
    monkeypatch.setattr("app.main.generate_sql", _fake_generate_sql_blocked)
    monkeypatch.setattr("app.main.summarize_result", _fake_summarize)
    resp, _ = _run_query(client, org_admin_a["token"], tmp_path, dbname="blocked.db")
    assert resp.status_code == 400  # validator blocked the DELETE

    # find the blocked query's log id via the super_admin audit log, then its calls
    logs = client.get("/audit-log", headers=_auth(super_admin_token)).json()
    entries = logs["items"]
    blocked = [e for e in entries if e.get("status") == "blocked"]
    assert blocked, "blocked query should be in the audit log"
    qid = blocked[0]["query_log_id"]
    calls = client.get(f"/audit-log/{qid}/llm-calls", headers=_auth(super_admin_token)).json()
    assert calls["count"] >= 1
    assert calls["calls"][0]["prompt_text"] is not None
    assert calls["calls"][0]["response_text"] is not None


def test_org_filter_narrows_to_one_org(client, super_admin_token, org_admin_a, org_admin_b, tmp_path, monkeypatch):
    monkeypatch.setattr("app.main.generate_sql", _fake_generate_sql)
    monkeypatch.setattr("app.main.summarize_result", _fake_summarize)
    ra, _ = _run_query(client, org_admin_a["token"], tmp_path, dbname="a.db", question="qA")
    rb, _ = _run_query(client, org_admin_b["token"], tmp_path, dbname="b.db", question="qB")
    qa, qb = ra.json()["query_log_id"], rb.json()["query_log_id"]

    def _ids(resp):
        return {e["query_log_id"] for e in resp.json()["items"]}

    only_a = _ids(client.get(f"/audit-log?organization_id={org_admin_a['org_id']}", headers=_auth(super_admin_token)))
    assert qa in only_a and qb not in only_a
    only_b = _ids(client.get(f"/audit-log?organization_id={org_admin_b['org_id']}", headers=_auth(super_admin_token)))
    assert qb in only_b and qa not in only_b
    # org_admin_a cannot widen to org B — param ignored, still only own org
    a_view = _ids(client.get(f"/audit-log?organization_id={org_admin_b['org_id']}", headers=_auth(org_admin_a["token"])))
    assert qb not in a_view


def test_capture_all_toggle_is_super_admin_only(client, super_admin_token, admin_token):
    assert client.patch("/settings/capture-all-llm-calls", json={"enabled": True}, headers=_auth(admin_token)).status_code == 403
    _, member_tok, _ = create_test_user(role="member")
    assert client.patch("/settings/capture-all-llm-calls", json={"enabled": True}, headers=_auth(member_tok)).status_code == 403
    r = client.patch("/settings/capture-all-llm-calls", json={"enabled": True}, headers=_auth(super_admin_token))
    assert r.status_code == 200 and r.json()["enabled"] is True
    assert client.get("/settings/capture-all-llm-calls", headers=_auth(super_admin_token)).json()["enabled"] is True
    client.patch("/settings/capture-all-llm-calls", json={"enabled": False}, headers=_auth(super_admin_token))


def test_audit_log_list_never_exposes_raw_text(client, super_admin_token, org_admin_a, tmp_path, monkeypatch):
    # The light list must NEVER carry prompt/response text — that's the whole
    # point of gating it behind the separate super_admin /llm-calls endpoint.
    monkeypatch.setattr("app.main.generate_sql", _fake_generate_sql)
    monkeypatch.setattr("app.main.summarize_result", _fake_summarize)
    _run_query(client, org_admin_a["token"], tmp_path)
    items = client.get("/audit-log", headers=_auth(super_admin_token)).json()["items"]
    assert items
    for it in items:
        assert "prompt_text" not in it
        assert "response_text" not in it


def test_capture_all_skips_scrub(client, super_admin_token):
    # With the global toggle ON, pass-(b) scrub is skipped even for old ok rows.
    from app.models import SessionLocal, LLMCallLog, QueryLog, AppSetting, _sweep_llm_call_logs
    now = datetime.datetime.utcnow()
    db = SessionLocal()
    try:
        row = db.query(AppSetting).get("capture_all_llm_calls")
        if row:
            row.value = "true"
        else:
            db.add(AppSetting(key="capture_all_llm_calls", value="true"))
        uid, _, _ = create_test_user(role="member")
        q = QueryLog(user_id=uid, question="x", status="ok", feedback=None)
        db.add(q); db.commit(); db.refresh(q)
        c = LLMCallLog(query_log_id=q.id, organization_id=None, call_type="sql_generation",
                       provider="p", model="m", prompt_text="keep me", response_text="keep me",
                       input_tokens=1, output_tokens=1, latency_ms=1,
                       created_at=now - datetime.timedelta(days=10))  # past grace
        db.add(c); db.commit(); db.refresh(c)
        cid = c.id
        _sweep_llm_call_logs()
        db.expire_all()
        # toggle on => not scrubbed
        assert db.query(LLMCallLog).get(cid).prompt_text == "keep me"
    finally:
        # restore toggle off so other tests aren't affected
        row = db.query(AppSetting).get("capture_all_llm_calls")
        if row:
            row.value = "false"
            db.commit()
        db.close()


def test_stamped_org_matches_querying_user(client, org_admin_a, tmp_path, monkeypatch):
    monkeypatch.setattr("app.main.generate_sql", _fake_generate_sql)
    monkeypatch.setattr("app.main.summarize_result", _fake_summarize)
    resp, _ = _run_query(client, org_admin_a["token"], tmp_path)
    qid = resp.json()["query_log_id"]
    from app.models import SessionLocal, LLMCallLog
    db = SessionLocal()
    try:
        rows = db.query(LLMCallLog).filter(LLMCallLog.query_log_id == qid).all()
        assert rows and all(r.organization_id == org_admin_a["org_id"] for r in rows)
    finally:
        db.close()


def test_retention_sweep_deletes_old_and_scrubs_ok_text():
    from app.models import SessionLocal, LLMCallLog, QueryLog, _sweep_llm_call_logs
    db = SessionLocal()
    now = datetime.datetime.utcnow()
    try:
        uid, _, _ = create_test_user(role="member")

        def _q(status, feedback):
            q = QueryLog(user_id=uid, question="x", status=status, feedback=feedback)
            db.add(q); db.commit(); db.refresh(q)
            return q.id

        q_ok = _q("ok", None)
        q_err = _q("error", None)
        q_down = _q("ok", "down")

        def _call(qid, age_days, text="secret prompt"):
            c = LLMCallLog(query_log_id=qid, organization_id=None, call_type="sql_generation",
                           provider="p", model="m", prompt_text=text, response_text=text,
                           input_tokens=1, output_tokens=1, latency_ms=1,
                           created_at=now - datetime.timedelta(days=age_days))
            db.add(c); db.commit(); db.refresh(c)
            return c.id

        very_old = _call(q_ok, 40)      # > 30d -> hard deleted
        grace_ok = _call(q_ok, 10)      # ok + old -> text scrubbed, row kept
        grace_err = _call(q_err, 10)    # errored -> text kept
        grace_down = _call(q_down, 10)  # downvoted -> text kept
        recent = _call(q_ok, 1)         # within grace -> text kept

        _sweep_llm_call_logs()
        db.expire_all()

        assert db.query(LLMCallLog).get(very_old) is None
        assert db.query(LLMCallLog).get(grace_ok).prompt_text is None
        assert db.query(LLMCallLog).get(grace_err).prompt_text is not None
        assert db.query(LLMCallLog).get(grace_down).prompt_text is not None
        assert db.query(LLMCallLog).get(recent).prompt_text is not None
    finally:
        db.close()
