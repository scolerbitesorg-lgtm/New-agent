"""Phase P9 bulk realistic user-like test scenarios (Hinglish, concurrent tasks, dead site fallback, junk search, deliverables, memory)."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "core"))

from aro_core.agent import AROAgent
from aro_core.config import AROConfig
from aro_core.pipeline import run_parallel_tasks
from aro_core.tools import ToolContext, ToolExecutor


class _BulkHinglishFallbackRouter:
    """Simulates a realistic Hinglish user task hitting a dead site then switching approach."""

    def __init__(self, out_file: Path) -> None:
        self.out_file = out_file
        self.turn = 0

    def status(self):
        return []

    def chat(self, messages, tier="fast", temperature=0.2, max_tokens=2000):
        self.turn += 1
        if self.turn == 1:
            return {
                "provider": "mock",
                "model": "m1",
                "content": json.dumps(
                    {
                        "thought": "Pehle primary URL try karte hain",
                        "plan": ["Fetch site", "Fallback if down", "Save Hinglish summary", "Verify"],
                        "action": "tool",
                        "tool": "web_fetch",
                        "args": {"url": "http://127.0.0.1:9/unreachable-site"},
                    }
                ),
            }
        if self.turn == 2:
            # Verify no-abort: error was reported, switch to memory/local artifact creation
            assert "failed" in messages[-1]["content"].lower()
            return {
                "provider": "mock",
                "model": "m1",
                "content": json.dumps(
                    {
                        "thought": "Site band hai, doosra raasta apnate hue summary file aur memory save karte hain",
                        "action": "tool",
                        "tool": "file_write",
                        "args": {"path": str(self.out_file), "content": "Hinglish Report: Primary site down thi, fallback route complete.\n"},
                    }
                ),
            }
        if self.turn == 3:
            return {
                "provider": "mock",
                "model": "m1",
                "content": json.dumps(
                    {
                        "thought": "Memory block bhi update kar dete hain",
                        "action": "tool",
                        "tool": "memory_block_set",
                        "args": {"block": "site_notes", "content": "unreachable-site was down; used fallback"},
                    }
                ),
            }
        return {
            "provider": "mock",
            "model": "m1",
            "content": json.dumps(
                {
                    "thought": "Sab verify ho gaya",
                    "action": "finish",
                    "summary": f"Kaam poora ho gaya bhai — site band thi isliye fallback report {self.out_file} mein save aur verify kar di hai.",
                    "proof": {"files": [str(self.out_file)], "checks": ["Fallback triggered cleanly"]},
                    "lesson": ["Site band ho toh turant fallback lo", "Hinglish summary concise rakho", "Memory block update karo"],
                }
            ),
        }


class TestP9BulkRealistic(unittest.TestCase):
    def test_hinglish_dead_site_fallback_and_concurrent_tasks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)
            out_a = cfg.artifacts_dir / "hinglish_report.txt"
            agent = AROAgent(cfg, router=_BulkHinglishFallbackRouter(out_a))
            try:
                res = agent.run_task("Bhai ye site check karo aur Hinglish report file bnao")
                self.assertEqual(res.status, "done")
                self.assertIn("Kaam poora", res.summary)
                self.assertTrue(out_a.is_file())
                self.assertIn("unreachable-site", agent.memory.get_block("site_notes"))

                # Two independent tasks running concurrently
                par = run_parallel_tasks(
                    [
                        ("calc", lambda: sum(range(100))),
                        ("file_check", lambda: out_a.read_text(encoding="utf-8").strip()),
                    ],
                    max_workers=2,
                )
                self.assertEqual(par["calc"]["result"], 4950)
                self.assertIn("Hinglish Report", par["file_check"]["result"])
            finally:
                agent.close()

    def test_junk_search_resilience(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)
            agent = AROAgent(cfg)
            ctx = ToolContext(cfg, agent.memory, agent.skills, agent.vault, agent.redactor, agent.browsers)
            exec_ = ToolExecutor(ctx)
            try:
                with patch("urllib.request.urlopen") as mock_open:
                    mock_resp = mock_open.return_value.__enter__.return_value
                    mock_resp.read.return_value = b"<html><body>No results</body></html>"
                    res = exec_.execute("web_search", {"query": "zxqvbnm1234567890junkquery"})
                    self.assertTrue(res["ok"])
                    self.assertEqual(json.loads(res["output"]), [])
            finally:
                agent.close()


if __name__ == "__main__":
    unittest.main()
