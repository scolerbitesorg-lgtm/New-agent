"""Comprehensive Phase P0 tests: DirtyJson, KeyPool/Race, DeterministicPipeline, Steering, Critic Gate, Parallel Subagents, GoalQueue."""

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "core"))

from aro_core.agent import AROAgent
from aro_core.config import AROConfig
from aro_core.dirty_json import parse_agent_json
from aro_core.pipeline import DeterministicPipeline, PipelineStage, run_parallel_tasks
from aro_core.retry_utils import KeyBudgetPool, reset_delay_from_message
from aro_core.router import ModelRouter


class _CriticAndSteeringRouter:
    """Tests: (1) plan-only finish rejected by critic gate, (2) mid-task steering injected, (3) deliverable written & verified."""

    def __init__(self, out_dir: Path, agent_ref: list) -> None:
        self.out_dir = out_dir
        self.agent_ref = agent_ref
        self.step = 0

    def status(self):
        return []

    def chat(self, messages, tier="fast", temperature=0.2, max_tokens=2000, model_override=None):
        self.step += 1
        target = str(self.out_dir / "note.txt")
        if self.step == 1:
            # Intentionally try plan-only finish on a creation task -> Critic gate must reject!
            return {
                "provider": "mock",
                "model": "m1",
                "content": json.dumps(
                    {
                        "thought": "Trying to finish with plan only",
                        "plan": ["Create note.txt"],
                        "action": "finish",
                        "summary": "Plan ready",
                        "proof": {"files": []},
                    }
                ),
            }
        if self.step == 2:
            # Push mid-task steering before step 3
            self.agent_ref[0].steer(self.agent_ref[1], "Add Hinglish greeting: Namaste")
            return {
                "provider": "mock",
                "model": "m1",
                "content": json.dumps(
                    {
                        "thought": "Critic rejected plan-only; creating real file now",
                        "action": "tool",
                        "tool": "file_write",
                        "args": {"path": target, "content": "Initial draft\n"},
                    }
                ),
            }
        if self.step == 3:
            joined = "\n".join(m["content"] for m in messages)
            assert "Namaste" in joined, "Mid-task steering message was not injected!"
            return {
                "provider": "mock",
                "model": "m1",
                "content": json.dumps(
                    {
                        "thought": "Applying mid-task steering to update note.txt",
                        "action": "tool",
                        "tool": "file_write",
                        "args": {"path": target, "content": "Namaste! ARO deliverable ready.\n"},
                    }
                ),
            }
        # Return noisy single-quoted JSON with trailing comma to verify DirtyJson repair!
        dirty = """```json
        {
          // final output with comment & single quotes
          'thought': 'Done after steering and deliverable check',
          'action': 'finish',
          'summary': 'Namaste! File ban gayi hai.',
          'proof': {'files': ['%s'], 'checks': ['verified']},
        }
        ```""" % target.replace("\\", "\\\\")
        return {"provider": "mock", "model": "m1", "content": dirty}


class _ParallelSubagentRouter:
    def status(self):
        return []

    def chat(self, messages, tier="fast", temperature=0.2, max_tokens=2000, model_override=None):
        user_msg = messages[-1]["content"]
        first_user = messages[1]["content"] if len(messages) > 1 else user_msg
        if "[researcher]" in first_user or "[coder]" in first_user:
            time.sleep(0.15)
            return {
                "provider": "mock",
                "model": "sub",
                "content": json.dumps(
                    {
                        "thought": "sub done",
                        "action": "finish",
                        "summary": f"Sub completed task on 2026-12-19 with verified result 100%. Source: https://example.org/sub",
                        "proof": {"sources": ["https://example.org/sub"]},
                    }
                ),
            }
        if "Tool 'spawn_subagents_parallel' succeeded" in user_msg:
            return {
                "provider": "mock",
                "model": "main",
                "content": json.dumps(
                    {
                        "thought": "aggregated",
                        "action": "finish",
                        "summary": "Both workers completed in parallel on 2026-12-19 with 2 verified outputs. Source: https://example.org/pricing",
                        "proof": {"sources": ["https://example.org/pricing"]},
                    }
                ),
            }
        return {
            "provider": "mock",
            "model": "main",
            "content": json.dumps(
                {
                    "thought": "Run two subagents in parallel",
                    "action": "tool",
                    "tool": "spawn_subagents_parallel",
                    "args": {
                        "tasks": [
                            {"role": "researcher", "goal": "Find pricing facts"},
                            {"role": "coder", "goal": "Draft parser helper"},
                        ]
                    },
                }
            ),
        }


class TestP0Core(unittest.TestCase):
    def test_dirty_json_repair(self) -> None:
        noisy = """Sure! Here is the response:
        ```json
        {{
          // comment
          'thought': 'working',
          'action': 'tool',
          'tool': 'shell',
          'args': {'command': 'echo ok',},
        }}
        ```"""
        parsed = parse_agent_json(noisy)
        self.assertEqual(parsed["action"], "tool")
        self.assertEqual(parsed["args"]["command"], "echo ok")

    def test_hermes_retry_patterns_and_key_pool_rotation(self) -> None:
        self.assertEqual(reset_delay_from_message("quotaResetDelay: 250ms"), 0.25)
        self.assertAlmostEqual(reset_delay_from_message("Please try again in 2m30s") or 0, 150.0, places=1)

        pool = KeyBudgetPool(default_rpm=2)
        avail = pool.available_keys("groq-fast", "key_a, key_b")
        self.assertEqual(len(avail), 2)
        pool.record_failure(avail[0][0], "retry after 30s")
        avail2 = pool.available_keys("groq-fast", "key_a, key_b")
        self.assertEqual(len(avail2), 1)
        self.assertEqual(avail2[0][1], "key_b")

    def test_multi_key_race_first_valid_wins(self) -> None:
        with patch.dict(os.environ, {"GROQ_API_KEY": "k1,k2", "GEMINI_API_KEY": ""}, clear=False):
            router = ModelRouter()

            def _mock_compat(ep, api_key, *_args, **_kwargs):
                if api_key == "k1":
                    time.sleep(0.25)
                    return ("slow", [])
                return ('{"winner": "k2"}', [])

            with patch.object(router, "_call_openai_compat", side_effect=_mock_compat):
                res = router.race_chat(
                    [{"role": "user", "content": "hi"}],
                    tier="fast",
                    validator=lambda txt: "winner" in txt,
                )
                self.assertIn("k2", res["content"])

    def test_deterministic_pipeline_and_parallel_tasks(self) -> None:
        pipe = DeterministicPipeline(
            [
                PipelineStage("fetch", lambda _c: [1, 2, 3], verify=lambda x: len(x) == 3),
                PipelineStage("sum", lambda c: sum(c["fetch"]), verify=lambda x: x == 6),
            ]
        )
        out = pipe.run()
        self.assertTrue(out.ok)
        self.assertEqual(out.outputs["sum"], 6)

        import threading
        barrier = threading.Barrier(3, timeout=2.0)

        def _worker(val: str) -> str:
            barrier.wait()  # Proves all 3 workers genuinely execute concurrently
            time.sleep(0.10)
            return val

        t0 = time.monotonic()
        par = run_parallel_tasks(
            [
                ("a", lambda: _worker("A")),
                ("b", lambda: _worker("B")),
                ("c", lambda: _worker("C")),
            ],
            max_workers=3,
        )
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 2.5)
        self.assertEqual(par["b"]["result"], "B")

    def test_critic_gate_steering_and_parallel_subagents(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)
            holder = [None, "task-p0-steer"]
            router = _CriticAndSteeringRouter(cfg.artifacts_dir, holder)
            agent = AROAgent(cfg, router=router)
            holder[0] = agent
            try:
                res = agent.run_task("Create note.txt in Hinglish", task_id="task-p0-steer")
                self.assertEqual(res.status, "done")
                content = (cfg.artifacts_dir / "note.txt").read_text(encoding="utf-8")
                self.assertIn("Namaste", content)

                # Test GoalQueue
                q_item = agent.goal_queue.add("Verify proactive queue", priority=1)
                self.assertEqual(len(agent.goal_queue.list_all()), 1)
                popped = agent.goal_queue.pop_next()
                self.assertEqual(popped["id"], q_item["id"])
            finally:
                agent.close()

        with tempfile.TemporaryDirectory() as tmp2:
            cfg2 = AROConfig.load(tmp2)
            agent2 = AROAgent(cfg2, router=_ParallelSubagentRouter())
            try:
                t0 = time.monotonic()
                res2 = agent2.run_task("Run research and coding together")
                self.assertEqual(res2.status, "done")
                self.assertLess(time.monotonic() - t0, 3.0)
            finally:
                agent2.close()


if __name__ == "__main__":
    unittest.main()
