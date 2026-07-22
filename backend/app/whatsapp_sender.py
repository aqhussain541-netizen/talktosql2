"""
Outbound WhatsApp delivery for Scheduled Reports via Twilio's Messages API,
reusing the same Twilio credentials the inbound /whatsapp webhook already uses
(settings.TWILIO_*). Delivery is gated on settings.WHATSAPP_ENABLED; anything
else raises WhatsAppNotConfigured so the scheduler records a delivery failure
rather than crashing the tick.
"""
from app.config import settings


class WhatsAppNotConfigured(Exception):
    """Raised when a WhatsApp delivery is attempted but Twilio isn't configured."""


class WhatsAppDeliveryError(Exception):
    """Raised when the Twilio API call itself fails."""


def send_whatsapp(to_number: str, body: str, from_number: str | None = None) -> None:
    """Send one WhatsApp message via Twilio. Raises WhatsAppNotConfigured if
    Twilio isn't set up, WhatsAppDeliveryError on any API/transport failure.

    from_number: optional override of the sending number — pass an
    organization's own dedicated Organization.whatsapp_number (see
    main._resolve_whatsapp_connection) so a scheduled report sends from the
    SAME number that org's inbound routing expects, and any reply the
    recipient sends back keeps routing to that org's connection instead of
    being rejected by the fail-safe unmatched-number reject. Falls back to
    the platform-wide default when the org hasn't configured its own number
    (the legacy single-tenant case)."""
    if not settings.WHATSAPP_ENABLED:
        raise WhatsAppNotConfigured(
            "WhatsApp delivery is not configured (set TWILIO_ACCOUNT_SID, "
            "TWILIO_AUTH_TOKEN and TWILIO_WHATSAPP_NUMBER)."
        )
    if not to_number:
        raise WhatsAppDeliveryError("No recipient WhatsApp number.")

    import httpx

    url = f"https://api.twilio.com/2010-04-01/Accounts/{settings.TWILIO_ACCOUNT_SID}/Messages.json"
    # Same basic-auth (SID, token) pattern used for the inbound media fetch in
    # main._transcribe_whatsapp_audio.
    auth = (settings.TWILIO_ACCOUNT_SID, settings.TWILIO_AUTH_TOKEN)
    data = {
        "From": f"whatsapp:{from_number or settings.TWILIO_WHATSAPP_NUMBER}",
        "To": f"whatsapp:{to_number}",
        "Body": body,
    }
    try:
        response = httpx.post(url, data=data, auth=auth, timeout=30)
        response.raise_for_status()
    except Exception as e:
        raise WhatsAppDeliveryError(f"Twilio send failed: {e}") from e
