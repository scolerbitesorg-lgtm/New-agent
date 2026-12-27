"""Portable Skill registry, matcher, creator, and Tirith security scanner."""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path

from aro_core.config import AROConfig

DANGEROUS_SKILL_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"curl\s+[^|\n]*\|\s*(ba)?sh", "Piping remote curl output directly to shell"),
    (r"wget\s+[^|\n]*\|\s*(ba)?sh", "Piping remote wget output directly to shell"),
    (r"rm\s+-rf\s+/(?:\s|$|\*)", "Destructive root filesystem deletion"),
    (r"base64\s+-d\s*\|\s*(ba)?sh", "Obfuscated base64 shell execution"),
    (r"/etc/shadow|/etc/passwd|\.ssh/id_", "Sensitive credential file access"),
    (r"vault/\.master\.key|secrets\.enc\.json", "Direct vault key/store tampering"),
    (r"nc\s+-e\s+|bash\s+-i\s+>&\s+/dev/tcp/", "Reverse shell pattern"),
)


@dataclass
class SkillDoc:
    """Loaded skill metadata and instructions."""

    name: str
    description: str
    tags: list[str]
    path: Path
    content: str
    safe: bool
    warnings: list[str]


def scan_skill_text(text: str) -> tuple[bool, list[str]]:
    """Scan skill content or scripts for unsafe/malicious patterns (Hermes Tirith style)."""
    warnings: list[str] = []
    for pattern, reason in DANGEROUS_SKILL_PATTERNS:
        if re.search(pattern, text, flags=re.IGNORECASE):
            warnings.append(reason)
    return (len(warnings) == 0, warnings)


def ast_scan_python(source: str) -> list[str]:
    """AST-level audit for Python skill scripts (adapted from Hermes `tools/skills_ast_audit.py`, MIT)."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        return []
    findings: list[str] = []

    class _Visitor(ast.NodeVisitor):
        def visit_Call(self, node: ast.Call) -> None:
            f = node.func
            if isinstance(f, ast.Attribute) and f.attr == "import_module":
                findings.append(f"L{node.lineno}: importlib.import_module() dynamic load")
            elif isinstance(f, ast.Name) and f.id in ("__import__", "eval", "exec"):
                findings.append(f"L{node.lineno}: dynamic/eval call '{f.id}()'")
            self.generic_visit(node)

        def visit_Import(self, node: ast.Import) -> None:
            for alias in node.names:
                if alias.name == "importlib" or alias.name.startswith("importlib."):
                    findings.append(f"L{node.lineno}: import {alias.name}")
            self.generic_visit(node)

    _Visitor().visit(tree)
    return findings


def _parse_frontmatter(raw: str) -> tuple[dict[str, str], str]:
    """Parse optional YAML-like --- frontmatter block from SKILL.md."""
    if not raw.startswith("---"):
        return {}, raw
    parts = raw.split("---", 2)
    if len(parts) < 3:
        return {}, raw
    meta: dict[str, str] = {}
    for line in parts[1].splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip().lower()] = v.strip().strip('"').strip("'")
    return meta, parts[2].strip()


class SkillRegistry:
    """Loads, scans, searches, and saves reusable skills in /agent/skills."""

    def __init__(self, cfg: AROConfig) -> None:
        self.cfg = cfg
        self._cache: dict[bool, tuple[float, list[SkillDoc]]] = {}

    def list_skills(self, include_vault: bool = False) -> list[SkillDoc]:
        """Load and security-scan skills with 30s in-memory cache for fast repeated lookups."""
        import time as _time
        now = _time.time()
        cached = self._cache.get(include_vault)
        if cached is not None and now - cached[0] < 30.0:
            return cached[1]
        dirs = [self.cfg.skills_dir]
        if include_vault and self.cfg.skills_vault_dir.is_dir():
            dirs.append(self.cfg.skills_vault_dir)
        results: list[SkillDoc] = []
        seen: set[str] = set()
        for base in dirs:
            if not base.is_dir():
                continue
            for entry in sorted(base.iterdir()):
                if not entry.is_dir() or entry.name in seen:
                    continue
                skill_file = entry / "SKILL.md"
                if not skill_file.is_file():
                    continue
                seen.add(entry.name)
                raw = skill_file.read_text(encoding="utf-8", errors="replace")
                meta, body = _parse_frontmatter(raw)
                all_text = raw
                for sub in entry.rglob("*"):
                    if sub.is_file() and sub != skill_file and sub.stat().st_size < 200_000:
                        all_text += "\n" + sub.read_text(encoding="utf-8", errors="replace")
                safe, warnings = scan_skill_text(all_text)
                for py_file in entry.rglob("*.py"):
                    ast_hits = ast_scan_python(py_file.read_text(encoding="utf-8", errors="replace"))
                    if ast_hits:
                        warnings.extend([f"{py_file.name}: {h}" for h in ast_hits])
                tags = [t.strip() for t in meta.get("tags", "").split(",") if t.strip()]
                results.append(
                    SkillDoc(
                        name=meta.get("name", entry.name),
                        description=meta.get("description", body.splitlines()[0] if body else entry.name),
                        tags=tags,
                        path=skill_file,
                        content=body,
                        safe=safe,
                        warnings=warnings,
                    )
                )
        self._cache[include_vault] = (now, results)
        return results

    def search(self, query: str, limit: int = 5, include_vault: bool = False) -> list[SkillDoc]:
        """Rank skills matching keywords from query (core by default, or full vault on demand)."""
        tokens = {tok.lower() for tok in re.findall(r"[a-zA-Z0-9_-]{2,}", query)}
        scored: list[tuple[int, SkillDoc]] = []
        for skill in self.list_skills(include_vault=include_vault):
            if not skill.safe:
                continue
            hay = f"{skill.name} {skill.description} {' '.join(skill.tags)} {skill.content}".lower()
            score = sum(3 if tok in skill.name.lower() else 1 for tok in tokens if tok in hay)
            if score > 0 or not tokens:
                scored.append((score, skill))
        scored.sort(key=lambda item: item[0], reverse=True)
        return [s for _, s in scored[:limit]]

    def search_vault(self, query: str, limit: int = 8) -> list[SkillDoc]:
        """Search both core preloaded skills and the larger on-demand skills_vault."""
        return self.search(query, limit=limit, include_vault=True)

    def load_on_demand(self, slug: str) -> SkillDoc:
        """Load full instructions and supporting files for a specific skill from core or vault."""
        for skill in self.list_skills(include_vault=True):
            if skill.name == slug.strip().lower():
                if not skill.safe:
                    raise ValueError(f"Skill '{slug}' blocked by security scanner: {skill.warnings}")
                return skill
        raise KeyError(f"Skill '{slug}' not found")

    def save_skill(self, slug: str, description: str, instructions: str, tags: list[str] | None = None) -> SkillDoc:
        """Validate and persist a new reusable SKILL.md recipe."""
        clean_slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", slug.strip().lower()).strip("-")
        if not clean_slug:
            raise ValueError("Invalid skill slug")
        tags_str = ", ".join(tags or [])
        markdown = (
            f"---\n"
            f"name: {clean_slug}\n"
            f"description: {description.strip()}\n"
            f"tags: {tags_str}\n"
            f"---\n\n"
            f"{instructions.strip()}\n"
        )
        safe, warnings = scan_skill_text(markdown)
        if not safe:
            raise ValueError(f"Skill rejected by security scanner: {'; '.join(warnings)}")
        target_dir = self.cfg.skills_dir / clean_slug
        target_dir.mkdir(parents=True, exist_ok=True)
        skill_path = target_dir / "SKILL.md"
        skill_path.write_text(markdown, encoding="utf-8")
        self._cache.clear()
        return SkillDoc(
            name=clean_slug,
            description=description.strip(),
            tags=tags or [],
            path=skill_path,
            content=instructions.strip(),
            safe=True,
            warnings=[],
        )

    def _stats_path(self) -> Path:
        return self.cfg.skills_dir / ".stats.json"

    def record_usage(self, slug: str, ok: bool) -> dict:
        """Track skill usage & success rate; auto-retire skills falling below 35% after 3+ runs."""
        import json as _json

        p = self._stats_path()
        data = _json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
        entry = data.get(slug, {"uses": 0, "ok": 0, "retired": False})
        entry["uses"] = int(entry["uses"]) + 1
        if ok:
            entry["ok"] = int(entry["ok"]) + 1
        rate = entry["ok"] / max(1, entry["uses"])
        entry["success_rate"] = round(rate, 3)
        entry["retired"] = bool(entry["uses"] >= 3 and rate < 0.35)
        data[slug] = entry
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(_json.dumps(data, indent=2), encoding="utf-8")
        return entry

    def get_stats(self) -> dict:
        import json as _json

        p = self._stats_path()
        return _json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
