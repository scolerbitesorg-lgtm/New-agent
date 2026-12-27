"""R1, R3, R4, R5, R8: Scripted replays of every live QA failure (<20s each, deterministic)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "core"))

from aro_core.agent import AROAgent, ApprovalBroker, normalize_proof
from aro_core.browser import BrowserPool
from aro_core.config import AROConfig
from aro_core.memory import MemoryStore
from aro_core.skills import SkillRegistry
from aro_core.tools import ToolContext, ToolExecutor
from aro_core.vault import SecretRedactor, SecretVault


class TestQAReplays(unittest.TestCase):
    def test_r1_approval_never_hangs_without_approver(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"ARO_APPROVER_CONNECTED": "0"}, clear=False):
            cfg = AROConfig.load(tmp)
            broker = ApprovalBroker(has_approver_fn=lambda: False)
            t0 = time.monotonic()
            ok = broker.request(lambda _e: None, "t-1", "shell", {"command": "rm -rf foo"}, "delete")
            self.assertFalse(ok)
            self.assertLess(time.monotonic() - t0, 1.0)

            class _OnlyApproveRouter:
                def status(self): return []
                def chat(self, messages, tier="fast", tools=None):
                    if "no approver" in messages[-1]["content"].lower() or "needs owner approval" in messages[-1]["content"].lower():
                        return {"provider": "m", "model": "m", "content": json.dumps({"action": "needs_input", "summary": "Needs owner approval to delete."})}
                    return {"provider": "m", "model": "m", "content": json.dumps({"action": "tool", "tool": "shell", "args": {"command": "rm -rf victim"}})}

            agent = AROAgent(cfg, router=_OnlyApproveRouter())
            agent.approvals = broker
            try:
                t1 = time.monotonic()
                res = agent.run_task("Delete victim dir")
                self.assertEqual(res.status, "needs_input")
                self.assertLess(time.monotonic() - t1, 10.0)
            finally:
                agent.close()

    def test_r3_relative_and_workspace_paths_work_and_escapes_denied(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)
            mem = MemoryStore(cfg)
            vault = SecretVault(cfg.vault_dir)
            ex = ToolExecutor(ToolContext(cfg, mem, SkillRegistry(cfg), vault, SecretRedactor(vault), BrowserPool(cfg)))
            try:
                # Relative, workspace/, and /workspace/ ALL work!
                self.assertTrue(ex.execute("file_write", {"path": "smoke.txt", "content": "ok-rel"})["ok"])
                self.assertIn("ok-rel", ex.execute("file_read", {"path": "workspace/smoke.txt"})["output"])
                self.assertIn("ok-rel", ex.execute("file_read", {"path": "/workspace/smoke.txt"})["output"])
                # PDF + CSV with relative paths also work
                self.assertTrue(ex.execute("csv_write", {"path": "data.csv", "headers": ["a"], "rows": [["1"]]})["ok"])
                self.assertTrue(ex.execute("pdf_write", {"path": "doc.pdf", "title": "T", "lines": ["Line 1"]})["ok"])
                self.assertTrue(ex.execute("doc_extract", {"path": "doc.pdf"})["ok"])
                # Escapes still denied with clear workspace guidance
                esc = ex.execute("file_read", {"path": "../.env"})
                self.assertFalse(esc["ok"])
                self.assertIn("relative paths", esc["error"].lower())
            finally:
                mem.close()

    def test_r4_normalize_proof_fuzz_12_plus_shapes(self) -> None:
        shapes = [
            None, [], ["a.txt"], "proof.txt", 42, 3.14, True, False,
            {"files": "one.txt", "checks": None},
            {"files": [1, None, "", "ok.txt"], "screenshots": 99},
            {"sources": {"bad": "nested"}},
            [{"nested": [1, 2]}],
            {},
        ]
        for s in shapes:
            norm = normalize_proof(s)
            self.assertIsInstance(norm, dict)
            self.assertIsInstance(norm["files"], list)
            self.assertIsInstance(norm["screenshots"], list)
            self.assertIsInstance(norm["checks"], list)

    def test_r8_scripted_qa_failure_replays_under_20s(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)

            # Replay 1: prime sum + relative file write/readback
            class _FilePrimeRouter:
                def __init__(self): self.t = 0
                def status(self): return []
                def chat(self, messages, tier="fast", tools=None):
                    self.t += 1
                    if self.t == 1:
                        return {"provider": "m", "model": "m", "content": json.dumps({"action": "tool", "tool": "code_run", "args": {"language": "python", "code": "print(sum(n for n in range(2,100) if all(n%d for d in range(2,n))))"}})}
                    if self.t == 2:
                        return {"provider": "m", "model": "m", "content": json.dumps({"action": "tool", "tool": "file_write", "args": {"path": "smoke.txt", "content": "1060"}})}
                    if self.t == 3:
                        return {"provider": "m", "model": "m", "content": json.dumps({"action": "tool", "tool": "file_read", "args": {"path": "workspace/smoke.txt"}})}
                    return {"provider": "m", "model": "m", "content": json.dumps({"action": "finish", "summary": "Sum is 1060, verified in smoke.txt.", "proof": {"files": ["smoke.txt"]}})}

            # Replay 2: UI HTML with one empty reply recovered cleanly
            class _EmptyThenHtmlRouter:
                def __init__(self): self.t = 0
                def status(self): return []
                def chat(self, messages, tier="fast", tools=None):
                    self.t += 1
                    if self.t == 1:
                        return {"provider": "m", "model": "m", "content": ""}
                    if self.t == 2:
                        return {"provider": "m", "model": "m", "content": json.dumps({"action": "tool", "tool": "file_write", "args": {"path": "counter.html", "content": "<!doctype html><title>Counter</title><h1>0</h1>"}})}
                    return {"provider": "m", "model": "m", "content": json.dumps({"action": "finish", "summary": "Created counter.html.", "proof": {"files": ["counter.html"]}})}

            # Replay 3: petrol price -> stops cleanly after 3 stale searches (R5)
            class _StaleSearchRouter:
                def __init__(self):
                    self.t = 0
                    self.queries = [
                        "jaipur petrol price indian oil",
                        "rajasthan fuel rate official bulletin",
                        "motor spirit retail tariff pink city",
                    ]
                def status(self): return []
                def chat(self, messages, tier="fast", tools=None):
                    self.t += 1
                    if self.t <= 3:
                        return {"provider": "m", "model": "m", "content": json.dumps({"action": "tool", "tool": "web_search", "args": {"query": self.queries[self.t - 1]}})}
                    joined = "\n".join(m["content"] for m in messages)
                    if "RESEARCH STOP RULE" not in joined:
                        raise AssertionError(f"Expected RESEARCH STOP RULE in messages, got: {joined[-300:]}")
                    return {"provider": "m", "model": "m", "content": json.dumps({"action": "finish", "summary": "No reliable live source found after 3 searches."})}

            # Replay 4: screenshot with no browser -> clear result fast
            class _NoBrowserRouter:
                def __init__(self): self.t = 0
                def status(self): return []
                def chat(self, messages, tier="fast", tools=None):
                    self.t += 1
                    if self.t == 1:
                        return {"provider": "m", "model": "m", "content": json.dumps({"action": "tool", "tool": "browser_screenshot", "args": {"name": "s1"}})}
                    return {"provider": "m", "model": "m", "content": json.dumps({"action": "finish", "summary": "Browser unavailable on this host."})}

            # Replay 5: dead site -> fast fail
            class _DeadSiteRouter:
                def __init__(self): self.t = 0
                def status(self): return []
                def chat(self, messages, tier="fast", tools=None):
                    self.t += 1
                    if self.t == 1:
                        return {"provider": "m", "model": "m", "content": json.dumps({"action": "tool", "tool": "web_fetch", "args": {"url": "http://127.0.0.1:1/dead"}})}
                    return {"provider": "m", "model": "m", "content": json.dumps({"action": "finish", "summary": "Site unreachable (connection refused)."})}

            for label, router_cls, goal in (
                ("prime+file", _FilePrimeRouter, "Compute prime sum and save smoke.txt"),
                ("ui+empty", _EmptyThenHtmlRouter, "Create HTML counter app"),
                ("no-browser", _NoBrowserRouter, "Take a browser screenshot"),
                ("dead-site", _DeadSiteRouter, "Open http://127.0.0.1:1/dead"),
            ):
                t0 = time.monotonic()
                agent = AROAgent(cfg, router=router_cls())
                try:
                    res = agent.run_task(goal)
                    self.assertEqual(res.status, "done", f"{label} failed: {res}")
                    self.assertLess(time.monotonic() - t0, 20.0, f"{label} too slow")
                finally:
                    agent.close()

            with patch.object(ToolExecutor, "_tool_web_search", return_value="1. Spam https://spam-example.invalid/a"):
                t0 = time.monotonic()
                agent = AROAgent(cfg, router=_StaleSearchRouter())
                try:
                    res = agent.run_task("What is Jaipur petrol price today?")
                    self.assertEqual(res.status, "done")
                    self.assertLess(time.monotonic() - t0, 20.0)
                finally:
                    agent.close()


if __name__ == "__main__":
    unittest.main()
