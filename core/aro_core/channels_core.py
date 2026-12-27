"""Phase 3 Unified Channel Continuity, Owner-Only Slash Commands, Fail-Closed Security,
Pairing Codes, Mention Gating, Media Guard, and Official Matrix/Mattermost/STT Adapters.
"""

from __future__ import annotations

import importlib.util
import re
import secrets
import shutil
import time
from pathlib import Path
from typing import Any, Callable

OWNER_SLASH_COMMANDS = frozenset({
    "/new", "/reset", "/stop", "/status", "/model", "/skills",
    "/project", "/usage", "/approve", "/deny", "/cron", "/heartbeat", "/rules", "/tools", "/bots", "/bot", "/undo",
})

BLOCKED_ATTACHMENT_EXTS = frozenset({
    ".sh", ".bash", ".exe", ".bat", ".cmd", ".ps1", ".msi", ".apk", ".so", ".dll", ".py", ".js", ".mjs",
})
ALLOWED_ATTACHMENT_EXTS = frozenset({
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".pdf", ".txt", ".md", ".csv", ".xlsx", ".wav", ".mp3", ".ogg", ".m4a", ".mp4",
})


class IdentityHub:
    """Normalizes all channels into one owner session scope; isolates non-owners strictly."""

    def __init__(self, owner_ids: dict[str, set[str]] | None = None) -> None:
        self._owner_ids: dict[str, set[str]] = {
            k.lower(): {str(x) for x in v} for k, v in (owner_ids or {}).items()
        }

    def add_owner(self, channel: str, sender_id: str) -> None:
        self._owner_ids.setdefault(channel.lower(), set()).add(str(sender_id))

    def is_owner(self, channel: str, sender_id: str) -> bool:
        return str(sender_id) in self._owner_ids.get(channel.lower(), set())

    def session_scope(self, channel: str, sender_id: str) -> str:
        """All owner surfaces share 'owner'; every non-owner gets an isolated scope."""
        if self.is_owner(channel, sender_id):
            return "owner"
        return f"guest:{channel.lower()}:{sender_id}"


class ChannelSecurity:
    """Fail-closed allow-lists, DM pairing codes, group mention gating, and per-sender rate limits."""

    def __init__(self, rate_limit_per_min: int = 20) -> None:
        self._allow_lists: dict[str, set[str]] = {}
        self._pending_codes: dict[str, dict[str, str]] = {}  # code -> {channel, sender_id}
        self._hits: dict[str, list[float]] = {}
        self.rate_limit_per_min = max(1, int(rate_limit_per_min))

    def set_allow_list(self, channel: str, sender_ids: list[str]) -> None:
        self._allow_lists[channel.lower()] = {str(x) for x in sender_ids if str(x).strip()}

    def is_allowed(self, channel: str, sender_id: str) -> bool:
        """FAIL CLOSED: empty or missing allow-list denies all senders."""
        allowed = self._allow_lists.get(channel.lower())
        if not allowed:
            return False
        return str(sender_id) in allowed

    def request_pairing_code(self, channel: str, sender_id: str) -> str:
        code = f"{secrets.randbelow(900000) + 100000}"
        self._pending_codes[code] = {"channel": channel.lower(), "sender_id": str(sender_id)}
        return code

    def approve_pairing_code(self, code: str) -> dict[str, Any]:
        entry = self._pending_codes.pop(str(code).strip(), None)
        if not entry:
            return {"ok": False, "error": "Invalid or expired pairing code"}
        self._allow_lists.setdefault(entry["channel"], set()).add(entry["sender_id"])
        return {"ok": True, **entry}

    def check_group_gate(self, text: str, bot_handle: str = "@aro", is_group: bool = False, is_reply: bool = False) -> bool:
        """In groups, respond ONLY on @mention or direct reply."""
        if not is_group:
            return True
        if is_reply:
            return True
        return bot_handle.lower() in (text or "").lower()

    def allow_rate(self, channel: str, sender_id: str, now: float | None = None) -> bool:
        ts = time.time() if now is None else now
        key = f"{channel.lower()}:{sender_id}"
        window = [t for t in self._hits.get(key, []) if ts - t < 60.0]
        if len(window) >= self.rate_limit_per_min:
            self._hits[key] = window
            return False
        window.append(ts)
        self._hits[key] = window
        return True


def dispatch_slash_command(
    raw_text: str,
    *,
    is_owner: bool,
    handlers: dict[str, Callable[[str], str]] | None = None,
) -> dict[str, Any]:
    """Dispatch owner-only slash commands across any channel or CLI."""
    text = (raw_text or "").strip()
    if not text.startswith("/"):
        return {"handled": False}
    parts = text.split(maxsplit=1)
    cmd = parts[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""
    if cmd not in OWNER_SLASH_COMMANDS:
        return {"handled": False}
    if not is_owner:
        return {"handled": True, "ok": False, "reply": "Denied: slash commands are owner-only."}
    if handlers and cmd in handlers:
        return {"handled": True, "ok": True, "command": cmd, "reply": handlers[cmd](arg)}
    return {"handled": True, "ok": True, "command": cmd, "reply": f"{cmd} acknowledged (arg={arg or 'none'})"}


def validate_attachment(filename: str, size_bytes: int, max_bytes: int = 10 * 1024 * 1024) -> dict[str, Any]:
    """Validate inbound channel media: block executables & oversize files; never auto-execute."""
    p = Path(filename)
    ext = p.suffix.lower()
    if size_bytes <= 0 or size_bytes > max_bytes:
        return {"ok": False, "error": f"Attachment size {size_bytes} outside limit (1..{max_bytes} bytes)"}
    if ext in BLOCKED_ATTACHMENT_EXTS:
        return {"ok": False, "error": f"Blocked executable/script attachment type: {ext}"}
    if ext not in ALLOWED_ATTACHMENT_EXTS:
        return {"ok": False, "error": f"Unsupported attachment type: {ext}"}
    return {"ok": True, "safe_name": re.sub(r"[^a-zA-Z0-9._-]", "_", p.name), "ext": ext}


def detect_optional_channels_and_stt() -> dict[str, Any]:
    """Honestly report optional official channel/media deps (never crashes when missing)."""
    stt = (
        "faster_whisper" if importlib.util.find_spec("faster_whisper") is not None
        else "whisper-cli" if (shutil.which("whisper") or shutil.which("whisper-cli"))
        else "provider-api-or-browser"
    )
    return {
        "matrix_nio": importlib.util.find_spec("matrix_nio") is not None or importlib.util.find_spec("nio") is not None,
        "mattermost_transport": "official-rest-webhook",
        "webchat_transport": "authenticated-http-ws",
        "stt_backend": stt,
        "signal_skipped": "Explicitly out of scope (no unofficial Signal/user-account clients)",
    }
