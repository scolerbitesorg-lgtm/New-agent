"""E1: Throttled progress streamer (<= 1 progress line every 15s for channels)."""

from __future__ import annotations

import time


class ProgressThrottler:
    """Rate-limits outbound progress lines so channels never get spammed."""

    def __init__(self, min_interval_sec: float = 15.0) -> None:
        self.min_interval_sec = min_interval_sec
        self._last_sent: dict[str, float] = {}

    def should_emit(self, task_id: str, now: float | None = None) -> bool:
        ts = time.monotonic() if now is None else now
        last = self._last_sent.get(task_id, -1e9)
        if ts - last >= self.min_interval_sec:
            self._last_sent[task_id] = ts
            return True
        return False
