"""Tests for system monitor (self-checks, log rotation) and SelfUpgrader git workflow."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "core"))

from aro_core.config import AROConfig
from aro_core.memory import MemoryStore
from aro_core.monitor import rotate_large_logs, run_self_check
from aro_core.upgrader import SelfUpgrader


class TestMonitorAndUpgrader(unittest.TestCase):
    def test_monitor_health_and_log_rotation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)
            big_log = cfg.logs_dir / "aro-events.jsonl"
            big_log.write_text("x" * 2048, encoding="utf-8")
            rotated = rotate_large_logs(cfg.logs_dir, max_bytes=1024, keep=2)
            self.assertEqual(len(rotated), 1)
            self.assertFalse(big_log.exists())

            health = run_self_check(cfg, auto_remediate=True)
            self.assertGreater(health.disk_free_gb, 0)

    def test_upgrader_audit_sandbox_and_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)
            mem = MemoryStore(cfg)
            try:
                mem.log_failure("t1", "step-2", "browser_click", "Timeout waiting for selector #login")
                upgrader = SelfUpgrader(cfg, mem)
                repo = upgrader.ensure_code_repo()

                # Write a lightweight passing test inside the sandbox repo
                tests_dir = repo / "tests"
                for existing in tests_dir.glob("test_*.py"):
                    existing.unlink()
                (tests_dir / "test_smoke.py").write_text(
                    "import unittest\nclass Smoke(unittest.TestCase):\n    def test_ok(self): self.assertTrue(True)\n",
                    encoding="utf-8",
                )
                upgrader._git(repo, "add", "-A")
                upgrader._git(repo, "commit", "-m", "Add smoke test")

                res = upgrader.run_idle_cycle()
                self.assertEqual(res.status, "upgraded")
                self.assertIn("Verified", (cfg.memory_dir / "upgrades.md").read_text(encoding="utf-8"))

                msg = upgrader.rollback_last()
                self.assertIn("Rolled back", msg)
            finally:
                mem.close()


if __name__ == "__main__":
    unittest.main()
