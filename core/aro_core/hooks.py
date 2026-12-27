"""Owner-defined tool hooks: deterministic pre/post policy around every tool call.

Config lives in `$ARO_HOME/hooks.json`:

    {
      "hooks": [
        {"id": "no-prod-git", "event": "before_tool", "tool": "shell",
         "when": {"args_contains": "git push"}, "action": "block",
         "reason": "no pushing from the agent"},
        {"id": "tag-writes", "event": "after_tool", "tool": "file_write",
         "action": "note", "reason": "write happened"}
      ]
    }

Actions: `block` (refuse the call), `approve` (require owner approval),
`rewrite` (replace args with `when.set_args`), `note` (after_tool: emit a note).
Matching is literal, case-insensitive substring or exact tool name; no code runs
from the config, so a hostile hooks file cannot execute anything.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


class HookDecision:
    def __init__(self, action: str = "allow", reason: str = "", args: dict[str, Any] | None = None, hook_id: str = "") -> None:
        self.action = action
        self.reason = reason
        self.args = args
        self.hook_id = hook_id

    def to_dict(self) -> dict[str, Any]:
        return {"action": self.action, "reason": self.reason, "hook_id": self.hook_id}


class HookManager:
    """Loads hooks.json and evaluates it before/after tool calls."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self._cache: tuple[float, list[dict[str, Any]]] | None = None

    def load(self) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        try:
            mtime = self.path.stat().st_mtime
        except OSError:
            return []
        if self._cache and self._cache[0] == mtime:
            return self._cache[1]
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        hooks = raw.get("hooks") if isinstance(raw, dict) else raw
        hooks = [h for h in (hooks or []) if isinstance(h, dict) and h.get("event") in ("before_tool", "after_tool")]
        self._cache = (mtime, hooks)
        return hooks

    @staticmethod
    def _matches(hook: dict[str, Any], tool: str, args: dict[str, Any]) -> bool:
        want_tool = str(hook.get("tool") or "*").strip()
        if want_tool not in ("*", tool):
            return False
        when = hook.get("when") or {}
        if not isinstance(when, dict):
            return True
        needle = str(when.get("args_contains") or "").strip().lower()
        if needle:
            haystack = json.dumps(args, ensure_ascii=False, sort_keys=True).lower()
            if needle not in haystack:
                return False
        exact = when.get("args_equals")
        if isinstance(exact, dict):
            for key, value in exact.items():
                if args.get(key) != value:
                    return False
        return True

    def before_tool(self, tool: str, args: dict[str, Any]) -> HookDecision:
        for hook in self.load():
            if hook.get("event") != "before_tool" or not self._matches(hook, tool, args):
                continue
            action = str(hook.get("action") or "note").lower()
            reason = str(hook.get("reason") or f"hook {hook.get('id', '?')} matched")
            hook_id = str(hook.get("id") or "")
            if action in ("block", "approve"):
                return HookDecision(action=action, reason=reason, hook_id=hook_id)
            if action == "rewrite":
                new_args = (hook.get("when") or {}).get("set_args")
                if isinstance(new_args, dict):
                    merged = dict(args)
                    merged.update(new_args)
                    return HookDecision(action="rewrite", reason=reason, args=merged, hook_id=hook_id)
            # "note" and anything unknown fall through to allow
        return HookDecision()

    def after_tool(self, tool: str, args: dict[str, Any], result: dict[str, Any]) -> list[str]:
        notes: list[str] = []
        for hook in self.load():
            if hook.get("event") != "after_tool" or not self._matches(hook, tool, args):
                continue
            if str(hook.get("action") or "note").lower() != "note":
                continue
            note = str(hook.get("reason") or f"hook {hook.get('id', '?')} fired")
            if hook.get("when", {}).get("on_error_only") and result.get("ok"):
                continue
            notes.append(note)
        return notes
