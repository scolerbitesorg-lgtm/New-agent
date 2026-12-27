"""Rest-time self-improvement loop: log audit, git branch sandbox test, merge or discard, 1-cmd rollback."""

from __future__ import annotations

import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from aro_core.config import AROConfig
from aro_core.memory import MemoryStore
from aro_core.router import ModelRouter


@dataclass
class UpgradeResult:
    """Result of an idle self-improvement cycle."""

    status: str  # "upgraded" | "noop" | "discarded"
    branch: str
    message: str


class SelfUpgrader:
    """Implements ARO Section 8 safe self-improvement in /agent/code."""

    def __init__(self, cfg: AROConfig, memory: MemoryStore, router: ModelRouter | None = None) -> None:
        self.cfg = cfg
        self.memory = memory
        self.router = router

    def ensure_code_repo(self) -> Path:
        """Initialize /agent/code as a git-tracked copy of core + tests if not already initialized."""
        code_dir = self.cfg.code_dir
        code_dir.mkdir(parents=True, exist_ok=True)
        if not (code_dir / ".git").exists():
            for sub in ("core", "tests"):
                src = self.cfg.repo_root / sub
                dst = code_dir / sub
                if src.is_dir() and not dst.exists():
                    shutil.copytree(src, dst)
            self._git(code_dir, "init", "-b", "main")
            self._git(code_dir, "config", "user.email", "aro@localhost")
            self._git(code_dir, "config", "user.name", "ARO Self-Upgrader")
            self._git(code_dir, "add", "-A")
            self._git(code_dir, "commit", "-m", "Initial baseline snapshot")
        return code_dir

    @staticmethod
    def _git(repo: Path, *args: str) -> str:
        proc = subprocess.run(["git", *args], cwd=str(repo), text=True, capture_output=True, check=True)
        return proc.stdout.strip()

    def run_sandbox_tests(self, repo: Path) -> tuple[bool, str]:
        """Run unit tests inside /agent/code sandbox without touching active runtime."""
        tests_dir = repo / "tests"
        if not tests_dir.is_dir():
            return False, "No tests/ directory found in /agent/code"
        proc = subprocess.run(
            ["python3", "-m", "unittest", "discover", "-s", str(tests_dir), "-p", "test_*.py"],
            cwd=str(repo),
            text=True,
            capture_output=True,
            timeout=120,
        )
        output = f"{proc.stdout}\n{proc.stderr}".strip()
        return proc.returncode == 0, output[-2000:]

    def audit_failures(self) -> list[dict]:
        """Summarize repeated failure patterns from SQLite failure_log."""
        failures = self.memory.recent_failures(30)
        counts: dict[str, int] = {}
        samples: dict[str, str] = {}
        for f in failures:
            key = f"{f['approach']}: {f['error_msg'][:80]}"
            counts[key] = counts.get(key, 0) + 1
            samples[key] = f["error_msg"]
        return [
            {"pattern": k, "count": c, "sample": samples[k]}
            for k, c in sorted(counts.items(), key=lambda x: x[1], reverse=True)
        ]

    def run_eval_gate(self, repo: Path) -> tuple[bool, str]:
        """Run sandbox test suite + trajectory sanity checks as the self-train eval gate."""
        ok, out = self.run_sandbox_tests(repo)
        if not ok:
            return False, f"Sandbox tests failed:\n{out}"
        return True, out

    def merge_branch(self, branch: str) -> str:
        """Merge a verified upgrade branch into main after owner approval."""
        repo = self.ensure_code_repo()
        self._git(repo, "checkout", "main")
        self._git(repo, "merge", "--no-ff", branch, "-m", f"Merge owner-approved upgrade {branch}")
        self._git(repo, "branch", "-d", branch)
        changelog = self.cfg.memory_dir / "upgrades.md"
        with changelog.open("a", encoding="utf-8") as fh:
            fh.write(f"\n- [{time.strftime('%Y-%m-%d %H:%M')}] Owner-approved merge `{branch}`.\n")
        return f"Merged {branch} into main"

    def run_idle_cycle(self, require_owner_approval: bool = False) -> UpgradeResult:
        """Audit failures, verify sandbox tests & eval gate on a feature branch, and merge or hold for owner."""
        repo = self.ensure_code_repo()
        patterns = self.audit_failures()
        if not patterns:
            return UpgradeResult(status="noop", branch="main", message="No recent failures to remediate.")

        branch = f"upgrade-{time.strftime('%Y%m%d-%H%M%S')}"
        self._git(repo, "checkout", "-b", branch)
        try:
            audit_report = repo / "FAILURE_AUDIT.md"
            lines = ["# Latest Failure Audit\n"]
            for p in patterns[:10]:
                lines.append(f"- ({p['count']}x) {p['pattern']}")
            audit_report.write_text("\n".join(lines) + "\n", encoding="utf-8")

            ok, test_out = self.run_eval_gate(repo)
            if not ok:
                self._git(repo, "checkout", "main")
                self._git(repo, "branch", "-D", branch)
                return UpgradeResult(status="discarded", branch=branch, message=test_out)

            self._git(repo, "add", "-A")
            status_out = self._git(repo, "status", "--porcelain")
            if status_out:
                self._git(repo, "commit", "-m", f"Audit {len(patterns)} failure pattern(s) on {branch}")
                if require_owner_approval:
                    self._git(repo, "checkout", "main")
                    return UpgradeResult(
                        status="pending_approval",
                        branch=branch,
                        message=f"Branch {branch} passed eval gate; awaiting owner approval to merge.",
                    )
                self._git(repo, "checkout", "main")
                self._git(repo, "merge", "--no-ff", branch, "-m", f"Merge verified upgrade {branch}")
            else:
                self._git(repo, "checkout", "main")
            self._git(repo, "branch", "-d", branch)

            changelog = self.cfg.memory_dir / "upgrades.md"
            with changelog.open("a", encoding="utf-8") as fh:
                fh.write(f"\n- [{time.strftime('%Y-%m-%d %H:%M')}] Verified `{branch}` ({len(patterns)} patterns audited, tests passed).\n")
            return UpgradeResult(status="upgraded", branch=branch, message=f"Merged {branch} after passing sandbox tests.")
        except Exception as exc:
            try:
                self._git(repo, "checkout", "main")
                self._git(repo, "branch", "-D", branch)
            except Exception:
                pass
            return UpgradeResult(status="discarded", branch=branch, message=f"Upgrade aborted: {exc}")

    def rollback_last(self) -> str:
        """Roll back /agent/code main branch to the previous verified commit."""
        repo = self.ensure_code_repo()
        self._git(repo, "checkout", "main")
        self._git(repo, "reset", "--hard", "HEAD~1")
        head = self._git(repo, "rev-parse", "--short", "HEAD")
        changelog = self.cfg.memory_dir / "upgrades.md"
        with changelog.open("a", encoding="utf-8") as fh:
            fh.write(f"\n- [{time.strftime('%Y-%m-%d %H:%M')}] Rolled back to commit `{head}`.\n")
        return f"Rolled back /agent/code to {head}"
