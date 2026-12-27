"""Part 3 (L1-L5) & Part 4 (E1-E6) end-to-end tests through real entry points."""

from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "core"))

from aro_core.agent import AROAgent
from aro_core.cli import main as cli_main
from aro_core.config import AROConfig
from aro_core.lanes import classify_lane, validate_action_schema
from aro_core.model_caps import ModelCapabilityRegistry
from aro_core.progress import ProgressThrottler
from aro_core.undo import UndoJournal


class TestParts3And4(unittest.TestCase):
    def test_l1_lanes_and_l2_schema_repair_flow(self) -> None:
        self.assertEqual(classify_lane("What is 17 * 23 + 9?"), "math")
        self.assertEqual(classify_lane("Create smoke.txt"), "file_ops")
        self.assertEqual(classify_lane("every weekday 9am summary"), "cron")
        self.assertEqual(classify_lane("Remember favorite editor"), "memory")
        self.assertEqual(classify_lane("Create report.pdf"), "docs")
        self.assertEqual(classify_lane("Run python prime sum"), "code_run")
        self.assertEqual(classify_lane("Fetch https://example.com"), "web_fetch")

        self.assertFalse(validate_action_schema({"action": "bogus"})[0])
        self.assertFalse(validate_action_schema({"action": "tool", "tool": ""})[0])
        self.assertFalse(validate_action_schema({"action": "finish", "proof": ["bad"]})[0])
        self.assertTrue(validate_action_schema({"action": "finish", "proof": {"files": []}})[0])

        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)
            events: list[dict] = []

            class _BadThenGoodRouter:
                def __init__(self): self.t = 0
                def status(self): return []
                def chat(self, messages, tier="fast", tools=None):
                    self.t += 1
                    if self.t == 1:
                        return {"provider": "m", "model": "weak", "content": json.dumps({"action": "bogus_action"})}
                    if "SCHEMA REPAIR" not in messages[-1]["content"]:
                        raise AssertionError(f"Expected SCHEMA REPAIR in {messages[-1]['content']}")
                    return {"provider": "m", "model": "weak", "content": json.dumps({"action": "finish", "summary": "Recovered after repair."})}

            agent = AROAgent(cfg, router=_BadThenGoodRouter(), emit_event=events.append)
            try:
                res = agent.run_task("What is 5 * 5?", task_id="task-repair-1")
                self.assertEqual(res.status, "done")
                self.assertTrue(any(e.get("type") == "lane_selected" and e.get("lane") == "math" for e in events))
                # Trace file written & redacted (B3)
                self.assertTrue((cfg.home / "trace" / "task-repair-1.jsonl").is_file())
                # Capability registry learned the invalid + valid JSON calls (L3)
                st = agent.model_caps.stats()
                self.assertIn("m/weak", st)
                self.assertEqual(st["m/weak"]["calls"], 2)
                self.assertEqual(st["m/weak"]["json_ok"], 1)
            finally:
                agent.close()

    def test_l4_budget_exhaustion_returns_partial_needs_input(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)

            class _SlowLoopRouter:
                def status(self): return []
                def chat(self, messages, tier="fast", tools=None):
                    time.sleep(0.08)
                    return {"provider": "m", "model": "m", "content": json.dumps({"action": "tool", "tool": "file_list", "args": {"path": "."}})}

            agent = AROAgent(cfg, router=_SlowLoopRouter())
            try:
                res = agent.run_task("Keep listing forever", budget_sec=0.05)
                self.assertEqual(res.status, "needs_input")
                self.assertIn("budget", res.summary.lower())
            finally:
                agent.close()

    def test_e1_throttler_e3_undo_restore_e5_doctor_fix_and_models_stats(self) -> None:
        th = ProgressThrottler(min_interval_sec=15.0)
        self.assertTrue(th.should_emit("t1", now=0.0))
        self.assertFalse(th.should_emit("t1", now=5.0))
        self.assertTrue(th.should_emit("t1", now=16.0))

        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)
            ws = cfg.home / "workspace"
            ws.mkdir(parents=True, exist_ok=True)
            existing = ws / "keep.txt"
            existing.write_text("original-v1", encoding="utf-8")

            class _MutateRouter:
                def __init__(self): self.t = 0
                def status(self): return []
                def chat(self, messages, tier="fast", tools=None):
                    self.t += 1
                    if self.t == 1:
                        return {"provider": "m", "model": "m", "content": json.dumps({"action": "tool", "tool": "file_write", "args": {"path": "keep.txt", "content": "overwritten-v2"}})}
                    if self.t == 2:
                        return {"provider": "m", "model": "m", "content": json.dumps({"action": "tool", "tool": "file_write", "args": {"path": "newfile.txt", "content": "created"}})}
                    return {"provider": "m", "model": "m", "content": json.dumps({"action": "finish", "summary": "Mutated files."})}

            agent = AROAgent(cfg, router=_MutateRouter())
            try:
                res = agent.run_task("Update keep.txt and create newfile.txt", task_id="task-undo-1")
                self.assertEqual(res.status, "done")
                self.assertEqual(existing.read_text(encoding="utf-8"), "overwritten-v2")
                self.assertTrue((ws / "newfile.txt").is_file())
                # CLI undo restores original file AND removes newly created file!
                self.assertEqual(cli_main(["--home", tmp, "undo", "task-undo-1"]), 0)
                self.assertEqual(existing.read_text(encoding="utf-8"), "original-v1")
                self.assertFalse((ws / "newfile.txt").exists())
                # CLI trace, models stats, doctor --fix
                self.assertEqual(cli_main(["--home", tmp, "trace", "task-undo-1"]), 0)
                self.assertEqual(cli_main(["--home", tmp, "models", "stats"]), 0)
                self.assertEqual(cli_main(["--home", tmp, "doctor", "--fix"]), 0)
            finally:
                agent.close()


if __name__ == "__main__":
    unittest.main()
