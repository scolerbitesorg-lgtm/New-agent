"""Tests for ModelRouter failover and AROAgent end-to-end execution loop."""

import json
import os
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "core"))

from aro_core.agent import AROAgent
from aro_core.config import AROConfig
from aro_core.router import ModelRouter


class FakeRouter:
    """Deterministic multi-step LLM stub for testing tool execution, verification, and learning."""

    def __init__(self, work_dir: Path) -> None:
        self.work_dir = work_dir
        self.turn = 0

    def status(self):
        return []

    def chat(self, messages, tier="fast", temperature=0.2, max_tokens=1800):
        self.turn += 1
        target_file = str(self.work_dir / "hello.txt")
        if self.turn == 1:
            payload = {
                "thought": "Write hello.txt first",
                "plan": ["Write hello.txt", "Verify hello.txt", "Finish"],
                "tier": "fast",
                "action": "tool",
                "tool": "file_write",
                "args": {"path": target_file, "content": "ARO works!\n"},
            }
        elif self.turn == 2:
            payload = {
                "thought": "Verify written file by reading it back",
                "plan": ["Write hello.txt", "Verify hello.txt", "Finish"],
                "tier": "fast",
                "action": "tool",
                "tool": "file_read",
                "args": {"path": target_file},
            }
        else:
            payload = {
                "thought": "Verified file content matches",
                "action": "finish",
                "summary": f"Done: created and verified {target_file}",
                "proof": {"files": [target_file], "checks": ["file_read verified 'ARO works!'"]},
                "lesson": ["Always verify file writes with file_read", "Keep plans concise", "Save repeatable patterns"],
                "save_skill": {
                    "slug": "write-and-verify-file",
                    "description": "Write a file and verify its contents",
                    "instructions": "1. Call file_write\n2. Call file_read to verify",
                    "tags": ["files"],
                },
            }
        return {"provider": "mock", "model": "mock-1", "content": json.dumps(payload)}


class TestRouterAndAgent(unittest.TestCase):
    def test_model_router_rate_limit_failover(self) -> None:
        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake-gem", "GROQ_API_KEY": "fake-groq"}, clear=False):
            router = ModelRouter()

            def _fake_gemini(*_args, **_kwargs):
                raise urllib.error.HTTPError("https://example.com", 429, "Rate limit", {}, None)

            with (
                patch.object(router, "_call_gemini", side_effect=_fake_gemini),
                patch.object(router, "_call_openai_compat", return_value=('{"ok": true}', [])),
            ):
                res = router.chat([{"role": "user", "content": "hi"}], tier="fast")
                self.assertTrue(res["provider"].startswith("groq:"))
                self.assertEqual(res["content"], '{"ok": true}')
                st = {item["name"]: item for item in router.status()}
                self.assertGreater(st["gemini:gemini-2.5-flash"]["cooldown_sec"], 0)

    def test_agent_end_to_end_loop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)
            events = []
            agent = AROAgent(cfg, router=FakeRouter(cfg.artifacts_dir), emit_event=events.append)
            try:
                res = agent.run_task("Create hello.txt and verify it")
                self.assertEqual(res.status, "done")
                self.assertEqual(res.steps_taken, 3)
                self.assertTrue((cfg.artifacts_dir / "hello.txt").is_file())
                self.assertTrue((cfg.skills_dir / "write-and-verify-file" / "SKILL.md").is_file())
                self.assertTrue((cfg.tasks_dir / res.task_id / "checkpoint.json").is_file())
                self.assertTrue(any(e["type"] == "task_end" for e in events))
            finally:
                agent.close()


if __name__ == "__main__":
    unittest.main()
