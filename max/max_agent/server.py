"""NDJSON stdio RPC bridge serving MaxAgent (and all ARO Core RPCs)."""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
from typing import Any

from aro_core.browser_live import LiveBrowserStream
from aro_core.config import AROConfig
from aro_core.monitor import run_self_check
from aro_core.server import GatewayBridge

from max_agent.agent import MaxAgent


class MaxGatewayBridge(GatewayBridge):
    """Extends ARO GatewayBridge with Max self-awareness, prompt editing, audit, providers, memory, and reply-to."""

    def __init__(self, cfg: AROConfig) -> None:
        self.cfg = cfg
        self._write_lock = threading.Lock()
        self.max = MaxAgent(cfg, emit_event=self.emit)
        self.agent = self.max.core
        self.agent.approvals.has_approver_fn = lambda: bool(self.agent.approvals._external_connected)
        self.upgrader = self.max.upgrader
        self.live_stream = LiveBrowserStream(self.emit)
        self.live_page: Any = None
        self.agent.browsers.set_page_listener(self._on_active_page)

    def handle_command(self, cmd: dict[str, Any]) -> None:
        action = cmd.get("cmd")
        req_id = cmd.get("id")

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
                "max": self.max.status_summary(),
            }
            self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": data})
            return

        if action == "run_task":
            goal = str(cmd.get("goal", "")).strip()
            reply_to = str(cmd.get("reply_to", "")).strip()
            task_id = cmd.get("task_id")

            def _worker() -> None:
                res = self.max.run_task(goal, reply_to=reply_to, task_id=task_id)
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

        if action == "max_inventory":
            self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": self.max.self_inventory()})
            return

        if action == "max_prompt_read":
            res = self.max.read_prompt()
            self.emit({"type": "rpc_reply", "id": req_id, "ok": bool(res.get("ok")), "data": res})
            return

        if action == "max_prompt_edit":
            res = self.max.edit_prompt(
                str(cmd.get("content", "")),
                str(cmd.get("reason", "Owner edit via Web UI")),
                approved=bool(cmd.get("approved", False)),
            )
            self.emit({"type": "rpc_reply", "id": req_id, "ok": bool(res.get("ok")), "data": res, "error": res.get("reason") or res.get("error")})
            return

        if action == "max_audit":
            limit = int(cmd.get("limit") or 20)
            self.emit(
                {
                    "type": "rpc_reply",
                    "id": req_id,
                    "ok": True,
                    "data": {"verify": self.max.audit_verify(), "tail": self.max.audit_tail(limit=limit)},
                }
            )
            return

        if action == "max_review":
            self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": self.max.self_review()})
            return

        if action == "max_provider_list":
            self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": self.max.list_providers()})
            return

        if action == "max_provider_add":
            res = self.max.add_provider(
                name=str(cmd.get("name", "")),
                base_url=str(cmd.get("base_url", "")),
                model=str(cmd.get("model", "")),
                api_key=str(cmd.get("api_key", "")),
                kind=str(cmd.get("kind", "openai_compat")),
                tier=str(cmd.get("tier", "fast")),
                env_key=str(cmd.get("env_key", "")),
                allow_local=bool(cmd.get("allow_local", False)),
            )
            self.emit({"type": "rpc_reply", "id": req_id, "ok": bool(res.get("ok")), "data": res, "error": res.get("error")})
            return

        if action == "max_provider_remove":
            res = self.max.remove_provider(str(cmd.get("name", "")), approved=bool(cmd.get("approved", False)))
            self.emit({"type": "rpc_reply", "id": req_id, "ok": bool(res.get("ok")), "data": res, "error": res.get("reason") or res.get("error")})
            return

        if action == "max_memory_dump":
            self.emit({"type": "rpc_reply", "id": req_id, "ok": True, "data": self.max.memory_dump()})
            return

        if action == "max_memory_delete":
            res = self.max.memory_delete(cmd.get("target", ""), approved=bool(cmd.get("approved", False)))
            self.emit({"type": "rpc_reply", "id": req_id, "ok": bool(res.get("ok")), "data": res, "error": res.get("reason") or res.get("error")})
            return

        if action == "max_repo_absorb":
            res = self.max.repo_absorb(
                str(cmd.get("source", "")),
                name=(str(cmd.get("name")).strip() or None) if cmd.get("name") else None,
                owner_approved=bool(cmd.get("owner_approved", False)),
            )
            self.emit({"type": "rpc_reply", "id": req_id, "ok": bool(res.get("ok")), "data": res, "error": res.get("reason") or res.get("error")})
            return

        super().handle_command(cmd)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="max-bridge", description="Max Master Agent NDJSON RPC Bridge")
    parser.add_argument("--home", default=None, help="Override ARO_HOME workspace directory")
    args = parser.parse_args(argv)
    cfg = AROConfig.load(args.home)
    MaxGatewayBridge(cfg).serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
