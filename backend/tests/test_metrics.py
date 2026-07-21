"""
Business Metrics / KPI layer tests.

Admins define canonical business metrics (name + SQL formula). A confirmed
metric's formula is injected into the LLM prompt so the model reuses the agreed
definition instead of guessing an aggregate. The formula is PROMPT-ONLY text —
never executed; the generated SQL still goes through sql_validator.py + the
read-only executor.

Coverage: CRUD + status, RBAC (member -> 403), tenant isolation (cross-org ->
404, proving fetch-then-ownership), sanitization, and prompt gating (only
confirmed metrics reach the LLM, section placed before the schema).

Cross-org assertions use TWO real Organization rows with distinct ids so the
checks are not vacuous (mirrors test_org_isolation.py).
"""
import random
import sqlite3

from conftest import create_test_user
from app.semantic_layer import build_semantic_context


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _create_connection(client, token, name="metric_conn"):
    r = client.post("/connections", json={
        "name": name, "db_type": "sqlite", "database": f"{name}_{random.randint(100000,999999)}.db",
    }, headers=_auth(token))
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _build_org(client, label):
    """Real Organization + org_admin + member + an owned connection (mirrors
    test_org_isolation.py's _build_org)."""
    from app.models import SessionLocal, Organization

    suffix = random.randint(1000000, 9999999)
    db = SessionLocal()
    try:
        org = Organization(name=f"MetricOrg {label} {suffix}", slug=f"metric-org-{label.lower()}-{suffix}")
        db.add(org)
        db.commit()
        db.refresh(org)
        org_id = org.id
    finally:
        db.close()

    admin_id, admin_token, _ = create_test_user(
        email=f"metric_admin_{label.lower()}_{suffix}@test.com", name=f"{label} Admin",
        group="admin", role="org_admin", organization_id=org_id,
    )
    member_id, member_token, _ = create_test_user(
        email=f"metric_member_{label.lower()}_{suffix}@test.com", name=f"{label} Member",
        group="user", role="member", organization_id=org_id,
    )
    conn_id = _create_connection(client, admin_token, f"{label.lower()}_metric_conn")
    return {
        "org_id": org_id, "admin_id": admin_id, "admin_token": admin_token,
        "member_id": member_id, "member_token": member_token, "conn_id": conn_id,
    }


def _seed_metric_orm(connection_id, name="orphan revenue", sql_expression="SUM(x)", status="confirmed"):
    """Insert a metric directly via the ORM (bypassing the API) — used to plant
    org B's metric so an org A admin acting on its id proves fetch-then-ownership."""
    from app.models import SessionLocal, BusinessMetric
    db = SessionLocal()
    try:
        m = BusinessMetric(connection_id=connection_id, name=name,
                           sql_expression=sql_expression, status=status)
        db.add(m)
        db.commit()
        db.refresh(m)
        return m.id
    finally:
        db.close()


# ---------- CRUD + status ----------

def test_add_metric_is_confirmed_by_default(client, admin_token):
    conn_id = _create_connection(client, admin_token)
    r = client.post("/metrics", json={
        "connection_id": conn_id, "name": "total revenue",
        "sql_expression": "SUM(orders.total_amount)", "table_name": "orders",
        "description": "gross sales", "synonyms": "sales, turnover",
    }, headers=_auth(admin_token))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "confirmed"
    assert body["name"] == "total revenue"
    assert body["sql_expression"] == "SUM(orders.total_amount)"


def test_list_update_review_delete(client, admin_token):
    conn_id = _create_connection(client, admin_token)
    created = client.post("/metrics", json={
        "connection_id": conn_id, "name": "avg order", "sql_expression": "AVG(orders.total)",
    }, headers=_auth(admin_token)).json()
    metric_id = created["id"]

    # list
    listed = client.get(f"/metrics/{conn_id}", headers=_auth(admin_token))
    assert listed.status_code == 200
    assert any(m["id"] == metric_id for m in listed.json())

    # update
    upd = client.patch(f"/metrics/{metric_id}", json={
        "connection_id": conn_id, "name": "average order value",
        "sql_expression": "AVG(orders.total_amount)", "table_name": "orders",
    }, headers=_auth(admin_token))
    assert upd.status_code == 200, upd.text
    assert upd.json()["name"] == "average order value"
    assert upd.json()["table_name"] == "orders"

    # review status change persists
    rev = client.patch(f"/metrics/{metric_id}/review", json={"status": "rejected"}, headers=_auth(admin_token))
    assert rev.status_code == 200
    assert rev.json()["status"] == "rejected"
    again = client.get(f"/metrics/{conn_id}", headers=_auth(admin_token)).json()
    assert next(m for m in again if m["id"] == metric_id)["status"] == "rejected"

    # delete
    d = client.delete(f"/metrics/{metric_id}", headers=_auth(admin_token))
    assert d.status_code == 200
    after = client.get(f"/metrics/{conn_id}", headers=_auth(admin_token)).json()
    assert all(m["id"] != metric_id for m in after)


def test_review_rejects_invalid_status(client, admin_token):
    conn_id = _create_connection(client, admin_token)
    metric_id = client.post("/metrics", json={
        "connection_id": conn_id, "name": "m", "sql_expression": "COUNT(*)",
    }, headers=_auth(admin_token)).json()["id"]
    r = client.patch(f"/metrics/{metric_id}/review", json={"status": "bogus"}, headers=_auth(admin_token))
    assert r.status_code == 400


# ---------- RBAC ----------

def test_member_cannot_list_metrics(client):
    a = _build_org(client, "A")
    r = client.get(f"/metrics/{a['conn_id']}", headers=_auth(a["member_token"]))
    assert r.status_code == 403


def test_member_cannot_add_metric(client):
    a = _build_org(client, "A")
    r = client.post("/metrics", json={
        "connection_id": a["conn_id"], "name": "x", "sql_expression": "COUNT(*)",
    }, headers=_auth(a["member_token"]))
    assert r.status_code == 403


# ---------- Tenant isolation (404, fetch-then-ownership) ----------

def test_cross_org_list_is_404(client):
    a = _build_org(client, "A")
    b = _build_org(client, "B")
    r = client.get(f"/metrics/{b['conn_id']}", headers=_auth(a["admin_token"]))
    assert r.status_code == 404


def test_cross_org_add_is_404(client):
    a = _build_org(client, "A")
    b = _build_org(client, "B")
    r = client.post("/metrics", json={
        "connection_id": b["conn_id"], "name": "x", "sql_expression": "COUNT(*)",
    }, headers=_auth(a["admin_token"]))
    assert r.status_code == 404


def test_cross_org_patch_review_delete_is_404(client, super_admin_token):
    a = _build_org(client, "A")
    b = _build_org(client, "B")
    # Seed org B's metric via ORM; org A admin acts on its id -> 404 each time.
    metric_id = _seed_metric_orm(b["conn_id"], name="B secret", sql_expression="SUM(b.amt)")

    r = client.patch(f"/metrics/{metric_id}", json={
        "connection_id": b["conn_id"], "name": "hijack", "sql_expression": "SUM(b.amt)",
    }, headers=_auth(a["admin_token"]))
    assert r.status_code == 404

    r = client.patch(f"/metrics/{metric_id}/review", json={"status": "rejected"}, headers=_auth(a["admin_token"]))
    assert r.status_code == 404

    r = client.delete(f"/metrics/{metric_id}", headers=_auth(a["admin_token"]))
    assert r.status_code == 404

    # super_admin positive control — bypasses org scoping.
    r = client.patch(f"/metrics/{metric_id}/review", json={"status": "rejected"}, headers=_auth(super_admin_token))
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "rejected"


# ---------- Sanitization ----------

def test_control_chars_stripped_from_sql_expression(client, admin_token):
    conn_id = _create_connection(client, admin_token)
    r = client.post("/metrics", json={
        "connection_id": conn_id, "name": "clean\x00metric",
        "sql_expression": "SUM(\x07orders.total)",
    }, headers=_auth(admin_token))
    assert r.status_code == 200, r.text
    assert "\x00" not in r.json()["name"]
    assert "\x07" not in r.json()["sql_expression"]
    assert r.json()["sql_expression"] == "SUM(orders.total)"


def test_oversized_definition_rejected(client, admin_token):
    conn_id = _create_connection(client, admin_token)
    r = client.post("/metrics", json={
        "connection_id": conn_id, "name": "big", "sql_expression": "x" * 2001,
    }, headers=_auth(admin_token))
    assert r.status_code == 400


def test_table_name_injection_rejected(client, admin_token):
    conn_id = _create_connection(client, admin_token)
    r = client.post("/metrics", json={
        "connection_id": conn_id, "name": "bad", "sql_expression": "COUNT(*)",
        "table_name": "orders; DROP TABLE users",
    }, headers=_auth(admin_token))
    assert r.status_code == 422


def test_empty_required_fields_rejected(client, admin_token):
    conn_id = _create_connection(client, admin_token)
    r = client.post("/metrics", json={
        "connection_id": conn_id, "name": "   ", "sql_expression": "COUNT(*)",
    }, headers=_auth(admin_token))
    assert r.status_code == 400


# ---------- Prompt gating (unit) ----------

def test_build_semantic_context_includes_metrics_before_schema():
    ctx = build_semantic_context(
        schema_text="TABLE orders (id, total_amount)",
        relationship_lines=[],
        glossary_text="",
        table_description_lines=[],
        metric_lines=["- total revenue: SUM(orders.total_amount)"],
    )
    assert "BUSINESS METRICS (canonical formulas" in ctx
    assert "SUM(orders.total_amount)" in ctx
    # Section must appear BEFORE the raw schema so the LLM sees the canonical
    # formula before it starts reasoning about columns.
    assert ctx.index("BUSINESS METRICS") < ctx.index("DATABASE SCHEMA:")


def test_build_semantic_context_omits_metrics_when_none_or_empty():
    for metric_lines in (None, []):
        ctx = build_semantic_context(
            schema_text="TABLE orders (id)", relationship_lines=[],
            glossary_text="", table_description_lines=[], metric_lines=metric_lines,
        )
        assert "BUSINESS METRICS" not in ctx


# ---------- Prompt gating (integration — only confirmed reaches the LLM) ----------

def _make_customer_db(tmp_path, name="metrics_customer.db"):
    path = tmp_path / name
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, total_amount INTEGER)")
    conn.executemany("INSERT INTO orders (total_amount) VALUES (?)", [(10,), (20,)])
    conn.commit()
    conn.close()
    return str(path)


def test_only_confirmed_metric_in_prompt(client, admin_token, tmp_path, monkeypatch):
    db_path = _make_customer_db(tmp_path)
    conn_id = client.post("/connections", json={
        "name": "metrics_prompt_conn", "db_type": "sqlite", "database": db_path,
        "send_result_rows_to_llm": False,
    }, headers=_auth(admin_token)).json()["id"]

    # Seed one confirmed + one suggested + one rejected metric.
    from app.models import SessionLocal, BusinessMetric
    db = SessionLocal()
    try:
        db.add(BusinessMetric(connection_id=conn_id, name="total revenue",
                              sql_expression="SUM(orders.total_amount)", status="confirmed"))
        db.add(BusinessMetric(connection_id=conn_id, name="suggested metric",
                              sql_expression="SUGGESTED_FORMULA_MARKER(x)", status="suggested"))
        db.add(BusinessMetric(connection_id=conn_id, name="rejected metric",
                              sql_expression="REJECTED_FORMULA_MARKER(x)", status="rejected"))
        db.commit()
    finally:
        db.close()

    captured = {}

    def fake_generate_sql(question, semantic_context, model=None, system_prompt=None, provider=None, **kwargs):
        captured["semantic_context"] = semantic_context
        return {"sql": "SELECT id, total_amount FROM orders", "needs_clarification": False,
                "clarification_question": "", "input_tokens": 10, "output_tokens": 5, "model": "fake"}

    monkeypatch.setattr("app.main.generate_sql", fake_generate_sql)

    session_id = client.post(f"/chat/sessions?connection_id={conn_id}", headers=_auth(admin_token)).json()["id"]
    r = client.post("/chat/query", json={
        "connection_id": conn_id, "session_id": session_id, "question": "what is total revenue",
    }, headers=_auth(admin_token))
    assert r.status_code == 200, r.text

    ctx = captured["semantic_context"]
    assert "SUM(orders.total_amount)" in ctx           # confirmed metric present
    assert "SUGGESTED_FORMULA_MARKER" not in ctx        # suggested never reaches LLM
    assert "REJECTED_FORMULA_MARKER" not in ctx         # rejected never reaches LLM


def test_metric_referencing_blocked_column_is_kept_out_of_prompt(client, admin_token, tmp_path, monkeypatch):
    """A confirmed metric whose formula names a column the requesting group has
    blocked must NOT be injected into the prompt — otherwise it re-introduces a
    column that column-level security stripped from the schema, and there is no
    downstream column re-check on the generated SQL."""
    db_path = _make_customer_db(tmp_path, name="blocked_col.db")
    conn_id = client.post("/connections", json={
        "name": "blocked_col_conn", "db_type": "sqlite", "database": db_path,
        "send_result_rows_to_llm": False,
    }, headers=_auth(admin_token)).json()["id"]

    from app.models import SessionLocal, BusinessMetric, AccessRule
    db = SessionLocal()
    try:
        # Block orders.total_amount for the "admin" group (the querying user's group).
        db.add(AccessRule(connection_id=conn_id, table_name="orders",
                          column_name="total_amount", rule_type="block",
                          applies_to_group="admin"))
        # A confirmed metric that references the blocked column.
        db.add(BusinessMetric(connection_id=conn_id, name="total revenue",
                              sql_expression="SUM(orders.total_amount)",
                              table_name="orders", status="confirmed"))
        # A confirmed metric that does NOT touch the blocked column — stays visible.
        db.add(BusinessMetric(connection_id=conn_id, name="order count",
                              sql_expression="COUNT(orders.id)",
                              table_name="orders", status="confirmed"))
        db.commit()
    finally:
        db.close()

    captured = {}

    def fake_generate_sql(question, semantic_context, model=None, system_prompt=None, provider=None, **kwargs):
        captured["semantic_context"] = semantic_context
        return {"sql": "SELECT id FROM orders", "needs_clarification": False,
                "clarification_question": "", "input_tokens": 10, "output_tokens": 5, "model": "fake"}

    monkeypatch.setattr("app.main.generate_sql", fake_generate_sql)

    session_id = client.post(f"/chat/sessions?connection_id={conn_id}", headers=_auth(admin_token)).json()["id"]
    r = client.post("/chat/query", json={
        "connection_id": conn_id, "session_id": session_id, "question": "revenue and counts",
    }, headers=_auth(admin_token))
    assert r.status_code == 200, r.text

    ctx = captured["semantic_context"]
    assert "SUM(orders.total_amount)" not in ctx    # blocked-column metric suppressed
    assert "total_amount" not in ctx                 # the blocked column name is nowhere
    assert "COUNT(orders.id)" in ctx                 # unrelated metric still present


def test_metric_referencing_blocked_table_is_kept_out_of_prompt(client, admin_token, tmp_path, monkeypatch):
    """A confirmed metric whose formula names a whole-table-blocked table must
    not leak that table's name/formula into the prompt, even if the metric's own
    table_name points elsewhere (or is null)."""
    db_path = _make_customer_db(tmp_path, name="blocked_tbl.db")
    conn_id = client.post("/connections", json={
        "name": "blocked_tbl_conn", "db_type": "sqlite", "database": db_path,
        "send_result_rows_to_llm": False,
    }, headers=_auth(admin_token)).json()["id"]

    from app.models import SessionLocal, BusinessMetric, AccessRule
    db = SessionLocal()
    try:
        # Whole-table block on "orders" for the admin group.
        db.add(AccessRule(connection_id=conn_id, table_name="orders",
                          column_name="*", rule_type="block",
                          applies_to_group="admin"))
        # Metric with NO table_name but a formula that references the blocked table.
        db.add(BusinessMetric(connection_id=conn_id, name="secret revenue",
                              sql_expression="SUM(orders.total_amount)",
                              table_name=None, status="confirmed"))
        db.commit()
    finally:
        db.close()

    captured = {}

    def fake_generate_sql(question, semantic_context, model=None, system_prompt=None, provider=None, **kwargs):
        captured["semantic_context"] = semantic_context
        return {"sql": "SELECT 1", "needs_clarification": False,
                "clarification_question": "", "input_tokens": 10, "output_tokens": 5, "model": "fake"}

    monkeypatch.setattr("app.main.generate_sql", fake_generate_sql)

    session_id = client.post(f"/chat/sessions?connection_id={conn_id}", headers=_auth(admin_token)).json()["id"]
    r = client.post("/chat/query", json={
        "connection_id": conn_id, "session_id": session_id, "question": "revenue",
    }, headers=_auth(admin_token))
    assert r.status_code == 200, r.text

    ctx = captured["semantic_context"]
    assert "SUM(orders.total_amount)" not in ctx    # blocked-table metric suppressed
