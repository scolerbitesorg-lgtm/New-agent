"""NDJSON stdio RPC server bridging Node/TS Gateway and Python ARO Core."""

from __future__ import annotations

import json
import os
import sys
import threading
from typing import Any

from aro_core.agent import AROAgent
from aro_core.browser_live import LiveBrowserStream
from aro_core.config import AROConfig
from aro_core.monitor import run_self_check
from aro_core.self_heal import diagnose_failures, propose_heal_patch
from aro_core.upgrader import SelfUpgrader

_ALLOWED_TAKEOVER_KEYS = frozenset({
    "Enter", "Tab", "Escape", "Backspace", "Delete",
    "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight",
    "Space", "Home", "End", "PageUp", "PageDown",
})


class GatewayBridge:
    """Reads JSON commands from stdin and streams structured events to stdout."""

    def __init__(self, cfg: AROConfig) -> None:
        self.cfg = cfg
        self._write_lock = threading.Lock()
        self.agent = AROAgent(cfg, emit_event=self.emit)
        # In gateway mode stdin is piped; rely strictly on Gateway RPC `set_approver_status`.
        self.agent.approvals.has_approver_fn = lambda: bool(self.agent.approvals._external_connected)
        self.upgrader = SelfUpgrader(cfg, self.agent.memory, self.agent.router)
        self.live_stream = LiveBrowserStream(self.emit)
        self.live_page: Any = None
        self.agent.browsers.set_page_listener(self._on_active_page)

    def _on_active_page(self, page: Any) -> None:
        self.live_page = page

    def emit(self, payload: dict[str, Any]) -> None:
        line = json.dumps(payload, ensure_ascii=False)
        with self._write_lock:
            sys.stdout.write(line + "\n")
            sys.stdout.flush()

    def handle_command(self, cmd: dict[str, Any]) -> None:
        action = cmd.get("cmd")
        req_id = cmd.get("id")

        if action == "ping":
            self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": {"pong": True, "home": str(self.cfg.home)}})
            return

        if action == "status":
            health = run_self_check(self.cfg, auto_remediate=False).to_dict()
            data = {
                "home": str(self.cfg.home),
                "health": health,
                "active_browsers": self.agent.browsers.active_count(),
                "max_browsers": self.cfg.max_browsers,
                "budgets": {
                    "simple_sec": float(os.environ.get("ARO_TASK_BUDGET_SIMPLE", "120")),
                    "general_sec": float(os.environ.get("ARO_TASK_BUDGET_GENERAL", "300")),
                },
                "playwright_available": self.agent.browsers.is_available(),
                "providers": self.agent.router.status(),
                "usage": self.agent.router.usage_summary() if hasattr(self.agent.router, "usage_summary") else {},
                "active_project": self.agent.projects.active_slug(),
                "heartbeat_enabled": self.agent.heartbeat.enabled,
                "skills": [{"name": s.name, "description": s.description, "safe": s.safe} for s in self.agent.skills.list_skills()],
                "tasks": self.agent.memory.list_tasks(20),
                "vault_keys": self.agent.vault.list_keys(),
                "latest_screenshot": self.agent.browsers.latest_screenshot_path(),
                "mcp_servers": __import__("aro_core.mcp", fromlist=["MCPConfigManager"]).MCPConfigManager(self.cfg.home / "mcp.json").list_servers(),
                "master": self.agent.master_status(),
            }
            self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": data})
            return

        if action == "run_task":
            goal = str(cmd.get("goal", "")).strip()
            task_id = cmd.get("task_id")

            def _worker() -> None:
                res = self.agent.run_task(goal, task_id=task_id)
                self.emit(
                    {
                        "type": "rpc_reply",
                        "id": req_id,
                        "ok": res.status != "failed",
                        "data": {
                            "task_id": res.task_id,
                            "status": res.status,
                            "summary": res.summary,
                            "proof": res.proof,
                            "steps_taken": res.steps_taken,
                            "provider_used": res.provider_used,
                        },
                    }
                )

            threading.Thread(target=_worker, daemon=True).start()
            return

        if action == "set_approver_status":
            st = self.agent.approvals.set_external_status(
                bool(cmd.get("connected", False)),
                list(cmd.get("via") or []),
            )
            self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": st})
            return

        if action == "resolve_approval":
            resolved = self.agent.approvals.resolve(str(cmd.get("request_id", "")), bool(cmd.get("approved", False)))
            self.emit({"type": "rpc_reply", "id": req_id, "ok": resolved, "data": {"resolved": resolved}})
            return

        if action == "stop":
            tid = str(cmd.get("task_id", "")).strip()
            if not tid:
                self.emit({"type": "rpc_reply", "id": req_id, "ok": False, "error": "task_id required"})
                return
            self.agent.stop(tid)
            self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": {"stopped": tid}})
            return

        if action == "steer":
            tid = str(cmd.get("task_id", "")).strip()
            msg = str(cmd.get("message", "")).strip()
            if not tid or not msg:
                self.emit({"type": "rpc_reply", "id": req_id, "ok": False, "error": "task_id and message required"})
                return
            self.agent.steer(tid, msg)
            self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": {"steered": tid}})
            return

        if action == "goal_add":
            entry = self.agent.goal_queue.add(str(cmd.get("goal", "")), int(cmd.get("priority", 5)), str(cmd.get("source", "owner")))
            self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": entry})
            return

        if action == "resume":
            def _resumer() -> None:
                items = self.agent.resume_interrupted_tasks()
                self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": {"resumed": len(items)}})

            threading.Thread(target=_resumer, daemon=True).start()
            return

        if action == "upgrade":
            res = self.upgrader.run_idle_cycle()
            self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": {"status": res.status, "branch": res.branch, "message": res.message}})
            return

        if action == "rollback":
            msg = self.upgrader.rollback_last()
            self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": {"message": msg}})
            return

        if action == "vault_set":
            self.agent.vault.set(str(cmd["name"]), str(cmd["value"]))
            self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": {"keys": self.agent.vault.list_keys()}})
            return

        if action == "memory_search":
            rows = self.agent.memory.search_memory(str(cmd.get("query", "")))
            self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": rows})
            return

        if action == "read_markdown":
            docs = self.agent.memory.read_markdown_configs()
            self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": docs})
            return

        if action == "write_markdown":
            name = str(cmd["name"])
            if name not in ("SOUL.md", "AGENTS.md", "USER.md", "TOOLS.md", "MEMORY.md"):
                self.emit({"type": "rpc_reply", "id": req_id, "ok": False, "error": "Invalid markdown config name"})
                return
            (self.cfg.memory_dir / name).write_text(str(cmd.get("content", "")), encoding="utf-8")
            self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": {"saved": name}})
            return

        if action == "browser_takeover":
            op = str(cmd.get("action", "pause")).lower()
            if op == "resume":
                st = self.agent.takeover.resume()
            else:
                st = self.agent.takeover.pause(str(cmd.get("reason", "owner_takeover")))
            self.emit({"type": "browser_takeover", **st})
            self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": st})
            return

        if action == "browser_click":
            import math
            try:
                x, y = float(cmd.get("x")), float(cmd.get("y"))
            except (TypeError, ValueError):
                self.emit({"type": "rpc_reply", "id": req_id, "ok": False, "error": "x and y must be numbers"})
                return
            if not (math.isfinite(x) and math.isfinite(y) and 0.0 <= x <= 10000.0 and 0.0 <= y <= 10000.0):
                self.emit({"type": "rpc_reply", "id": req_id, "ok": False, "error": "x and y out of valid bounds [0, 10000]"})
                return
            if self.live_page is not None:
                res = self.agent.takeover.forward_input(self.live_page, "click", {"x": x, "y": y})
                self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": res})
            else:
                self.emit({"type": "rpc_reply", "id": req_id, "ok": False, "error": "No active live browser page"})
            return

        if action == "browser_type":
            text = str(cmd.get("text", ""))
            if self.live_page is not None:
                # Forward real text directly; NEVER log or broadcast raw text
                res = self.agent.takeover.forward_input(self.live_page, "type", {"text": text})
                self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": res})
            else:
                self.emit({"type": "rpc_reply", "id": req_id, "ok": False, "error": "No active live browser page"})
            return

        if action == "browser_key":
            key = str(cmd.get("key", ""))
            if key not in _ALLOWED_TAKEOVER_KEYS:
                self.emit({"type": "rpc_reply", "id": req_id, "ok": False, "error": f"Key '{key}' is not on allow-list"})
                return
            if self.live_page is not None:
                res = self.agent.takeover.forward_input(self.live_page, "key", {"key": key})
                self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": res})
            else:
                self.emit({"type": "rpc_reply", "id": req_id, "ok": False, "error": "No active live browser page"})
            return

        if action == "browser_timeline":
            self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": self.live_stream.get_timeline()})
            return

        if action == "heal_diagnose":
            diag = diagnose_failures(self.agent.memory)
            self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": diag})
            return

        if action == "heal_propose":
            out = propose_heal_patch(
                self.upgrader,
                str(cmd["target_rel_path"]),
                str(cmd["new_content"]),
                str(cmd.get("description", "self-heal candidate")),
            )
            self.emit({"type": "rpc_reply", "id": req_id, "ok": bool(out.get("ok")), "data": out})
            return

        if action == "channel_inbound":
            from aro_core.channels_core import dispatch_slash_command
            ch = str(cmd.get("channel", "webui")).lower()
            sender = str(cmd.get("sender_id", "")).strip()
            text = str(cmd.get("text", "")).strip()
            is_group = bool(cmd.get("is_group", False))
            is_reply = bool(cmd.get("is_reply", False))

            if not self.agent.channel_security.is_allowed(ch, sender):
                code = self.agent.channel_security.request_pairing_code(ch, sender) if sender else ""
                self.emit({"type": "rpc_reply", "id": req_id, "ok": False, "error": "sender_not_allowed", "data": {"pairing_code": code}})
                return
            if not self.agent.channel_security.allow_rate(ch, sender):
                self.emit({"type": "rpc_reply", "id": req_id, "ok": False, "error": "rate_limited"})
                return

            routed_bot = self.agent.bots.route_inbound(
                ch,
                text,
                is_group=is_group,
                group_id=str(cmd.get("group_id", "")),
                reply_to_bot=str(cmd.get("reply_to_bot", "")),
            )
            if not self.agent.channel_security.check_group_gate(text, is_group=is_group, is_reply=is_reply) and routed_bot is None:
                self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": {"ignored": True, "reason": "mention_required"}})
                return

            is_owner = self.agent.identity.is_owner(ch, sender)
            scope = f"bot:{routed_bot.name}:{self.agent.identity.session_scope(ch, sender)}" if routed_bot else self.agent.identity.session_scope(ch, sender)

            def _status_reply(_arg: str) -> str:
                provs = self.agent.router.status(configured_only=True)
                usage = self.agent.router.usage_summary() if hasattr(self.agent.router, "usage_summary") else {}
                return f"providers={len(provs)} project={self.agent.projects.active_slug()} sandbox={self.cfg.code_sandbox} usage_keys={len(usage)}"

            def _rules_cmd(arg: str) -> str:
                from aro_core.projects import confirm_behavior_rule, list_pending_rules, reject_behavior_rule
                slug = self.agent.projects.active_slug()
                pdir = (self.agent.projects.root / slug) if (slug != "default" and (self.agent.projects.root / slug).is_dir()) else self.cfg.home
                parts = arg.split(maxsplit=1)
                sub = parts[0].lower() if parts else "list"
                rid = parts[1].strip() if len(parts) > 1 else ""
                if sub == "approve" and rid:
                    return json.dumps(confirm_behavior_rule(pdir, rid))
                if sub == "reject" and rid:
                    return json.dumps(reject_behavior_rule(pdir, rid))
                return json.dumps(list_pending_rules(pdir))

            slash = dispatch_slash_command(
                text,
                is_owner=is_owner,
                handlers={
                    "/status": _status_reply,
                    "/usage": lambda _a: json.dumps(self.agent.router.usage_summary() if hasattr(self.agent.router, "usage_summary") else {}),
                    "/project": lambda a: json.dumps(self.agent.projects.use(a) if a else self.agent.projects.list_projects()),
                    "/skills": lambda _a: json.dumps([s.name for s in self.agent.skills.list_skills()][:20]),
                    "/cron": lambda _a: json.dumps(self.agent.cron_store.list_jobs()),
                    "/heartbeat": lambda _a: json.dumps({"enabled": self.agent.heartbeat.enabled}),
                    "/rules": _rules_cmd,
                    "/tools": lambda a: json.dumps(
                        self.agent.toolsets.enable(a.split()[1]) if a.startswith("enable ") and len(a.split()) > 1
                        else self.agent.toolsets.disable(a.split()[1]) if a.startswith("disable ") and len(a.split()) > 1
                        else self.agent.toolsets.status()
                    ),
                    "/bots": lambda _a: json.dumps(self.agent.bots.list_bots()),
                    "/bot": lambda a: json.dumps(self.agent.bots.get(a).to_dict() if self.agent.bots.get(a) else {"error": f"Bot '{a}' not found"}),
                    "/undo": lambda a: json.dumps(self.agent.undo.restore(a)),
                },
            )
            if slash.get("handled"):
                self.emit({"type": "rpc_reply", "id": req_id, "ok": bool(slash.get("ok")), "data": {"slash": True, "scope": scope, "reply": slash["reply"]}})
                return
            self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": {"accepted": True, "scope": scope, "is_owner": is_owner, "bot": routed_bot.name if routed_bot else "", "toolsets": routed_bot.toolsets if routed_bot else None}})
            return

        if action == "project_list":
            self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": self.agent.projects.list_projects()})
            return

        if action == "project_create":
            try:
                meta = self.agent.projects.create(str(cmd.get("name", "")), model_preset=str(cmd.get("model_preset", "")))
                self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": meta})
            except Exception as exc:
                self.emit({"type": "rpc_reply", "id": req_id, "ok": False, "error": str(exc)})
            return

        if action == "project_use":
            try:
                meta = self.agent.projects.use(str(cmd.get("name", "")))
                self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": meta})
            except Exception as exc:
                self.emit({"type": "rpc_reply", "id": req_id, "ok": False, "error": str(exc)})
            return

        if action == "kb_query":
            from aro_core.knowledge import KnowledgeStore
            slug = self.agent.projects.active_slug()
            kb_path = self.agent.projects.knowledge_db(slug) if slug != "default" else (self.cfg.home / "knowledge" / "kb.db")
            kb = KnowledgeStore(kb_path)
            try:
                self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": kb.answer_with_citations(str(cmd.get("query", "")))})
            finally:
                kb.close()
            return

        if action == "session_search":
            from aro_core.memory_enhanced import session_search
            self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": session_search(self.agent.memory, str(cmd.get("query", "")))})
            return

        if action == "cron_propose":
            out = self.agent.cron_store.propose(str(cmd.get("schedule_text", "")), default_target=str(cmd.get("delivery_target", "webui")))
            self.emit({"type": "rpc_reply", "id": req_id, "ok": bool(out.get("ok")), "data": out})
            return

        if action == "cron_confirm":
            out = self.agent.cron_store.confirm(str(cmd.get("job_id", "")))
            self.emit({"type": "rpc_reply", "id": req_id, "ok": bool(out.get("ok")), "data": out})
            return

        if action == "cron_list":
            self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": self.agent.cron_store.list_jobs()})
            return

        if action == "usage":
            data = self.agent.router.usage_summary() if hasattr(self.agent.router, "usage_summary") else {}
            self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": data})
            return

        if action == "memory_nudges":
            nf = self.cfg.memory_dir / "pending_nudges.json"
            if str(cmd.get("action", "list")).lower() == "clear":
                nf.write_text("[]\n", encoding="utf-8")
                self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": []})
                return
            items = json.loads(nf.read_text(encoding="utf-8")) if nf.is_file() else []
            self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": items})
            return

        if action == "rules_pending":
            from aro_core.projects import list_pending_rules
            slug = self.agent.projects.active_slug()
            pdir = (self.agent.projects.root / slug) if (slug != "default" and (self.agent.projects.root / slug).is_dir()) else self.cfg.home
            self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": list_pending_rules(pdir)})
            return

        if action == "rule_approve":
            from aro_core.projects import confirm_behavior_rule
            slug = self.agent.projects.active_slug()
            pdir = (self.agent.projects.root / slug) if (slug != "default" and (self.agent.projects.root / slug).is_dir()) else self.cfg.home
            out = confirm_behavior_rule(pdir, str(cmd.get("rule_id", "")))
            self.emit({"type": "rpc_reply", "id": req_id, "ok": bool(out.get("ok")), "data": out})
            return

        if action == "rule_reject":
            from aro_core.projects import reject_behavior_rule
            slug = self.agent.projects.active_slug()
            pdir = (self.agent.projects.root / slug) if (slug != "default" and (self.agent.projects.root / slug).is_dir()) else self.cfg.home
            out = reject_behavior_rule(pdir, str(cmd.get("rule_id", "")))
            self.emit({"type": "rpc_reply", "id": req_id, "ok": bool(out.get("ok")), "data": out})
            return

        if action == "tools_list":
            self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": self.agent.toolsets.status()})
            return

        if action == "tools_enable":
            out = self.agent.toolsets.enable(str(cmd.get("toolset", "")), scope=str(cmd.get("scope", "global")), name=str(cmd.get("name", "")))
            self.emit({"type": "rpc_reply", "id": req_id, "ok": bool(out.get("ok")), "data": out})
            return

        if action == "tools_disable":
            out = self.agent.toolsets.disable(str(cmd.get("toolset", "")), scope=str(cmd.get("scope", "global")), name=str(cmd.get("name", "")))
            self.emit({"type": "rpc_reply", "id": req_id, "ok": bool(out.get("ok")), "data": out})
            return

        if action == "bots_list":
            self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": self.agent.bots.list_bots()})
            return

        if action == "bot_create":
            try:
                out = self.agent.bots.create(
                    str(cmd.get("name", "")),
                    persona=str(cmd.get("persona", "")),
                    model_preset=str(cmd.get("model_preset", "")),
                    toolsets=cmd.get("toolsets") if isinstance(cmd.get("toolsets"), list) else None,
                    allowed_channels=cmd.get("allowed_channels") if isinstance(cmd.get("allowed_channels"), list) else None,
                    is_default_for=cmd.get("is_default_for") if isinstance(cmd.get("is_default_for"), list) else None,
                )
                self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": out})
            except Exception as exc:
                self.emit({"type": "rpc_reply", "id": req_id, "ok": False, "error": str(exc)})
            return

        if action == "bot_toggle":
            out = self.agent.bots.set_enabled(str(cmd.get("name", "")), bool(cmd.get("enabled", True)))
            self.emit({"type": "rpc_reply", "id": req_id, "ok": bool(out.get("ok")), "data": out})
            return

        if action == "bot_handoff":
            out = self.agent.bots.handoff(
                goal_id=str(cmd.get("goal_id", "g-1")),
                from_bot=str(cmd.get("from_bot", "")),
                to_bot=str(cmd.get("to_bot", "")),
                message=str(cmd.get("message", "")),
                trail=cmd.get("trail") if isinstance(cmd.get("trail"), list) else None,
                max_hops=int(cmd.get("max_hops", 3)),
            )
            self.emit({"type": "rpc_reply", "id": req_id, "ok": bool(out.get("ok")), "data": out})
            return

        if action == "voice_status":
            from aro_core.duplex_voice import detect_voice_engines
            self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": detect_voice_engines()})
            return

        if action == "blackboard_read":
            goal_id = str(cmd.get("goal_id") or "").strip()
            kind = str(cmd.get("kind") or "").strip() or None
            scope = str(cmd.get("scope") or "").strip() or None
            limit = int(cmd.get("limit") or 40)
            if goal_id:
                rows = self.agent.blackboard.read(goal_id, kind=kind, scope=scope)
            else:
                rows = self.agent.blackboard.recent(limit=limit, scope=scope, kind=kind)
            self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": rows})
            return

        if action == "run_dag":
            goal_id = str(cmd.get("goal_id") or f"dag-{os.urandom(4).hex()}").strip()
            nodes = cmd.get("nodes") if isinstance(cmd.get("nodes"), list) else []
            if not nodes:
                self.emit({"type": "rpc_reply", "id": req_id, "ok": False, "error": "nodes list is required"})
                return

            def _dag_worker() -> None:
                res = self.agent.run_dag(
                    goal_id,
                    nodes,
                    max_llm_calls=int(cmd.get("max_llm_calls") or 24),
                    max_parallel=int(cmd.get("max_parallel") or 3),
                    require_tests_passed=bool(cmd.get("require_tests_passed", False)),
                )
                self.emit({"type": "rpc_reply", "id": req_id, "ok": res.get("status") != "failed", "data": res})

            threading.Thread(target=_dag_worker, daemon=True).start()
            return

        self.emit({"type": "rpc_reply", "id": req_id, "ok": False, "error": f"Unknown command: {action}"})

    def serve_forever(self) -> None:
        self.emit({"type": "ready", "home": str(self.cfg.home)})
        for raw in sys.stdin:
            line = raw.strip()
            if not line:
                continue
            try:
                cmd = json.loads(line)
                self.handle_command(cmd)
            except Exception as exc:
                self.emit({"type": "error", "error": str(exc)})
        self.agent.close()
