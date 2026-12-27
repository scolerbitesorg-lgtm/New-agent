"""Phase 4 Repo Ingestion: license-checked shallow cloning, PROVENANCE.md recording,
compact FTS5 repo card, and capability extraction routed through Phase 3 staging.

Rules:
- MIT / Apache-2.0 / BSD / ISC / Unlicense -> compatible (copy/wrap allowed with attribution).
- GPL / AGPL / LGPL / unknown / missing LICENSE -> REFUSED for code copying; reason reported clearly.
- Never modifies ARO core automatically (core changes go via SelfUpgrader branch + eval gate + owner approval).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from aro_core.coding import build_repo_map
from aro_core.config import AROConfig
from aro_core.memory import MemoryStore

_COMPATIBLE_PATTERNS: tuple[tuple[str, str], ...] = (
    ("MIT License", r"\bmit license\b|permission is hereby granted, free of charge"),
    ("Apache-2.0", r"apache license\s+version 2\.0"),
    ("BSD-3-Clause", r"redistribution and use in source and binary forms.*neither the name"),
    ("BSD-2-Clause", r"redistribution and use in source and binary forms"),
    ("ISC", r"\bisc license\b|permission to use, copy, modify, and/or distribute this software"),
    ("Unlicense", r"this is free and unencumbered software released into the public domain"),
)

_INCOMPATIBLE_PATTERNS: tuple[tuple[str, str], ...] = (
    ("AGPL", r"affero general public license|\bagpl\b"),
    ("GPL", r"gnu general public license|\bgplv?[23]\b"),
    ("LGPL", r"lesser general public license|\blgpl\b"),
)


def detect_license(repo_dir: Path) -> dict[str, Any]:
    """Inspect LICENSE/COPYING file and determine compatibility for code reuse."""
    candidates = [
        p for p in repo_dir.iterdir()
        if p.is_file() and re.match(r"^(license|copying|unlicense)(\.[a-z0-9]+)?$", p.name, flags=re.I)
    ]
    if not candidates:
        return {"found": False, "license": "NONE", "compatible": False, "file": "", "reason": "No LICENSE file found; refusing to copy code."}
    lic_file = sorted(candidates, key=lambda x: x.name.lower())[0]
    text = lic_file.read_text(encoding="utf-8", errors="replace")[:12000]
    low = text.lower()
    for label, pat in _INCOMPATIBLE_PATTERNS:
        if re.search(pat, low, flags=re.S):
            return {
                "found": True,
                "license": label,
                "compatible": False,
                "file": lic_file.name,
                "reason": f"Incompatible copyleft license ({label}); refusing to copy code into ARO.",
            }
    for label, pat in _COMPATIBLE_PATTERNS:
        if re.search(pat, low, flags=re.S):
            return {
                "found": True,
                "license": label,
                "compatible": True,
                "file": lic_file.name,
                "reason": f"Compatible permissive license ({label}); allowed with PROVENANCE attribution.",
            }
    return {
        "found": True,
        "license": "UNKNOWN",
        "compatible": False,
        "file": lic_file.name,
        "reason": f"Unrecognized license in {lic_file.name}; refusing to copy code until owner reviews.",
    }


def _record_provenance(cfg: AROConfig, name: str, source: str, lic_info: dict[str, Any]) -> Path:
    prov = cfg.home / "PROVENANCE.md"
    if not prov.exists():
        prov.write_text("# ARO Ingested Repository Provenance\n\n| Date | Repo | Source | License | Compatible |\n|---|---|---|---|---|\n", encoding="utf-8")
    row = f"| {time.strftime('%Y-%m-%d')} | `{name}` | `{source}` | {lic_info['license']} | {'yes' if lic_info['compatible'] else 'NO (refused)'} |\n"
    with prov.open("a", encoding="utf-8") as fh:
        fh.write(row)
    return prov


def build_repo_card(repo_dir: Path, name: str, lic_info: dict[str, Any]) -> dict[str, Any]:
    """Summarize repo structure, languages, entry points, manifests, tests, and README."""
    ext_counts: dict[str, int] = {}
    entry_points: list[str] = []
    manifests: list[str] = []
    has_tests = False
    for p in repo_dir.rglob("*"):
        if ".git" in p.parts or "__pycache__" in p.parts or "node_modules" in p.parts:
            continue
        if p.is_dir() and p.name in ("tests", "test", "__tests__"):
            has_tests = True
        if not p.is_file():
            continue
        ext = p.suffix.lower()
        if ext:
            ext_counts[ext] = ext_counts.get(ext, 0) + 1
        if p.name in ("main.py", "cli.py", "__main__.py", "index.js", "index.ts", "app.py", "setup.py"):
            entry_points.append(str(p.relative_to(repo_dir)))
        if p.name in ("pyproject.toml", "requirements.txt", "package.json", "Cargo.toml", "go.mod"):
            manifests.append(str(p.relative_to(repo_dir)))

    readme_summary = ""
    for rn in ("README.md", "README.rst", "README.txt", "readme.md"):
        rp = repo_dir / rn
        if rp.is_file():
            readme_summary = " ".join(rp.read_text(encoding="utf-8", errors="replace").splitlines()[:12])[:400]
            break

    repo_map = ""
    try:
        repo_map = build_repo_map(repo_dir)[:1500]
    except Exception:
        repo_map = ""

    return {
        "name": name,
        "path": str(repo_dir),
        "license": lic_info["license"],
        "compatible": lic_info["compatible"],
        "languages": dict(sorted(ext_counts.items(), key=lambda x: x[1], reverse=True)[:8]),
        "entry_points": sorted(entry_points)[:10],
        "manifests": sorted(manifests)[:10],
        "has_tests": has_tests,
        "readme_summary": readme_summary,
        "repo_map_preview": repo_map,
    }


def propose_capabilities(card: dict[str, Any]) -> list[dict[str, str]]:
    """Suggest how an ingested repo can safely extend ARO via plugins or skills."""
    proposals: list[dict[str, str]] = []
    name = card["name"]
    if card.get("entry_points"):
        proposals.append({
            "mode": "cli_wrapper_plugin",
            "title": f"Wrap {name} CLI ({card['entry_points'][0]}) as a staged plugin",
            "next_step": "Stage via plugin_create -> tests -> owner approval",
        })
    proposals.append({
        "mode": "skill_recipe",
        "title": f"Create on-demand SKILL.md recipe documenting {name} usage",
        "next_step": "Save to skills_vault with license attribution",
    })
    if card.get("compatible"):
        proposals.append({
            "mode": "attributed_port",
            "title": f"Port a small helper from {name} ({card['license']}) into a plugin",
            "next_step": "Stage via plugin_create with AST guard + tests + owner approval",
        })
    return proposals


def _is_forbidden_local_path(path: Path, cfg: AROConfig) -> str | None:
    """Refuse local paths inside OR containing ARO vault, ~/.ssh, or ~/.config even when owner approves."""
    resolved = path.expanduser().resolve(strict=False)
    forbidden = [
        (cfg.vault_dir.expanduser().resolve(strict=False), "ARO_HOME/vault"),
        ((Path.home() / ".ssh").resolve(strict=False), "~/.ssh"),
        ((Path.home() / ".config").resolve(strict=False), "~/.config"),
    ]
    for root, label in forbidden:
        if resolved == root or root in resolved.parents or resolved in root.parents:
            return f"Local repo ingestion refused (intersects protected path): {label}"
    return None


def _is_safe_https_host(url: str) -> tuple[bool, str]:
    """Resolve DNS and reject loopback, private, link-local, multicast, reserved, or metadata IPs."""
    import ipaddress
    import socket
    import urllib.parse

    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").strip()
    if not host:
        return False, "Missing hostname in URL"
    try:
        ip_obj = ipaddress.ip_address(host)
        addrs = [ip_obj]
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, parsed.port or 443, type=socket.SOCK_STREAM)
            addrs = [ipaddress.ip_address(info[4][0]) for info in infos]
        except Exception as exc:
            return False, f"DNS resolution failed for '{host}': {exc}"
    for ip in addrs:
        if ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
            return False, f"Refusing URL resolving to non-public IP: {ip}"
    return True, ""


def repo_ingest(
    url_or_path: str,
    cfg: AROConfig,
    memory: MemoryStore,
    name: str | None = None,
    owner_approved: bool = False,
) -> dict[str, Any]:
    """Shallow-clone an https:// repo (or owner-approved safe local path), check license, record PROVENANCE."""
    repos_dir = cfg.home / "repos"
    repos_dir.mkdir(parents=True, exist_ok=True)
    src = url_or_path.strip()
    low_src = src.lower()

    # Detect URL scheme vs local path
    is_url = "://" in src or low_src.startswith("ext::") or low_src.startswith("git@")
    if is_url:
        if not low_src.startswith("https://") and not owner_approved:
            scheme = src.split(":", 1)[0]
            return {
                "ok": False,
                "status": "rejected_scheme",
                "reason": f"Only https:// git URLs are allowed by default (rejected '{scheme}://' without owner approval).",
            }
        if low_src.startswith("https://"):
            ip_ok, ip_reason = _is_safe_https_host(src)
            if not ip_ok:
                return {"ok": False, "status": "rejected_ip", "reason": ip_reason}
        raw_name = name or Path(src.rstrip("/")).stem or "repo"
        clean_name = "".join(c for c in raw_name.lower() if c.isalnum() or c in ("-", "_"))
        if not clean_name:
            return {"ok": False, "error": "Invalid repository name"}
        dest = repos_dir / clean_name
        if dest.exists():
            shutil.rmtree(dest)
        proc = subprocess.run(
            ["git", "clone", "--depth", "1", "--no-tags", "--", src, str(dest)],
            text=True,
            capture_output=True,
            timeout=120,
        )
        if proc.returncode != 0:
            return {"ok": False, "error": f"git clone failed: {proc.stderr[-500:]}"}
    else:
        src_path = Path(src).expanduser()
        bad_path_reason = _is_forbidden_local_path(src_path, cfg)
        if bad_path_reason:
            return {"ok": False, "status": "rejected_path", "reason": bad_path_reason}
        if not owner_approved:
            return {
                "ok": False,
                "status": "approval_required",
                "reason": "Local path ingestion requires explicit owner approval.",
            }
        if not src_path.is_dir():
            return {"ok": False, "error": f"Local repo path not found: {src}"}
        raw_name = name or src_path.name or "repo"
        clean_name = "".join(c for c in raw_name.lower() if c.isalnum() or c in ("-", "_"))
        if not clean_name:
            return {"ok": False, "error": "Invalid repository name"}
        dest = repos_dir / clean_name
        if dest.exists():
            shutil.rmtree(dest)
        try:
            shutil.copytree(src_path, dest, ignore=shutil.ignore_patterns(".git", "__pycache__", "node_modules"))
        except (OSError, shutil.Error) as exc:
            return {"ok": False, "status": "copy_error", "error": f"Failed copying local repo: {exc}"}

    lic_info = detect_license(dest)
    prov_path = _record_provenance(cfg, clean_name, src, lic_info)
    if not lic_info["compatible"]:
        # Do not keep unlicensed/incompatible code for copying
        shutil.rmtree(dest, ignore_errors=True)
        return {
            "ok": False,
            "status": "refused_license",
            "name": clean_name,
            "license": lic_info["license"],
            "reason": lic_info["reason"],
            "provenance_file": str(prov_path),
        }

    card = build_repo_card(dest, clean_name, lic_info)
    memory.save_memory(
        "repo_card",
        f"Repo: {clean_name} ({lic_info['license']})",
        json.dumps(card, ensure_ascii=False),
        tags=f"repo,{clean_name},{lic_info['license'].lower()}",
    )
    proposals = propose_capabilities(card)
    return {
        "ok": True,
        "status": "ingested",
        "name": clean_name,
        "path": str(dest),
        "license": lic_info,
        "provenance_file": str(prov_path),
        "card": card,
        "capabilities": proposals,
    }
