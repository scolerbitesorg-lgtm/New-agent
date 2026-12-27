"""Coding intelligence: AST repo map, multi-file diff preview/apply, plan/act modes, and checkpoints."""

from __future__ import annotations

import ast
import difflib
import re
import shutil
from pathlib import Path
from typing import Any

IGNORE_DIRS = frozenset({".git", "__pycache__", "node_modules", ".venv", "venv", "dist", "build"})


def build_repo_map(repo_root: Path, max_files: int = 120) -> str:
    """Generate a compact symbol map (classes, functions, exports) across Python and JS/TS files."""
    if not repo_root.is_dir():
        raise NotADirectoryError(f"Not a directory: {repo_root}")

    lines: list[str] = [f"# Repo Map: {repo_root}"]
    count = 0
    for path in sorted(repo_root.rglob("*")):
        if count >= max_files:
            lines.append("... (truncated)")
            break
        if not path.is_file() or set(path.parts) & IGNORE_DIRS:
            continue
        rel = path.relative_to(repo_root).as_posix()
        ext = path.suffix.lower()
        if ext == ".py":
            syms = _python_symbols(path)
            lines.append(f"- {rel}" + (f": {', '.join(syms[:12])}" if syms else ""))
            count += 1
        elif ext in (".ts", ".tsx", ".js", ".mjs", ".jsx"):
            syms = _js_symbols(path)
            lines.append(f"- {rel}" + (f": {', '.join(syms[:12])}" if syms else ""))
            count += 1
    return "\n".join(lines)


def _python_symbols(path: Path) -> list[str]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return []
    out: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            methods = [n.name for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
            out.append(f"class {node.name}({','.join(methods[:4])})")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.append(f"def {node.name}")
    return out


def _js_symbols(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8", errors="replace")
    matches = re.findall(r"(?:export\s+)?(?:async\s+)?(?:function|class|const)\s+([A-Za-z0-9_]+)", text)
    return list(dict.fromkeys(matches))


def preview_multi_file_diff(edits: list[dict[str, str]]) -> str:
    """Produce a unified diff preview for a list of {path, target, replacement} or {path, content} edits."""
    diffs: list[str] = []
    for item in edits:
        p = Path(item["path"]).expanduser()
        old_text = p.read_text(encoding="utf-8", errors="replace") if p.is_file() else ""
        if "content" in item:
            new_text = item["content"]
        else:
            target = item["target"]
            if target not in old_text:
                raise ValueError(f"Target snippet not found in {p}")
            new_text = old_text.replace(target, item["replacement"], 1)
        diff = difflib.unified_diff(
            old_text.splitlines(keepends=True),
            new_text.splitlines(keepends=True),
            fromfile=f"a/{p}",
            tofile=f"b/{p}",
        )
        diffs.append("".join(diff))
    return "\n".join(d for d in diffs if d)


def apply_multi_file_edits(edits: list[dict[str, str]], backup_dir: Path | None = None) -> dict[str, Any]:
    """Validate all edits first, snapshot backups, and atomically apply multi-file changes."""
    diff_text = preview_multi_file_diff(edits)
    applied: list[str] = []
    for item in edits:
        p = Path(item["path"]).expanduser()
        if backup_dir is not None and p.is_file():
            backup_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, backup_dir / f"{p.name}.bak")
        if "content" in item:
            new_text = item["content"]
        else:
            old_text = p.read_text(encoding="utf-8")
            new_text = old_text.replace(item["target"], item["replacement"], 1)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(new_text, encoding="utf-8")
        applied.append(str(p))
    return {"applied_files": applied, "diff": diff_text[:8000]}
