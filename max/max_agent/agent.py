"""Max — Standalone Master Agent package composing ARO unified core with self-model & versioned prompt."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Callable

from aro_core.agent import AROAgent, TaskResult
from aro_core.audit import AuditLog
from aro_core.config import AROConfig
from aro_core.repo_ingest import repo_ingest
from aro_core.upgrader import SelfUpgrader

from max_agent.boundaries import check_hard_boundaries, classify_risk
from max_agent.providers import DynamicProviderManager
from max_agent.self_model import SelfInspector


def _default_prompt_paths(repo_root: Path) -> tuple[Path, Path]:
    base = repo_root / "max" / "prompts"
    return base / "MAX_MASTER_PROMPT.md", base / "CHANGELOG.md"


class MaxAgent:
    """Aarav Malik's standalone Master Agent synthesizing all repo engines behind a versioned Master Prompt."""

    def __init__(
        self,
        cfg: AROConfig,
        *,
        emit_event: Callable[[dict[str, Any]], None] | None = None,
        prompt_path: Path | None = None,
        changelog_path: Path | None = None,
    ) -> None:
        self.cfg = cfg
        self.emit_event = emit_event or (lambda _ev: None)
        self.audit = AuditLog(cfg.home / "logs" / "audit.jsonl")

        default_prompt, default_changelog = _default_prompt_paths(cfg.repo_root)
        self.prompt_path = Path(prompt_path) if prompt_path else default_prompt
        self.changelog_path = Path(changelog_path) if changelog_path else default_changelog

        self.core = AROAgent(cfg, emit_event=self.emit_event)
        self.upgrader = SelfUpgrader(cfg, self.core.memory, self.core.router)
        self.providers = DynamicProviderManager(cfg.home, self.core.vault, self.audit)
        self.inspector = SelfInspector(self.prompt_path, self.changelog_path, cfg.home, self.audit)

        # Dynamically inject live MAX_MASTER_PROMPT.md into every core system prompt build.
        self._orig_build_system_prompt = self.core._build_system_prompt
        self.core._build_system_prompt = self._build_max_system_prompt  # type: ignore[method-assign]

    def _build_max_system_prompt(self, goal: str, **kwargs: Any) -> str:
        base_prompt = self._orig_build_system_prompt(goal, **kwargs)
        pinfo = self.inspector.read_prompt()
        master_text = str(pinfo.get("content") or "").strip()
        version = str(pinfo.get("version") or "1.0")
        if not master_text:
            return base_prompt
        return (
            f"=== MAX MASTER PROMPT (v{version}, loaded dynamically from {self.prompt_path.name}) ===\n"
            f"{master_text}\n\n"
            f"{base_prompt}"
        )

    def run_task(
        self,
        goal: str,
        *,
        reply_to: str = "",
        task_id: str | None = None,
        parent_id: str | None = None,
        depth: int = 0,
        resume_state: dict[str, Any] | None = None,
        model_override: str | None = None,
        is_owner: bool = True,
        channel: str = "",
        bot_name: str = "",
        allowed_toolsets: list[str] | None = None,
        send_message_hook: Callable[[str, str, str], dict[str, Any]] | None = None,
        budget_sec: float | None = None,
    ) -> TaskResult:
        """Execute a task through Max with Rule 5 boundary enforcement and reply-to context awareness."""
        clean_goal = (goal or "").strip()
        clean_reply = (reply_to or "").strip()

        boundary = check_hard_boundaries(f"{clean_reply}\n{clean_goal}" if clean_reply else clean_goal)
        if not boundary["allowed"]:
            self.audit.record(
                "max_boundary_blocked",
                boundary=boundary["boundary"],
                goal_preview=clean_goal[:180],
                channel=channel,
            )
            return TaskResult(
                task_id=task_id or f"blocked-{int(time.time())}",
                status="failed",
                summary=boundary["reason"],
                proof={"checks": [f"Blocked by hard boundary: {boundary['boundary']}"]},
                steps_taken=0,
                provider_used="",
            )

        effective_goal = clean_goal
        if clean_reply:
            effective_goal = (
                f"[REPLY-TO CONTEXT: Owner is replying directly to this earlier message]\n"
                f"> {clean_reply[:1200]}\n\n"
                f"[CURRENT MESSAGE]\n{clean_goal}"
            )

        risk = classify_risk("task", effective_goal)
        self.audit.record(
            "max_task_start",
            task_id=task_id or "",
            channel=channel or "webui",
            has_reply_to=bool(clean_reply),
            risk_flagged=bool(risk["risky"]),
            risk_category=risk["category"],
            prompt_version=self.inspector.read_prompt().get("version"),
        )
        res = self.core.run_task(
            effective_goal,
            task_id=task_id,
            parent_id=parent_id,
            depth=depth,
            resume_state=resume_state,
            model_override=model_override,
            is_owner=is_owner,
            channel=channel,
            bot_name=bot_name,
            allowed_toolsets=allowed_toolsets,
            send_message_hook=send_message_hook,
            budget_sec=budget_sec,
        )
        self.audit.record(
            "max_task_end",
            task_id=res.task_id,
            status=res.status,
            steps_taken=res.steps_taken,
            provider_used=res.provider_used,
        )
        return res

    # --- Self-awareness & versioned prompt ---
    def self_inventory(self) -> dict[str, Any]:
        return self.inspector.self_inventory(self)

    def read_prompt(self) -> dict[str, Any]:
        return self.inspector.read_prompt()

    def edit_prompt(self, new_content: str, reason: str, *, approved: bool = False) -> dict[str, Any]:
        return self.inspector.edit_prompt(new_content, reason, approved=approved)

    def self_review(self) -> dict[str, Any]:
        return self.inspector.self_review(self)

    # --- Dynamic providers (Rule 9) ---
    def add_provider(
        self,
        name: str,
        base_url: str,
        model: str,
        api_key: str = "",
        *,
        kind: str = "openai_compat",
        tier: str = "fast",
        env_key: str = "",
        allow_local: bool = False,
    ) -> dict[str, Any]:
        return self.providers.add_provider(
            name,
            base_url,
            model,
            api_key,
            kind=kind,
            tier=tier,
            env_key=env_key,
            allow_local=allow_local,
        )

    def list_providers(self) -> list[dict[str, Any]]:
        return self.providers.list_providers()

    def remove_provider(self, name: str, *, approved: bool = False) -> dict[str, Any]:
        return self.providers.remove_provider(name, approved=approved)

    # --- Memory (Rule 7) ---
    def remember(self, category: str, title: str, content: str, tags: str = "") -> int:
        mid = self.core.memory.save_memory(category, title, content, tags)
        self.audit.record("max_memory_save", memory_id=mid, category=category, title=title[:120])
        return mid

    def recall(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        return self.core.memory.search_memory(query, limit=limit)

    def memory_dump(self) -> dict[str, Any]:
        conn = self.core.memory.conn
        memories = [dict(r) for r in conn.execute("SELECT * FROM memories ORDER BY id ASC").fetchall()]
        blocks = self.core.memory.list_blocks()
        tasks = self.core.memory.list_tasks(100)
        markdown = self.core.memory.read_markdown_configs()
        self.audit.record("max_memory_dump", memories_count=len(memories), tasks_count=len(tasks))
        return {
            "ok": True,
            "exported_at": time.time(),
            "memories": memories,
            "blocks": blocks,
            "tasks": tasks,
            "markdown": markdown,
        }

    def memory_delete(self, target: str | int, *, approved: bool = False) -> dict[str, Any]:
        """Delete one memory by id or 'all' (Rule 10: requires explicit owner approval)."""
        if not approved:
            self.audit.record("max_memory_delete_blocked", target=str(target), reason="approval_required")
            return {
                "ok": False,
                "status": "approval_required",
                "reason": "Deleting memory requires explicit owner approval (Rule 7 & Rule 10).",
            }
        conn = self.core.memory.conn
        if str(target).strip().lower() == "all":
            cur = conn.execute("DELETE FROM memories")
            conn.commit()
            deleted = int(cur.rowcount or 0)
            self.audit.record("max_memory_delete", target="all", deleted=deleted, approved=True)
            return {"ok": True, "deleted": deleted, "target": "all"}
        try:
            mid = int(target)
        except (TypeError, ValueError):
            return {"ok": False, "error": "Target must be an integer memory id or 'all'."}
        cur = conn.execute("DELETE FROM memories WHERE id = ?", (mid,))
        conn.commit()
        deleted = int(cur.rowcount or 0)
        self.audit.record("max_memory_delete", target=mid, deleted=deleted, approved=True)
        return {"ok": deleted > 0, "deleted": deleted, "target": mid}

    # --- Repo Absorb (Rule 4 & Rule 5) ---
    def repo_absorb(self, url_or_path: str, *, name: str | None = None, owner_approved: bool = False) -> dict[str, Any]:
        src = (url_or_path or "").strip()
        boundary = check_hard_boundaries(f"{name or ''} {src}")
        if not boundary["allowed"]:
            self.audit.record("max_repo_absorb_blocked", source=src[:200], boundary=boundary["boundary"])
            return {"ok": False, "status": "blocked_boundary", "reason": boundary["reason"]}

        res = repo_ingest(src, self.cfg, self.core.memory, name=name, owner_approved=owner_approved)
        self.audit.record(
            "max_repo_absorb",
            source=src[:200],
            name=name or res.get("name", ""),
            ok=bool(res.get("ok")),
            status=str(res.get("status", "")),
            owner_approved=bool(owner_approved),
        )
        return res

    # --- Audit (Rule 3 & Rule 10) ---
    def audit_verify(self) -> dict[str, Any]:
        return self.audit.verify()

    def audit_tail(self, limit: int = 20) -> list[dict[str, Any]]:
        return self.audit.tail(limit=limit)

    def status_summary(self) -> dict[str, Any]:
        pinfo = self.inspector.read_prompt()
        return {
            "identity": "Max",
            "owner": "Aarav Malik",
            "family": "Aurotrone",
            "prompt_version": pinfo.get("version"),
            "audit_ok": bool(self.audit.verify().get("ok")),
            "custom_providers_count": len(self.providers.list_providers()),
        }

    def close(self) -> None:
        self.core.close()
