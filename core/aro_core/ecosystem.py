"""Phase 5 Skills Ecosystem & Onboarding: SKILL.md search/install with security scanner + approval,
non-interactive setup wizard, backup-gated update+rollback, dry-run importer from
Hermes/OpenClaw/Agent Zero, and UsageTracker.
"""

from __future__ import annotations

import json
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Callable

from aro_core.backup import create_backup, restore_backup
from aro_core.config import AROConfig
from aro_core.skills import scan_skill_text as scan_skill_safety


def install_skill_from_path(
    src_dir: Path,
    dest_root: Path,
    *,
    approved: bool = False,
) -> dict[str, Any]:
    """Scan a SKILL.md directory for safety, report plain-language permissions, and install only when approved."""
    src = Path(src_dir).expanduser()
    skill_md = src / "SKILL.md"
    if not skill_md.is_file():
        return {"ok": False, "status": "missing_manifest", "error": f"No SKILL.md found in {src}"}
    raw = skill_md.read_text(encoding="utf-8", errors="replace")
    safe, reasons = scan_skill_safety(raw)
    if not safe:
        return {
            "ok": False,
            "status": "rejected_security",
            "reasons": reasons,
            "error": f"Skill rejected by security scanner: {'; '.join(reasons[:3])}",
        }
    slug = re.sub(r"[^a-z0-9_-]+", "-", src.name.lower()).strip("-") or "skill"
    perms = {
        "mentions_shell": bool(re.search(r"\b(bash|shell|curl|wget)\b", raw, flags=re.I)),
        "mentions_network": bool(re.search(r"https?://", raw, flags=re.I)),
    }
    if not approved:
        return {
            "ok": False,
            "status": "pending_approval",
            "slug": slug,
            "permissions": perms,
            "permissions_plain": f"network={'yes' if perms['mentions_network'] else 'no'}; shell_cmds={'yes' if perms['mentions_shell'] else 'no'}",
        }
    dest = dest_root / slug
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(src, dest)
    return {"ok": True, "status": "installed", "slug": slug, "path": str(dest)}


def run_setup_wizard(cfg: AROConfig, *, non_interactive: bool = True) -> dict[str, Any]:
    """Inspect workspace, isolation engines, and configured keys (never prints or asks for secret values)."""
    import os
    engines = {e: (shutil.which(e) is not None) for e in ("docker", "podman", "bwrap")}
    configured_providers = [
        k for k in ("GEMINI_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY", "NVIDIA_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY")
        if os.environ.get(k, "").strip()
    ]
    return {
        "ok": True,
        "non_interactive": non_interactive,
        "home": str(cfg.home),
        "isolation_engines": engines,
        "configured_provider_env_names": configured_providers,
        "playwright_installed": shutil.which("playwright") is not None,
    }


def safe_update_with_rollback(
    cfg: AROConfig,
    apply_fn: Callable[[], bool],
    backup_dest: Path | None = None,
) -> dict[str, Any]:
    """Create a SHA-256 verified backup before applying an update; restore automatically on failure."""
    bkp = backup_dest or (cfg.artifacts_dir / f"pre_update_{int(time.time())}.zip")
    create_backup(cfg, bkp)
    try:
        ok = bool(apply_fn())
    except Exception as exc:
        restore_backup(cfg, bkp)
        return {"ok": False, "status": "rolled_back", "backup": str(bkp), "error": str(exc)}
    if not ok:
        restore_backup(cfg, bkp)
        return {"ok": False, "status": "rolled_back", "backup": str(bkp), "error": "Update check returned False"}
    return {"ok": True, "status": "updated", "backup": str(bkp)}


def import_from_agent(
    source_kind: str,
    src_path: Path,
    cfg: AROConfig,
    *,
    dry_run: bool = True,
    include_secrets: bool = False,
) -> dict[str, Any]:
    """Import persona, non-secret memories, and scanned skills from Hermes/OpenClaw/Agent Zero."""
    kind = source_kind.strip().lower()
    if kind not in ("hermes", "openclaw", "agent-zero"):
        return {"ok": False, "error": f"Unsupported source: {source_kind}"}
    src = Path(src_path).expanduser()
    if not src.is_dir():
        return {"ok": False, "error": f"Source directory not found: {src}"}

    plan: dict[str, Any] = {
        "ok": True,
        "source": kind,
        "dry_run": dry_run,
        "persona": [],
        "skills_safe": [],
        "skills_rejected": [],
        "secrets_skipped": not include_secrets,
    }

    soul = src / "SOUL.md"
    if soul.is_file():
        plan["persona"].append("SOUL.md")
        if not dry_run:
            shutil.copy2(soul, cfg.memory_dir / "SOUL.md")

    skills_dir = src / "skills"
    if skills_dir.is_dir():
        for item in sorted(skills_dir.iterdir()):
            if not item.is_dir() or not (item / "SKILL.md").is_file():
                continue
            raw = (item / "SKILL.md").read_text(encoding="utf-8", errors="replace")
            safe, reasons = scan_skill_safety(raw)
            if safe:
                plan["skills_safe"].append(item.name)
                if not dry_run:
                    dest = cfg.skills_dir / item.name
                    if dest.exists():
                        shutil.rmtree(dest)
                    shutil.copytree(item, dest)
            else:
                plan["skills_rejected"].append({"name": item.name, "reasons": reasons})
    return plan


class UsageTracker:
    """Tracks per provider/model calls, tokens, failures, 429s, and key rotations (hidden from LLM prompts)."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._stats: dict[str, dict[str, int]] = {}
        if path is not None and path.is_file():
            try:
                self._stats = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                self._stats = {}

    def record(
        self,
        provider: str,
        model: str,
        *,
        tokens: int = 0,
        ok: bool = True,
        is_429: bool = False,
        rotated: bool = False,
    ) -> None:
        key = f"{provider}:{model}"
        with self._lock:
            row = self._stats.setdefault(key, {"calls": 0, "tokens": 0, "failures": 0, "rate_limits_429": 0, "key_rotations": 0})
            row["calls"] += 1
            row["tokens"] += max(0, int(tokens))
            if not ok:
                row["failures"] += 1
            if is_429:
                row["rate_limits_429"] += 1
            if rotated:
                row["key_rotations"] += 1
            if self.path is not None:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self.path.write_text(json.dumps(self._stats, indent=2, sort_keys=True), encoding="utf-8")

    def summary(self) -> dict[str, dict[str, int]]:
        with self._lock:
            return {k: dict(v) for k, v in self._stats.items()}
