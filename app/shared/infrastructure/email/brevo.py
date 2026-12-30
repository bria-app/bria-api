"""Transactional email through Brevo's HTTPS API (https://developers.brevo.com).

HTTPS and not SMTP on purpose: Railway closes the SMTP ports on its Hobby plan. Off until
`BREVO_API_KEY` and `EMAILS_FROM_EMAIL` are set. Logs neither the address nor the content.
"""
from __future__ import annotations

import logging

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

URL = "https://api.brevo.com/v3/smtp/email"


def is_configured() -> bool:
    sender = settings.emails_from_email.strip()
    return bool(settings.brevo_api_key.get_secret_value().strip()) and "@" in sender and not sender.endswith("@example.com")


def send_email(*, to: str, name: str, subject: str, html: str, text: str) -> bool:
    """Runs after the response was sent, so a failure is logged and never raised."""
    try:
        response = httpx.post(
            URL,
            headers={"api-key": settings.brevo_api_key.get_secret_value().strip(), "accept": "application/json"},
            json={
                "sender": {"email": settings.emails_from_email.strip(), "name": settings.emails_from_name},
                "to": [{"email": to, "name": name[:70] or to}],
                "subject": subject,
                "htmlContent": html,
                "textContent": text,
            },
            timeout=15,
        )
        response.raise_for_status()
    except httpx.HTTPError as error:
        status = error.response.status_code if isinstance(error, httpx.HTTPStatusError) else type(error).__name__
        logger.error("Brevo did not accept an email: %s", status)
        return False
    return True
