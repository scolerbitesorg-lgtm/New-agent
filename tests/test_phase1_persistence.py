"""Phase 1 Persistence Engine tests: (a) 4 fails then 5th succeeds, (b) repeat refused,
(c) captcha hard-stop without bypass, (d) zero-progress escalation, (e) L6 one-question report + queue continues,
(f) StrategyLedger survives kill -9 + resume.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "core"))

from aro_core.agent import AROAgent
from aro_core.config import AROConfig
from aro_core.strategy import StrategyLedger, args_signature, classify_error, jittered_strategy_backoff


class TestPhase1Persistence(unittest.TestCase):
    def test_a_four_strategies_fail_fifth_succeeds_no_repeat(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)
            ok_file = cfg.artifacts_dir / "winner.txt"

            class _FiveStepRouter:
                def __init__(self) -> None:
                    self.turn = 0

                def status(self):
                    return []

                def chat(self, messages, tier="fast", tools=None):
                    self.turn += 1
                    steps = [
                        {"action": "tool", "tool": "file_read", "args": {"path": str(cfg.artifacts_dir / "missing_1.txt")}},
                        {"action": "tool", "tool": "file_read", "args": {"path": str(cfg.artifacts_dir / "missing_2.txt")}},
                        {"action": "tool", "tool": "file_read", "args": {"path": str(cfg.artifacts_dir / "missing_3.txt")}},
                        {"action": "tool", "tool": "file_read", "args": {"path": str(cfg.artifacts_dir / "missing_4.txt")}},
                        {"action": "tool", "tool": "file_write", "args": {"path": str(ok_file), "content": "5th strategy won\n"}},
                        {"action": "finish", "summary": "Succeeded on 5th strategy", "proof": {"files": [str(ok_file)]}},
                    ]
                    return {"provider": "mock", "model": "m", "content": json.dumps(steps[self.turn - 1])}

            agent = AROAgent(cfg, router=_FiveStepRouter())
            try:
                res = agent.run_task("Try 5 strategies until winner.txt exists")
                self.assertEqual(res.status, "done")
                self.assertTrue(ok_file.is_file())
                ledger = agent.last_ledger
                assert ledger is not None
                sigs = [(e.tool, e.args_signature) for e in ledger.entries]
                self.assertEqual(len(sigs), len(set(sigs)), "No strategy should be repeated")
                self.assertEqual(sum(1 for e in ledger.entries if e.outcome == "fail"), 4)
            finally:
                agent.close()

    def test_b_repeated_identical_failing_call_refused_by_ledger(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)
            ok_file = cfg.artifacts_dir / "alt.txt"
            events = []

            class _RepeatRouter:
                def __init__(self) -> None:
                    self.turn = 0

                def status(self):
                    return []

                def chat(self, messages, tier="fast", tools=None):
                    self.turn += 1
                    bad = {"action": "tool", "tool": "file_read", "args": {"path": str(cfg.artifacts_dir / "nope.txt")}}
                    if self.turn in (1, 2):
                        return {"provider": "mock", "model": "m", "content": json.dumps(bad)}
                    if self.turn == 3:
                        self.saw_refusal = any("STRATEGY LEDGER REFUSED REPEAT" in m["content"] for m in messages)
                        return {"provider": "mock", "model": "m", "content": json.dumps({"action": "tool", "tool": "file_write", "args": {"path": str(ok_file), "content": "alt ok"}})}
                    return {"provider": "mock", "model": "m", "content": json.dumps({"action": "finish", "summary": "Switched after refusal", "proof": {"files": [str(ok_file)]}})}

            router = _RepeatRouter()
            agent = AROAgent(cfg, router=router, emit_event=events.append)
            try:
                res = agent.run_task("Read nope or recover cleanly")
                self.assertEqual(res.status, "done")
                self.assertTrue(router.saw_refusal)
                self.assertTrue(any(e["type"] == "strategy_repeat_refused" for e in events))
            finally:
                agent.close()

    def test_c_captcha_pauses_without_bypass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)

            class _CaptchaRouter:
                def __init__(self) -> None:
                    self.turn = 0

                def status(self):
                    return []

                def chat(self, messages, tier="fast", tools=None):
                    self.turn += 1
                    return {"provider": "mock", "model": "m", "content": json.dumps({"action": "tool", "tool": "unknown_captcha_tool", "args": {}})}

            agent = AROAgent(cfg, router=_CaptchaRouter())
            # Force tool failure returning captcha text
            from unittest.mock import patch
            with patch("aro_core.agent.ToolExecutor.execute", return_value={"ok": False, "output": "", "error": "Cloudflare Turnstile captcha challenge detected"}):
                try:
                    res = agent.run_task("Open protected portal")
                    self.assertEqual(res.status, "needs_input")
                    self.assertIn("captcha", res.summary.lower())
                    self.assertEqual(res.steps_taken, 1, "Must pause immediately without retrying/bypassing captcha")
                finally:
                    agent.close()

    def test_d_zero_progress_escalates_and_backoff_jitter(self) -> None:
        ledger = StrategyLedger("t-zero")
        self.assertEqual(ledger.current_level(), "L1_retry_backoff")
        for i in range(3):
            ledger.record("web_fetch", {"url": f"https://dead-{i}.test"}, "fail", error_msg="HTTP 403 forbidden")
        self.assertEqual(ledger.current_level(), "L2_alternative_tool")
        for i in range(3, 6):
            ledger.record("web_fetch", {"url": f"https://dead-{i}.test"}, "fail", error_msg="timed out")
        self.assertEqual(ledger.current_level(), "L3_alternative_plan")
        delay = jittered_strategy_backoff(2)
        self.assertGreater(delay, 0.0)
        self.assertEqual(classify_error("No module named foo"), "dependency_missing")
        self.assertEqual(classify_error("element not found: #btn"), "element_not_found")
        self.assertEqual(classify_error("Traceback: KeyError"), "tool_bug")

    def test_e_l6_report_and_queue_continues(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)
            cfg_done = cfg.artifacts_dir / "q2.txt"

            class _QueueRouter:
                def __init__(self) -> None:
                    self.turn = 0

                def status(self):
                    return []

                def chat(self, messages, tier="fast", tools=None):
                    goal_text = " ".join(m["content"] for m in messages if "Owner Goal:" in m["content"])
                    if "BLOCKED_GOAL" in goal_text:
                        return {"provider": "mock", "model": "m", "content": json.dumps({"action": "tool", "tool": "blocked_t", "args": {}})}
                    if not cfg_done.exists():
                        return {"provider": "mock", "model": "m", "content": json.dumps({"action": "tool", "tool": "file_write", "args": {"path": str(cfg_done), "content": "queued ok"}})}
                    return {"provider": "mock", "model": "m", "content": json.dumps({"action": "finish", "summary": "Second queued goal completed", "proof": {"files": [str(cfg_done)]}})}

            agent = AROAgent(cfg, router=_QueueRouter())
            agent.goal_queue.add("BLOCKED_GOAL requiring login", priority=1)
            agent.goal_queue.add("SECOND_GOAL create q2.txt", priority=2)
            from unittest.mock import patch
            real_exec = __import__("aro_core.tools", fromlist=["ToolExecutor"]).ToolExecutor.execute

            def _exec_dispatch(self_exec, name, args):
                if name == "blocked_t":
                    return {"ok": False, "output": "", "error": "401 login required"}
                return real_exec(self_exec, name, args)

            with patch("aro_core.agent.ToolExecutor.execute", _exec_dispatch):
                try:
                    results = agent.run_proactive_backlog()
                    self.assertEqual(len(results), 2)
                    self.assertEqual(results[0].status, "needs_input")
                    self.assertIn("Question for you:", results[0].summary)
                    self.assertEqual(results[1].status, "done")
                    self.assertTrue(cfg_done.is_file())
                finally:
                    agent.close()

    def test_f_ledger_survives_kill9_and_resume(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "aro_home"
            env = dict(os.environ, ARO_HOME=str(home), PYTHONPATH=str(Path(__file__).resolve().parent.parent / "core"))
            worker = f"""
import json, time
from aro_core.config import AROConfig
from aro_core.memory import MemoryStore
from aro_core.strategy import StrategyLedger

cfg = AROConfig.load({str(home)!r})
mem = MemoryStore(cfg)
tid = "task-ledger-kill9"
ledger = StrategyLedger(tid)
ledger.record("web_fetch", {{"url": "https://blocked.test"}}, "fail", error_msg="HTTP 403 forbidden")
mem.upsert_task(tid, "Survive kill9 with ledger", "running", plan=["S1", "S2"], current_step=1)
ckpt = cfg.tasks_dir / tid / "checkpoint.json"
ckpt.parent.mkdir(parents=True, exist_ok=True)
ckpt.write_text(json.dumps({{
    "task_id": tid, "goal": "Survive kill9 with ledger", "status": "running", "step": 1,
    "plan": ["S1", "S2"], "strategy_ledger": ledger.to_dict(),
    "messages": [{{"role": "system", "content": "SYS"}}, {{"role": "user", "content": "Owner Goal: Survive kill9 with ledger"}}],
}}))
print("READY", flush=True)
time.sleep(30)
"""
            proc = subprocess.Popen([sys.executable, "-c", worker], stdout=subprocess.PIPE, text=True, env=env)
            try:
                assert proc.stdout is not None
                self.assertEqual(proc.stdout.readline().strip(), "READY")
                os.kill(proc.pid, signal.SIGKILL)
            finally:
                if proc.poll() is None:
                    os.kill(proc.pid, signal.SIGKILL)
                proc.wait(timeout=5)
                if proc.stdout is not None:
                    proc.stdout.close()

            class _ResumeLedgerRouter:
                def __init__(self) -> None:
                    self.turn = 0

                def status(self):
                    return []

                def chat(self, messages, tier="fast", tools=None):
                    self.turn += 1
                    if self.turn == 1:
                        # Try repeating the exact approach that failed before kill -9
                        return {"provider": "mock", "model": "m", "content": json.dumps({"action": "tool", "tool": "web_fetch", "args": {"url": "https://blocked.test"}})}
                    self.saw_refusal = any("STRATEGY LEDGER REFUSED REPEAT" in m["content"] for m in messages)
                    return {"provider": "mock", "model": "m", "content": json.dumps({"action": "finish", "summary": "Resumed cleanly with ledger intact"})}

            cfg = AROConfig.load(str(home))
            rtr = _ResumeLedgerRouter()
            agent = AROAgent(cfg, router=rtr)
            try:
                res = agent.resume_interrupted_tasks()
                self.assertEqual(len(res), 1)
                self.assertEqual(res[0].status, "done")
                self.assertTrue(rtr.saw_refusal)
            finally:
                agent.close()


if __name__ == "__main__":
    unittest.main()
