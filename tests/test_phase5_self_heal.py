"""Phase 5 Self-Healing tests: failure diagnosis, branch patch + diff + approval gate,
selective HealthWatchdog component restart + checkpoint resume, and opt-in idle loop.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "core"))

from aro_core.config import AROConfig
from aro_core.memory import MemoryStore
from aro_core.self_heal import HealthWatchdog, diagnose_failures, propose_heal_patch, run_idle_improvement_cycle
from aro_core.upgrader import SelfUpgrader


class TestPhase5SelfHeal(unittest.TestCase):
    def test_diagnose_and_branch_patch_holds_for_approval(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)
            mem = MemoryStore(cfg)
            try:
                mem.log_failure("t1", "s1", "web_fetch", "HTTP 403 forbidden")
                mem.log_failure("t2", "s2", "web_fetch", "HTTP 403 forbidden")
                diag = diagnose_failures(mem)
                self.assertEqual(diag[0]["error_class"], "blocked_403")
                self.assertEqual(diag[0]["count"], 2)

                up = SelfUpgrader(cfg, mem)
                # Fast eval gate mock so test stays deterministic & snappy
                with patch.object(up, "run_eval_gate", return_value=(True, "ok")):
                    res = propose_heal_patch(
                        up,
                        "NOTES.md",
                        "# Healed\nFixed 403 fallback\n",
                        "Add 403 fallback note",
                        replay_fn=lambda _repo: True,
                    )
                self.assertTrue(res["ok"])
                self.assertEqual(res["status"], "awaiting_owner_approval")
                self.assertIn("+Fixed 403 fallback", res["diff"])
                # Never auto-merged into main
                self.assertFalse((cfg.code_dir / "NOTES.md").exists())
                # Replay failure must discard branch
                with patch.object(up, "run_eval_gate", return_value=(True, "ok")):
                    bad = propose_heal_patch(up, "BAD.md", "bad", "bad replay", replay_fn=lambda _r: False)
                self.assertFalse(bad["ok"])
                self.assertEqual(bad["status"], "discarded")
            finally:
                mem.close()

    def test_watchdog_restarts_only_broken_component_and_resumes(self) -> None:
        events: list[str] = []
        wd = HealthWatchdog(stale_after_sec=10.0)
        wd.register("core", lambda: events.append("restart_core"))
        wd.register("gateway", lambda: events.append("restart_gateway"))
        wd.register("browser_pool", lambda: events.append("restart_browser"))

        wd.heartbeat("core", ts=100.0)
        wd.heartbeat("gateway", ts=100.0)
        wd.heartbeat("browser_pool", ts=50.0)  # hung!

        out = wd.check_and_heal(now=105.0, resume_fn=lambda: "resumed-1")
        self.assertEqual(out["restarted"], ["browser_pool"])
        self.assertEqual(out["healthy"], ["core", "gateway"])
        self.assertEqual(out["resumed"], "resumed-1")
        self.assertEqual(events, ["restart_browser"])

    def test_idle_loop_is_opt_in_and_score_gated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)
            mem = MemoryStore(cfg)
            try:
                mem.log_failure("t1", "s1", "tool_x", "timeout error")
                self.assertEqual(run_idle_improvement_cycle(mem, enabled=False)["status"], "disabled")
                self.assertEqual(run_idle_improvement_cycle(mem, enabled=True, is_busy=True)["status"], "busy")
                r_no = run_idle_improvement_cycle(mem, enabled=True, baseline_score=0.8, research_fn=lambda _f: {"score": 0.7})
                self.assertEqual(r_no["status"], "discarded_no_improvement")
                r_yes = run_idle_improvement_cycle(mem, enabled=True, baseline_score=0.8, research_fn=lambda _f: {"score": 0.9})
                self.assertEqual(r_yes["status"], "candidate_ready_for_approval")
                self.assertTrue(r_yes["kept"])
            finally:
                mem.close()


if __name__ == "__main__":
    unittest.main()
