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


def send_whatsapp(to_number: str, body: str) -> None:
    """Send one WhatsApp message via Twilio. Raises WhatsAppNotConfigured if
    Twilio isn't set up, WhatsAppDeliveryError on any API/transport failure."""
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
        "From": f"whatsapp:{settings.TWILIO_WHATSAPP_NUMBER}",
        "To": f"whatsapp:{to_number}",
        "Body": body,
    }
    try:
        response = httpx.post(url, data=data, auth=auth, timeout=30)
        response.raise_for_status()
    except Exception as e:
        raise WhatsAppDeliveryError(f"Twilio send failed: {e}") from e
