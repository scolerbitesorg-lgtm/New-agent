"""Tamper-evident audit log for every tool call (hash-chained JSONL).

OpenClaw ships an audit directory; ARO had none. Each entry carries the hash of the
previous entry, so deleting or editing a line breaks the chain and `verify()` reports
the first bad sequence number. Arguments are hashed, never stored in clear, so the
log can be shown to the owner without leaking secrets.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

GENESIS = "0" * 64


def _canonical(payload: dict[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def args_digest(args: dict[str, Any] | None) -> str:
    return hashlib.sha256(_canonical(args or {}).encode("utf-8")).hexdigest()


class AuditLog:
    """Append-only, hash-chained audit log stored as JSONL."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def _last_hash_and_seq(self) -> tuple[str, int]:
        if not self.path.is_file():
            return GENESIS, 0
        last_hash, last_seq = GENESIS, 0
        try:
            with self.path.open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    last_hash = str(row.get("hash") or last_hash)
                    last_seq = int(row.get("seq") or last_seq)
        except OSError:
            return GENESIS, 0
        return last_hash, last_seq

    def record(self, kind: str, **fields: Any) -> dict[str, Any]:
        """Append one entry and return it."""
        with self._lock:
            prev_hash, seq = self._last_hash_and_seq()
            entry: dict[str, Any] = {
                "seq": seq + 1,
                "ts": time.time(),
                "kind": str(kind),
                "prev": prev_hash,
            }
            for key, value in fields.items():
                if key in ("seq", "ts", "kind", "prev", "hash"):
                    continue
                entry[key] = value
            entry["hash"] = hashlib.sha256(_canonical(entry).encode("utf-8")).hexdigest()
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            return entry

    def record_tool_call(
        self,
        tool: str,
        args: dict[str, Any] | None,
        result: dict[str, Any] | None,
        *,
        task_id: str = "",
        channel: str = "",
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        res = result or {}
        fields: dict[str, Any] = {
            "tool": str(tool),
            "args_sha256": args_digest(args),
            "ok": bool(res.get("ok", False)),
            "error": str(res.get("error") or "")[:300],
            "output_bytes": len(str(res.get("output") or "")),
            "task_id": task_id,
            "channel": channel,
        }
        if extra:
            fields.update(extra)
        return self.record("tool_call", **fields)

    def verify(self) -> dict[str, Any]:
        """Re-walk the chain; report the first entry whose hash or link does not match."""
        if not self.path.is_file():
            return {"ok": True, "entries": 0, "first_bad_seq": None}
        prev = GENESIS
        count = 0
        with self.path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                count += 1
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    return {"ok": False, "entries": count, "first_bad_seq": count, "reason": "unparseable line"}
                stored = str(row.pop("hash", ""))
                if row.get("prev") != prev:
                    return {"ok": False, "entries": count, "first_bad_seq": int(row.get("seq") or count), "reason": "broken link"}
                if hashlib.sha256(_canonical(row).encode("utf-8")).hexdigest() != stored:
                    return {"ok": False, "entries": count, "first_bad_seq": int(row.get("seq") or count), "reason": "hash mismatch"}
                prev = stored
        return {"ok": True, "entries": count, "first_bad_seq": None}

    def tail(self, limit: int = 20) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        rows: list[dict[str, Any]] = []
        with self.path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        return rows[-max(1, int(limit)):]
