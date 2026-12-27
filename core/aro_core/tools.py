"""Unified A2Z tool suite combining Hermes, OpenClaw, Agent Zero, and ARO capabilities."""

from __future__ import annotations

import html
import json
import logging
import os
import re
import shlex
import subprocess
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

from aro_core.backup import create_backup, restore_backup
from aro_core.browser import BrowserPool
from aro_core.coding import apply_multi_file_edits, build_repo_map, preview_multi_file_diff
from aro_core.computer import desktop_capabilities, extract_document, write_csv_file, write_pdf
from aro_core.config import AROConfig
from aro_core.crew import RoleCrew
from aro_core.integrations import IntegrationsRunner
from aro_core.mcp import MCPStdioClient, load_mcp_servers
from aro_core.memory import MemoryStore
from aro_core.research import append_freshness_year, filter_junk_results, is_freshness_query, prefer_news_or_official
from aro_core.code_guard import scan_python_code_safety
from aro_core.safety import OneTimeApprovalStore, evaluate_tool_call, resolve_approval_mode
from aro_core.skills import SkillRegistry
from aro_core.tools_extra import (
    EXTRA_TOOL_DESCRIPTIONS,
    BackgroundProcessPool,
    OutboundSendGuard,
    run_transcribe,
    run_tts,
    todo_manage,
    web_extract_batch,
)
from aro_core.toolsets import ToolsetManager
from aro_core.vault import SecretRedactor, SecretVault
from aro_core.web_extract import detect_captcha, dom_snapshot, extract_reader_markdown, page_to_markdown
from aro_core.worktrees import WorktreePool


class ToolContext:
    """Shared dependencies passed into every tool execution."""

    def __init__(
        self,
        cfg: AROConfig,
        memory: MemoryStore,
        skills: SkillRegistry,
        vault: SecretVault,
        redactor: SecretRedactor,
        browsers: BrowserPool,
        emit_event: Callable[[dict[str, Any]], None] | None = None,
        approval_hook: Callable[[str, dict[str, Any], str], bool] | None = None,
        subagent_hook: Callable[[str, str], str] | None = None,
        parallel_subagent_hook: Callable[[list[dict[str, str]]], list[dict[str, Any]]] | None = None,
        takeover: Any = None,
        is_owner: bool = True,
        channel: str = "",
        bot_name: str = "",
        allowed_toolsets: list[str] | None = None,
        send_message_hook: Callable[[str, str, str], dict[str, Any]] | None = None,
        router: Any = None,
        channel_allow_check: Callable[[str, str], bool] | None = None,
        undo_journal: Any = None,
        task_id: str = "",
    ) -> None:
        self.cfg = cfg
        self.memory = memory
        self.skills = skills
        self.vault = vault
        self.redactor = redactor
        self.browsers = browsers
        self.emit_event = emit_event or (lambda _ev: None)
        self.approval_hook = approval_hook
        self.subagent_hook = subagent_hook
        self.parallel_subagent_hook = parallel_subagent_hook
        self.takeover = takeover
        self.is_owner = is_owner
        self.channel = channel
        self.bot_name = bot_name
        self.allowed_toolsets = allowed_toolsets
        self.send_message_hook = send_message_hook
        self.router = router
        self.channel_allow_check = channel_allow_check
        self.undo_journal = undo_journal
        self.task_id = task_id


TOOL_DESCRIPTIONS: list[dict[str, str]] = [
    {"name": "shell", "args": '{"command": "...", "cwd": "...", "timeout": 60}', "desc": "Execute a bash command."},
    {"name": "code_run", "args": '{"language": "python|node|bash", "code": "..."}', "desc": "Run inline Python, Node.js, or Bash code."},
    {"name": "file_read", "args": '{"path": "...", "start_line": 1, "end_line": 200}', "desc": "Read file contents."},
    {"name": "file_write", "args": '{"path": "...", "content": "..."}', "desc": "Write/overwrite a file."},
    {"name": "file_edit", "args": '{"path": "...", "target": "...", "replacement": "..."}', "desc": "Replace exact text in a file."},
    {"name": "file_list", "args": '{"path": "..."}', "desc": "List files in a directory."},
    {"name": "web_search", "args": '{"query": "..."}', "desc": "Search the web and return titles/URLs/snippets."},
    {"name": "web_fetch", "args": '{"url": "..."}', "desc": "Fetch URL and extract readable text."},
    {"name": "http_request", "args": '{"method": "GET|POST", "url": "...", "headers": {}, "body": ""}', "desc": "Make HTTP/API calls."},
    {"name": "browser_open", "args": '{"url": "...", "profile": "default"}', "desc": "Open URL in isolated Playwright Chromium profile."},
    {"name": "browser_click", "args": '{"selector": "...", "profile": "default", "x": null, "y": null}', "desc": "Click selector or coordinates."},
    {"name": "browser_type", "args": '{"selector": "...", "text": "...", "submit": false, "profile": "default"}', "desc": "Type into input."},
    {"name": "browser_scroll", "args": '{"delta_y": 700, "profile": "default"}', "desc": "Scroll browser page."},
    {"name": "browser_extract", "args": '{"selector": "body", "profile": "default"}', "desc": "Extract page text."},
    {"name": "browser_screenshot", "args": '{"name": "shot", "profile": "default"}', "desc": "Take browser screenshot."},
    {"name": "browser_dom_snapshot", "args": '{"profile": "default"}', "desc": "Get indexed DOM elements [1],[2]... and Markdown."},
    {"name": "browser_open_tabs", "args": '{"urls": ["..."], "profile": "default"}', "desc": "Open multiple tabs in parallel."},
    {"name": "browser_close", "args": '{"profile": "default"}', "desc": "Close browser profile."},
    {"name": "doc_extract", "args": '{"path": "..."}', "desc": "Extract text/rows from PDF, XLSX, CSV, JSON, or Markdown."},
    {"name": "csv_write", "args": '{"path": "...", "headers": [], "rows": []}', "desc": "Write tabular data to CSV."},
    {"name": "pdf_write", "args": '{"path": "...", "title": "...", "lines": []}', "desc": "Create a clean PDF 1.4 document (stdlib)."},
    {"name": "github_action", "args": '{"action": "status|list_issues|create_issue", "repo": "owner/repo", "title": "", "body": ""}', "desc": "Real GitHub CLI/REST integration."},
    {"name": "sheets_action", "args": '{"action": "read|write|append", "path": "...", "headers": [], "rows": []}', "desc": "Read/write/append CSV/XLSX sheets."},
    {"name": "email_action", "args": '{"action": "unread|send", "to": "", "subject": "", "body": "", "in_reply_to": ""}', "desc": "Real IMAP/SMTP email integration."},
    {"name": "calendar_ics", "args": '{"path": "...", "summary": "...", "dtstart_utc": "20261220T090000Z", "dtend_utc": "20261220T100000Z", "description": ""}', "desc": "Create portable .ics calendar invite."},
    {"name": "vault_skill_search", "args": '{"query": "..."}', "desc": "Search full on-demand skills vault (46+ MIT skills)."},
    {"name": "desktop_status", "args": '{}', "desc": "Inspect Linux desktop (Xvfb/xdotool/noVNC) availability."},
    {"name": "repo_map", "args": '{"repo": "..."}', "desc": "Generate compact AST symbol map of repository."},
    {"name": "multi_edit_preview", "args": '{"edits": [{"path": "...", "target": "...", "replacement": "..."}]}', "desc": "Preview unified multi-file diff."},
    {"name": "multi_edit_apply", "args": '{"edits": [...]}', "desc": "Atomically apply multi-file edits with backups."},
    {"name": "research_swarm", "args": '{"topic": "...", "angles": []}', "desc": "Run parallel multi-angle research workers."},
    {"name": "backup_create", "args": '{"dest": ""}', "desc": "Create SHA-256 verified workspace backup zip."},
    {"name": "backup_restore", "args": '{"archive": "..."}', "desc": "Verify and restore workspace backup zip."},
    {"name": "git_ops", "args": '{"repo": "...", "action": "status|diff|branch|commit|rollback", "arg": ""}', "desc": "Git operations."},
    {"name": "memory_search", "args": '{"query": "..."}', "desc": "Search long-term memory (FTS5)."},
    {"name": "memory_save", "args": '{"category": "...", "title": "...", "content": "...", "tags": ""}', "desc": "Save long-term memory."},
    {"name": "memory_block_set", "args": '{"block": "user_prefs|scratch", "content": "...", "max_chars": 2000}', "desc": "Update a self-editing memory block."},
    {"name": "memory_block_get", "args": '{"block": "..."}', "desc": "Read a self-editing memory block."},
    {"name": "memory_consolidate", "args": '{}', "desc": "Deduplicate and consolidate stored memories."},
    {"name": "skill_search", "args": '{"query": "..."}', "desc": "Search reusable recipes in /agent/skills."},
    {"name": "skill_load", "args": '{"slug": "..."}', "desc": "Load full skill instructions on demand."},
    {"name": "skill_save", "args": '{"slug": "...", "description": "...", "instructions": "...", "tags": []}', "desc": "Save reusable skill."},
    {"name": "worktree_create", "args": '{"repo": "...", "name": "..."}', "desc": "Create isolated git worktree for parallel coding."},
    {"name": "worktree_remove", "args": '{"repo": "...", "name": "..."}', "desc": "Remove git worktree after work finishes."},
    {"name": "backlog_add", "args": '{"goal": "...", "priority": 5}', "desc": "Add a task to persistent GoalQueue backlog."},
    {"name": "backlog_list", "args": '{}', "desc": "List backlog goals."},
    {"name": "vault_get", "args": '{"name": "..."}', "desc": "Read secret from encrypted /agent/vault."},
    {"name": "vault_set", "args": '{"name": "...", "value": "..."}', "desc": "Store secret in encrypted /agent/vault."},
    {"name": "vault_list", "args": '{}', "desc": "List stored secret names."},
    {"name": "spawn_subagent", "args": '{"role": "...", "goal": "..."}', "desc": "Delegate subtask to an isolated subagent."},
    {"name": "spawn_subagents_parallel", "args": '{"tasks": [{"role": "...", "goal": "..."}]}', "desc": "Run multiple subagents concurrently and aggregate outputs."},
    {"name": "notify_owner", "args": '{"message": "...", "screenshot_path": ""}', "desc": "Send notification/screenshot to owner."},
    {"name": "mcp_call", "args": '{"server": "...", "tool": "...", "arguments": {}}', "desc": "Invoke an external MCP stdio tool."},
    {"name": "plugin_create", "args": '{"name": "...", "version": "1.0.0", "description": "...", "tool_code": "...", "test_code": "...", "permissions": {}}', "desc": "Stage a new plugin, run AST guard and tests, then await owner approval."},
    {"name": "plugin_run", "args": '{"name": "...", "args": {}}', "desc": "Execute an enabled plugin."},
    {"name": "plugin_disable", "args": '{"name": "...", "reason": "..."}', "desc": "Disable a plugin."},
    {"name": "plugin_rollback", "args": '{"name": "..."}', "desc": "Rollback a plugin to its previous git version."},
    {"name": "repo_ingest", "args": '{"url_or_path": "...", "name": ""}', "desc": "Shallow-clone repo, check license, save PROVENANCE and searchable repo card."},
    {"name": "session_search", "args": '{"query": "...", "limit": 5}', "desc": "Search past sessions/tasks and memories with a concise recap."},
    {"name": "kb_ingest", "args": '{"path": "", "url": "", "source": "", "text": ""}', "desc": "Ingest jailed local file, public https URL, or text into active project knowledge base."},
    {"name": "kb_query", "args": '{"query": "...", "top_k": 3}', "desc": "Query active project knowledge base and return untrusted cited chunks."},
    {"name": "project_list", "args": '{}', "desc": "List isolated projects and show which one is active."},
    {"name": "project_use", "args": '{"name": "..."}', "desc": "Switch active isolated project (or create if missing)."},
    {"name": "cron_create", "args": '{"schedule_text": "...", "delivery_target": "webui"}', "desc": "Propose a natural-language cron job awaiting owner confirmation."},
    {"name": "cron_list", "args": '{}', "desc": "List cron jobs and run history."},
    {"name": "cron_pause", "args": '{"job_id": "..."}', "desc": "Pause a cron job."},
    {"name": "cron_delete", "args": '{"job_id": "..."}', "desc": "Delete a cron job."},
    {"name": "heartbeat_status", "args": '{}', "desc": "Check heartbeat enabled/rate-cap status."},
    {"name": "behavior_adjustment", "args": '{"rule": "..."}', "desc": "Save a persistent owner preference rule (refuses unsafe/blind-agreement rules)."},
    {"name": "memory_nudge_review", "args": '{"action": "list|clear"}', "desc": "Review or clear post-task memory nudges."},
    {"name": "user_model_view", "args": '{}', "desc": "View compact local editable owner profile."},
    {"name": "user_model_forget", "args": '{"key": "..."}', "desc": "Forget a stored owner profile fact."},
    {"name": "script_run", "args": '{"code": "..."}', "desc": "Run allow-listed Python script calling ARO tools via approval-gated ProgrammaticToolBridge."},
] + EXTRA_TOOL_DESCRIPTIONS


def _strip_html(raw: str) -> str:
    cleaned = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw, flags=re.S | re.I)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    cleaned = html.unescape(cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def _json_type_for(sample: Any) -> str:
    if isinstance(sample, bool):
        return "boolean"
    if isinstance(sample, (int, float)):
        return "number"
    if isinstance(sample, list):
        return "array"
    if isinstance(sample, dict):
        return "object"
    return "string"


def build_tool_schemas() -> list[dict[str, Any]]:
    """Build provider-agnostic native tool schemas directly from TOOL_DESCRIPTIONS."""
    schemas: list[dict[str, Any]] = []
    for item in TOOL_DESCRIPTIONS:
        props: dict[str, Any] = {}
        try:
            raw_args = json.loads(item.get("args", "{}"))
            if isinstance(raw_args, dict):
                for k, v in raw_args.items():
                    props[str(k)] = {"type": _json_type_for(v)}
        except Exception:
            props = {}
        schemas.append(
            {
                "name": item["name"],
                "description": item.get("desc", ""),
                "parameters": {"type": "object", "properties": props},
            }
        )
    return schemas


_BASE_ENV_KEYS = ("PATH", "HOME", "LANG")


def _scrubbed_env(allow_env: dict[str, str] | None = None) -> dict[str, str]:
    """Build minimal subprocess env (PATH, HOME, LANG + explicit allow-listed vars), never secrets."""
    clean: dict[str, str] = {}
    for k in _BASE_ENV_KEYS:
        val = os.environ.get(k)
        if val is not None:
            clean[k] = val
    if allow_env:
        for k, v in allow_env.items():
            upper = k.upper()
            if upper.endswith("_API_KEY") or upper.endswith("_TOKEN") or upper.startswith("ARO_VAULT_"):
                continue
            clean[k] = str(v)
    return clean


class ToolExecutor:
    """Executes ARO tools with safety checks, secret redaction, and live event emission."""

    def __init__(self, ctx: ToolContext) -> None:
        self.ctx = ctx
        self._one_time_approvals = OneTimeApprovalStore()
        self.untrusted_in_context = False
        self.toolsets = ToolsetManager(ctx.cfg.home)
        self.bg_procs = BackgroundProcessPool()
        self.send_guard = OutboundSendGuard()
        from aro_core.audit import AuditLog
        from aro_core.hooks import HookManager

        self.hooks = HookManager(ctx.cfg.home / "hooks.json")
        self.audit = AuditLog(ctx.cfg.home / "logs" / "audit.jsonl")

    def execute(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        """Run a tool, then record it in the hash-chained audit log and fire after-hooks."""
        result = self._execute_inner(name, args)
        try:
            notes = self.hooks.after_tool(name, args, result)
            if notes:
                result = {**result, "hook_notes": notes}
            self.audit.record_tool_call(
                name,
                args,
                result,
                task_id=str(getattr(self.ctx, "task_id", "") or ""),
                channel=str(getattr(self.ctx, "channel", "") or ""),
            )
        except Exception:
            # Auditing must never break a tool call; failures stay silent here and are
            # visible through `aro audit --verify`.
            pass
        return result

    def _execute_inner(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        """Run a named tool with toolset gating, strict safety policy, single-use approvals, and secret redaction."""
        hook = self.hooks.before_tool(name, args)
        if hook.action == "block":
            return {"ok": False, "output": "", "error": f"Blocked by owner hook: {hook.reason}", "hook": hook.hook_id}
        if hook.action == "approve":
            if not self._one_time_approvals.consume(name, args):
                return {
                    "ok": False,
                    "output": "",
                    "error": f"Owner hook requires approval: {hook.reason}",
                    "hook": hook.hook_id,
                }
        if hook.action == "rewrite" and hook.args is not None:
            args = hook.args
        ts_ok, ts_err = self.toolsets.is_tool_allowed(
            name,
            is_owner=self.ctx.is_owner,
            bot=self.ctx.bot_name,
            channel=self.ctx.channel,
            allowed_override=self.ctx.allowed_toolsets,
        )
        if not ts_ok:
            return {"ok": False, "output": "", "error": ts_err}
        decision = evaluate_tool_call(name, args)
        if name in ("shell", "process_start"):
            from aro_core.exec_policy import evaluate_exec_command
            ws_default = self.ctx.cfg.home / "workspace"
            ws_default.mkdir(parents=True, exist_ok=True)
            try:
                eff_cwd = self._resolve_jailed_path(str(args.get("cwd") or ws_default))
            except PermissionError as exc:
                decision = type(decision)("approve", str(exc))
            else:
                pol = evaluate_exec_command(args.get("command") or "", cfg_home=self.ctx.cfg.home, cwd=eff_cwd, artifacts_dir=self.ctx.cfg.artifacts_dir)
                decision = type(decision)(pol.decision, pol.reason)
        elif name == "code_run" and str(args.get("language", "python")).lower() in ("bash", "sh"):
            from aro_core.exec_policy import evaluate_exec_command
            pol = evaluate_exec_command(str(args.get("code") or ""), cfg_home=self.ctx.cfg.home, artifacts_dir=self.ctx.cfg.artifacts_dir)
            decision = type(decision)(pol.decision, pol.reason)
        if decision.decision == "block":
            return {"ok": False, "output": "", "error": f"Blocked by safety policy: {decision.reason}"}
        if decision.decision == "approve":
            if not self._one_time_approvals.consume(name, args):
                mode = resolve_approval_mode(interactive=(self.ctx.approval_hook is not None))
                if mode == "deny":
                    return {
                        "ok": False,
                        "output": "",
                        "error": f"needs owner approval: {name} {args} ({decision.reason})",
                    }
                approved = False
                if self.ctx.approval_hook is not None:
                    self.ctx.emit_event({"type": "notify", "message": f"Waiting for owner approval (5-minute timeout): {decision.reason}"})
                    approved = self.ctx.approval_hook(name, args, decision.reason)
                if not approved:
                    return {
                        "ok": False,
                        "output": "",
                        "error": f"needs owner approval: {name} ({decision.reason})",
                    }

        handler = getattr(self, f"_tool_{name}", None)
        if handler is None:
            return {"ok": False, "output": "", "error": f"Unknown tool: {name}"}

        if name.startswith("browser_") and self.ctx.takeover is not None:
            resumed = self.ctx.takeover.wait_while_paused(
                timeout=float(args.get("takeover_timeout", 300.0)),
                notify=lambda msg: self.ctx.emit_event({"type": "notify", "message": msg}),
            )
            if not resumed:
                return {"ok": False, "output": "", "error": "Browser paused for owner Takeover; timed out waiting for Resume."}

        _untrusted_tools = frozenset({
            "web_search", "web_fetch", "http_request", "browser_extract",
            "browser_dom_snapshot", "browser_open", "doc_extract", "kb_query",
            "mcp_call", "email_action", "repo_ingest",
        })
        if name in _untrusted_tools:
            self.untrusted_in_context = True

        try:
            raw_result = handler(args)
            text = raw_result if isinstance(raw_result, str) else json.dumps(raw_result, ensure_ascii=False, indent=2)
            safe_text = self.ctx.redactor.redact(text)
            return {"ok": True, "output": safe_text[:16000], "error": ""}
        except Exception as exc:
            err = self.ctx.redactor.redact(str(exc))
            return {"ok": False, "output": "", "error": err[:2000]}

    def _run_subprocess(
        self,
        cmd: list[str],
        cwd: str | None = None,
        timeout: int = 60,
        allow_env: dict[str, str] | None = None,
    ) -> str:
        """Execute command via argv list only (`shell=False`) with scrubbed environment."""
        proc = subprocess.run(
            cmd,
            cwd=cwd or str(self.ctx.cfg.home),
            env=_scrubbed_env(allow_env),
            shell=False,
            text=True,
            capture_output=True,
            timeout=timeout,
        )
        combined = f"exit={proc.returncode}\n"
        if proc.stdout:
            combined += f"--- stdout ---\n{proc.stdout}"
        if proc.stderr:
            combined += f"\n--- stderr ---\n{proc.stderr}"
        self.ctx.emit_event({"type": "terminal", "text": self.ctx.redactor.redact(combined[-4000:])})
        if proc.returncode != 0:
            raise RuntimeError(combined[-4000:])
        return combined[-8000:]

    def _check_shell_readonly_jail(self, argv: list[str], cwd: Path) -> None:
        """Apply the exact same workspace jail to every path argument of allow-listed read-only shell commands."""
        readonly_path_bins = {"ls", "cat", "head", "tail", "wc", "grep", "find", "stat", "file", "du"}
        if not argv:
            return
        bin_name = argv[0].split("/")[-1].lower()
        if bin_name not in readonly_path_bins:
            return

        def _check_one(raw: str) -> None:
            import glob as _glob
            expanded = os.path.expandvars(os.path.expanduser(raw))
            matches = _glob.glob(expanded) if any(ch in expanded for ch in "*?[") else [expanded]
            if not matches:
                matches = [expanded]
            for m in matches:
                p = Path(m)
                if not p.is_absolute():
                    p = cwd / p
                resolved = p.resolve(strict=False)
                # Deny /proc/*/environ, /etc/shadow, ~/.ssh, ~/.config explicitly
                rs = str(resolved)
                if re.match(r"^/proc/[^/]+/environ$", rs) or rs == "/etc/shadow":
                    raise PermissionError(f"Workspace jail denied sensitive system path: {raw}")
                for home_sub in (Path.home() / ".ssh", Path.home() / ".config"):
                    hs = home_sub.resolve(strict=False)
                    if resolved == hs or hs in resolved.parents:
                        raise PermissionError(f"Workspace jail denied protected path: {raw}")
                # Check against ARO workspace/artifacts/allowed_dirs jail AND refuse directories containing .env/vault
                self._resolve_jailed_path(str(resolved))
                if resolved == self.ctx.cfg.home.resolve(strict=False):
                    raise PermissionError(f"Workspace jail denied scanning ARO_HOME root (contains .env/vault): {raw}")

        args = argv[1:]
        path_args: list[str] = []
        skip_next = False
        saw_pattern_flag = False
        for i, tok in enumerate(args):
            if skip_next:
                skip_next = False
                continue
            if bin_name == "grep":
                if tok == "-e":
                    saw_pattern_flag = True
                    skip_next = True
                    continue
                if tok == "-f":
                    if i + 1 < len(args):
                        path_args.append(args[i + 1])
                    skip_next = True
                    continue
                if tok.startswith("-"):
                    continue
                path_args.append(tok)
            elif bin_name == "find":
                if tok.startswith("-") or tok in ("(", ")", "!", ","):
                    break
                path_args.append(tok)
            else:
                if tok == "--":
                    path_args.extend(args[i + 1 :])
                    break
                if tok.startswith("-"):
                    continue
                path_args.append(tok)

        if bin_name == "grep" and not saw_pattern_flag and path_args:
            # First positional arg to grep (without -e) is the search pattern, rest are paths
            path_args = path_args[1:]

        if not path_args:
            _check_one(str(cwd))
        else:
            for pa in path_args:
                _check_one(pa)

    def _expand_segment_argv(self, argv: list[str], cwd: Path) -> list[str]:
        """Safely expand globs and map workspace/ paths on allow-listed binaries (keeping shell=False)."""
        import glob as _glob
        bin_name = argv[0].split("/")[-1].lower()
        out = [argv[0]]
        for a in argv[1:]:
            if a.startswith("-"):
                out.append(a)
                continue
            # Map /workspace/ or workspace/ onto real workspace path for binaries
            if a.startswith("/workspace/"):
                a = str(self._resolve_jailed_path(a))
            elif a.startswith("workspace/"):
                a = str(self._resolve_jailed_path(a))
            if bin_name in {"ls", "cat", "head", "tail", "wc", "grep", "stat", "file", "du", "cp", "touch"} and any(ch in a for ch in "*?["):
                pat = os.path.expandvars(os.path.expanduser(a))
                if not Path(pat).is_absolute():
                    pat = str(cwd / pat)
                matches = sorted(_glob.glob(pat))
                if matches:
                    for m in matches:
                        self._resolve_jailed_path(m)
                    out.extend(matches)
                    continue
            out.append(a)
        return out

    def _run_pipeline_segments(self, segments: list[Any], cwd: Path, timeout: int) -> str:
        """Execute validated PipelineSegments with real OS pipes (`shell=False`) and Python-opened redirects."""
        env = _scrubbed_env()
        last_rc = 0
        out_chunks: list[str] = []
        i = 0
        while i < len(segments):
            seg = segments[i]
            if seg.op_before == "&&" and last_rc != 0:
                i += 1
                continue
            if seg.op_before == "||" and last_rc == 0:
                i += 1
                continue
            # Collect contiguous `|` chain
            pipe_group = [seg]
            while i + 1 < len(segments) and segments[i + 1].op_before == "|":
                i += 1
                pipe_group.append(segments[i])

            procs: list[subprocess.Popen[str]] = []
            prev_out = None
            try:
                for idx, pseg in enumerate(pipe_group):
                    argv = self._expand_segment_argv(pseg.argv, cwd)
                    is_last = idx == len(pipe_group) - 1
                    p = subprocess.Popen(
                        argv,
                        cwd=str(cwd),
                        env=env,
                        shell=False,
                        stdin=prev_out,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                    )
                    if prev_out is not None:
                        prev_out.close()
                    prev_out = p.stdout
                    procs.append(p)
                final_out, final_err = procs[-1].communicate(timeout=timeout)
                for p in procs[:-1]:
                    p.wait(timeout=timeout)
                last_rc = procs[-1].returncode
                # Handle safe in-workspace redirect on last segment in Python (never shell=True)
                last_seg = pipe_group[-1]
                if last_seg.redirect_path:
                    cand = last_seg.redirect_path if (Path(last_seg.redirect_path).is_absolute() or last_seg.redirect_path.startswith(("workspace/", "/workspace/"))) else str(cwd / last_seg.redirect_path)
                    rpath = self._resolve_jailed_path(cand)
                    rpath.parent.mkdir(parents=True, exist_ok=True)
                    with rpath.open(last_seg.redirect_mode or "w", encoding="utf-8") as fh:
                        fh.write(final_out)
                    out_chunks.append(f"exit={last_rc} (redirected {len(final_out)} chars to {rpath})")
                else:
                    piece = f"exit={last_rc}\n"
                    if final_out:
                        piece += f"--- stdout ---\n{final_out}"
                    if final_err:
                        piece += f"\n--- stderr ---\n{final_err}"
                    out_chunks.append(piece)
            finally:
                for p in procs:
                    for pipe in (p.stdout, p.stderr):
                        if pipe is not None:
                            try:
                                pipe.close()
                            except OSError:
                                pass
            i += 1
        combined = "\n".join(out_chunks)[-8000:]
        self.ctx.emit_event({"type": "terminal", "text": self.ctx.redactor.redact(combined[-4000:])})
        if last_rc != 0:
            raise RuntimeError(combined[-4000:])
        return combined

    def _tool_shell(self, args: dict[str, Any]) -> str:
        from aro_core.exec_policy import evaluate_exec_command
        raw_cmd = args["command"]
        default_ws = self.ctx.cfg.home / "workspace"
        default_ws.mkdir(parents=True, exist_ok=True)
        cwd = self._resolve_jailed_path(str(args.get("cwd") or default_ws))
        cwd.mkdir(parents=True, exist_ok=True)
        timeout = int(args.get("timeout", 60))
        pol = evaluate_exec_command(raw_cmd, cfg_home=self.ctx.cfg.home, cwd=cwd, artifacts_dir=self.ctx.cfg.artifacts_dir)
        if pol.decision == "block":
            raise PermissionError(pol.reason)
        if pol.segments:
            return self._run_pipeline_segments(pol.segments, cwd, timeout)
        argv = raw_cmd if isinstance(raw_cmd, list) else shlex.split(str(raw_cmd))
        if not argv:
            raise ValueError("Empty command")
        return self._run_subprocess([str(a) for a in argv], cwd=str(cwd), timeout=timeout)

    def _docker_sandbox_cmd(self, lang: str, code: str, workdir: Path) -> list[str]:
        """Build throwaway non-root Docker sandbox invocation with no network and read-only rootfs."""
        py_img = os.environ.get("ARO_SANDBOX_PYTHON_IMAGE", "python:3.12-slim").strip()
        node_img = os.environ.get("ARO_SANDBOX_NODE_IMAGE", "node:22-slim").strip()
        sh_img = os.environ.get("ARO_SANDBOX_SHELL_IMAGE", "alpine:3.20").strip()
        host_uid_gid = f"{os.getuid()}:{os.getgid()}"
        base = [
            "docker", "run", "--rm",
            "--user", host_uid_gid,
            "--network", "none",
            "--read-only",
            "--memory", "512m",
            "--cpus", "1",
            "--pids-limit", "128",
            "--security-opt", "no-new-privileges:true",
            "--cap-drop", "ALL",
            "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m",
            "-v", f"{workdir.resolve()}:/work",
            "-w", "/work",
        ]
        if lang in ("python", "py", "python3"):
            return [*base, py_img, "python3", "-c", code]
        if lang in ("node", "js", "javascript", "ts", "typescript"):
            return [*base, node_img, "node", "-e", code]
        if lang in ("bash", "sh"):
            return [*base, sh_img, "sh", "-c", code]
        raise ValueError(f"Unsupported language: {lang}")

    def _tool_code_run(self, args: dict[str, Any]) -> str:
        lang = str(args.get("language", "python")).lower()
        code = str(args["code"])
        timeout = int(args.get("timeout", 60))
        sandbox_dir = self.ctx.cfg.artifacts_dir / "sandbox"
        sandbox_dir.mkdir(parents=True, exist_ok=True)
        mode = getattr(self.ctx.cfg, "code_sandbox", "local")
        logging.getLogger("aro.tools").info("code_run active sandbox=%s lang=%s", mode, lang)
        self.ctx.emit_event({"type": "terminal", "text": f"[code_run] sandbox={mode} lang={lang}"})
        if mode == "docker":
            cmd = self._docker_sandbox_cmd(lang, code, sandbox_dir)
            return self._run_subprocess(cmd, cwd=str(sandbox_dir), timeout=timeout)
        if lang in ("python", "py", "python3"):
            return self._run_subprocess(["python3", "-c", code], cwd=str(sandbox_dir), timeout=timeout)
        if lang in ("node", "js", "javascript"):
            return self._run_subprocess(["node", "-e", code], cwd=str(sandbox_dir), timeout=timeout)
        if lang in ("bash", "sh"):
            return self._run_subprocess(["bash", "-c", code], cwd=str(sandbox_dir), timeout=timeout)
        raise ValueError(f"Unsupported language: {lang}")

    def _resolve_jailed_path(self, raw_path: str) -> Path:
        """Restrict file tools to ARO_HOME/workspace, artifacts, and ARO_FILE_ALLOWED_DIRS; map relative & /workspace/."""
        from aro_core.exec_policy import resolve_workspace_path
        return resolve_workspace_path(raw_path, self.ctx.cfg.home, self.ctx.cfg.artifacts_dir)

    def _tool_file_read(self, args: dict[str, Any]) -> str:
        path = self._resolve_jailed_path(str(args["path"]))
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        start = max(1, int(args.get("start_line", 1)))
        end = min(len(lines), int(args.get("end_line", start + 250)))
        numbered = [f"{idx}: {lines[idx - 1]}" for idx in range(start, end + 1)]
        return "\n".join(numbered)

    def _tool_file_write(self, args: dict[str, Any]) -> str:
        path = self._resolve_jailed_path(str(args["path"]))
        if self.ctx.undo_journal is not None and self.ctx.task_id:
            self.ctx.undo_journal.snapshot_before_write(self.ctx.task_id, path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(args["content"]), encoding="utf-8")
        return f"Wrote {len(str(args['content']))} chars to {path}"

    def _tool_file_edit(self, args: dict[str, Any]) -> str:
        path = self._resolve_jailed_path(str(args["path"]))
        if self.ctx.undo_journal is not None and self.ctx.task_id:
            self.ctx.undo_journal.snapshot_before_write(self.ctx.task_id, path)
        content = path.read_text(encoding="utf-8")
        target = str(args["target"])
        replacement = str(args["replacement"])
        if target not in content:
            raise ValueError(f"Target snippet not found in {path}")
        updated = content.replace(target, replacement, 1)
        path.write_text(updated, encoding="utf-8")
        return f"Updated {path}"

    def _tool_file_list(self, args: dict[str, Any]) -> list[str]:
        default_dir = str(self.ctx.cfg.home / "workspace")
        path = self._resolve_jailed_path(str(args.get("path") or default_dir))
        if not path.is_dir():
            raise ValueError(f"Not a directory: {path}")
        return sorted(f"{p.name}{'/' if p.is_dir() else ''}" for p in path.iterdir())[:200]

    def _tool_web_search(self, args: dict[str, Any]) -> list[dict[str, str]]:
        from aro_core.search_hub import build_default_search_providers, search_with_fallback

        raw_query = str(args["query"]).strip()
        providers = build_default_search_providers(vault=self.ctx.vault)

        def _wiki_fallback(q: str) -> list[dict[str, str]]:
            wiki_url = (
                f"https://en.wikipedia.org/w/api.php?action=query&list=search"
                f"&srsearch={urllib.parse.quote_plus(q)}&srlimit=6&utf8=&format=json"
            )
            w_req = urllib.request.Request(wiki_url, headers={"User-Agent": "ARO-Agent/0.3"})
            with urllib.request.urlopen(w_req, timeout=10) as w_resp:
                w_data = json.loads(w_resp.read().decode("utf-8", errors="replace"))
            hits = w_data.get("query", {}).get("search", [])
            out: list[dict[str, str]] = []
            for h in hits if isinstance(hits, list) else []:
                title = str(h.get("title", "")).strip()
                slug = urllib.parse.quote(title.replace(" ", "_"))
                out.append({
                    "title": title,
                    "url": f"https://en.wikipedia.org/wiki/{slug}",
                    "snippet": _strip_html(str(h.get("snippet", "")))[:240],
                    "date": str(h.get("timestamp", ""))[:10],
                })
            return out

        providers.append(("wikipedia", _wiki_fallback))
        res = search_with_fallback(raw_query, providers, limit=8)
        return res.get("results", [])

    def _tool_web_fetch(self, args: dict[str, Any]) -> dict[str, Any]:
        url = str(args["url"])
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (ARO Agent)"})
        with urllib.request.urlopen(req, timeout=25) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        captcha, reason = detect_captcha(raw, url)
        snap = dom_snapshot(raw)
        return {
            "url": url,
            "markdown": extract_reader_markdown(raw, max_chars=10000),
            "elements_count": len(snap["elements"]),
            "captcha_required": captcha,
            "captcha_reason": reason,
        }

    def _tool_http_request(self, args: dict[str, Any]) -> dict[str, Any]:
        method = str(args.get("method", "GET")).upper()
        url = str(args["url"])
        headers = dict(args.get("headers") or {})
        body = args.get("body")
        data = body.encode("utf-8") if isinstance(body, str) else (json.dumps(body).encode("utf-8") if body else None)
        if data and "Content-Type" not in headers:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=30) as resp:
            text = resp.read().decode("utf-8", errors="replace")
            return {"status": resp.status, "body": text[:8000]}

    def _tool_browser_open(self, args: dict[str, Any]) -> dict[str, Any]:
        res = self.ctx.browsers.open_url(str(args["url"]), profile=str(args.get("profile", "default")))
        self.ctx.emit_event({"type": "browser", **res})
        return res

    def _tool_browser_click(self, args: dict[str, Any]) -> dict[str, Any]:
        res = self.ctx.browsers.click(
            str(args.get("selector", "")),
            profile=str(args.get("profile", "default")),
            x=args.get("x"),
            y=args.get("y"),
        )
        self.ctx.emit_event({"type": "browser", **res})
        return res

    def _tool_browser_type(self, args: dict[str, Any]) -> dict[str, Any]:
        res = self.ctx.browsers.type_text(
            str(args["selector"]),
            str(args["text"]),
            profile=str(args.get("profile", "default")),
            submit=bool(args.get("submit", False)),
        )
        self.ctx.emit_event({"type": "browser", **res})
        return res

    def _tool_browser_scroll(self, args: dict[str, Any]) -> dict[str, Any]:
        res = self.ctx.browsers.scroll(int(args.get("delta_y", 700)), profile=str(args.get("profile", "default")))
        self.ctx.emit_event({"type": "browser", **res})
        return res

    def _tool_browser_extract(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.ctx.browsers.extract_text(
            str(args.get("selector", "body")),
            profile=str(args.get("profile", "default")),
        )

    def _tool_browser_screenshot(self, args: dict[str, Any]) -> dict[str, str]:
        shot = self.ctx.browsers.screenshot(
            profile=str(args.get("profile", "default")),
            name=str(args.get("name", "shot")),
        )
        res = {"screenshot": shot}
        self.ctx.emit_event({"type": "browser", **res})
        return res

    def _tool_browser_close(self, args: dict[str, Any]) -> dict[str, bool]:
        closed = self.ctx.browsers.close_profile(str(args.get("profile", "default")))
        return {"closed": closed}

    def _tool_browser_dom_snapshot(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.ctx.browsers.dom_snapshot(profile=str(args.get("profile", "default")))

    def _tool_browser_open_tabs(self, args: dict[str, Any]) -> list[dict[str, Any]]:
        return self.ctx.browsers.open_tabs(list(args.get("urls") or []), profile=str(args.get("profile", "default")))

    def _tool_doc_extract(self, args: dict[str, Any]) -> dict[str, Any]:
        return extract_document(self._resolve_jailed_path(str(args["path"])))

    def _tool_csv_write(self, args: dict[str, Any]) -> dict[str, str]:
        target = self._resolve_jailed_path(str(args["path"]))
        target.parent.mkdir(parents=True, exist_ok=True)
        out = write_csv_file(target, list(args.get("headers") or []), list(args.get("rows") or []))
        return {"path": out}

    def _tool_pdf_write(self, args: dict[str, Any]) -> dict[str, str]:
        target = self._resolve_jailed_path(str(args["path"]))
        target.parent.mkdir(parents=True, exist_ok=True)
        out = write_pdf(
            target,
            str(args.get("title", "ARO Document")),
            [str(x) for x in (args.get("lines") or [])],
        )
        return {"path": out}

    def _tool_github_action(self, args: dict[str, Any]) -> dict[str, Any]:
        return IntegrationsRunner(self.ctx.vault).github(
            str(args.get("action", "status")),
            str(args.get("repo", "")),
            str(args.get("title", "")),
            str(args.get("body", "")),
        )

    def _tool_sheets_action(self, args: dict[str, Any]) -> dict[str, Any]:
        return IntegrationsRunner(self.ctx.vault).sheets(
            str(args.get("action", "read")),
            str(args["path"]),
            list(args.get("headers") or []) or None,
            list(args.get("rows") or []) or None,
        )

    def _tool_email_action(self, args: dict[str, Any]) -> dict[str, Any]:
        return IntegrationsRunner(self.ctx.vault).email(
            str(args.get("action", "unread")),
            str(args.get("to", "")),
            str(args.get("subject", "")),
            str(args.get("body", "")),
            str(args.get("in_reply_to", "")),
        )

    def _tool_calendar_ics(self, args: dict[str, Any]) -> dict[str, str]:
        out = IntegrationsRunner.create_calendar_ics(
            Path(str(args["path"])).expanduser(),
            str(args["summary"]),
            str(args["dtstart_utc"]),
            str(args["dtend_utc"]),
            str(args.get("description", "")),
        )
        return {"path": out}

    def _tool_vault_skill_search(self, args: dict[str, Any]) -> list[dict[str, Any]]:
        skills = self.ctx.skills.search_vault(str(args.get("query", "")), limit=8)
        return [{"name": s.name, "description": s.description, "tags": s.tags} for s in skills]

    def _tool_desktop_status(self, _args: dict[str, Any]) -> dict[str, Any]:
        return desktop_capabilities()

    def _tool_repo_map(self, args: dict[str, Any]) -> str:
        return build_repo_map(Path(str(args.get("repo") or self.ctx.cfg.code_dir)).expanduser())

    def _tool_multi_edit_preview(self, args: dict[str, Any]) -> str:
        return preview_multi_file_diff(list(args.get("edits") or []))

    def _tool_multi_edit_apply(self, args: dict[str, Any]) -> dict[str, Any]:
        return apply_multi_file_edits(list(args.get("edits") or []), backup_dir=self.ctx.cfg.tasks_dir / "edit_backups")

    def _tool_research_swarm(self, args: dict[str, Any]) -> dict[str, Any]:
        if self.ctx.subagent_hook is None:
            raise RuntimeError("Research swarm requires subagent_hook")
        crew = RoleCrew(lambda role, g: {"summary": self.ctx.subagent_hook(role, g)})
        return crew.research_swarm(str(args["topic"]), list(args.get("angles") or []) or None)

    def _tool_backup_create(self, args: dict[str, Any]) -> dict[str, Any]:
        dest = Path(str(args["dest"])).expanduser() if args.get("dest") else None
        return create_backup(self.ctx.cfg, dest_zip=dest)

    def _tool_backup_restore(self, args: dict[str, Any]) -> dict[str, Any]:
        return restore_backup(self.ctx.cfg, Path(str(args["archive"])).expanduser())

    def _tool_git_ops(self, args: dict[str, Any]) -> str:
        repo = str(args.get("repo") or self.ctx.cfg.code_dir)
        action = str(args.get("action", "status")).lower()
        arg = str(args.get("arg", ""))
        if action == "init":
            target = Path(repo) if Path(repo).is_absolute() else (self.ctx.cfg.home / "workspace" / repo)
            target.mkdir(parents=True, exist_ok=True)
            if (target / ".git").is_dir():
                return f"repo already initialised at {target}"
            return self._run_subprocess(["git", "init"], cwd=str(target))
        if action == "log":
            return self._run_subprocess(["git", "log", "--oneline", "-n", arg or "5"], cwd=repo)
        if action == "status":
            return self._run_subprocess(["git", "status", "-sb"], cwd=repo)
        if action == "diff":
            return self._run_subprocess(["git", "diff"], cwd=repo)
        if action == "branch":
            return self._run_subprocess(["git", "checkout", "-b", arg], cwd=repo)
        if action == "commit":
            self._run_subprocess(["git", "add", "-A"], cwd=repo)
            return self._run_subprocess(["git", "commit", "-m", arg or "ARO update"], cwd=repo)
        if action == "rollback":
            return self._run_subprocess(["git", "reset", "--hard", arg or "HEAD~1"], cwd=repo)
        raise ValueError(f"Unsupported git action: {action}")

    def _tool_memory_search(self, args: dict[str, Any]) -> list[dict[str, Any]]:
        return self.ctx.memory.search_memory(str(args.get("query", "")), limit=int(args.get("limit", 8)))

    def _tool_memory_save(self, args: dict[str, Any]) -> dict[str, int]:
        row_id = self.ctx.memory.save_memory(
            str(args.get("category", "note")),
            str(args["title"]),
            str(args["content"]),
            str(args.get("tags", "")),
        )
        return {"id": row_id}

    def _tool_memory_block_set(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.ctx.memory.set_block(
            str(args["block"]),
            str(args["content"]),
            int(args.get("max_chars", 2000)),
        )

    def _tool_memory_block_get(self, args: dict[str, Any]) -> str:
        return self.ctx.memory.get_block(str(args["block"]))

    def _tool_memory_consolidate(self, _args: dict[str, Any]) -> dict[str, int]:
        return self.ctx.memory.consolidate_memories()

    def _tool_skill_search(self, args: dict[str, Any]) -> list[dict[str, Any]]:
        skills = self.ctx.skills.search(str(args.get("query", "")), limit=5)
        return [{"name": s.name, "description": s.description, "content": s.content[:1500]} for s in skills]

    def _tool_skill_load(self, args: dict[str, Any]) -> dict[str, Any]:
        doc = self.ctx.skills.load_on_demand(str(args["slug"]))
        return {"name": doc.name, "description": doc.description, "tags": doc.tags, "content": doc.content}

    def _tool_worktree_create(self, args: dict[str, Any]) -> dict[str, str]:
        repo = Path(str(args.get("repo") or self.ctx.cfg.code_dir))
        wt = WorktreePool(repo).create(str(args["name"]))
        return {"worktree_path": str(wt)}

    def _tool_worktree_remove(self, args: dict[str, Any]) -> dict[str, bool]:
        repo = Path(str(args.get("repo") or self.ctx.cfg.code_dir))
        return {"removed": WorktreePool(repo).remove(str(args["name"]))}

    def _tool_backlog_add(self, args: dict[str, Any]) -> dict[str, Any]:
        from aro_core.agent import GoalQueue
        q = GoalQueue(self.ctx.cfg.tasks_dir / "goal_queue.json")
        return q.add(str(args["goal"]), int(args.get("priority", 5)), source="agent")

    def _tool_backlog_list(self, _args: dict[str, Any]) -> list[dict[str, Any]]:
        from aro_core.agent import GoalQueue
        return GoalQueue(self.ctx.cfg.tasks_dir / "goal_queue.json").list_all()

    def _tool_skill_save(self, args: dict[str, Any]) -> dict[str, str]:
        doc = self.ctx.skills.save_skill(
            str(args["slug"]),
            str(args["description"]),
            str(args["instructions"]),
            list(args.get("tags") or []),
        )
        return {"name": doc.name, "path": str(doc.path)}

    def _tool_vault_get(self, args: dict[str, Any]) -> str:
        val = self.ctx.vault.get(str(args["name"]))
        if val is None:
            raise KeyError(f"Secret '{args['name']}' not found in vault")
        return val

    def _tool_vault_set(self, args: dict[str, Any]) -> str:
        self.ctx.vault.set(str(args["name"]), str(args["value"]))
        return f"Stored secret '{args['name']}' in encrypted vault"

    def _tool_vault_list(self, _args: dict[str, Any]) -> list[str]:
        return self.ctx.vault.list_keys()

    def _tool_spawn_subagent(self, args: dict[str, Any]) -> str:
        if self.ctx.subagent_hook is None:
            raise RuntimeError("Subagent spawning not enabled in this context")
        return self.ctx.subagent_hook(str(args.get("role", "worker")), str(args["goal"]))

    def _tool_spawn_subagents_parallel(self, args: dict[str, Any]) -> list[dict[str, Any]]:
        if self.ctx.parallel_subagent_hook is None:
            raise RuntimeError("Parallel subagent spawning not enabled in this context")
        tasks = list(args.get("tasks") or [])
        if not tasks:
            raise ValueError("Provide a non-empty 'tasks' list of {role, goal}")
        return self.ctx.parallel_subagent_hook(tasks)

    def _tool_notify_owner(self, args: dict[str, Any]) -> str:
        msg = str(args["message"])
        shot = str(args.get("screenshot_path", ""))
        self.ctx.emit_event({"type": "notify", "message": msg, "screenshot": shot})
        return "Notification queued to owner gateway"

    def _tool_mcp_call(self, args: dict[str, Any]) -> dict[str, Any]:
        servers = load_mcp_servers(self.ctx.cfg.home / "mcp.json")
        srv_name = str(args["server"])
        if srv_name not in servers:
            raise KeyError(f"MCP server '{srv_name}' not found in {self.ctx.cfg.home / 'mcp.json'}")
        client = MCPStdioClient(servers[srv_name])
        return client.call_tool(str(args["tool"]), dict(args.get("arguments") or {}))

    def _tool_plugin_create(self, args: dict[str, Any]) -> dict[str, Any]:
        from aro_core.plugins import PluginManager
        pm = PluginManager(self.ctx.cfg)
        return pm.create_staged_plugin(
            name=str(args["name"]),
            version=str(args.get("version", "1.0.0")),
            description=str(args.get("description", "")),
            tool_code=str(args["tool_code"]),
            test_code=str(args["test_code"]),
            permissions=dict(args.get("permissions") or {}),
        )

    def _tool_plugin_run(self, args: dict[str, Any]) -> dict[str, Any]:
        from aro_core.plugins import PluginManager
        pm = PluginManager(self.ctx.cfg)
        return pm.run_plugin(str(args["name"]), dict(args.get("args") or {}), self.ctx)

    def _tool_plugin_disable(self, args: dict[str, Any]) -> dict[str, Any]:
        from aro_core.plugins import PluginManager
        return PluginManager(self.ctx.cfg).disable_plugin(str(args["name"]), str(args.get("reason", "owner_disabled")))

    def _tool_plugin_rollback(self, args: dict[str, Any]) -> dict[str, Any]:
        from aro_core.plugins import PluginManager
        return PluginManager(self.ctx.cfg).rollback_plugin(str(args["name"]))

    def _tool_repo_ingest(self, args: dict[str, Any]) -> dict[str, Any]:
        from aro_core.repo_ingest import repo_ingest
        src = str(args["url_or_path"]).strip()
        is_local = not ("://" in src or src.lower().startswith("ext::") or src.lower().startswith("git@"))
        owner_ok = False
        if is_local:
            if self.ctx.approval_hook is not None and resolve_approval_mode(interactive=True) != "deny":
                owner_ok = bool(self.ctx.approval_hook("repo_ingest_local", {"path": src}, "Local repository ingestion requires owner approval"))
            else:
                return {"ok": False, "status": "approval_required", "reason": "needs owner approval for local repo_ingest"}
        # Never accept owner_approved from LLM args!
        return repo_ingest(
            src,
            self.ctx.cfg,
            self.ctx.memory,
            name=(str(args["name"]) if args.get("name") else None),
            owner_approved=owner_ok,
        )

    def _active_kb_path(self) -> Path:
        from aro_core.projects import ProjectManager
        pm = ProjectManager(self.ctx.cfg)
        slug = pm.active_slug()
        if slug != "default" and (pm.root / slug).is_dir():
            return pm.knowledge_db(slug)
        d = self.ctx.cfg.home / "knowledge"
        d.mkdir(parents=True, exist_ok=True)
        return d / "kb.db"

    def _tool_session_search(self, args: dict[str, Any]) -> dict[str, Any]:
        from aro_core.memory_enhanced import session_search
        return session_search(self.ctx.memory, str(args["query"]), limit=int(args.get("limit", 5)))

    def _tool_kb_ingest(self, args: dict[str, Any]) -> dict[str, Any]:
        from aro_core.knowledge import KnowledgeStore
        kb = KnowledgeStore(self._active_kb_path())
        try:
            if args.get("url"):
                res = kb.ingest_url(str(args["url"]))
                if not res.get("ok"):
                    raise PermissionError(str(res.get("error") or res.get("status") or "KB URL ingestion denied"))
                return res
            if args.get("path"):
                jailed = self._resolve_jailed_path(str(args["path"]))
                return kb.ingest_file(jailed)
            return kb.ingest_text(str(args.get("source") or "note"), str(args.get("text") or ""))
        finally:
            kb.close()

    def _tool_kb_query(self, args: dict[str, Any]) -> dict[str, Any]:
        from aro_core.knowledge import KnowledgeStore
        kb = KnowledgeStore(self._active_kb_path())
        try:
            return kb.answer_with_citations(str(args["query"]), top_k=int(args.get("top_k", 3)))
        finally:
            kb.close()

    def _tool_project_list(self, _args: dict[str, Any]) -> list[dict[str, Any]]:
        from aro_core.projects import ProjectManager
        return ProjectManager(self.ctx.cfg).list_projects()

    def _tool_project_use(self, args: dict[str, Any]) -> dict[str, Any]:
        from aro_core.projects import ProjectManager
        pm = ProjectManager(self.ctx.cfg)
        name = str(args["name"])
        try:
            return pm.use(name)
        except FileNotFoundError:
            pm.create(name)
            return pm.use(name)

    def _tool_cron_create(self, args: dict[str, Any]) -> dict[str, Any]:
        from aro_core.automation import CronStore
        cs = CronStore(self.ctx.cfg.tasks_dir / "cron_jobs.json")
        return cs.propose(str(args["schedule_text"]), default_target=str(args.get("delivery_target", "webui")))

    def _tool_cron_list(self, _args: dict[str, Any]) -> list[dict[str, Any]]:
        from aro_core.automation import CronStore
        return CronStore(self.ctx.cfg.tasks_dir / "cron_jobs.json").list_jobs()

    def _tool_cron_pause(self, args: dict[str, Any]) -> dict[str, Any]:
        from aro_core.automation import CronStore
        return CronStore(self.ctx.cfg.tasks_dir / "cron_jobs.json").pause(str(args["job_id"]))

    def _tool_cron_delete(self, args: dict[str, Any]) -> dict[str, Any]:
        from aro_core.automation import CronStore
        removed = CronStore(self.ctx.cfg.tasks_dir / "cron_jobs.json").delete(str(args["job_id"]))
        return {"ok": removed, "deleted": removed}

    def _tool_heartbeat_status(self, _args: dict[str, Any]) -> dict[str, Any]:
        enabled = os.environ.get("ARO_HEARTBEAT_ENABLED", "0").strip().lower() in ("1", "true", "yes")
        return {"enabled": enabled, "checklist_exists": (self.ctx.cfg.home / "HEARTBEAT.md").is_file()}

    def _tool_behavior_adjustment(self, args: dict[str, Any]) -> dict[str, Any]:
        from aro_core.projects import ProjectManager, propose_behavior_rule
        pm = ProjectManager(self.ctx.cfg)
        slug = pm.active_slug()
        pdir = (pm.root / slug) if (slug != "default" and (pm.root / slug).is_dir()) else self.ctx.cfg.home
        return propose_behavior_rule(
            pdir,
            str(args["rule"]),
            source="tool:behavior_adjustment",
            untrusted_in_context=self.untrusted_in_context,
        )

    def _tool_memory_nudge_review(self, args: dict[str, Any]) -> dict[str, Any]:
        nf = self.ctx.cfg.memory_dir / "pending_nudges.json"
        if str(args.get("action", "list")).lower() == "clear":
            nf.write_text("[]\n", encoding="utf-8")
            return {"ok": True, "nudges": []}
        items = json.loads(nf.read_text(encoding="utf-8")) if nf.is_file() else []
        return {"ok": True, "nudges": items}

    def _tool_user_model_view(self, _args: dict[str, Any]) -> dict[str, Any]:
        from aro_core.memory_enhanced import UserModel
        return UserModel(self.ctx.cfg.memory_dir / "user_model.json").list_facts()

    def _tool_user_model_forget(self, args: dict[str, Any]) -> dict[str, Any]:
        from aro_core.memory_enhanced import UserModel
        return {"forgotten": UserModel(self.ctx.cfg.memory_dir / "user_model.json").forget(str(args["key"]))}

    def _tool_script_run(self, args: dict[str, Any]) -> dict[str, Any]:
        from aro_core.automation import ProgrammaticToolBridge
        return ProgrammaticToolBridge(self, max_calls=10).run_script(str(args["code"]))

    def _tool_vision_analyze(self, args: dict[str, Any]) -> dict[str, Any]:
        img_path = str(args.get("path", "")).strip()
        img_url = str(args.get("url", "")).strip()
        prompt = str(args.get("prompt", "Describe this image"))
        if img_path:
            p = self._resolve_jailed_path(img_path)
            if not p.is_file():
                raise FileNotFoundError(f"Image not found: {p}")
            source = str(p)
        elif img_url:
            from aro_core.tools_extra import _assert_public_https_url
            _assert_public_https_url(img_url)
            source = img_url
        else:
            raise ValueError("vision_analyze requires jailed 'path' or public https 'url'")
        router = self.ctx.router
        if router is not None and hasattr(router, "vision_chat"):
            return router.vision_chat(source, prompt)
        return {
            "ok": False,
            "status": "PARTIAL_NEEDS_KEY_OR_BIN",
            "source": source,
            "error": "No vision-capable model provider configured.",
        }

    def _tool_image_generate(self, args: dict[str, Any]) -> dict[str, Any]:
        if os.environ.get("ARO_IMAGE_GEN_ENABLED", "0").strip().lower() not in ("1", "true", "yes"):
            return {"ok": False, "status": "disabled", "error": "image_generate is off by default (set ARO_IMAGE_GEN_ENABLED=1 and provider key)."}
        return {"ok": False, "status": "PARTIAL_NEEDS_KEY_OR_BIN", "error": "Image generation provider not configured on this host."}

    def _tool_text_to_speech(self, args: dict[str, Any]) -> dict[str, Any]:
        return run_tts(str(args.get("text", "")), str(args.get("lang", "hi")), self.ctx.cfg.artifacts_dir, str(args.get("name", "tts")))

    def _tool_transcribe_audio(self, args: dict[str, Any]) -> dict[str, Any]:
        p = self._resolve_jailed_path(str(args["path"]))
        if not p.is_file():
            raise FileNotFoundError(f"Audio file not found: {p}")
        return run_transcribe(p, str(args.get("lang", "hi")))

    def _tool_send_message(self, args: dict[str, Any]) -> dict[str, Any]:
        ch = str(args.get("channel", "")).strip().lower()
        target = str(args.get("target", "")).strip()
        text = str(args.get("text", "")).strip()
        if not ch or not target or not text:
            raise ValueError("send_message requires channel, target, and text")
        if self.ctx.channel_allow_check is not None and not self.ctx.channel_allow_check(ch, target):
            raise PermissionError(f"Target '{target}' on channel '{ch}' is not on owner allow-list (fail-closed)")
        allowed, needs_approval, err = self.send_guard.check_target(ch, target)
        if not allowed:
            raise RuntimeError(err)
        if needs_approval:
            mode = resolve_approval_mode(interactive=(self.ctx.approval_hook is not None))
            if mode == "deny":
                raise PermissionError(f"needs owner approval: first outbound message to {ch}:{target}")
            ok = self.ctx.approval_hook("send_message", {"channel": ch, "target": target, "text": text[:200]}, f"First message to {ch}:{target}") if self.ctx.approval_hook else False
            if not ok:
                raise PermissionError(f"needs owner approval: first outbound message to {ch}:{target}")
            self.send_guard.mark_approved(ch, target)
        if self.ctx.send_message_hook is not None:
            return self.ctx.send_message_hook(ch, target, text)
        return {"ok": False, "status": "PARTIAL_NEEDS_KEY_OR_BIN", "error": f"No active adapter hook for channel '{ch}'"}

    def _tool_ask_user(self, args: dict[str, Any]) -> dict[str, Any]:
        q = str(args.get("question", "")).strip()
        if not q:
            raise ValueError("ask_user requires a question")
        opts = [str(x) for x in (args.get("options") or [])][:6]
        return {"ok": True, "ask_user": True, "question": q, "options": opts}

    def _tool_todo_manage(self, args: dict[str, Any]) -> dict[str, Any]:
        return todo_manage(self.ctx.cfg.tasks_dir / "todo.json", args)

    def _tool_process_start(self, args: dict[str, Any]) -> dict[str, Any]:
        from aro_core.exec_policy import evaluate_exec_command
        cmd_str = str(args.get("command", "")).strip()
        if not cmd_str:
            raise ValueError("process_start requires command")
        cwd = self._resolve_jailed_path(str(args.get("cwd") or (self.ctx.cfg.home / "workspace")))
        cwd.mkdir(parents=True, exist_ok=True)
        pol = evaluate_exec_command(cmd_str, cfg_home=self.ctx.cfg.home, cwd=cwd, artifacts_dir=self.ctx.cfg.artifacts_dir)
        if pol.decision == "block":
            raise PermissionError(pol.reason)
        if pol.decision == "approve":
            mode = resolve_approval_mode(interactive=(self.ctx.approval_hook is not None))
            if mode == "deny":
                raise PermissionError(f"needs owner approval: process_start ({pol.reason})")
            ok = self.ctx.approval_hook("process_start", {"command": cmd_str}, pol.reason) if self.ctx.approval_hook else False
            if not ok:
                raise PermissionError(f"needs owner approval: process_start ({pol.reason})")
        if len(pol.segments) > 1 or (pol.segments and pol.segments[0].redirect_path):
            raise PermissionError("needs owner approval: pipelines/redirects in background process_start")
        argv = self._expand_segment_argv(pol.segments[0].argv, cwd) if pol.segments else shlex.split(cmd_str)
        return self.bg_procs.start(argv, cwd, _scrubbed_env())

    def _tool_process_poll(self, args: dict[str, Any]) -> dict[str, Any]:
        from aro_core.mcp import sanitize_untrusted_result
        res = self.bg_procs.poll(str(args["process_id"]))
        if res.get("ok"):
            res["stdout"] = sanitize_untrusted_result(self.ctx.redactor.redact(str(res.get("stdout", ""))), max_chars=4000)
            res["stderr"] = sanitize_untrusted_result(self.ctx.redactor.redact(str(res.get("stderr", ""))), max_chars=2000)
        return res

    def _tool_process_kill(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.bg_procs.kill(str(args["process_id"]))

    def _tool_process_list(self, _args: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True, "processes": self.bg_procs.list_all()}

    def _tool_browser_back(self, args: dict[str, Any]) -> dict[str, Any]:
        prof = str(args.get("profile", "default"))
        if hasattr(self.ctx.browsers, "go_back"):
            return self.ctx.browsers.go_back(prof)
        return {"ok": False, "error": "Active browser backend does not support go_back"}

    def _tool_browser_forward(self, args: dict[str, Any]) -> dict[str, Any]:
        prof = str(args.get("profile", "default"))
        if hasattr(self.ctx.browsers, "go_forward"):
            return self.ctx.browsers.go_forward(prof)
        return {"ok": False, "error": "Active browser backend does not support go_forward"}

    def _tool_browser_press_key(self, args: dict[str, Any]) -> dict[str, Any]:
        prof = str(args.get("profile", "default"))
        key = str(args.get("key", "Enter"))
        if hasattr(self.ctx.browsers, "press_key"):
            return self.ctx.browsers.press_key(prof, key)
        return {"ok": False, "error": "Active browser backend does not support press_key"}

    def _tool_browser_console_logs(self, args: dict[str, Any]) -> dict[str, Any]:
        from aro_core.mcp import sanitize_untrusted_result
        prof = str(args.get("profile", "default"))
        if hasattr(self.ctx.browsers, "console_logs"):
            raw = self.ctx.browsers.console_logs(prof)
            return {"ok": True, "logs": sanitize_untrusted_result(json.dumps(raw, default=str))}
        return {"ok": False, "error": "Active browser backend does not expose console_logs"}

    def _tool_browser_get_images(self, args: dict[str, Any]) -> dict[str, Any]:
        from aro_core.mcp import sanitize_untrusted_result
        prof = str(args.get("profile", "default"))
        if hasattr(self.ctx.browsers, "get_images"):
            raw = self.ctx.browsers.get_images(prof)
            return {"ok": True, "images": sanitize_untrusted_result(json.dumps(raw, default=str))}
        return {"ok": False, "error": "Active browser backend does not expose get_images"}

    def _tool_browser_annotated_screenshot(self, args: dict[str, Any]) -> dict[str, Any]:
        prof = str(args.get("profile", "default"))
        name = str(args.get("name", "som"))
        if hasattr(self.ctx.browsers, "annotated_screenshot"):
            return self.ctx.browsers.annotated_screenshot(prof, name)
        return {"ok": False, "status": "PARTIAL_NEEDS_KEY_OR_BIN", "error": "Chromium/Playwright required for annotated Set-of-Marks screenshots"}

    def _tool_web_extract_batch(self, args: dict[str, Any]) -> dict[str, Any]:
        return web_extract_batch(list(args.get("urls") or []))

    def _tool_consensus_query(self, args: dict[str, Any]) -> dict[str, Any]:
        prompt = str(args.get("prompt", "")).strip()
        if not prompt:
            raise ValueError("consensus_query requires prompt")
        router = self.ctx.router
        if router is not None and hasattr(router, "race_chat"):
            models = list(args.get("models") or [])
            replies = []
            for m in (models or ["fast", "heavy"])[:3]:
                try:
                    r = router.chat([{"role": "user", "content": prompt}], tier=m if m in ("fast", "heavy") else "fast", model_override=None if m in ("fast", "heavy") else m)
                    replies.append({"model": f"{r.get('provider')}/{r.get('model')}", "content": str(r.get("content", ""))[:1000]})
                except Exception as exc:
                    replies.append({"model": m, "error": str(exc)[:200]})
            return {"ok": any("content" in r for r in replies), "responses": replies}
        return {"ok": False, "status": "PARTIAL_NEEDS_KEY_OR_BIN", "error": "Configure >=2 model keys to run consensus_query."}
