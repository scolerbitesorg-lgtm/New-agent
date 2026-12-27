"""Real bidirectional Email (IMAP read + SMTP send/reply) using Python stdlib only."""

from __future__ import annotations

import email
import imaplib
import os
import smtplib
from email.header import decode_header
from email.message import EmailMessage
from typing import Any

from aro_core.vault import SecretVault


def _decode_hdr(raw: str | None) -> str:
    if not raw:
        return ""
    parts = decode_header(raw)
    out: list[str] = []
    for chunk, enc in parts:
        if isinstance(chunk, bytes):
            out.append(chunk.decode(enc or "utf-8", errors="replace"))
        else:
            out.append(str(chunk))
    return "".join(out)


def _get_cred(key: str, vault: SecretVault | None = None, default: str = "") -> str:
    val = os.environ.get(key, "").strip()
    if val:
        return val
    if vault is not None:
        v = vault.get(key)
        if v:
            return v.strip()
    return default


def email_configured(vault: SecretVault | None = None) -> dict[str, bool]:
    imap_ok = bool(_get_cred("IMAP_HOST", vault) and _get_cred("IMAP_USER", vault) and _get_cred("IMAP_PASSWORD", vault))
    smtp_ok = bool(_get_cred("SMTP_HOST", vault) and _get_cred("SMTP_USER", vault) and _get_cred("SMTP_PASSWORD", vault))
    return {"imap": imap_ok, "smtp": smtp_ok}


def fetch_unread_emails(limit: int = 10, vault: SecretVault | None = None, mark_seen: bool = False) -> list[dict[str, Any]]:
    """Fetch unread messages from IMAP inbox."""
    host = _get_cred("IMAP_HOST", vault)
    port = int(_get_cred("IMAP_PORT", vault, "993"))
    user = _get_cred("IMAP_USER", vault)
    password = _get_cred("IMAP_PASSWORD", vault)
    if not (host and user and password):
        raise RuntimeError("IMAP credentials missing (set IMAP_HOST, IMAP_USER, IMAP_PASSWORD in env or vault).")

    messages: list[dict[str, Any]] = []
    with imaplib.IMAP4_SSL(host, port) as client:
        client.login(user, password)
        client.select("INBOX")
        typ, data = client.search(None, "UNSEEN")
        if typ != "OK" or not data or not data[0]:
            return messages
        ids = data[0].split()[-limit:]
        for msg_id in ids:
            flag = "(RFC822)" if mark_seen else "(BODY.PEEK[])"
            _, msg_data = client.fetch(msg_id, flag)
            if not msg_data or not isinstance(msg_data[0], tuple):
                continue
            parsed = email.message_from_bytes(msg_data[0][1])
            body = ""
            if parsed.is_multipart():
                for part in parsed.walk():
                    if part.get_content_type() == "text/plain":
                        payload = part.get_payload(decode=True)
                        if payload:
                            body = payload.decode("utf-8", errors="replace")
                            break
            else:
                payload = parsed.get_payload(decode=True)
                if payload:
                    body = payload.decode("utf-8", errors="replace")

            messages.append(
                {
                    "uid": msg_id.decode("ascii", errors="ignore"),
                    "from": _decode_hdr(parsed.get("From")),
                    "subject": _decode_hdr(parsed.get("Subject")),
                    "message_id": parsed.get("Message-ID", ""),
                    "date": parsed.get("Date", ""),
                    "body": body[:4000],
                }
            )
    return messages


def send_email(
    to_addr: str,
    subject: str,
    body: str,
    in_reply_to: str = "",
    vault: SecretVault | None = None,
) -> dict[str, Any]:
    """Send an email or threaded reply over SMTP (STARTTLS or SSL)."""
    host = _get_cred("SMTP_HOST", vault)
    port = int(_get_cred("SMTP_PORT", vault, "465"))
    user = _get_cred("SMTP_USER", vault)
    password = _get_cred("SMTP_PASSWORD", vault)
    if not (host and user and password):
        raise RuntimeError("SMTP credentials missing (set SMTP_HOST, SMTP_USER, SMTP_PASSWORD in env or vault).")

    msg = EmailMessage()
    msg["From"] = _get_cred("SMTP_FROM", vault, user)
    msg["To"] = to_addr
    msg["Subject"] = subject if not in_reply_to or subject.lower().startswith("re:") else f"Re: {subject}"
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = in_reply_to
    msg.set_content(body)

    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=25) as srv:
            srv.login(user, password)
            srv.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=25) as srv:
            srv.starttls()
            srv.login(user, password)
            srv.send_message(msg)

    return {"ok": True, "to": to_addr, "subject": msg["Subject"]}
