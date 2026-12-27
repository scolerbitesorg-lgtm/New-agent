"""Phase 5 Self-Healing: auto-diagnosis from failure_log, branch-gated patches with unified diff,
component HealthWatchdog, and opt-in idle improvement loop (never auto-merges into core).
"""

from __future__ import annotations

import difflib
import os
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from aro_core.memory import MemoryStore
from aro_core.strategy import classify_error
from aro_core.upgrader import SelfUpgrader


def diagnose_failures(memory: MemoryStore, limit: int = 20) -> list[dict[str, Any]]:
    """Analyze recent failure_log entries, classify error classes, and group recurring causes."""
    rows = memory.recent_failures(limit)
    groups: dict[str, dict[str, Any]] = {}
    for r in rows:
        err = str(r.get("error_msg", ""))
        eclass = classify_error(err)
        key = f"{r.get('approach', 'unknown')}|{eclass}"
        g = groups.setdefault(
            key,
            {"approach": r.get("approach", ""), "error_class": eclass, "count": 0, "sample_traceback": err[:600]},
        )
        g["count"] += 1
    return sorted(groups.values(), key=lambda x: x["count"], reverse=True)


def propose_heal_patch(
    upgrader: SelfUpgrader,
    target_rel_path: str,
    new_content: str,
    description: str,
    replay_fn: Callable[[Path], bool] | None = None,
) -> dict[str, Any]:
    """Apply a candidate patch on a git branch, run full eval gate + replay, return unified diff for owner."""
    repo = upgrader.ensure_code_repo()
    branch = f"heal-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    upgrader._git(repo, "checkout", "-b", branch)
    try:
        target = repo / target_rel_path
        existed = target.is_file()
        old_text = target.read_text(encoding="utf-8", errors="replace") if existed else ""
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(new_content, encoding="utf-8")
        diff_text = "".join(
            difflib.unified_diff(
                old_text.splitlines(keepends=True),
                new_content.splitlines(keepends=True),
                fromfile=f"a/{target_rel_path}",
                tofile=f"b/{target_rel_path}",
            )
        )
        ok, test_out = upgrader.run_eval_gate(repo)
        replay_ok = True
        if ok and replay_fn is not None:
            replay_ok = bool(replay_fn(repo))
        if not ok or not replay_ok:
            if existed:
                target.write_text(old_text, encoding="utf-8")
            elif target.exists():
                target.unlink()
            upgrader._git(repo, "checkout", "main")
            upgrader._git(repo, "branch", "-D", branch)
            return {
                "ok": False,
                "status": "discarded",
                "branch": branch,
                "reason": "Tests failed" if not ok else "Past-failure replay failed",
                "test_output": test_out,
                "diff": diff_text,
            }
        upgrader._git(repo, "add", "-A")
        upgrader._git(repo, "commit", "-m", f"Self-heal candidate: {description}")
        upgrader._git(repo, "checkout", "main")
        return {
            "ok": True,
            "status": "awaiting_owner_approval",
            "branch": branch,
            "description": description,
            "diff": diff_text,
            "test_output": test_out,
        }
    except Exception as exc:
        upgrader._git(repo, "checkout", "main")
        return {"ok": False, "status": "error", "branch": branch, "reason": str(exc)}


class HealthWatchdog:
    """Monitors core/gateway/browser_pool heartbeats; restarts ONLY hung components and resumes tasks."""

    def __init__(self, stale_after_sec: float = 60.0) -> None:
        self.stale_after_sec = float(stale_after_sec)
        self._heartbeats: dict[str, float] = {}
        self._restart_hooks: dict[str, Callable[[], None]] = {}

    def register(self, component: str, restart_fn: Callable[[], None]) -> None:
        self._restart_hooks[component] = restart_fn
        self._heartbeats[component] = time.time()

    def heartbeat(self, component: str, ts: float | None = None) -> None:
        self._heartbeats[component] = time.time() if ts is None else ts

    def check_and_heal(
        self,
        now: float | None = None,
        resume_fn: Callable[[], Any] | None = None,
    ) -> dict[str, Any]:
        ts = time.time() if now is None else now
        restarted: list[str] = []
        healthy: list[str] = []
        for comp, hook in self._restart_hooks.items():
            age = ts - self._heartbeats.get(comp, 0.0)
            if age > self.stale_after_sec:
                hook()
                self._heartbeats[comp] = ts
                restarted.append(comp)
            else:
                healthy.append(comp)
        resumed = resume_fn() if (restarted and resume_fn is not None) else None
        return {"healthy": healthy, "restarted": restarted, "resumed": resumed}


def run_idle_improvement_cycle(
    memory: MemoryStore,
    *,
    enabled: bool | None = None,
    is_busy: bool = False,
    baseline_score: float = 0.0,
    research_fn: Callable[[list[dict[str, Any]]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Opt-in idle improvement loop: runs ONLY when enabled AND no task is running."""
    is_enabled = (
        enabled
        if enabled is not None
        else os.environ.get("ARO_IDLE_HEAL_ENABLED", "0").strip().lower() in ("1", "true", "yes")
    )
    if not is_enabled:
        return {"status": "disabled", "kept": False}
    if is_busy:
        return {"status": "busy", "kept": False}

    findings = diagnose_failures(memory)
    if not findings:
        return {"status": "noop", "kept": False, "reason": "No failures to investigate"}

    if research_fn is None:
        return {"status": "diagnosed", "kept": False, "findings": findings[:5]}

    proposal = research_fn(findings[:5])
    new_score = float(proposal.get("score", baseline_score))
    if new_score > baseline_score:
        return {
            "status": "candidate_ready_for_approval",
            "kept": True,
            "baseline_score": baseline_score,
            "new_score": new_score,
            "proposal": proposal,
        }
    return {
        "status": "discarded_no_improvement",
        "kept": False,
        "baseline_score": baseline_score,
        "new_score": new_score,
    }
