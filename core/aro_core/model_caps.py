"""L3 Model Capability Registry: learns per-model reliability locally for smart routing."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any


class ModelCapabilityRegistry:
    """Persists per-model JSON validity, tool success, empty replies, latency, and 429s."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._data: dict[str, dict[str, Any]] = self._load()

    def _load(self) -> dict[str, dict[str, Any]]:
        if not self.path.is_file():
            return {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            return raw if isinstance(raw, dict) else {}
        except Exception:
            return {}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self._data, indent=2, sort_keys=True), encoding="utf-8")

    def record(
        self,
        model_id: str,
        *,
        latency_ms: float = 0.0,
        json_ok: bool = True,
        tool_ok: bool | None = None,
        empty: bool = False,
        rate_limited: bool = False,
    ) -> None:
        key = str(model_id or "unknown").strip()
        with self._lock:
            row = self._data.setdefault(
                key,
                {
                    "calls": 0,
                    "json_ok": 0,
                    "tool_attempts": 0,
                    "tool_ok": 0,
                    "empty_replies": 0,
                    "rate_limits_429": 0,
                    "avg_latency_ms": 0.0,
                    "updated_at": 0.0,
                },
            )
            n = row["calls"] + 1
            row["calls"] = n
            if json_ok:
                row["json_ok"] += 1
            if tool_ok is not None:
                row["tool_attempts"] += 1
                if tool_ok:
                    row["tool_ok"] += 1
            if empty:
                row["empty_replies"] += 1
            if rate_limited:
                row["rate_limits_429"] += 1
            if latency_ms > 0:
                row["avg_latency_ms"] = round(((row["avg_latency_ms"] * (n - 1)) + latency_ms) / n, 1)
            row["updated_at"] = time.time()
            self._save()

    def stats(self) -> dict[str, Any]:
        with self._lock:
            out: dict[str, Any] = {}
            for k, v in self._data.items():
                calls = max(1, int(v.get("calls", 0)))
                t_att = int(v.get("tool_attempts", 0))
                out[k] = {
                    **v,
                    "json_validity_pct": round(100.0 * v.get("json_ok", 0) / calls, 1),
                    "tool_success_pct": round(100.0 * v.get("tool_ok", 0) / max(1, t_att), 1) if t_att else None,
                    "empty_rate_pct": round(100.0 * v.get("empty_replies", 0) / calls, 1),
                }
            return out

    def prefer_best(self, candidates: list[str]) -> str | None:
        if not candidates:
            return None
        st = self.stats()

        def _score(cid: str) -> float:
            row = st.get(cid)
            if not row:
                return 50.0  # neutral prior
            return float(row["json_validity_pct"]) - float(row["empty_rate_pct"]) * 0.5 - float(row["rate_limits_429"]) * 5.0

        return max(candidates, key=_score)
