"""Named toolset system, per-tool safety metadata, and scope-based filtering.

Inspired by Hermes Agent (`tools/toolsets.py`, MIT) and OpenClaw (`src/agents/agent-tool-availability.ts`, MIT).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

TOOLSET_NAMES: tuple[str, ...] = (
    "core",
    "files",
    "shell",
    "web",
    "browser",
    "vision",
    "media",
    "memory",
    "automation",
    "messaging",
    "coding",
    "mcp",
    "admin",
    "bots",
)

# Toolsets NEVER exposed or callable from non-owner channels.
NON_OWNER_FORBIDDEN_TOOLSETS: frozenset[str] = frozenset({"admin", "shell"})

# Tools disabled by default unless explicitly opted in via config/env.
DEFAULT_DISABLED_TOOLSETS: frozenset[str] = frozenset()

TOOLSET_TOOLS: dict[str, tuple[str, ...]] = {
    "core": ("ask_user", "todo_manage", "consensus_query", "desktop_status"),
    "files": ("file_read", "file_write", "file_edit", "file_list", "doc_extract", "csv_write", "pdf_write", "sheets_action"),
    "shell": ("shell", "code_run", "script_run", "process_start", "process_poll", "process_kill", "process_list"),
    "web": ("web_search", "web_fetch", "web_extract_batch", "http_request", "research_swarm"),
    "browser": (
        "browser_open", "browser_click", "browser_type", "browser_scroll", "browser_extract",
        "browser_screenshot", "browser_dom_snapshot", "browser_open_tabs", "browser_close",
        "browser_back", "browser_forward", "browser_press_key", "browser_console_logs",
        "browser_get_images", "browser_annotated_screenshot",
    ),
    "vision": ("vision_analyze",),
    "media": ("image_generate", "text_to_speech", "transcribe_audio"),
    "memory": (
        "memory_search", "memory_save", "memory_block_set", "memory_block_get", "memory_consolidate",
        "session_search", "kb_ingest", "kb_query", "memory_nudge_review", "user_model_view", "user_model_forget",
        "skill_search", "skill_load", "skill_save", "vault_skill_search",
    ),
    "automation": ("cron_create", "cron_list", "cron_pause", "cron_delete", "heartbeat_status", "backlog_add", "backlog_list", "calendar_ics"),
    "messaging": ("send_message", "notify_owner", "email_action"),
    "coding": ("repo_map", "multi_edit_preview", "multi_edit_apply", "git_ops", "worktree_create", "worktree_remove", "repo_ingest", "github_action"),
    "mcp": ("mcp_call",),
    "admin": (
        "vault_get", "vault_set", "vault_list", "backup_create", "backup_restore",
        "plugin_create", "plugin_run", "plugin_disable", "plugin_rollback",
        "project_list", "project_use", "behavior_adjustment",
    ),
    "bots": ("spawn_subagent", "spawn_subagents_parallel"),
}

TOOL_TO_TOOLSET: dict[str, str] = {
    tool_name: ts_name
    for ts_name, tools in TOOLSET_TOOLS.items()
    for tool_name in tools
}


@dataclass(frozen=True)
class ToolMeta:
    toolset: str
    safety_class: str  # read | write | network | exec | admin
    untrusted_output: bool = False
    requires_owner: bool = False
    timeout_sec: int = 60


_READ_TOOLS = frozenset({
    "file_read", "file_list", "doc_extract", "desktop_status", "repo_map", "multi_edit_preview",
    "memory_search", "memory_block_get", "skill_search", "skill_load", "vault_skill_search",
    "backlog_list", "session_search", "project_list", "cron_list", "heartbeat_status",
    "memory_nudge_review", "user_model_view", "process_list", "process_poll", "todo_manage",
    "browser_dom_snapshot", "browser_extract", "browser_screenshot", "browser_console_logs",
    "browser_get_images", "browser_annotated_screenshot", "ask_user",
})
_NETWORK_TOOLS = frozenset({
    "web_search", "web_fetch", "web_extract_batch", "http_request", "research_swarm",
    "browser_open", "browser_click", "browser_type", "browser_scroll", "browser_open_tabs",
    "browser_close", "browser_back", "browser_forward", "browser_press_key", "vision_analyze",
    "image_generate", "consensus_query", "kb_query", "github_action", "repo_ingest", "send_message",
    "notify_owner", "email_action", "mcp_call", "transcribe_audio",
})
_EXEC_TOOLS = frozenset({
    "shell", "code_run", "script_run", "process_start", "process_kill",
})
_ADMIN_TOOLS = frozenset({
    "vault_get", "vault_set", "vault_list", "backup_create", "backup_restore",
    "plugin_create", "plugin_run", "plugin_disable", "plugin_rollback",
    "project_use", "behavior_adjustment", "cron_delete",
})
_UNTRUSTED_OUTPUT_TOOLS = frozenset({
    "web_search", "web_fetch", "web_extract_batch", "http_request", "research_swarm",
    "browser_open", "browser_extract", "browser_dom_snapshot", "browser_console_logs",
    "browser_get_images", "doc_extract", "kb_query", "mcp_call", "email_action", "repo_ingest",
})


GOAL_TOOLSET_KEYWORDS: dict[str, tuple[str, ...]] = {
    "files": ("file", "folder", "directory", "write", "read", "save", "edit", "csv", "pdf", "doc", "sheet", "report"),
    "shell": ("shell", "command", "terminal", "script", "bash", "install", "build", "compile", "execute", "process", "run the"),
    "web": ("web", "search", "http", "url", "fetch", "download", "research", "news", "website content", "api"),
    "browser": ("browser", "click", "screenshot", "login", "sign in", "form", "webpage", "navigate"),
    "memory": ("remember", "recall", "memory", "knowledge", "skill", "earlier", "past"),
    "messaging": ("message", "email", "notify", "reply", "send to", "whatsapp", "telegram"),
    "coding": ("git", "commit", "repo", "code", "patch", "diff", "branch", "review"),
    "automation": ("cron", "schedule", "remind", "calendar", "recurring", "every day", "backlog"),
    "media": ("image", "audio", "voice", "speak", "transcribe", "generate image"),
    "vision": ("look at", "analyze image", "photo", "picture"),
    "admin": ("vault", "secret", "backup", "plugin", "restore"),
}


def select_toolsets_for_goal(goal: str, available: list[str], max_extra: int = 3) -> list[str]:
    """Deterministic fallback toolset picker: keyword match, capped, always keeps 'core'."""
    text = (goal or "").lower()
    picked: list[str] = []
    for ts_name, words in GOAL_TOOLSET_KEYWORDS.items():
        if ts_name not in available:
            continue
        if any(w in text for w in words):
            picked.append(ts_name)
    if not picked:
        for default in ("files", "web", "shell"):
            if default in available:
                picked.append(default)
    out = ["core"] if "core" in available else []
    for name in picked:
        if name not in out:
            out.append(name)
    return out[: 1 + max(0, max_extra)]


def get_tool_meta(tool_name: str) -> ToolMeta:
    """Return authoritative safety class, toolset, untrusted flag, and timeout for any tool."""
    ts = TOOL_TO_TOOLSET.get(tool_name, "admin")
    if tool_name in _ADMIN_TOOLS or ts == "admin":
        sc = "admin"
    elif tool_name in _EXEC_TOOLS or ts == "shell":
        sc = "exec"
    elif tool_name in _NETWORK_TOOLS:
        sc = "network"
    elif tool_name in _READ_TOOLS:
        sc = "read"
    else:
        sc = "write"
    req_owner = sc in ("admin", "exec") or ts in NON_OWNER_FORBIDDEN_TOOLSETS
    return ToolMeta(
        toolset=ts,
        safety_class=sc,
        untrusted_output=tool_name in _UNTRUSTED_OUTPUT_TOOLS,
        requires_owner=req_owner,
        timeout_sec=120 if sc == "exec" else 60,
    )


class ToolsetManager:
    """Persisted toolset enable/disable rules (global, per-project, per-bot, per-channel)."""

    def __init__(self, home: Path) -> None:
        self.path = home / "toolsets.json"

    def _load(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {"disabled": sorted(DEFAULT_DISABLED_TOOLSETS), "projects": {}, "bots": {}, "channels": {}}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {
                    "disabled": list(data.get("disabled") or []),
                    "projects": dict(data.get("projects") or {}),
                    "bots": dict(data.get("bots") or {}),
                    "channels": dict(data.get("channels") or {}),
                }
        except Exception:
            pass
        return {"disabled": [], "projects": {}, "bots": {}, "channels": {}}

    def _save(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")

    def enable(self, toolset: str, *, scope: str = "global", name: str = "") -> dict[str, Any]:
        ts = toolset.strip().lower()
        if ts not in TOOLSET_TOOLS:
            return {"ok": False, "error": f"Unknown toolset '{ts}'. Valid: {', '.join(TOOLSET_NAMES)}"}
        data = self._load()
        if scope == "global":
            data["disabled"] = sorted({x for x in data["disabled"] if x != ts})
        else:
            bucket = data.setdefault(scope, {})
            entry = bucket.setdefault(name, {"enabled": list(TOOLSET_NAMES), "disabled": []})
            entry["disabled"] = sorted({x for x in entry.get("disabled", []) if x != ts})
            if ts not in entry.get("enabled", []):
                entry.setdefault("enabled", []).append(ts)
        self._save(data)
        return {"ok": True, "toolset": ts, "scope": scope, "name": name, "enabled": True}

    def disable(self, toolset: str, *, scope: str = "global", name: str = "") -> dict[str, Any]:
        ts = toolset.strip().lower()
        if ts not in TOOLSET_TOOLS:
            return {"ok": False, "error": f"Unknown toolset '{ts}'. Valid: {', '.join(TOOLSET_NAMES)}"}
        data = self._load()
        if scope == "global":
            if ts not in data["disabled"]:
                data["disabled"].append(ts)
                data["disabled"] = sorted(set(data["disabled"]))
        else:
            bucket = data.setdefault(scope, {})
            entry = bucket.setdefault(name, {"enabled": list(TOOLSET_NAMES), "disabled": []})
            if ts not in entry.get("disabled", []):
                entry.setdefault("disabled", []).append(ts)
            entry["enabled"] = [x for x in entry.get("enabled", []) if x != ts]
        self._save(data)
        return {"ok": True, "toolset": ts, "scope": scope, "name": name, "enabled": False}

    def enabled_toolsets(
        self,
        *,
        is_owner: bool = True,
        project: str = "",
        bot: str = "",
        channel: str = "",
        allowed_override: list[str] | None = None,
    ) -> list[str]:
        data = self._load()
        enabled: set[str] = set(TOOLSET_NAMES) - set(data.get("disabled") or [])
        for scope, key in (("projects", project), ("bots", bot), ("channels", channel)):
            if key and key in data.get(scope, {}):
                cfg = data[scope][key]
                if cfg.get("enabled"):
                    enabled &= set(cfg["enabled"])
                enabled -= set(cfg.get("disabled") or [])
        if allowed_override is not None:
            enabled &= set(allowed_override)
        if not is_owner:
            enabled -= NON_OWNER_FORBIDDEN_TOOLSETS
        return sorted(enabled)

    def is_tool_allowed(
        self,
        tool_name: str,
        *,
        is_owner: bool = True,
        project: str = "",
        bot: str = "",
        channel: str = "",
        allowed_override: list[str] | None = None,
    ) -> tuple[bool, str]:
        meta = get_tool_meta(tool_name)
        if not is_owner and (meta.requires_owner or meta.toolset in NON_OWNER_FORBIDDEN_TOOLSETS):
            return False, f"Tool '{tool_name}' ({meta.toolset}/{meta.safety_class}) is forbidden on non-owner channels"
        active = set(
            self.enabled_toolsets(
                is_owner=is_owner,
                project=project,
                bot=bot,
                channel=channel,
                allowed_override=allowed_override,
            )
        )
        if meta.toolset not in active:
            return False, f"Toolset '{meta.toolset}' is disabled for tool '{tool_name}'"
        return True, ""

    def filter_descriptions(
        self,
        descriptions: list[dict[str, str]],
        *,
        is_owner: bool = True,
        project: str = "",
        bot: str = "",
        channel: str = "",
        allowed_override: list[str] | None = None,
    ) -> list[dict[str, str]]:
        out: list[dict[str, str]] = []
        for item in descriptions:
            ok, _ = self.is_tool_allowed(
                item["name"],
                is_owner=is_owner,
                project=project,
                bot=bot,
                channel=channel,
                allowed_override=allowed_override,
            )
            if ok:
                out.append(item)
        return out

    def status(self) -> dict[str, Any]:
        data = self._load()
        disabled = set(data.get("disabled") or [])
        return {
            "toolsets": [
                {
                    "name": ts,
                    "enabled": ts not in disabled,
                    "non_owner_forbidden": ts in NON_OWNER_FORBIDDEN_TOOLSETS,
                    "tools": list(TOOLSET_TOOLS[ts]),
                }
                for ts in TOOLSET_NAMES
            ],
            "overrides": {k: data[k] for k in ("projects", "bots", "channels") if data.get(k)},
        }
