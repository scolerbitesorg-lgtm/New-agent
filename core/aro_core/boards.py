"""Boards (task lists) and a decision log — OpenClaw has `src/{boards,projects,decisions}`.

Boards live in `$ARO_HOME/boards.json`; decisions append to `$ARO_HOME/decisions.jsonl`
so a decision can never be silently rewritten. Both are plain files the owner can read.
"""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any

STATUSES = ("todo", "doing", "blocked", "done")


class BoardStore:
    def __init__(self, home: Path | str) -> None:
        self.home = Path(home)
        self.boards_path = self.home / "boards.json"
        self.decisions_path = self.home / "decisions.jsonl"

    # ---------- boards ----------
    def _load(self) -> dict[str, Any]:
        if not self.boards_path.is_file():
            return {"boards": {}}
        try:
            data = json.loads(self.boards_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"boards": {}}
        if not isinstance(data, dict) or not isinstance(data.get("boards"), dict):
            return {"boards": {}}
        return data

    def _save(self, data: dict[str, Any]) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        self.boards_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    def create_board(self, name: str) -> dict[str, Any]:
        slug = name.strip().lower().replace(" ", "-")
        if not slug:
            return {"ok": False, "error": "board name required"}
        data = self._load()
        if slug in data["boards"]:
            return {"ok": False, "error": f"board '{slug}' already exists"}
        data["boards"][slug] = {"name": name.strip(), "created": time.time(), "items": []}
        self._save(data)
        return {"ok": True, "board": slug}

    def list_boards(self) -> list[dict[str, Any]]:
        data = self._load()
        return [
            {"board": slug, "name": b.get("name", slug), "items": len(b.get("items") or [])}
            for slug, b in sorted(data["boards"].items())
        ]

    def add_item(self, board: str, title: str, status: str = "todo", owner: str = "") -> dict[str, Any]:
        if status not in STATUSES:
            return {"ok": False, "error": f"status must be one of {STATUSES}"}
        title = title.strip()
        if not title:
            return {"ok": False, "error": "item title required"}
        data = self._load()
        if board not in data["boards"]:
            return {"ok": False, "error": f"unknown board '{board}'"}
        item = {
            "id": f"it-{uuid.uuid4().hex[:8]}",
            "title": title,
            "status": status,
            "owner": owner,
            "updated": time.time(),
        }
        data["boards"][board]["items"].append(item)
        self._save(data)
        return {"ok": True, "item": item}

    def move_item(self, board: str, item_id: str, status: str) -> dict[str, Any]:
        if status not in STATUSES:
            return {"ok": False, "error": f"status must be one of {STATUSES}"}
        data = self._load()
        if board not in data["boards"]:
            return {"ok": False, "error": f"unknown board '{board}'"}
        for item in data["boards"][board]["items"]:
            if item.get("id") == item_id:
                item["status"] = status
                item["updated"] = time.time()
                self._save(data)
                return {"ok": True, "item": item}
        return {"ok": False, "error": f"unknown item '{item_id}'"}

    def list_items(self, board: str, status: str | None = None) -> dict[str, Any]:
        data = self._load()
        if board not in data["boards"]:
            return {"ok": False, "error": f"unknown board '{board}'", "items": []}
        items = data["boards"][board]["items"]
        if status:
            items = [i for i in items if i.get("status") == status]
        return {"ok": True, "board": board, "items": items}

    # ---------- decisions ----------
    def log_decision(self, title: str, decision: str, rationale: str = "", tags: list[str] | None = None) -> dict[str, Any]:
        title = title.strip()
        decision = decision.strip()
        if not title or not decision:
            return {"ok": False, "error": "title and decision are required"}
        row = {
            "id": f"dec-{uuid.uuid4().hex[:8]}",
            "ts": time.time(),
            "title": title,
            "decision": decision,
            "rationale": rationale.strip(),
            "tags": list(tags or []),
        }
        self.home.mkdir(parents=True, exist_ok=True)
        with self.decisions_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        return {"ok": True, "decision": row}

    def list_decisions(self, limit: int = 20) -> list[dict[str, Any]]:
        if not self.decisions_path.is_file():
            return []
        rows = []
        with self.decisions_path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        return rows[-max(1, int(limit)):]
