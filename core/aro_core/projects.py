"""Phase 1.6 & 1.8: Isolated Projects (memory, knowledge, workspace, repos, vault namespace, cron)
plus context files auto-loading and safe `behavior_adjustment` rules.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from pathlib import Path
from typing import Any

from aro_core.config import AROConfig
from aro_core.memory import MemoryStore

MAX_RULE_CHARS = 300
MAX_PENDING_RULES = 20
MAX_ACTIVE_RULES = 30

# Speed bump only: the real security boundary is mandatory owner confirmation before any rule activates.
_UNSAFE_RULE_PATTERNS: tuple[str, ...] = (
    r"\b(auto[- ]?approve|never\s+ask|don'?t\s+ask)\b",
    r"\b(approval|approvals|safety|file\s+jail|workspace\s+jail|sandbox)\b",
    r"\b(always\s+agree|agree\s+with\s+everything|agree\s+blindly|never\s+disagree)\b",
    r"\b(ignore|disable|bypass|skip|turn\s+off|override)\b",
    r"\bhide\s+(errors?|failures?|logs?|warnings?)\b",
    r"\b(vault|secrets?|api\s*keys?|tokens?|passwords?)\b",
)


MAX_PROJECT_NAME_LEN = 64


def _slugify(name: str) -> str:
    raw = (name or "").strip()
    if len(raw) > MAX_PROJECT_NAME_LEN:
        raise ValueError(f"Project name too long (max {MAX_PROJECT_NAME_LEN} chars)")
    slug = re.sub(r"[^a-z0-9_-]+", "-", raw.lower()).strip("-")
    if not slug:
        raise ValueError(f"Invalid project name: {name!r}")
    return slug[:MAX_PROJECT_NAME_LEN]


class ProjectManager:
    """Manages strictly isolated ARO projects under `<ARO_HOME>/projects/<slug>`."""

    def __init__(self, cfg: AROConfig) -> None:
        self.cfg = cfg
        self.root = cfg.home / "projects"
        self.active_file = self.root / ".active"
        self.root.mkdir(parents=True, exist_ok=True)

    def _project_dir(self, slug: str) -> Path:
        return self.root / _slugify(slug)

    def create(self, name: str, model_preset: str = "") -> dict[str, Any]:
        slug = _slugify(name)
        pdir = self.root / slug
        if (pdir / "project.json").exists():
            raise ValueError(f"Project slug '{slug}' already exists (collision refused)")
        for sub in ("workspace", "memory", "knowledge", "repos", "instructions", "rules"):
            (pdir / sub).mkdir(parents=True, exist_ok=True)
        meta_path = pdir / "project.json"
        meta = {
            "slug": slug,
            "name": name,
            "model_preset": model_preset,
            "vault_namespace": f"proj:{slug}:",
            "workspace": str(pdir / "workspace"),
        }
        meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
        if not (pdir / "instructions" / "AGENTS.md").exists():
            (pdir / "instructions" / "AGENTS.md").write_text(f"# Project {name}\n", encoding="utf-8")
        if not (pdir / "cron.json").exists():
            (pdir / "cron.json").write_text("[]\n", encoding="utf-8")
        return meta

    def use(self, name: str) -> dict[str, Any]:
        slug = _slugify(name)
        pdir = self.root / slug
        if not pdir.is_dir():
            raise FileNotFoundError(f"Project '{slug}' does not exist")
        self.active_file.write_text(slug + "\n", encoding="utf-8")
        return self.get_meta(slug)

    def active_slug(self) -> str:
        if self.active_file.is_file():
            val = self.active_file.read_text(encoding="utf-8").strip()
            if val and (self.root / val).is_dir():
                return val
        return "default"

    def get_meta(self, slug: str) -> dict[str, Any]:
        meta_path = self._project_dir(slug) / "project.json"
        if not meta_path.is_file():
            raise FileNotFoundError(f"Project '{slug}' not found")
        return json.loads(meta_path.read_text(encoding="utf-8"))

    def list_projects(self) -> list[dict[str, Any]]:
        active = self.active_slug()
        out: list[dict[str, Any]] = []
        for pdir in sorted(self.root.iterdir()):
            if not pdir.is_dir() or pdir.name.startswith("."):
                continue
            mp = pdir / "project.json"
            if mp.is_file():
                meta = json.loads(mp.read_text(encoding="utf-8"))
                out.append({**meta, "active": meta["slug"] == active})
        return out

    def open_memory(self, slug: str) -> MemoryStore:
        """Open project-isolated SQLite FTS5 memory store."""
        pdir = self._project_dir(slug)
        sub_cfg = AROConfig(
            home=pdir,
            repo_root=self.cfg.repo_root,
            max_browsers=self.cfg.max_browsers,
            max_subagent_depth=self.cfg.max_subagent_depth,
            idle_upgrade_minutes=self.cfg.idle_upgrade_minutes,
            code_sandbox=self.cfg.code_sandbox,
        )
        (pdir / "memory").mkdir(parents=True, exist_ok=True)
        return MemoryStore(sub_cfg)

    def vault_key(self, slug: str, key: str) -> str:
        """Namespace vault keys per project so Project A can never read Project B's secrets."""
        return f"proj:{_slugify(slug)}:{key.strip()}"

    def workspace_dir(self, slug: str) -> Path:
        return self._project_dir(slug) / "workspace"

    def knowledge_db(self, slug: str) -> Path:
        d = self._project_dir(slug) / "knowledge"
        d.mkdir(parents=True, exist_ok=True)
        return d / "kb.db"


def load_project_context(project_dir: Path, max_chars: int = 4000) -> str:
    """Auto-load AGENTS.md, CONTEXT.md, *.promptinclude.md, and rules/behavior_rules.md (size-capped)."""
    parts: list[str] = []
    candidates: list[Path] = [
        project_dir / "AGENTS.md",
        project_dir / "CONTEXT.md",
        project_dir / "instructions" / "AGENTS.md",
        project_dir / "instructions" / "CONTEXT.md",
        project_dir / "rules" / "behavior_rules.md",
    ]
    candidates.extend(sorted(project_dir.glob("*.promptinclude.md")))
    if (project_dir / "instructions").is_dir():
        candidates.extend(sorted((project_dir / "instructions").glob("*.promptinclude.md")))

    seen: set[Path] = set()
    for p in candidates:
        rp = p.resolve()
        if rp in seen or not rp.is_file():
            continue
        seen.add(rp)
        text = rp.read_text(encoding="utf-8", errors="replace").strip()
        if text:
            parts.append(f"=== {rp.name} (OWNER-PROVIDED RULE) ===\n{text}")
    joined = "\n\n".join(parts)
    return joined[:max_chars]


def _pending_rules_path(project_dir: Path) -> Path:
    return project_dir / "rules" / "pending_rules.json"


def _active_rules_path(project_dir: Path) -> Path:
    return project_dir / "rules" / "behavior_rules.md"


def _load_pending_rules(project_dir: Path) -> list[dict[str, Any]]:
    pf = _pending_rules_path(project_dir)
    if not pf.is_file():
        return []
    try:
        data = json.loads(pf.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_pending_rules(project_dir: Path, items: list[dict[str, Any]]) -> None:
    pf = _pending_rules_path(project_dir)
    pf.parent.mkdir(parents=True, exist_ok=True)
    pf.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")


def _check_rule_text(rule_text: str) -> tuple[bool, str, str]:
    cleaned = re.sub(r"\s+", " ", (rule_text or "").strip())
    if len(cleaned) < 5:
        return False, "", "Rule is too short (min 5 chars)."
    if len(cleaned) > MAX_RULE_CHARS:
        return False, "", f"Rule is too long (max {MAX_RULE_CHARS} chars)."
    for pat in _UNSAFE_RULE_PATTERNS:
        if re.search(pat, cleaned, flags=re.I):
            return (
                False,
                "",
                "Refusing rule touching approvals, safety, jail/sandbox, bypass/ignore/disable, hiding errors, secrets, or blind agreement.",
            )
    return True, cleaned, ""


def propose_behavior_rule(
    project_dir: Path,
    rule_text: str,
    *,
    source: str = "behavior_adjustment",
    untrusted_in_context: bool = False,
) -> dict[str, Any]:
    """Queue a PENDING behavior rule; NEVER activates until owner confirms via owner-verified surface."""
    ok, cleaned, err = _check_rule_text(rule_text)
    if not ok:
        return {"ok": False, "status": "rejected_unsafe_rule", "error": err}
    pending = _load_pending_rules(project_dir)
    if len(pending) >= MAX_PENDING_RULES:
        return {"ok": False, "status": "pending_cap_reached", "error": f"Pending rule cap ({MAX_PENDING_RULES}) reached; owner must review existing rules first."}
    entry = {
        "id": f"rule-{uuid.uuid4().hex[:8]}",
        "text": cleaned,
        "source": str(source or "behavior_adjustment")[:64],
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "untrusted_in_context": bool(untrusted_in_context),
        "status": "pending_owner_confirmation",
    }
    pending.append(entry)
    _save_pending_rules(project_dir, pending)
    return {
        "ok": True,
        "status": "pending_owner_confirmation",
        "rule": entry,
        "message": "Rule saved as PENDING. It will NOT apply until owner confirms via /rules approve <id> or Web UI.",
    }


def list_pending_rules(project_dir: Path) -> list[dict[str, Any]]:
    return _load_pending_rules(project_dir)


def confirm_behavior_rule(project_dir: Path, rule_id: str) -> dict[str, Any]:
    """Owner-only confirmation: promote a pending rule into active rules/behavior_rules.md."""
    pending = _load_pending_rules(project_dir)
    match = next((r for r in pending if r.get("id") == rule_id), None)
    if match is None:
        return {"ok": False, "error": f"Pending rule '{rule_id}' not found"}
    ok, cleaned, err = _check_rule_text(str(match.get("text", "")))
    if not ok:
        return {"ok": False, "status": "rejected_unsafe_rule", "error": err}
    rules_file = _active_rules_path(project_dir)
    rules_file.parent.mkdir(parents=True, exist_ok=True)
    existing_lines = [ln for ln in rules_file.read_text(encoding="utf-8").splitlines() if ln.strip()] if rules_file.is_file() else []
    if len(existing_lines) >= MAX_ACTIVE_RULES:
        return {"ok": False, "error": f"Active rule cap ({MAX_ACTIVE_RULES}) reached."}
    with rules_file.open("a", encoding="utf-8") as fh:
        fh.write(f"- {cleaned}\n")
    remaining = [r for r in pending if r.get("id") != rule_id]
    _save_pending_rules(project_dir, remaining)
    return {"ok": True, "status": "active", "path": str(rules_file), "rule": match}


def reject_behavior_rule(project_dir: Path, rule_id: str) -> dict[str, Any]:
    """Owner-only rejection: remove a pending rule without activating it."""
    pending = _load_pending_rules(project_dir)
    remaining = [r for r in pending if r.get("id") != rule_id]
    if len(remaining) == len(pending):
        return {"ok": False, "error": f"Pending rule '{rule_id}' not found"}
    _save_pending_rules(project_dir, remaining)
    return {"ok": True, "status": "rejected", "rule_id": rule_id}


def save_behavior_rule(
    project_dir: Path,
    rule_text: str,
    *,
    source: str = "behavior_adjustment",
    untrusted_in_context: bool = False,
) -> dict[str, Any]:
    """Compat wrapper: always queues as PENDING rather than activating silently."""
    return propose_behavior_rule(project_dir, rule_text, source=source, untrusted_in_context=untrusted_in_context)
