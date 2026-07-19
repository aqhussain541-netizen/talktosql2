"""
Admin-controlled voice-input toggle: /auth/config exposes voice_input_enabled
(default true), and PATCH /settings/voice (admin-only) flips it.
"""
from conftest import create_test_user


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def test_voice_enabled_by_default(client):
    c = client.get("/auth/config").json()
    assert c["voice_input_enabled"] is True


def test_super_admin_can_disable_and_enable_voice(client, super_admin_token):
    # Voice is a platform-global toggle — only super_admin may change it.
    r = client.patch("/settings/voice", json={"enabled": False}, headers=_auth(super_admin_token))
    assert r.status_code == 200
    assert r.json()["voice_input_enabled"] is False
    assert client.get("/auth/config").json()["voice_input_enabled"] is False

    r = client.patch("/settings/voice", json={"enabled": True}, headers=_auth(super_admin_token))
    assert r.json()["voice_input_enabled"] is True
    assert client.get("/auth/config").json()["voice_input_enabled"] is True


def test_voice_toggle_rejects_org_admin_and_member(client, admin_token):
    # org_admin (the deployment-scoped admin) can no longer change the global toggle.
    assert client.patch("/settings/voice", json={"enabled": False}, headers=_auth(admin_token)).status_code == 403
    _, tok, _ = create_test_user(name="V")
    assert client.patch("/settings/voice", json={"enabled": False}, headers=_auth(tok)).status_code == 403
