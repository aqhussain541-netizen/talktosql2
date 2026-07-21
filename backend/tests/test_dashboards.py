"""
Dashboards feature (charts Phase 2) — private, per-user saved result tiles.

The whole point of this feature's data model is tenant isolation: a dashboard
is PRIVATE to the user who created it, and cross-user AND cross-org access must
both return 404 (the IDOR posture matched by test_idor.py / get_owned_connection).
These tests drive the real FastAPI app via TestClient — the actual authorization
checks in main.py (_get_owned_dashboard + strict user_id filters), not mocks.

Dashboards store NO result data at rest (see test_tile_refresh.py for the full
refresh/edit-question coverage): a tile is created from a real, owned,
successfully-executed query_log_id, and columns_json/rows_json are always
persisted empty. The create RESPONSE still echoes back the columns/rows the
client already has (from the chat result it just saw) purely for immediate
display — that echo is never written to the database.
"""
import sqlite3

from conftest import create_test_user


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _user_token():
    # org_admin so this user can create the connection _query_log_id needs to
    # produce a real, owned query_log_id — the isolation assertions in this
    # file are about user_id/org_id, not role level, so this doesn't weaken them.
    _, token, _ = create_test_user(name="Dash User", group="admin", role="org_admin")
    return token


def _make_dashboard(client, token, name="My Board"):
    r = client.post("/dashboards", json={"name": name}, headers=_auth(token))
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _make_customer_db(tmp_path, name="dash_cust.db"):
    path = tmp_path / name
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE sales (region TEXT, total INTEGER)")
    conn.executemany("INSERT INTO sales (region, total) VALUES (?, ?)",
                      [("North", 100), ("South", 250)])
    conn.commit()
    conn.close()
    return str(path)


def _gen(sql):
    def _fake_generate_sql(question, semantic_context, model=None, system_prompt=None,
                           provider=None, call_sink=None, **kwargs):
        return {"sql": sql, "needs_clarification": False, "clarification_question": "",
                "input_tokens": 1, "output_tokens": 1, "model": "fake"}
    return _fake_generate_sql


def _query_log_id(client, token, tmp_path, monkeypatch, dbname="dash_cust.db",
                   sql="SELECT region, total FROM sales", question="sales by region"):
    """Create a connection, run one real chat query against it, and return
    (query_log_id, columns, rows) for use as a tile's source."""
    db_path = _make_customer_db(tmp_path, dbname)
    conn_id = client.post("/connections", json={"name": dbname, "db_type": "sqlite", "database": db_path},
                          headers=_auth(token)).json()["id"]
    from app.models import SessionLocal
    from app import metadata_store
    _db = SessionLocal()
    try:
        metadata_store.invalidate(_db, conn_id)
    finally:
        _db.close()
    session_id = client.post(f"/chat/sessions?connection_id={conn_id}", headers=_auth(token)).json()["id"]
    monkeypatch.setattr("app.main.generate_sql", _gen(sql))
    res = client.post("/chat/query", json={"connection_id": conn_id, "session_id": session_id, "question": question},
                      headers=_auth(token))
    assert res.status_code == 200, res.text
    body = res.json()
    return body["query_log_id"], body["columns"], body["rows"]


def _post_tile(client, token, dash_id, query_log_id, columns, rows, title="Sales by region", **overrides):
    payload = {"title": title, "columns": columns, "rows": rows, "query_log_id": query_log_id}
    payload.update(overrides)
    return client.post(f"/dashboards/{dash_id}/tiles", json=payload, headers=_auth(token))


# ---------- happy path ----------

def test_create_and_list_dashboard(client):
    token = _user_token()
    dash_id = _make_dashboard(client, token, name="Q3 Metrics")

    r = client.get("/dashboards", headers=_auth(token))
    assert r.status_code == 200
    boards = r.json()
    mine = [b for b in boards if b["id"] == dash_id]
    assert len(mine) == 1
    assert mine[0]["name"] == "Q3 Metrics"
    assert mine[0]["tile_count"] == 0


def test_create_tile_echoes_result_but_stores_nothing(client, tmp_path, monkeypatch):
    """The create response echoes back the columns/rows the client already saw
    (for instant display), but nothing is persisted — a reload shows an empty
    (refreshable) tile, exactly like a fresh refresh/reload always will."""
    token = _user_token()
    dash_id = _make_dashboard(client, token)
    qid, columns, rows = _query_log_id(client, token, tmp_path, monkeypatch)

    r = _post_tile(client, token, dash_id, qid, columns, rows)
    assert r.status_code == 200, r.text
    created = r.json()
    assert created["columns"] == columns
    assert created["rows"] == rows
    assert created["refreshable"] is True

    reloaded = client.get(f"/dashboards/{dash_id}", headers=_auth(token))
    assert reloaded.status_code == 200
    data = reloaded.json()
    assert len(data["tiles"]) == 1
    tile = data["tiles"][0]
    assert tile["title"] == "Sales by region"
    # Nothing was persisted — data-at-rest was removed from dashboards.
    assert tile["columns"] == []
    assert tile["rows"] == []
    assert tile["refreshable"] is True
    assert "created_at" in tile


def test_add_and_remove_tile(client, tmp_path, monkeypatch):
    token = _user_token()
    dash_id = _make_dashboard(client, token)
    qid, columns, rows = _query_log_id(client, token, tmp_path, monkeypatch)

    r = _post_tile(client, token, dash_id, qid, columns, rows)
    tile_id = r.json()["id"]

    r = client.get("/dashboards", headers=_auth(token))
    assert [b for b in r.json() if b["id"] == dash_id][0]["tile_count"] == 1

    r = client.delete(f"/dashboards/{dash_id}/tiles/{tile_id}", headers=_auth(token))
    assert r.status_code == 200

    r = client.get(f"/dashboards/{dash_id}", headers=_auth(token))
    assert r.json()["tiles"] == []


def test_tile_without_visualization_ok(client, tmp_path, monkeypatch):
    token = _user_token()
    dash_id = _make_dashboard(client, token)
    qid, columns, rows = _query_log_id(client, token, tmp_path, monkeypatch)
    r = _post_tile(client, token, dash_id, qid, columns, rows, visualization=None)
    assert r.status_code == 200, r.text

    r = client.get(f"/dashboards/{dash_id}", headers=_auth(token))
    assert r.json()["tiles"][0]["visualization"] is None


def test_delete_dashboard_cascades_tiles(client, tmp_path, monkeypatch):
    """FK-cascade regression pin: SQLite won't raise on an orphan, so assert
    directly against the table that no DashboardTile rows survive the parent."""
    from app.models import SessionLocal, DashboardTile
    token = _user_token()
    dash_id = _make_dashboard(client, token)
    qid, columns, rows = _query_log_id(client, token, tmp_path, monkeypatch)
    _post_tile(client, token, dash_id, qid, columns, rows)
    qid2, columns2, rows2 = _query_log_id(client, token, tmp_path, monkeypatch, dbname="dash_cust2.db")
    _post_tile(client, token, dash_id, qid2, columns2, rows2)

    r = client.delete(f"/dashboards/{dash_id}", headers=_auth(token))
    assert r.status_code == 200

    db = SessionLocal()
    try:
        orphans = db.query(DashboardTile).filter(DashboardTile.dashboard_id == dash_id).count()
        assert orphans == 0
    finally:
        db.close()

    r = client.get(f"/dashboards/{dash_id}", headers=_auth(token))
    assert r.status_code == 404


# ---------- isolation (critical) ----------

def test_user_cannot_read_another_users_dashboard(client):
    token_a = _user_token()
    token_b = _user_token()
    dash_id = _make_dashboard(client, token_a)

    r = client.get(f"/dashboards/{dash_id}", headers=_auth(token_b))
    assert r.status_code == 404


def test_user_cannot_delete_another_users_dashboard(client):
    token_a = _user_token()
    token_b = _user_token()
    dash_id = _make_dashboard(client, token_a)

    r = client.delete(f"/dashboards/{dash_id}", headers=_auth(token_b))
    assert r.status_code == 404

    # still there for the owner
    r = client.get(f"/dashboards/{dash_id}", headers=_auth(token_a))
    assert r.status_code == 200


def test_user_cannot_add_tile_to_another_users_dashboard(client, tmp_path, monkeypatch):
    token_a = _user_token()
    token_b = _user_token()
    dash_id = _make_dashboard(client, token_a)
    qid, columns, rows = _query_log_id(client, token_b, tmp_path, monkeypatch)

    r = _post_tile(client, token_b, dash_id, qid, columns, rows)
    assert r.status_code == 404

    # owner's board still empty
    r = client.get(f"/dashboards/{dash_id}", headers=_auth(token_a))
    assert r.json()["tiles"] == []


def test_user_cannot_delete_tile_of_another_users_dashboard(client, tmp_path, monkeypatch):
    token_a = _user_token()
    token_b = _user_token()
    dash_id = _make_dashboard(client, token_a)
    qid, columns, rows = _query_log_id(client, token_a, tmp_path, monkeypatch)
    r = _post_tile(client, token_a, dash_id, qid, columns, rows)
    tile_id = r.json()["id"]

    r = client.delete(f"/dashboards/{dash_id}/tiles/{tile_id}", headers=_auth(token_b))
    assert r.status_code == 404

    # still there for the owner
    r = client.get(f"/dashboards/{dash_id}", headers=_auth(token_a))
    assert len(r.json()["tiles"]) == 1


def test_dashboard_list_is_per_user(client):
    token_a = _user_token()
    token_b = _user_token()
    dash_a = _make_dashboard(client, token_a, name="A board")
    dash_b = _make_dashboard(client, token_b, name="B board")

    ids_a = {b["id"] for b in client.get("/dashboards", headers=_auth(token_a)).json()}
    ids_b = {b["id"] for b in client.get("/dashboards", headers=_auth(token_b)).json()}
    assert dash_a in ids_a and dash_a not in ids_b
    assert dash_b in ids_b and dash_b not in ids_a


# ---------- cross-org isolation ----------

def test_cross_org_cannot_read_or_delete_dashboard(client, org_admin_a, org_admin_b, tmp_path, monkeypatch):
    token_a = org_admin_a["token"]
    token_b = org_admin_b["token"]
    dash_id = _make_dashboard(client, token_a, name="Org A board")
    qid, columns, rows = _query_log_id(client, token_b, tmp_path, monkeypatch)

    assert client.get(f"/dashboards/{dash_id}", headers=_auth(token_b)).status_code == 404
    assert client.delete(f"/dashboards/{dash_id}", headers=_auth(token_b)).status_code == 404
    assert _post_tile(client, token_b, dash_id, qid, columns, rows).status_code == 404

    # A's list never contains a B dashboard and vice versa
    dash_b = _make_dashboard(client, token_b, name="Org B board")
    ids_a = {b["id"] for b in client.get("/dashboards", headers=_auth(token_a)).json()}
    assert dash_id in ids_a and dash_b not in ids_a


def test_dashboard_org_is_stamped_from_user_not_body(client, org_admin_a):
    """organization_id is taken from current_user, never the request body."""
    from app.models import SessionLocal, Dashboard
    token_a = org_admin_a["token"]
    # attempt to smuggle a bogus organization_id in the body
    r = client.post("/dashboards", json={"name": "stamped", "organization_id": 999999}, headers=_auth(token_a))
    assert r.status_code == 200
    dash_id = r.json()["id"]
    db = SessionLocal()
    try:
        dash = db.query(Dashboard).get(dash_id)
        assert dash.organization_id == org_admin_a["org_id"]
    finally:
        db.close()


# ---------- tile parent mismatch ----------

def test_deleting_tile_via_wrong_dashboard_path_404(client, tmp_path, monkeypatch):
    token = _user_token()
    d1 = _make_dashboard(client, token, name="D1")
    d2 = _make_dashboard(client, token, name="D2")
    qid, columns, rows = _query_log_id(client, token, tmp_path, monkeypatch)
    r = _post_tile(client, token, d1, qid, columns, rows)
    d1_tile = r.json()["id"]

    # delete a D1 tile via the D2 path — wrong parent -> 404
    r = client.delete(f"/dashboards/{d2}/tiles/{d1_tile}", headers=_auth(token))
    assert r.status_code == 404

    # tile still present under its real parent
    r = client.get(f"/dashboards/{d1}", headers=_auth(token))
    assert len(r.json()["tiles"]) == 1


# ---------- robustness ----------

def test_oversized_rows_payload_rejected(client, tmp_path, monkeypatch):
    from app.config import settings
    token = _user_token()
    dash_id = _make_dashboard(client, token)
    qid, columns, _ = _query_log_id(client, token, tmp_path, monkeypatch)
    r = _post_tile(client, token, dash_id, qid, ["a"], [[i] for i in range(settings.MAX_ROWS + 1)])
    assert r.status_code == 400


def test_over_long_title_rejected(client, tmp_path, monkeypatch):
    token = _user_token()
    dash_id = _make_dashboard(client, token)
    qid, columns, rows = _query_log_id(client, token, tmp_path, monkeypatch)
    r = _post_tile(client, token, dash_id, qid, columns, rows, title="x" * 5000)
    assert r.status_code == 422


def test_control_char_title_sanitized(client, tmp_path, monkeypatch):
    token = _user_token()
    dash_id = _make_dashboard(client, token)
    qid, columns, rows = _query_log_id(client, token, tmp_path, monkeypatch)
    r = _post_tile(client, token, dash_id, qid, columns, rows, title="clean\x00title")
    assert r.status_code == 200
    assert r.json()["title"] == "cleantitle"


def test_empty_dashboard_name_rejected(client):
    token = _user_token()
    r = client.post("/dashboards", json={"name": "   "}, headers=_auth(token))
    assert r.status_code == 422
