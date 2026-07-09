"""
SAML 2.0 Service Provider (SP) client — SP-initiated flow only (IdP-initiated
login, where the flow starts from the IdP's own app dashboard rather than
QueryFloor's login page, is a deliberate v1 scope cut, not an oversight).

A second, independent SSO mechanism alongside app/sso.py's OIDC client, for
IdPs that only speak SAML (some older on-prem ADFS setups, in particular).

Uses python3-saml (OneLogin's toolkit, wraps xmlsec1) rather than hand-rolling
XML signature verification. SAML's classic vulnerability class — XML
Signature Wrapping, where an attacker smuggles a second, forged assertion
alongside a validly-signed one and hopes a naive extractor reads the wrong
one — requires signature verification to be tied to the exact signed
subtree, which is exactly the property a hand-rolled verifier is prone to
get subtly wrong. python3-saml/xmlsec1 refuse a Response containing more
than one Assertion outright, eliminating this class of bug by construction
rather than by careful custom code (see tests/test_saml.py's XSW regression
test).

Flow (see the /auth/saml/* routes in main.py):
  1. GET /auth/saml/login   -> redirect (HTTP-Redirect binding) to the IdP's
     SSO URL with a SAML AuthnRequest. RelayState carries this app's existing
     provider-agnostic sso.create_sso_state() CSRF token (reused verbatim —
     it's just a signed JWT, nothing OIDC-specific about it).
  2. IdP POSTs back to /auth/saml/acs with SAMLResponse + RelayState (SAML
     uses HTTP-POST binding for the response — a form POST, not a query
     string like OIDC's callback).
  3. /auth/saml/acs verifies RelayState (sso.verify_sso_state), verifies the
     signed Response/Assertion via python3-saml, and normalizes the claims
     into the same {sub, email, name} shape sso.verify_id_token() returns for
     OIDC, so main.py's user provisioning/linking logic (_complete_sso_login)
     is shared between both flows rather than duplicated.
  4. Same one-time-code hand-off to the frontend as OIDC (sso_code_store).

Deliberately NOT deriving the SP's own host/scheme from the live incoming
request (e.g. via X-Forwarded-Host) — that would make the Destination/
Audience checks below only as trustworthy as whatever headers a
reverse proxy chooses to forward. SAML_SP_ACS_URL/SAML_SP_ENTITY_ID are
static, admin-configured values instead, the same way OIDC_REDIRECT_URI is
static rather than request-derived in app/sso.py.
"""
from urllib.parse import urlparse

from onelogin.saml2.auth import OneLogin_Saml2_Auth
from onelogin.saml2.settings import OneLogin_Saml2_Settings

from app.config import settings


class SamlError(Exception):
    """Any failure in the SAML flow — always surfaced to the caller as a 400,
    never a 500: a misbehaving/misconfigured IdP or a forged callback is a
    client-side problem, not a bug in us. Mirrors app.sso.SsoError's role."""
    pass


def _settings_dict() -> dict:
    sp = {
        "entityId": settings.SAML_SP_ENTITY_ID,
        "assertionConsumerService": {
            "url": settings.SAML_SP_ACS_URL,
            "binding": "urn:oasis:names:tc:SAML:2.0:bindings:HTTP-POST",
        },
        "NameIDFormat": "urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress",
    }
    if settings.SAML_SP_SIGN_REQUESTS and settings.SAML_SP_PRIVATE_KEY and settings.SAML_SP_CERT:
        sp["privateKey"] = settings.SAML_SP_PRIVATE_KEY
        sp["x509cert"] = settings.SAML_SP_CERT

    return {
        "strict": True,
        "sp": sp,
        "idp": {
            "entityId": settings.SAML_IDP_ENTITY_ID,
            "singleSignOnService": {
                "url": settings.SAML_IDP_SSO_URL,
                "binding": "urn:oasis:names:tc:SAML:2.0:bindings:HTTP-Redirect",
            },
            "x509cert": settings.SAML_IDP_X509_CERT,
        },
        "security": {
            # The IdP signing the Response/Assertion is the security-critical
            # direction (this is what stops a forged login) and is always
            # required. SP-signed AuthnRequests is opt-in (SAML_SP_SIGN_REQUESTS)
            # — see config.py's comment on why it isn't required by default.
            "wantAssertionsSigned": True,
            "wantMessagesSigned": False,
            "authnRequestsSigned": settings.SAML_SP_SIGN_REQUESTS,
        },
    }


def _request_data() -> dict:
    """A synthetic request-data dict for python3-saml, derived from the
    static configured SAML_SP_ACS_URL rather than the live incoming request
    — see this module's docstring for why."""
    parsed = urlparse(settings.SAML_SP_ACS_URL)
    return {
        "https": "on" if parsed.scheme == "https" else "off",
        "http_host": parsed.netloc,
        "script_name": parsed.path,
        "get_data": {},
        "post_data": {},
    }


def build_authn_request(relay_state: str) -> str:
    """Returns the URL to redirect the browser to for SP-initiated login —
    the IdP's SSO endpoint with a SAML AuthnRequest (HTTP-Redirect binding)
    and the given RelayState. Mirrors sso.build_authorize_url(state)'s role."""
    auth = OneLogin_Saml2_Auth(_request_data(), old_settings=_settings_dict())
    return auth.login(return_to=relay_state)


def process_response(saml_response: str) -> dict:
    """Verifies a POSTed SAMLResponse (signature, conditions, audience,
    destination — all library-checked) and returns normalized claims:
    {"sub": <NameID>, "email": ..., "name": ...}, the same shape
    sso.verify_id_token() returns for OIDC. Raises SamlError on any failure."""
    request_data = _request_data()
    request_data["post_data"] = {"SAMLResponse": saml_response}

    auth = OneLogin_Saml2_Auth(request_data, old_settings=_settings_dict())
    try:
        auth.process_response()
    except Exception as e:
        # Malformed base64/XML, or anything else the library doesn't turn
        # into an auth.get_errors() entry, raises directly (e.g. lxml parse
        # errors) rather than being collected — catch broadly here so a
        # malformed/forged callback surfaces as our own SamlError (-> 400),
        # never an unhandled exception (-> 500).
        raise SamlError(f"Could not process identity provider's SAML response: {e}")

    errors = auth.get_errors()
    if errors or not auth.is_authenticated():
        raise SamlError(
            f"Identity provider's SAML response failed verification: "
            f"{auth.get_last_error_reason() or ', '.join(errors) or 'unknown error'}"
        )

    subject = auth.get_nameid()
    if not subject:
        raise SamlError("Identity provider's SAML response did not include a NameID.")

    attributes = auth.get_attributes()

    def _first(attr_name: str):
        values = attributes.get(attr_name)
        return values[0] if values else None

    return {
        "sub": subject,
        "email": _first(settings.SAML_EMAIL_ATTRIBUTE),
        "name": _first(settings.SAML_NAME_ATTRIBUTE),
    }


def sp_metadata_xml() -> str:
    """SP metadata XML for the customer's IdP admin to upload/reference when
    configuring their side of the integration — the standard onboarding path
    for Okta/Azure AD/OneLogin admin consoles. Not secret; unauthenticated
    route in main.py."""
    saml_settings = OneLogin_Saml2_Settings(settings=_settings_dict(), sp_validation_only=True)
    metadata = saml_settings.get_sp_metadata()
    errors = saml_settings.validate_metadata(metadata)
    if errors:
        raise SamlError(f"Invalid SP metadata configuration: {', '.join(errors)}")
    return metadata.decode() if isinstance(metadata, bytes) else metadata
