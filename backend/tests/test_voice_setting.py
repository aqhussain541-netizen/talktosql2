"""
Admin-controlled voice-input toggle: /auth/config exposes voice_input_enabled
(default true), and PATCH /settings/voice (admin-only) flips it.
"""
import random


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def test_voice_enabled_by_default(client):
    c = client.get("/auth/config").json()
    assert c["voice_input_enabled"] is True


def test_admin_can_disable_and_enable_voice(client, admin_token):
    r = client.patch("/settings/voice", json={"enabled": False}, headers=_auth(admin_token))
    assert r.status_code == 200
    assert r.json()["voice_input_enabled"] is False
    assert client.get("/auth/config").json()["voice_input_enabled"] is False

    r = client.patch("/settings/voice", json={"enabled": True}, headers=_auth(admin_token))
    assert r.json()["voice_input_enabled"] is True
    assert client.get("/auth/config").json()["voice_input_enabled"] is True


def test_voice_toggle_is_admin_only(client):
    email = f"v_{random.randint(1000000,9999999)}@test.com"
    client.post("/auth/signup", json={"email": email, "name": "V", "password": "testpass123"})
    tok = client.post("/auth/login", json={"email": email, "password": "testpass123"}).json()["token"]
    assert client.patch("/settings/voice", json={"enabled": False}, headers=_auth(tok)).status_code == 403
