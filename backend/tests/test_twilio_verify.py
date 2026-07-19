"""
Twilio signature verification for the /whatsapp webhook.
Includes an end-to-end webhook rejection test (unsigned request -> 403).
"""
from app.twilio_verify import compute_signature, verify_signature


AUTH = "test_auth_token_123"
URL = "https://api.example.com/whatsapp"
PARAMS = {"Body": "hello", "From": "whatsapp:+15551234567", "To": "whatsapp:+14155238886"}


def test_valid_signature_accepted():
    sig = compute_signature(AUTH, URL, PARAMS)
    assert verify_signature(AUTH, sig, URL, PARAMS) is True


def test_tampered_body_rejected():
    sig = compute_signature(AUTH, URL, PARAMS)
    tampered = {**PARAMS, "Body": "DROP everything"}
    assert verify_signature(AUTH, sig, URL, tampered) is False


def test_wrong_token_rejected():
    sig = compute_signature(AUTH, URL, PARAMS)
    assert verify_signature("other_token", sig, URL, PARAMS) is False


def test_missing_signature_or_token_fails_closed():
    assert verify_signature(AUTH, "", URL, PARAMS) is False
    assert verify_signature("", "whatever", URL, PARAMS) is False


def test_whatsapp_webhook_rejects_unsigned_request(client, monkeypatch):
    # With an auth token configured, an unsigned/forged POST must be 403 —
    # this is the core auth-bypass fix.
    from app import config, main
    monkeypatch.setattr(config.settings, "TWILIO_AUTH_TOKEN", AUTH, raising=False)
    monkeypatch.setattr(main.settings, "TWILIO_AUTH_TOKEN", AUTH, raising=False)
    r = client.post("/whatsapp", data={"Body": "total sales", "From": "whatsapp:+1555", "To": "whatsapp:+1444", "connection_id": "1"})
    assert r.status_code == 403
