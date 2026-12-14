"""SMTP delivery. Defaults to Gmail on port 587 with STARTTLS."""

from __future__ import annotations

import os
import smtplib
import ssl
from email.message import EmailMessage


class EmailError(RuntimeError):
    """The digest was written, but it could not be sent."""


def send_email(
    *,
    subject: str,
    html: str,
    text: str,
    dry_run: bool,
) -> bool:
    """Send the digest. Returns True when a message was handed to the SMTP server.

    A dry run returns False without contacting a server. Missing secrets raise
    EmailError so a scheduled run fails visibly instead of pretending the mail went out.
    """
    if dry_run:
        return False
    host = os.environ.get("SMTP_HOST", "").strip() or "smtp.gmail.com"
    port_raw = os.environ.get("SMTP_PORT", "").strip() or "587"
    user = os.environ.get("SMTP_USER", "").strip()
    password = os.environ.get("SMTP_PASSWORD", "").strip()
    recipient = os.environ.get("EMAIL_TO", "").strip()
    sender = os.environ.get("EMAIL_FROM", "").strip() or user
    try:
        port = int(port_raw)
    except ValueError as exc:
        raise EmailError(f"SMTP_PORT must be an integer, got {port_raw!r}") from exc
    missing = [
        name
        for name, value in (
            ("SMTP_USER", user),
            ("SMTP_PASSWORD", password),
            ("EMAIL_TO", recipient),
            ("EMAIL_FROM", sender),
        )
        if not value
    ]
    if missing:
        raise EmailError(
            "Email was not sent. Add these GitHub Actions secrets (or environment variables): "
            + ", ".join(missing)
            + ". The digest file was still written."
        )
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = sender
    message["To"] = recipient
    message.set_content(text)
    message.add_alternative(html, subtype="html")
    try:
        if port == 465:
            with smtplib.SMTP_SSL(host, port, timeout=60) as smtp:
                smtp.login(user, password)
                smtp.send_message(message)
        else:
            with smtplib.SMTP(host, port, timeout=60) as smtp:
                smtp.ehlo()
                smtp.starttls(context=ssl.create_default_context())
                smtp.ehlo()
                smtp.login(user, password)
                smtp.send_message(message)
    except smtplib.SMTPAuthenticationError as exc:
        raise EmailError(
            "SMTP authentication failed. For Gmail, SMTP_PASSWORD must be a 16-character "
            "app password, not the account password."
        ) from exc
    except (OSError, smtplib.SMTPException) as exc:
        raise EmailError(f"SMTP send failed via {host}:{port}: {exc}") from exc
    return True
