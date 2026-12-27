"""Parallel Git Worktree manager for isolated concurrent coding subagents."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path


class WorktreePool:
    """Creates, lists, and cleans up isolated git worktrees so parallel coders never collide."""

    def __init__(self, repo_path: Path) -> None:
        self.repo_path = repo_path.resolve()

    def _git(self, *args: str) -> str:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(self.repo_path),
            text=True,
            capture_output=True,
            check=True,
        )
        return proc.stdout.strip()

    def create(self, name: str, base_branch: str = "HEAD") -> Path:
        """Create a dedicated branch and worktree directory for a worker task."""
        slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", name.strip()).strip("-")
        if not slug:
            raise ValueError("Worktree name cannot be empty")
        wt_root = self.repo_path.parent / f".worktrees-{self.repo_path.name}"
        wt_root.mkdir(parents=True, exist_ok=True)
        wt_dir = wt_root / slug
        branch = f"wt/{slug}"
        if wt_dir.exists():
            return wt_dir
        self._git("worktree", "add", "-b", branch, str(wt_dir), base_branch)
        return wt_dir

    def list_worktrees(self) -> list[str]:
        """List active worktree paths."""
        out = self._git("worktree", "list", "--porcelain")
        paths: list[str] = []
        for line in out.splitlines():
            if line.startswith("worktree "):
                paths.append(line.split(" ", 1)[1].strip())
        return paths

    def remove(self, name: str, delete_branch: bool = True) -> bool:
        """Remove a worktree directory and optionally its worker branch."""
        slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", name.strip()).strip("-")
        wt_dir = self.repo_path.parent / f".worktrees-{self.repo_path.name}" / slug
        branch = f"wt/{slug}"
        if not wt_dir.exists():
            return False
        self._git("worktree", "remove", "--force", str(wt_dir))
        if delete_branch:
            subprocess.run(["git", "branch", "-D", branch], cwd=str(self.repo_path), capture_output=True)
        return True
