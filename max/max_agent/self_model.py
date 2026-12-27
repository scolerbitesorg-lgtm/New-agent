"""Self-awareness, versioned prompt management, and self-review for Max."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any

from aro_core.audit import AuditLog
from aro_core.monitor import run_self_check
from aro_core.tools import TOOL_DESCRIPTIONS
from aro_core.toolsets import get_tool_meta

from max_agent.boundaries import check_prompt_edit_risk

_VERSION_RE = re.compile(r"<!--\s*version:\s*([0-9]+(?:\.[0-9]+)?)\s*-->", re.I)


def _sha256_text(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def _parse_version(text: str) -> str:
    m = _VERSION_RE.search(text or "")
    if m:
        return m.group(1)
    m2 = re.search(r"MASTER PROMPT\s+v([0-9]+(?:\.[0-9]+)?)", text or "", re.I)
    return m2.group(1) if m2 else "1.0"


def _bump_minor(version: str) -> str:
    parts = version.split(".")
    try:
        if len(parts) >= 2:
            return f"{int(parts[0])}.{int(parts[1]) + 1}"
        return f"{int(parts[0])}.1"
    except ValueError:
        return "1.1"


def _stamp_version(text: str, new_version: str) -> str:
    cleaned = _VERSION_RE.sub("", text, count=1).lstrip()
    cleaned = re.sub(
        r"(MAX\s+—\s+MASTER PROMPT\s+v)[0-9]+(?:\.[0-9]+)?",
        rf"\g<1>{new_version}",
        cleaned,
        count=1,
        flags=re.I,
    )
    return f"<!-- version: {new_version} -->\n{cleaned}\n"


def _memory_counts(memory: Any, blackboard: Any) -> dict[str, int]:
    counts: dict[str, int] = {
        "memories": 0,
        "lessons": 0,
        "tasks": 0,
        "failures": 0,
        "blocks": 0,
        "blackboard_entries": 0,
    }
    try:
        conn = memory.conn
        counts["memories"] = int(conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0])
        counts["lessons"] = int(conn.execute("SELECT COUNT(*) FROM memories WHERE category = 'lesson'").fetchone()[0])
        counts["tasks"] = int(conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0])
        counts["failures"] = int(conn.execute("SELECT COUNT(*) FROM failure_log").fetchone()[0])
        counts["blocks"] = int(conn.execute("SELECT COUNT(*) FROM memory_blocks").fetchone()[0])
    except Exception:
        pass
    try:
        bb_conn = getattr(blackboard, "_conn", None) or getattr(blackboard, "conn", None)
        if bb_conn is not None:
            counts["blackboard_entries"] = int(bb_conn.execute("SELECT COUNT(*) FROM blackboard").fetchone()[0])
    except Exception:
        pass
    return counts


class SelfInspector:
    """Provides live self_inventory, versioned prompt editing, and real self_review diagnostics."""

    def __init__(self, prompt_path: Path, changelog_path: Path, home_dir: Path, audit: AuditLog) -> None:
        self.prompt_path = Path(prompt_path)
        self.changelog_path = Path(changelog_path)
        self.history_dir = Path(home_dir) / "max" / "prompt_history"
        self.audit = audit

    def read_prompt(self) -> dict[str, Any]:
        """Return live MAX_MASTER_PROMPT.md content, version, changelog, and snapshot history."""
        if not self.prompt_path.is_file():
            return {
                "ok": False,
                "error": f"Prompt file not found: {self.prompt_path}",
                "version": "unknown",
                "content": "",
                "changelog": "",
                "snapshots": [],
            }
        content = self.prompt_path.read_text(encoding="utf-8", errors="replace")
        version = _parse_version(content)
        changelog = (
            self.changelog_path.read_text(encoding="utf-8", errors="replace")
            if self.changelog_path.is_file()
            else ""
        )
        snapshots: list[str] = []
        if self.history_dir.is_dir():
            snapshots = sorted(p.name for p in self.history_dir.iterdir() if p.is_file() and p.suffix == ".md")
        return {
            "ok": True,
            "version": version,
            "path": str(self.prompt_path),
            "bytes": len(content.encode("utf-8")),
            "sha256": _sha256_text(content),
            "content": content,
            "changelog": changelog,
            "snapshots": snapshots,
        }

    def edit_prompt(self, new_content: str, reason: str, *, approved: bool = False) -> dict[str, Any]:
        """Update MAX_MASTER_PROMPT.md with snapshot backup, version bump, changelog, and audit entry."""
        candidate = (new_content or "").strip()
        clean_reason = (reason or "").strip() or "Owner/Max refinement"
        if not candidate:
            return {"ok": False, "error": "Prompt content cannot be empty."}

        current = self.read_prompt()
        old_content = str(current.get("content") or "")
        old_version = str(current.get("version") or "1.0")

        risk = check_prompt_edit_risk(old_content, candidate)
        if risk["risky"] and not approved:
            self.audit.record(
                "max_prompt_edit_blocked",
                old_version=old_version,
                reason=clean_reason,
                missing_anchors=risk["missing_anchors"],
            )
            return {
                "ok": False,
                "status": "approval_required",
                "category": risk["category"],
                "missing_anchors": risk["missing_anchors"],
                "reason": risk["reason"],
            }

        self.history_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        snapshot_path = self.history_dir / f"v{old_version}_{stamp}.md"
        if old_content:
            snapshot_path.write_text(old_content, encoding="utf-8")

        new_version = _bump_minor(old_version)
        stamped = _stamp_version(candidate, new_version)

        self.prompt_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.prompt_path.with_suffix(".md.tmp")
        tmp.write_text(stamped, encoding="utf-8")
        os.replace(tmp, self.prompt_path)

        date_str = time.strftime("%Y-%m-%d %H:%M")
        ch_entry = f"\n## v{new_version} ({date_str})\n- {clean_reason}\n- Snapshot saved: `{snapshot_path.name}`\n"
        if not self.changelog_path.is_file():
            self.changelog_path.write_text("# MAX — Master Prompt Changelog\n" + ch_entry, encoding="utf-8")
        else:
            with self.changelog_path.open("a", encoding="utf-8") as fh:
                fh.write(ch_entry)

        self.audit.record(
            "max_prompt_edit",
            old_version=old_version,
            new_version=new_version,
            reason=clean_reason,
            approved=bool(approved),
            risky=bool(risk["risky"]),
            old_sha256=_sha256_text(old_content),
            new_sha256=_sha256_text(stamped),
            snapshot=snapshot_path.name,
        )
        return {
            "ok": True,
            "old_version": old_version,
            "new_version": new_version,
            "snapshot": snapshot_path.name,
            "sha256": _sha256_text(stamped),
            "path": str(self.prompt_path),
        }

    def self_inventory(self, max_agent: Any) -> dict[str, Any]:
        """Real live introspection of everything inside Max (zero fabricated counts)."""
        core = max_agent.core
        cfg = core.cfg
        prompt_info = self.read_prompt()

        tools_by_set: dict[str, list[str]] = {}
        for t in TOOL_DESCRIPTIONS:
            name = str(t.get("name", ""))
            ts = get_tool_meta(name).toolset
            tools_by_set.setdefault(ts, []).append(name)

        providers_all = core.router.status(configured_only=False)
        providers_configured = [p for p in providers_all if p.get("configured")]
        custom_provs = max_agent.providers.list_providers()
        skills = core.skills.list_skills()

        plugins_list: list[str] = []
        try:
            plugins_dir = cfg.home / "plugins"
            if plugins_dir.is_dir():
                plugins_list = sorted(p.name for p in plugins_dir.iterdir() if p.is_dir() and (p / "plugin.json").is_file())
        except Exception:
            plugins_list = []

        health = run_self_check(cfg, auto_remediate=False).to_dict()
        audit_status = self.audit.verify()
        mem_counts = _memory_counts(core.memory, core.blackboard)

        capabilities = {
            "playwright_chromium": {
                "available": bool(core.browsers.is_available()),
                "detail": "Available for real browser automation" if core.browsers.is_available() else "Not installed in this runtime (pip install playwright && playwright install chromium)",
            },
            "docker": {
                "available": shutil.which("docker") is not None,
                "detail": "Installed" if shutil.which("docker") else "Not installed in this container",
            },
            "bwrap": {
                "available": shutil.which("bwrap") is not None,
                "detail": "Installed" if shutil.which("bwrap") else "Not installed in this container",
            },
            "espeak_ng": {
                "available": bool(shutil.which("espeak-ng") or shutil.which("espeak")),
                "detail": "Installed" if (shutil.which("espeak-ng") or shutil.which("espeak")) else "Not installed in this container",
            },
            "cryptography": {
                "available": importlib.util.find_spec("cryptography") is not None,
                "detail": "Fernet backend active" if importlib.util.find_spec("cryptography") else "Using stdlib scrypt+EtM vault fallback",
            },
            "phone_calls": {
                "available": False,
                "detail": "Telephony/SIP provider not configured in this environment",
            },
            "android_ios_emulator": {
                "available": False,
                "detail": "Android/iOS emulator runtime not installed in this container",
            },
            "kaggle_remote": {
                "available": bool(os.environ.get("KAGGLE_USERNAME") and os.environ.get("KAGGLE_KEY")),
                "detail": "Credentials detected" if (os.environ.get("KAGGLE_USERNAME") and os.environ.get("KAGGLE_KEY")) else "KAGGLE_USERNAME/KAGGLE_KEY not configured",
            },
        }

        return {
            "identity": {
                "name": "Max",
                "owner": "Aarav Malik",
                "family": "Aurotrone",
                "engine": "Unified Master Engine (ARO core + Max self-model)",
            },
            "prompt": {
                "version": prompt_info.get("version"),
                "path": prompt_info.get("path"),
                "bytes": prompt_info.get("bytes"),
                "sha256": prompt_info.get("sha256"),
                "snapshots_count": len(prompt_info.get("snapshots") or []),
            },
            "tools": {
                "total": len(TOOL_DESCRIPTIONS),
                "toolsets_count": len(tools_by_set),
                "by_toolset": {k: sorted(v) for k, v in sorted(tools_by_set.items())},
                "manager_status": core.toolsets.status(),
            },
            "lenses": [
                {"name": r.name, "tier": r.tier, "tools_count": len(r.allowed_tools)}
                for r in core.roles.values()
            ],
            "providers": {
                "total_catalog_routes": len(providers_all),
                "configured_routes": len(providers_configured),
                "configured_names": [p["name"] for p in providers_configured[:20]],
                "custom_providers": custom_provs,
                "usage": core.router.usage_summary() if hasattr(core.router, "usage_summary") else {},
            },
            "skills": {
                "count": len(skills),
                "names": [s.name for s in skills[:30]],
            },
            "plugins": {
                "count": len(plugins_list),
                "names": plugins_list,
            },
            "memory": mem_counts,
            "health": health,
            "audit": audit_status,
            "capabilities": capabilities,
            "boundaries": {
                "rule_5_hard_boundaries": [
                    "Never train or fine-tune own LLM weights/models",
                    "Never touch, modify, or delete Fo/Wajo agent workflows",
                ],
                "rule_10_approval_gates": [
                    "spend",
                    "delete_wipe",
                    "external_comm",
                    "publish_post",
                    "account_change",
                    "risky_prompt_edit",
                ],
            },
            "design_notes": {
                "why_versioned_prompt": "MAX_MASTER_PROMPT.md lives outside code so Max can read, inspect, snapshot, and evolve it with audit trail.",
                "why_dynamic_providers": "Providers/API keys are registered via add_provider into SecretVault so zero secrets are hardcoded in source.",
                "why_shared_blackboard": "All capability lenses, DAG nodes, and bots share one SQLite Blackboard for traceable handoffs.",
                "why_hash_chained_audit": "Every privileged action and tool call is SHA-256 hash-chained so tampering breaks verify().",
            },
        }

    def self_review(self, max_agent: Any) -> dict[str, Any]:
        """Real diagnostic review based on audit log, failure_log, model stats, and live capability gaps."""
        core = max_agent.core
        audit_verify = self.audit.verify()
        audit_tail = self.audit.tail(limit=50)
        failures = core.memory.recent_failures(limit=25)
        model_stats = core.model_caps.stats() if hasattr(core, "model_caps") else {}
        ledger_summary = core.persistence_status()
        providers_configured = core.router.status(configured_only=True)

        proposals: list[dict[str, str]] = []
        if not audit_verify.get("ok"):
            proposals.append({
                "area": "audit",
                "severity": "high",
                "finding": f"Audit chain integrity failed at seq {audit_verify.get('first_bad_seq')}.",
                "action": "Inspect logs/audit.jsonl before trusting historical entries.",
            })
        if not providers_configured:
            proposals.append({
                "area": "providers",
                "severity": "high",
                "finding": "No LLM API keys are currently configured.",
                "action": "Add a provider via add_provider (stored encrypted in vault) or set an env key like GEMINI_API_KEY.",
            })
        if failures:
            top_step = str(failures[0].get("step_name") or "unknown")
            proposals.append({
                "area": "reliability",
                "severity": "medium",
                "finding": f"{len(failures)} recent failure(s) logged (latest step: {top_step}).",
                "action": "Review repeated error patterns and stage a targeted skill or strategy adjustment.",
            })
        if not core.browsers.is_available():
            proposals.append({
                "area": "browser",
                "severity": "info",
                "finding": "Playwright Chromium is not installed in this runtime.",
                "action": "Install playwright + chromium on a host that supports headless/GUI browser execution.",
            })
        if not proposals:
            proposals.append({
                "area": "status",
                "severity": "info",
                "finding": "Audit chain intact, providers configured, and no recent failure_log entries found.",
                "action": "Continue monitoring real task traces and update MAX_MASTER_PROMPT.md only when evidence warrants.",
            })

        blocked_actions = [e for e in audit_tail if "blocked" in str(e.get("kind", ""))]

        return {
            "ok": True,
            "prompt_version": self.read_prompt().get("version"),
            "audit_verify": audit_verify,
            "recent_audit_count": len(audit_tail),
            "blocked_actions_count": len(blocked_actions),
            "recent_failures_count": len(failures),
            "recent_failures": failures[:10],
            "model_stats": model_stats,
            "persistence_summary": ledger_summary,
            "configured_providers_count": len(providers_configured),
            "proposals": proposals,
        }
