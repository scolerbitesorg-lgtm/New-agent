"""E3: Per-task Undo Journal — snapshots files before write/edit/delete for one-command rollback."""

from __future__ import annotations

import base64
import json
import threading
import time
from pathlib import Path
from typing import Any


class UndoJournal:
    """Snapshots original file contents into `<ARO_HOME>/undo/<task_id>.json` before mutation."""

    def __init__(self, undo_dir: Path) -> None:
        self.undo_dir = undo_dir
        self.undo_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def _path_for(self, task_id: str) -> Path:
        safe = "".join(c for c in str(task_id) if c.isalnum() or c in ("-", "_")) or "default"
        return self.undo_dir / f"{safe}.json"

    def snapshot_before_write(self, task_id: str, file_path: Path) -> None:
        fp = file_path.resolve(strict=False)
        with self._lock:
            jp = self._path_for(task_id)
            entries: list[dict[str, Any]] = json.loads(jp.read_text(encoding="utf-8")) if jp.is_file() else []
            # Only record the FIRST original snapshot per path in a given task
            if any(e.get("path") == str(fp) for e in entries):
                return
            if fp.is_file():
                raw = fp.read_bytes()
                if len(raw) > 2_000_000:
                    return
                entries.append({
                    "path": str(fp),
                    "existed": True,
                    "content_b64": base64.b64encode(raw).decode("ascii"),
                    "ts": time.time(),
                })
            else:
                entries.append({"path": str(fp), "existed": False, "content_b64": "", "ts": time.time()})
            jp.write_text(json.dumps(entries, indent=2), encoding="utf-8")

    def restore(self, task_id: str) -> dict[str, Any]:
        with self._lock:
            jp = self._path_for(task_id)
            if not jp.is_file():
                return {"ok": False, "error": f"No undo journal found for task '{task_id}'"}
            entries: list[dict[str, Any]] = json.loads(jp.read_text(encoding="utf-8"))
            restored = 0
            removed = 0
            for e in reversed(entries):
                fp = Path(e["path"])
                if e.get("existed"):
                    fp.parent.mkdir(parents=True, exist_ok=True)
                    fp.write_bytes(base64.b64decode(e["content_b64"]))
                    restored += 1
                elif fp.exists():
                    fp.unlink()
                    removed += 1
            return {"ok": True, "task_id": task_id, "restored": restored, "removed_created": removed}
