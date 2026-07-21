"""
Minimal SMTP email delivery for Scheduled Reports, using only the Python
standard library (smtplib + email.message) — NO new dependency. Delivery is
gated on settings.EMAIL_ENABLED (SMTP_HOST + SMTP_FROM both set); anything else
raises EmailNotConfigured so the scheduler can record a delivery failure rather
than crash the tick.
"""
import smtplib
from email.message import EmailMessage

from app.config import settings


class EmailNotConfigured(Exception):
    """Raised when an email delivery is attempted but SMTP isn't configured."""


class EmailDeliveryError(Exception):
    """Raised when the SMTP send itself fails (connection/auth/transport error)."""


def send_email(to: str, subject: str, html_body: str,
               csv_attachment: str | None = None, csv_filename: str = "report.csv") -> None:
    """Send one HTML email, optionally with a CSV attachment. Raises
    EmailNotConfigured if SMTP isn't set up, EmailDeliveryError on any transport
    failure — the caller (scheduler) translates either into a recorded
    delivery_failed status, never a crash."""
    if not settings.EMAIL_ENABLED:
        raise EmailNotConfigured(
            "Email delivery is not configured (set SMTP_HOST and SMTP_FROM)."
        )
    if not to:
        raise EmailDeliveryError("No recipient email address.")

    msg = EmailMessage()
    msg["From"] = settings.SMTP_FROM
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content("This report requires an HTML-capable email client.")
    msg.add_alternative(html_body, subtype="html")

    if csv_attachment is not None:
        msg.add_attachment(
            csv_attachment.encode("utf-8"),
            maintype="text",
            subtype="csv",
            filename=csv_filename,
        )

    try:
        with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=30) as server:
            if settings.SMTP_USE_TLS:
                server.starttls()
            if settings.SMTP_USER:
                server.login(settings.SMTP_USER, settings.SMTP_PASSWORD)
            server.send_message(msg)
    except EmailDeliveryError:
        raise
    except Exception as e:
        raise EmailDeliveryError(f"SMTP send failed: {e}") from e
