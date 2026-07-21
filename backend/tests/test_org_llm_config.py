"""
Per-organization LLM configuration: each Organization may OPTIONALLY set its
own provider + model + API key (encrypted at rest). When set, that org's
/chat/query uses it and bills to the org's own account; when unset, the global
env default is used.

Covers CRUD + encryption-at-rest, RBAC/IDOR (own-org only, no cross-org, member
blocked, super_admin via /organizations/{id}), the "leave key unchanged"
semantics, live-pipeline wiring (org key threaded into BOTH sql-gen and summary,
plus fallback suppression), validation, and a security regression that the key
never lands in a persisted LLMCallLog.
"""
import random
import sqlite3

import pytest

from conftest import create_test_user, _make_org_admin


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _make_customer_db(tmp_path, name="customer.db"):
    path = tmp_path / name
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE widgets (id INTEGER PRIMARY KEY, name TEXT)")
    conn.executemany("INSERT INTO widgets (name) VALUES (?)", [("foo",), ("bar",)])
    conn.commit()
    conn.close()
    return str(path)


# ---------- CRUD + encryption at rest ----------

def test_patch_sets_config_and_get_never_leaks_key(client, org_admin_a):
    token = org_admin_a["token"]
    plaintext = "sk_secret_ABCDEF123456"

    r = client.patch("/settings/llm-config", json={
        "llm_provider": "openai", "llm_model": "gpt-4o-mini", "llm_api_key": plaintext,
    }, headers=_auth(token))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["llm_provider"] == "openai"
    assert body["llm_model"] == "gpt-4o-mini"
    assert body["llm_api_key_set"] is True
    # Never the real key, only a masked hint.
    assert plaintext not in str(body)
    assert body["llm_api_key_masked"] and body["llm_api_key_masked"] != plaintext

    g = client.get("/settings/llm-config", headers=_auth(token))
    assert g.status_code == 200
    gbody = g.json()
    assert gbody["llm_api_key_set"] is True
    assert plaintext not in str(gbody)

    # DB-level: stored value is ciphertext (not plaintext) and decrypts back.
    from app.models import SessionLocal, Organization
    from app.security import decrypt
    db = SessionLocal()
    try:
        org = db.query(Organization).get(org_admin_a["org_id"])
        assert org.llm_api_key_encrypted is not None
        assert org.llm_api_key_encrypted != plaintext
        assert decrypt(org.llm_api_key_encrypted) == plaintext
    finally:
        db.close()


def test_get_empty_when_no_org(client):
    """A user with no organization_id gets an all-empty config, not a 500."""
    _, token, _ = create_test_user(name="No Org Admin", group="admin", role="org_admin", organization_id=None)
    r = client.get("/settings/llm-config", headers=_auth(token))
    assert r.status_code == 200
    body = r.json()
    assert body["llm_provider"] is None
    assert body["llm_api_key_set"] is False


# ---------- RBAC / IDOR ----------

def test_org_admin_write_does_not_touch_other_org(client, org_admin_a, org_admin_b):
    client.patch("/settings/llm-config", json={
        "llm_provider": "groq", "llm_api_key": "sk_org_a_key",
    }, headers=_auth(org_admin_a["token"]))

    # Org B admin sees its OWN (still empty) config — never A's.
    b = client.get("/settings/llm-config", headers=_auth(org_admin_b["token"])).json()
    assert b["llm_provider"] is None
    assert b["llm_api_key_set"] is False


def test_member_forbidden_on_get_and_patch(client, org_admin_a):
    _, member_token, _ = create_test_user(
        name="Member", group="user", role="member", organization_id=org_admin_a["org_id"],
    )
    assert client.get("/settings/llm-config", headers=_auth(member_token)).status_code == 403
    assert client.patch("/settings/llm-config", json={"llm_provider": "groq", "llm_api_key": "x"},
                        headers=_auth(member_token)).status_code == 403


def test_super_admin_sets_any_org_via_organizations_route(client, super_admin_token, org_admin_a):
    plaintext = "sk_super_set_key_999"
    r = client.patch(f"/organizations/{org_admin_a['org_id']}", json={
        "llm_provider": "claude", "llm_model": "claude-3-5-sonnet-latest", "llm_api_key": plaintext,
    }, headers=_auth(super_admin_token))
    assert r.status_code == 200, r.text
    assert plaintext not in str(r.json())

    # The org's own admin now sees it configured.
    a = client.get("/settings/llm-config", headers=_auth(org_admin_a["token"])).json()
    assert a["llm_provider"] == "claude"
    assert a["llm_api_key_set"] is True


# ---------- "Leave key unchanged" semantics ----------

def test_omitted_key_leaves_stored_key_unchanged(client, org_admin_a):
    token = org_admin_a["token"]
    original = "sk_original_key_0001"
    client.patch("/settings/llm-config", json={"llm_provider": "openai", "llm_api_key": original},
                 headers=_auth(token))

    # Change only the model; key field OMITTED entirely.
    r = client.patch("/settings/llm-config", json={"llm_model": "gpt-4o"}, headers=_auth(token))
    assert r.status_code == 200
    assert r.json()["llm_model"] == "gpt-4o"

    from app.models import SessionLocal, Organization
    from app.security import decrypt
    db = SessionLocal()
    try:
        org = db.query(Organization).get(org_admin_a["org_id"])
        assert decrypt(org.llm_api_key_encrypted) == original  # untouched
    finally:
        db.close()


def test_empty_key_clears_override(client, org_admin_a):
    token = org_admin_a["token"]
    client.patch("/settings/llm-config", json={"llm_provider": "openai", "llm_api_key": "sk_to_clear"},
                 headers=_auth(token))

    r = client.patch("/settings/llm-config", json={"llm_api_key": ""}, headers=_auth(token))
    assert r.status_code == 200
    body = r.json()
    assert body["llm_api_key_set"] is False
    assert body["llm_provider"] is None  # whole override reverts to global default

    from app.models import SessionLocal, Organization
    db = SessionLocal()
    try:
        org = db.query(Organization).get(org_admin_a["org_id"])
        assert org.llm_api_key_encrypted is None
    finally:
        db.close()


# ---------- Validation ----------

def test_unknown_provider_rejected(client, org_admin_a):
    r = client.patch("/settings/llm-config", json={"llm_provider": "definitely-not-a-provider", "llm_api_key": "x"},
                     headers=_auth(org_admin_a["token"]))
    assert r.status_code == 400


def test_over_length_key_rejected(client, org_admin_a):
    r = client.patch("/settings/llm-config", json={"llm_provider": "groq", "llm_api_key": "x" * 600},
                     headers=_auth(org_admin_a["token"]))
    assert r.status_code == 400


def test_provider_without_key_rejected(client, org_admin_a):
    r = client.patch("/settings/llm-config", json={"llm_provider": "openai"}, headers=_auth(org_admin_a["token"]))
    assert r.status_code == 400


# ---------- Pipeline wiring ----------

def _fake_generate_once_factory(captured):
    def fake(provider_name, *, messages, model, temperature, max_tokens, response_format=None, api_key=None):
        captured.append({"provider": provider_name, "api_key": api_key, "messages": messages})
        if response_format:
            content = '{"sql": "SELECT id, name FROM widgets", "needs_clarification": false, "clarification_question": ""}'
        else:
            content = "short summary"
        return {"content": content, "usage": {"prompt_tokens": 1, "completion_tokens": 1},
                "model": model, "provider": provider_name}
    return fake


def _run_query(client, token, conn_id):
    # Test-isolation guard (same landmine test_tile_refresh.py/test_dashboards.py
    # already guard against): test_metadata_store.py seeds SchemaCache for
    # hardcoded connection_ids 101/102 without a real Connection, which can
    # collide with whatever id this freshly-created connection is assigned in
    # the full suite. Drop any such stale cache row so this connection fetches
    # its own (widgets) schema, not another test's orphaned one.
    from app.models import SessionLocal
    from app import metadata_store
    _db = SessionLocal()
    try:
        metadata_store.invalidate(_db, conn_id)
    finally:
        _db.close()

    session = client.post(f"/chat/sessions?connection_id={conn_id}", headers=_auth(token))
    session_id = session.json()["id"]
    return client.post("/chat/query", json={
        "connection_id": conn_id, "session_id": session_id, "question": "list all widgets please",
    }, headers=_auth(token))


def test_org_key_threaded_into_sqlgen_and_summary(client, org_admin_a, tmp_path, monkeypatch):
    token = org_admin_a["token"]
    org_key = "sk_pipeline_org_key_777"
    client.patch("/settings/llm-config", json={"llm_provider": "groq", "llm_api_key": org_key},
                 headers=_auth(token))

    db_path = _make_customer_db(tmp_path, "org_key.db")
    conn_id = client.post("/connections", json={"name": "orgkey_conn", "db_type": "sqlite", "database": db_path},
                          headers=_auth(token)).json()["id"]

    captured = []
    monkeypatch.setattr("app.llm_provider._generate_once", _fake_generate_once_factory(captured))

    r = _run_query(client, token, conn_id)
    assert r.status_code == 200, r.text
    # The sql-generation call carried the org's key. (There is no separate summary
    # call anymore — result rows are never sent to the LLM.)
    assert len(captured) >= 1
    assert all(c["api_key"] == org_key for c in captured)
    assert all(c["provider"] == "groq" for c in captured)


def test_no_org_config_uses_global_key_path(client, tmp_path, monkeypatch):
    org = _make_org_admin(client, "NoCfg")
    token = org["token"]

    db_path = _make_customer_db(tmp_path, "global_key.db")
    conn_id = client.post("/connections", json={"name": "global_conn", "db_type": "sqlite", "database": db_path},
                          headers=_auth(token)).json()["id"]

    captured = []
    monkeypatch.setattr("app.llm_provider._generate_once", _fake_generate_once_factory(captured))

    r = _run_query(client, token, conn_id)
    assert r.status_code == 200, r.text
    # No org override -> api_key is None (global env key path).
    assert len(captured) >= 1
    assert all(c["api_key"] is None for c in captured)


def test_org_key_suppresses_global_fallback(client, org_admin_a, tmp_path, monkeypatch):
    token = org_admin_a["token"]
    client.patch("/settings/llm-config", json={"llm_provider": "groq", "llm_api_key": "sk_no_fallback"},
                 headers=_auth(token))

    db_path = _make_customer_db(tmp_path, "no_fallback.db")
    conn_id = client.post("/connections", json={"name": "nofb_conn", "db_type": "sqlite", "database": db_path},
                          headers=_auth(token)).json()["id"]

    # Force a global fallback provider to exist, so we can prove it's NOT tried.
    from app.config import settings
    monkeypatch.setattr(settings, "LLM_FALLBACK_PROVIDER", "openai")

    attempts = []

    def always_fail(provider_name, *, messages, model, temperature, max_tokens, response_format=None, api_key=None):
        attempts.append(provider_name)
        from app.llm_provider import LLMProviderError
        raise LLMProviderError("primary provider down")

    monkeypatch.setattr("app.llm_provider._generate_once", always_fail)

    r = _run_query(client, token, conn_id)
    # sql-gen failed -> 502; the point is HOW it failed.
    assert r.status_code == 502
    # Only the org's provider was attempted; the platform fallback was NEVER tried.
    assert attempts == ["groq"]
    assert "openai" not in attempts


# ---------- Security regression ----------

def test_org_key_never_persisted_in_llm_call_log(client, org_admin_a, tmp_path, monkeypatch):
    token = org_admin_a["token"]
    org_key = "sk_regression_leak_check_555"
    client.patch("/settings/llm-config", json={"llm_provider": "groq", "llm_api_key": org_key},
                 headers=_auth(token))

    db_path = _make_customer_db(tmp_path, "leakcheck.db")
    conn_id = client.post("/connections", json={"name": "leak_conn", "db_type": "sqlite", "database": db_path},
                          headers=_auth(token)).json()["id"]

    captured = []
    monkeypatch.setattr("app.llm_provider._generate_once", _fake_generate_once_factory(captured))

    r = _run_query(client, token, conn_id)
    assert r.status_code == 200, r.text

    # The key must never appear inside the messages sent to the provider (so it
    # can never reach prompt_text) nor in any persisted LLMCallLog row.
    for c in captured:
        assert org_key not in str(c["messages"])

    from app.models import SessionLocal, LLMCallLog
    db = SessionLocal()
    try:
        for row in db.query(LLMCallLog).all():
            assert org_key not in (row.prompt_text or "")
            assert org_key not in (row.response_text or "")
    finally:
        db.close()


def test_provider_error_never_leaks_key_to_client_or_audit(client, org_admin_a, tmp_path, monkeypatch):
    """Regression for the Gemini-key-in-URL leak: when a provider call FAILS,
    the org's API key must not survive in the 502 body, QueryLog.error_message,
    or LLMCallLog.response_text — even if the underlying error string echoes it
    back (as httpx's HTTPStatusError does for a URL-embedded key)."""
    token = org_admin_a["token"]
    sentinel = "AIzaSyLIVE_SENTINEL_KEY_abcd1234"
    client.patch("/settings/llm-config", json={"llm_provider": "gemini", "llm_api_key": sentinel},
                 headers=_auth(token))

    db_path = _make_customer_db(tmp_path, "err_leak.db")
    conn_id = client.post("/connections", json={"name": "errleak_conn", "db_type": "sqlite", "database": db_path},
                          headers=_auth(token)).json()["id"]

    def raise_with_key(provider_name, *, messages, model, temperature, max_tokens, response_format=None, api_key=None):
        # Simulate a provider surfacing the key inside its error string.
        raise Exception(
            f"Client error '400 Bad Request' for url "
            f"'https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}'"
        )

    monkeypatch.setattr("app.llm_provider._generate_once", raise_with_key)

    r = _run_query(client, token, conn_id)
    assert r.status_code == 502
    assert sentinel not in r.text          # never in the client-facing error body

    from app.models import SessionLocal, LLMCallLog, QueryLog
    db = SessionLocal()
    try:
        for row in db.query(QueryLog).all():
            assert sentinel not in (row.error_message or "")
        for row in db.query(LLMCallLog).all():
            assert sentinel not in (row.prompt_text or "")
            assert sentinel not in (row.response_text or "")
    finally:
        db.close()


def test_redact_secrets_strips_key_shapes():
    from app.llm_provider import _redact_secrets
    samples = [
        "url '...:generateContent?key=AIzaSyABCDEFGHIJKLMNOP'",
        "Authorization: Bearer sk-abcdef123456789",
        "x-goog-api-key: AIzaSyZZZZZZZZZZZZ",
        "leaked gsk_abcdef12345 groq key",
    ]
    for s in samples:
        out = _redact_secrets(s)
        assert "[REDACTED]" in out
    # A specific secret value is gone.
    assert "AIzaSyABCDEFGHIJKLMNOP" not in _redact_secrets("?key=AIzaSyABCDEFGHIJKLMNOP")
    assert "sk-abcdef123456789" not in _redact_secrets("Bearer sk-abcdef123456789")
