"""
SAML SSO tests. Mirrors tests/test_sso.py's structure: most tests mock
`saml.process_response` (the one place this app talks to a real SAML
assertion), so state/RelayState verification, the one-time code hand-off,
user provisioning/linking, and disabled-user enforcement are all tested for
real through the shared `_complete_sso_login` helper. Two tests deliberately
do NOT mock `saml.process_response` — they exercise real python3-saml/xmlsec
signature verification against a self-signed test IdP cert, since the crypto
path itself must not be 100% mocked (see LIVE_IDP_TEST_GUIDE.md-adjacent
reasoning in PROJECT_DOCUMENTATION.md's SAML section).

Skipped entirely (not failed) if python3-saml/xmlsec isn't installed — see
app/main.py's import-guard around `from app import saml` for why that's a
legitimate state for a dev environment to be in.
"""
import base64
import datetime
import random
import uuid

import pytest
from urllib.parse import urlparse, parse_qs

pytest.importorskip("onelogin.saml2.auth", reason="python3-saml (and its native xmlsec dependency) is not installed")

from app.config import settings
from app import sso
from app import saml


def _unique_email():
    return f"saml_{random.randint(1000000, 9999999)}@test.com"


SP_ACS_URL = "http://localhost:8000/auth/saml/acs"
SP_ENTITY_ID = "http://localhost:8000/auth/saml/metadata"
IDP_ENTITY_ID = "http://fake-idp.example.com/metadata"
IDP_SSO_URL = "http://fake-idp.example.com/sso"


@pytest.fixture
def saml_enabled(monkeypatch):
    """Turns SAML SSO on for the duration of one test without touching the
    real .env. The x509 cert value here is a placeholder — fine for every
    test that mocks saml.process_response; the two real-crypto tests below
    override it with a matching self-signed test cert instead."""
    monkeypatch.setattr(settings, "SAML_ENABLED", True)
    monkeypatch.setattr(settings, "SAML_IDP_ENTITY_ID", IDP_ENTITY_ID)
    monkeypatch.setattr(settings, "SAML_IDP_SSO_URL", IDP_SSO_URL)
    monkeypatch.setattr(settings, "SAML_IDP_X509_CERT", "placeholder-not-a-real-cert")
    monkeypatch.setattr(settings, "SAML_SP_ENTITY_ID", SP_ENTITY_ID)
    monkeypatch.setattr(settings, "SAML_SP_ACS_URL", SP_ACS_URL)
    monkeypatch.setattr(settings, "SAML_PROVIDER_NAME", "test-saml-idp")
    yield


def _mock_idp_saml(monkeypatch, *, sub, email, name="Test User"):
    monkeypatch.setattr(saml, "process_response", lambda saml_response: {"sub": sub, "email": email, "name": name})


# ---------- SAML disabled by default ----------

def test_saml_login_404_when_disabled(client):
    r = client.get("/auth/saml/login", follow_redirects=False)
    assert r.status_code == 404


def test_saml_acs_404_when_disabled(client):
    r = client.post("/auth/saml/acs", data={"SAMLResponse": "x", "RelayState": "y"}, follow_redirects=False)
    assert r.status_code == 404


def test_saml_metadata_404_when_disabled(client):
    r = client.get("/auth/saml/metadata")
    assert r.status_code == 404


# ---------- Full login flow (config + auth endpoints), IdP calls mocked ----------

def test_saml_login_redirects_with_relay_state(client, saml_enabled, monkeypatch):
    monkeypatch.setattr(saml, "build_authn_request", lambda relay_state: f"http://fake-idp.example.com/sso?RelayState={relay_state}")
    r = client.get("/auth/saml/login", follow_redirects=False)
    assert r.status_code in (302, 307)
    assert "RelayState=" in r.headers["location"]


def test_saml_acs_provisions_new_user_as_non_admin(client, saml_enabled, monkeypatch):
    # Seed one throwaway signup first so this isn't the very-first-user
    # bootstrap case — same reasoning as test_sso.py's equivalent.
    client.post("/auth/signup", json={"email": _unique_email(), "name": "Seed", "password": "pass12345"})
    email = _unique_email()
    _mock_idp_saml(monkeypatch, sub=f"idp-sub-{email}", email=email)
    state = sso.create_sso_state()

    r = client.post("/auth/saml/acs", data={"SAMLResponse": "fake-response", "RelayState": state}, follow_redirects=False)
    assert r.status_code in (302, 307)
    location = r.headers["location"]
    assert location.startswith("http://localhost:5173")
    login_code = parse_qs(urlparse(location).query)["sso_code"][0]

    exchange = client.post("/auth/sso/exchange", json={"code": login_code})
    assert exchange.status_code == 200, exchange.text
    body = exchange.json()
    assert body["user"]["email"] == email
    assert body["user"]["group"] == "user"

    # The one-time code is single-use — same store as OIDC, reused verbatim.
    replay = client.post("/auth/sso/exchange", json={"code": login_code})
    assert replay.status_code == 400


def test_saml_acs_links_existing_account_by_email(client, saml_enabled, monkeypatch):
    email = _unique_email()
    signup = client.post("/auth/signup", json={"email": email, "name": "Existing User", "password": "pass12345"})
    assert signup.status_code == 200
    existing_user_id = signup.json()["user"]["id"]

    _mock_idp_saml(monkeypatch, sub=f"idp-sub-link-{email}", email=email)
    state = sso.create_sso_state()
    r = client.post("/auth/saml/acs", data={"SAMLResponse": "fake-response", "RelayState": state}, follow_redirects=False)
    login_code = parse_qs(urlparse(r.headers["location"]).query)["sso_code"][0]

    exchange = client.post("/auth/sso/exchange", json={"code": login_code})
    assert exchange.status_code == 200
    assert exchange.json()["user"]["id"] == existing_user_id  # linked, not duplicated


def test_saml_acs_rejects_disabled_account(client, saml_enabled, monkeypatch, admin_token):
    email = _unique_email()
    signup = client.post("/auth/signup", json={"email": email, "name": "Disabled User", "password": "pass12345"})
    user_id = signup.json()["user"]["id"]
    client.patch(f"/users/{user_id}/status", json={"is_active": False},
                 headers={"Authorization": f"Bearer {admin_token}"})

    _mock_idp_saml(monkeypatch, sub=f"idp-sub-disabled-{email}", email=email)
    state = sso.create_sso_state()
    r = client.post("/auth/saml/acs", data={"SAMLResponse": "fake-response", "RelayState": state}, follow_redirects=False)
    assert r.status_code == 403


def test_saml_acs_rejects_invalid_relay_state(client, saml_enabled, monkeypatch):
    _mock_idp_saml(monkeypatch, sub="whatever", email=_unique_email())
    r = client.post("/auth/saml/acs", data={"SAMLResponse": "fake-response", "RelayState": "garbage"}, follow_redirects=False)
    assert r.status_code == 400


def test_saml_acs_rejects_missing_relay_state(client, saml_enabled, monkeypatch):
    _mock_idp_saml(monkeypatch, sub="whatever", email=_unique_email())
    r = client.post("/auth/saml/acs", data={"SAMLResponse": "fake-response"}, follow_redirects=False)
    assert r.status_code == 400


# ---------- Real signature verification (NOT mocked) ----------

def _generate_test_idp_keypair():
    """A self-signed RSA keypair/cert standing in for 'the customer's IdP
    signing key' — generated fresh per test via `cryptography` (already a
    dependency), not hand-written/committed XML, so this actually exercises
    the real xmlsec verification path rather than a canned fixture nobody
    re-derives."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test-idp")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(name).issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime.datetime.utcnow() - datetime.timedelta(days=1))
        .not_valid_after(datetime.datetime.utcnow() + datetime.timedelta(days=365))
        .sign(key, hashes.SHA256())
    )
    private_key_pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption(),
    ).decode()
    cert_pem = cert.public_bytes(serialization.Encoding.PEM).decode()
    cert_pem_body = "".join(cert_pem.splitlines()[1:-1])
    return private_key_pem, cert_pem, cert_pem_body


def _make_assertion_xml(*, assertion_id, subject_email, attr_email, attr_name, issue_instant, not_on_or_after):
    return f"""<saml:Assertion xmlns:saml="urn:oasis:names:tc:SAML:2.0:assertion" ID="{assertion_id}" Version="2.0" IssueInstant="{issue_instant}">
  <saml:Issuer>{IDP_ENTITY_ID}</saml:Issuer>
  <saml:Subject>
    <saml:NameID Format="urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress">{subject_email}</saml:NameID>
    <saml:SubjectConfirmation Method="urn:oasis:names:tc:SAML:2.0:cm:bearer">
      <saml:SubjectConfirmationData NotOnOrAfter="{not_on_or_after}" Recipient="{SP_ACS_URL}"/>
    </saml:SubjectConfirmation>
  </saml:Subject>
  <saml:Conditions NotBefore="{issue_instant}" NotOnOrAfter="{not_on_or_after}">
    <saml:AudienceRestriction><saml:Audience>{SP_ENTITY_ID}</saml:Audience></saml:AudienceRestriction>
  </saml:Conditions>
  <saml:AuthnStatement AuthnInstant="{issue_instant}" SessionIndex="_session123">
    <saml:AuthnContext><saml:AuthnContextClassRef>urn:oasis:names:tc:SAML:2.0:ac:classes:PasswordProtectedTransport</saml:AuthnContextClassRef></saml:AuthnContext>
  </saml:AuthnStatement>
  <saml:AttributeStatement>
    <saml:Attribute Name="email" NameFormat="urn:oasis:names:tc:SAML:2.0:attrname-format:basic"><saml:AttributeValue>{attr_email}</saml:AttributeValue></saml:Attribute>
    <saml:Attribute Name="name" NameFormat="urn:oasis:names:tc:SAML:2.0:attrname-format:basic"><saml:AttributeValue>{attr_name}</saml:AttributeValue></saml:Attribute>
  </saml:AttributeStatement>
</saml:Assertion>"""


def _wrap_response_xml(body, *, issue_instant):
    return f"""<samlp:Response xmlns:samlp="urn:oasis:names:tc:SAML:2.0:protocol" xmlns:saml="urn:oasis:names:tc:SAML:2.0:assertion" ID="_r{uuid.uuid4().hex}" Version="2.0" IssueInstant="{issue_instant}" Destination="{SP_ACS_URL}" InResponseTo="_fakereqid">
  <saml:Issuer>{IDP_ENTITY_ID}</saml:Issuer>
  <samlp:Status><samlp:StatusCode Value="urn:oasis:names:tc:SAML:2.0:status:Success"/></samlp:Status>
  {body}
</samlp:Response>"""


def test_saml_real_signature_verification_end_to_end(client, saml_enabled, monkeypatch):
    """No mocking of saml.process_response here — this exercises the real
    python3-saml/xmlsec1 verification path against a genuinely signed SAML
    Response, so the crypto-critical code isn't 100% mocked in this suite."""
    from onelogin.saml2.utils import OneLogin_Saml2_Utils

    private_key_pem, cert_pem, cert_pem_body = _generate_test_idp_keypair()
    monkeypatch.setattr(settings, "SAML_IDP_X509_CERT", cert_pem_body)

    now = datetime.datetime.utcnow()
    issue_instant = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    not_on_or_after = (now + datetime.timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    email = _unique_email()

    assertion = _make_assertion_xml(
        assertion_id="_" + uuid.uuid4().hex, subject_email=email, attr_email=email, attr_name="Real Crypto User",
        issue_instant=issue_instant, not_on_or_after=not_on_or_after,
    )
    signed = OneLogin_Saml2_Utils.add_sign(assertion, private_key_pem, cert_pem, debug=False)
    if isinstance(signed, bytes):
        signed = signed.decode()
    response_xml = _wrap_response_xml(signed, issue_instant=issue_instant)
    b64_response = base64.b64encode(response_xml.encode()).decode()

    client.post("/auth/signup", json={"email": _unique_email(), "name": "Seed", "password": "pass12345"})
    state = sso.create_sso_state()
    r = client.post("/auth/saml/acs", data={"SAMLResponse": b64_response, "RelayState": state}, follow_redirects=False)
    assert r.status_code in (302, 307), r.text
    login_code = parse_qs(urlparse(r.headers["location"]).query)["sso_code"][0]
    exchange = client.post("/auth/sso/exchange", json={"code": login_code})
    assert exchange.status_code == 200, exchange.text
    assert exchange.json()["user"]["email"] == email


def test_saml_xsw_multi_assertion_response_rejected(client, saml_enabled, monkeypatch):
    """XML Signature Wrapping regression-pin test: a Response containing two
    Assertions (one validly signed as 'legit', a second unsigned one injected
    as 'attacker') must never result in a login as the attacker identity.
    python3-saml/xmlsec1 refuse a multi-assertion Response outright (reference
    -ID-based verification, not a naive 'find any Assertion element' lookup)
    — this test exists to PIN that guarantee against a future refactor that
    might accidentally bypass it (e.g. adding a manual XPath assertion
    lookup alongside the verified one), not because this app has any custom
    verification logic of its own to prove correct."""
    from onelogin.saml2.utils import OneLogin_Saml2_Utils

    private_key_pem, cert_pem, cert_pem_body = _generate_test_idp_keypair()
    monkeypatch.setattr(settings, "SAML_IDP_X509_CERT", cert_pem_body)

    now = datetime.datetime.utcnow()
    issue_instant = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    not_on_or_after = (now + datetime.timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")

    legit_assertion = _make_assertion_xml(
        assertion_id="_" + uuid.uuid4().hex, subject_email="legit@test.com", attr_email="legit@test.com",
        attr_name="Legit User", issue_instant=issue_instant, not_on_or_after=not_on_or_after,
    )
    signed_legit = OneLogin_Saml2_Utils.add_sign(legit_assertion, private_key_pem, cert_pem, debug=False)
    if isinstance(signed_legit, bytes):
        signed_legit = signed_legit.decode()

    evil_assertion = _make_assertion_xml(
        assertion_id="_" + uuid.uuid4().hex, subject_email="attacker@test.com", attr_email="attacker@test.com",
        attr_name="Attacker", issue_instant=issue_instant, not_on_or_after=not_on_or_after,
    )

    response_xml = _wrap_response_xml(evil_assertion + signed_legit, issue_instant=issue_instant)
    b64_response = base64.b64encode(response_xml.encode()).decode()

    state = sso.create_sso_state()
    r = client.post("/auth/saml/acs", data={"SAMLResponse": b64_response, "RelayState": state}, follow_redirects=False)
    assert r.status_code == 400
    assert "attacker" not in r.text
