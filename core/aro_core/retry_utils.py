"""Rate-limit retry parsing, jittered backoff, and silent internal per-key budget pool.

Adapted from Hermes Agent (`NousResearch/hermes-agent`, MIT License, Copyright (c) 2025 Nous Research):
- `agent/retry_utils.py` (parse_retry_after_seconds, reset_delay_from_message, jittered_backoff)
"""

from __future__ import annotations

import math
import random
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

try:  # Python 3.11+
    from datetime import UTC
except ImportError:  # Python 3.10 compatibility
    UTC = timezone.utc
from email.utils import parsedate_to_datetime
from typing import Any, Optional

_jitter_counter = 0
_jitter_lock = threading.Lock()

_UNIT_END = r"(?![a-z])"
_QUOTA_RESET_DELAY_RE = re.compile(r"quotaResetDelay[:\s\"]+(\d+(?:\.\d+)?)(ms|s)", re.IGNORECASE)
_RETRY_AFTER_SECONDS_RE = re.compile(r"retry\s+(?:after\s+)?(\d+(?:\.\d+)?)\s*(?:sec|secs|seconds|s\b)", re.IGNORECASE)
_RESETS_IN_SECONDS_FIELD_RE = re.compile(
    r"\bresets_in_seconds['\"]?\s*[:=]\s*(?P<quote>['\"]?)(\d+(?:\.\d+)?)(?P=quote)(?=\s*[,}\]]|\s*$)",
    re.IGNORECASE,
)
_RESETS_IN_RE = re.compile(
    r"(?:resets?|try\s+again|retry|available(?:\s+again)?)\s+(?:in|after)\s+"
    rf"(?:(\d+(?:\.\d+)?)\s*(?:d|day|days){_UNIT_END}\s*,?\s*)?"
    rf"(?:(\d+(?:\.\d+)?)\s*(?:h|hr|hrs|hour|hours){_UNIT_END}\s*,?\s*)?"
    rf"(?:(\d+(?:\.\d+)?)\s*(?:m|min|mins|minute|minutes){_UNIT_END}\s*,?\s*)?"
    rf"(?:(\d+(?:\.\d+)?)\s*(?:s|sec|secs|second|seconds){_UNIT_END})?"
    rf"(?:(\d+(?:\.\d+)?)\s*(?:ms|msec|milliseconds){_UNIT_END})?",
    re.IGNORECASE,
)
_RESETS_AT_RE = re.compile(
    r"(?:resets?|try\s+again|retry|available(?:\s+again)?)\s+(?:at|on)\s+"
    r"(?:(\d{4}-\d{2}-\d{2}[t ]\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:z|[+-]\d{2}:?\d{2})?)"
    r"|(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?(?:\s*\(?(utc|gmt|z)\)?)?)(?![\d:])",
    re.IGNORECASE,
)


def http_date_timestamp(text: str) -> Optional[float]:
    try:
        when = parsedate_to_datetime(text.strip())
    except (TypeError, ValueError, OverflowError):
        return None
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return (when - datetime(1970, 1, 1, tzinfo=UTC)).total_seconds()


def parse_retry_after_seconds(value_or_headers: Any) -> Optional[float]:
    """Parse Retry-After header (seconds or HTTP-date) into float seconds."""
    raw = value_or_headers
    if raw is not None and not isinstance(raw, (str, int, float)):
        getter = getattr(raw, "get", None)
        if not callable(getter):
            return None
        raw = getter("Retry-After") or getter("retry-after")
    if raw is None or isinstance(raw, bool):
        return None
    try:
        seconds = float(raw)
    except (TypeError, ValueError, OverflowError):
        instant = http_date_timestamp(raw) if isinstance(raw, str) else None
        return max(0.0, instant - time.time()) if instant is not None else None
    return max(0.0, seconds) if math.isfinite(seconds) else None


def _resets_at_seconds(m: re.Match[str]) -> Optional[float]:
    iso, hour, minute, meridiem, utc = m.groups()
    now = datetime.now(UTC)
    if iso:
        try:
            when = datetime.fromisoformat(iso.upper().replace(" ", "T"))
        except ValueError:
            return None
        when = when if when.tzinfo else when.astimezone()
        return max(0.0, (when - now).total_seconds())
    if minute is None and meridiem is None:
        return None
    hour_val = int(hour)
    if meridiem:
        if not 1 <= hour_val <= 12:
            return None
        hour_val = hour_val % 12 + (12 if meridiem.lower().startswith("p") else 0)
    if hour_val > 23 or int(minute or 0) > 59:
        return None
    local_now = now if utc else now.astimezone()
    when = local_now.replace(hour=hour_val, minute=int(minute or 0), second=0, microsecond=0)
    if when <= local_now:
        when += timedelta(days=1)
    return (when - local_now).total_seconds()


def reset_delay_from_message(message: str) -> Optional[float]:
    """Extract provider cooldown seconds from free-text error body."""
    if not message:
        return None
    patterns = (
        (_QUOTA_RESET_DELAY_RE, lambda m: float(m.group(1)) / (1000.0 if m.group(2).lower() == "ms" else 1.0)),
        (_RETRY_AFTER_SECONDS_RE, lambda m: float(m.group(1))),
        (_RESETS_IN_SECONDS_FIELD_RE, lambda m: float(m.group(2))),
        (
            _RESETS_IN_RE,
            lambda m: (
                sum(float(g or 0) * mult for g, mult in zip(m.groups(), (86400, 3600, 60, 1, 0.001)))
                if any(m.groups())
                else None
            ),
        ),
        (_RESETS_AT_RE, _resets_at_seconds),
    )
    for pat, conv in patterns:
        for m in pat.finditer(message):
            val = conv(m)
            if val is not None and math.isfinite(val):
                return min(600.0, max(0.0, val))
    return None


def jittered_backoff(attempt: int, base_delay: float = 2.0, max_delay: float = 90.0, jitter_ratio: float = 0.4) -> float:
    """Decorrelated exponential backoff with jitter."""
    global _jitter_counter
    with _jitter_lock:
        _jitter_counter += 1
        tick = _jitter_counter
    exponent = max(0, attempt - 1)
    delay = max_delay if (exponent >= 63 or base_delay <= 0) else min(base_delay * (2 ** exponent), max_delay)
    seed = (time.time_ns() ^ (tick * 0x9E3779B9)) & 0xFFFFFFFF
    return delay + random.Random(seed).uniform(0, jitter_ratio * delay)


@dataclass
class KeyState:
    """Internal per-key quota, cooldown, and health state (never exposed to end users)."""

    key: str
    label: str
    cooldown_until: float = 0.0
    failures: int = 0
    calls_this_window: int = 0
    window_start: float = 0.0
    rpm_limit: int = 0  # 0 = unlimited / unknown


class KeyBudgetPool:
    """Rotates multiple API keys per provider with silent internal budget & cooldown tracking."""

    def __init__(self, default_rpm: int = 30) -> None:
        self._lock = threading.Lock()
        self._states: dict[str, KeyState] = {}
        self.default_rpm = default_rpm

    @staticmethod
    def split_keys(raw: str) -> list[str]:
        """Support comma/newline separated keys for multi-key rotation & racing."""
        return [k.strip() for k in re.split(r"[,;\n]+", raw or "") if k.strip()]

    def _key_id(self, provider: str, idx: int) -> str:
        return f"{provider}#k{idx}"

    def available_keys(self, provider: str, raw_keys: str) -> list[tuple[str, str]]:
        """Return healthy (key_id, api_key) pairs ordered by fewest recent calls."""
        keys = self.split_keys(raw_keys)
        now = time.time()
        ready: list[tuple[int, str, str]] = []
        with self._lock:
            for idx, key in enumerate(keys):
                kid = self._key_id(provider, idx)
                st = self._states.get(kid)
                if st is None:
                    st = KeyState(key=key, label=kid, window_start=now, rpm_limit=self.default_rpm)
                    self._states[kid] = st
                if now - st.window_start >= 60.0:
                    st.window_start = now
                    st.calls_this_window = 0
                if now < st.cooldown_until:
                    continue
                if st.rpm_limit > 0 and st.calls_this_window >= st.rpm_limit:
                    continue
                ready.append((st.calls_this_window, kid, key))
        ready.sort(key=lambda item: item[0])
        return [(kid, key) for _, kid, key in ready]

    def record_success(self, kid: str) -> None:
        with self._lock:
            st = self._states.get(kid)
            if st:
                st.calls_this_window += 1
                st.failures = 0
                st.cooldown_until = 0.0

    def record_failure(self, kid: str, error_text: str = "", retry_after: float | None = None) -> None:
        with self._lock:
            st = self._states.get(kid)
            if not st:
                return
            st.failures += 1
            parsed = retry_after or reset_delay_from_message(error_text)
            wait = parsed if parsed is not None else jittered_backoff(st.failures, base_delay=3.0, max_delay=120.0)
            st.cooldown_until = time.time() + min(600.0, max(1.0, wait))

    def cooldown_remaining(self, provider: str) -> int:
        now = time.time()
        with self._lock:
            waits = [
                max(0.0, st.cooldown_until - now)
                for kid, st in self._states.items()
                if kid.startswith(f"{provider}#")
            ]
        return int(min(waits)) if waits else 0
