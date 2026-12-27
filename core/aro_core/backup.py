"""Integrity-verified Backup & Restore service for /agent workspace.

Adapted from Agent Zero (`agent0ai/agent-zero`, MIT License, Copyright (c) 2025 Agent Zero, s.r.o):
- `helpers/backup.py`
"""

from __future__ import annotations

import hashlib
import json
import time
import zipfile
from pathlib import Path
from typing import Any

from aro_core.config import AROConfig

BACKUP_DIRS = ("memory", "skills", "tasks", "vault", "code")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(65536):
            h.update(chunk)
    return h.hexdigest()


def create_backup(cfg: AROConfig, dest_zip: Path | None = None) -> dict[str, Any]:
    """Create a zip archive of ARO persistent state with SHA-256 manifest."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out_zip = dest_zip or (cfg.artifacts_dir / f"aro-backup-{stamp}.zip")
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    checksums: dict[str, str] = {}

    with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        for folder in BACKUP_DIRS:
            root = cfg.home / folder
            if not root.is_dir():
                continue
            for item in sorted(root.rglob("*")):
                if not item.is_file() or "__pycache__" in item.parts:
                    continue
                rel = item.relative_to(cfg.home).as_posix()
                checksums[rel] = _sha256(item)
                zf.write(item, rel)
        manifest = {"created_at": time.time(), "files": len(checksums), "checksums": checksums}
        zf.writestr("backup_manifest.json", json.dumps(manifest, indent=2))

    return {"archive": str(out_zip), "files_backed_up": len(checksums), "size_bytes": out_zip.stat().st_size}


def restore_backup(cfg: AROConfig, archive_zip: Path) -> dict[str, Any]:
    """Verify SHA-256 manifest and restore ARO state safely into cfg.home."""
    if not archive_zip.is_file():
        raise FileNotFoundError(f"Backup archive not found: {archive_zip}")

    restored = 0
    with zipfile.ZipFile(archive_zip, "r") as zf:
        manifest = json.loads(zf.read("backup_manifest.json").decode("utf-8"))
        checksums: dict[str, str] = manifest.get("checksums", {})

        for rel, expected_hash in checksums.items():
            target = (cfg.home / rel).resolve()
            if not str(target).startswith(str(cfg.home.resolve())):
                raise ValueError(f"Unsafe path traversal in backup archive: {rel}")
            data = zf.read(rel)
            actual = hashlib.sha256(data).hexdigest()
            if actual != expected_hash:
                raise ValueError(f"Checksum mismatch for {rel}: expected {expected_hash}, got {actual}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            restored += 1

    return {"restored_files": restored, "home": str(cfg.home)}
