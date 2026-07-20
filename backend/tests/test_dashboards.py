"""
Dashboards feature (charts Phase 2) — private, per-user saved result tiles.

The whole point of this feature's data model is tenant isolation: a dashboard
is PRIVATE to the user who created it, and cross-user AND cross-org access must
both return 404 (the IDOR posture matched by test_idor.py / get_owned_connection).
Tiles freeze a snapshot of columns/rows/visualization at save time. These tests
drive the real FastAPI app via TestClient — the actual authorization checks in
main.py (_get_owned_dashboard + strict user_id filters), not mocks.
"""
from conftest import create_test_user


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _user_token():
    _, token, _ = create_test_user(name="Dash User")
    return token


def _make_dashboard(client, token, name="My Board"):
    r = client.post("/dashboards", json={"name": name}, headers=_auth(token))
    assert r.status_code == 200, r.text
    return r.json()["id"]


_SAMPLE_TILE = {
    "title": "Sales by region",
    "columns": ["region", "total"],
    "rows": [["North", 100], ["South", 250]],
    "visualization": {"type": "bar", "x": "region", "y": "total"},
}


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


def test_get_dashboard_round_trips_tile_snapshot(client):
    token = _user_token()
    dash_id = _make_dashboard(client, token)

    r = client.post(f"/dashboards/{dash_id}/tiles", json=_SAMPLE_TILE, headers=_auth(token))
    assert r.status_code == 200, r.text

    r = client.get(f"/dashboards/{dash_id}", headers=_auth(token))
    assert r.status_code == 200
    data = r.json()
    assert len(data["tiles"]) == 1
    tile = data["tiles"][0]
    assert tile["title"] == _SAMPLE_TILE["title"]
    assert tile["columns"] == _SAMPLE_TILE["columns"]
    assert tile["rows"] == _SAMPLE_TILE["rows"]
    assert tile["visualization"] == _SAMPLE_TILE["visualization"]
    assert "created_at" in tile


def test_add_and_remove_tile(client):
    token = _user_token()
    dash_id = _make_dashboard(client, token)

    r = client.post(f"/dashboards/{dash_id}/tiles", json=_SAMPLE_TILE, headers=_auth(token))
    tile_id = r.json()["id"]

    r = client.get("/dashboards", headers=_auth(token))
    assert [b for b in r.json() if b["id"] == dash_id][0]["tile_count"] == 1

    r = client.delete(f"/dashboards/{dash_id}/tiles/{tile_id}", headers=_auth(token))
    assert r.status_code == 200

    r = client.get(f"/dashboards/{dash_id}", headers=_auth(token))
    assert r.json()["tiles"] == []


def test_tile_without_visualization_ok(client):
    token = _user_token()
    dash_id = _make_dashboard(client, token)
    payload = {"title": "plain table", "columns": ["a"], "rows": [[1]]}
    r = client.post(f"/dashboards/{dash_id}/tiles", json=payload, headers=_auth(token))
    assert r.status_code == 200, r.text

    r = client.get(f"/dashboards/{dash_id}", headers=_auth(token))
    assert r.json()["tiles"][0]["visualization"] is None


def test_delete_dashboard_cascades_tiles(client):
    """FK-cascade regression pin: SQLite won't raise on an orphan, so assert
    directly against the table that no DashboardTile rows survive the parent."""
    from app.models import SessionLocal, DashboardTile
    token = _user_token()
    dash_id = _make_dashboard(client, token)
    client.post(f"/dashboards/{dash_id}/tiles", json=_SAMPLE_TILE, headers=_auth(token))
    client.post(f"/dashboards/{dash_id}/tiles", json=_SAMPLE_TILE, headers=_auth(token))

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


def test_user_cannot_add_tile_to_another_users_dashboard(client):
    token_a = _user_token()
    token_b = _user_token()
    dash_id = _make_dashboard(client, token_a)

    r = client.post(f"/dashboards/{dash_id}/tiles", json=_SAMPLE_TILE, headers=_auth(token_b))
    assert r.status_code == 404

    # owner's board still empty
    r = client.get(f"/dashboards/{dash_id}", headers=_auth(token_a))
    assert r.json()["tiles"] == []


def test_user_cannot_delete_tile_of_another_users_dashboard(client):
    token_a = _user_token()
    token_b = _user_token()
    dash_id = _make_dashboard(client, token_a)
    r = client.post(f"/dashboards/{dash_id}/tiles", json=_SAMPLE_TILE, headers=_auth(token_a))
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

def test_cross_org_cannot_read_or_delete_dashboard(client, org_admin_a, org_admin_b):
    token_a = org_admin_a["token"]
    token_b = org_admin_b["token"]
    dash_id = _make_dashboard(client, token_a, name="Org A board")

    assert client.get(f"/dashboards/{dash_id}", headers=_auth(token_b)).status_code == 404
    assert client.delete(f"/dashboards/{dash_id}", headers=_auth(token_b)).status_code == 404
    assert client.post(f"/dashboards/{dash_id}/tiles", json=_SAMPLE_TILE, headers=_auth(token_b)).status_code == 404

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

def test_deleting_tile_via_wrong_dashboard_path_404(client):
    token = _user_token()
    d1 = _make_dashboard(client, token, name="D1")
    d2 = _make_dashboard(client, token, name="D2")
    r = client.post(f"/dashboards/{d1}/tiles", json=_SAMPLE_TILE, headers=_auth(token))
    d1_tile = r.json()["id"]

    # delete a D1 tile via the D2 path — wrong parent -> 404
    r = client.delete(f"/dashboards/{d2}/tiles/{d1_tile}", headers=_auth(token))
    assert r.status_code == 404

    # tile still present under its real parent
    r = client.get(f"/dashboards/{d1}", headers=_auth(token))
    assert len(r.json()["tiles"]) == 1


# ---------- robustness ----------

def test_oversized_rows_payload_rejected(client):
    from app.config import settings
    token = _user_token()
    dash_id = _make_dashboard(client, token)
    payload = {
        "title": "too big",
        "columns": ["a"],
        "rows": [[i] for i in range(settings.MAX_ROWS + 1)],
    }
    r = client.post(f"/dashboards/{dash_id}/tiles", json=payload, headers=_auth(token))
    assert r.status_code == 400


def test_over_long_title_rejected(client):
    token = _user_token()
    dash_id = _make_dashboard(client, token)
    payload = {"title": "x" * 5000, "columns": ["a"], "rows": [[1]]}
    r = client.post(f"/dashboards/{dash_id}/tiles", json=payload, headers=_auth(token))
    assert r.status_code == 422


def test_control_char_title_sanitized(client):
    token = _user_token()
    dash_id = _make_dashboard(client, token)
    payload = {"title": "clean\x00title", "columns": ["a"], "rows": [[1]]}
    r = client.post(f"/dashboards/{dash_id}/tiles", json=payload, headers=_auth(token))
    assert r.status_code == 200
    assert r.json()["title"] == "cleantitle"


def test_empty_dashboard_name_rejected(client):
    token = _user_token()
    r = client.post("/dashboards", json={"name": "   "}, headers=_auth(token))
    assert r.status_code == 422
