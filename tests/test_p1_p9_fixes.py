"""P1-P9 reproduction & verification test suite (written BEFORE fixes).

All mock tests are LOCAL_TEST_GREEN only.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "core"))

from aro_core.agent import AROAgent
from aro_core.config import AROConfig
from aro_core.mcp import MCPHub, MCPServerSpec, sanitize_untrusted_result
from aro_core.memory import MemoryStore
from aro_core.plugins import PluginManager
from aro_core.repo_ingest import repo_ingest
from aro_core.research import classify_intent, filter_junk_results
from aro_core.safety import evaluate_tool_call
from aro_core.server import GatewayBridge
from aro_core.strategy import StrategyLedger
from aro_core.tools import TOOL_DESCRIPTIONS, ToolContext, ToolExecutor
from aro_core.browser import BrowserPool
from aro_core.skills import SkillRegistry
from aro_core.vault import SecretRedactor, SecretVault


class TestP1ToP9Fixes(unittest.TestCase):
    def test_p1_realtime_context_and_freshness_year(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)
            with patch.dict(os.environ, {"ARO_TZ": "Asia/Kolkata"}, clear=False):
                agent = AROAgent(cfg)
                try:
                    prompt = agent._build_system_prompt("hello")
                    self.assertIn("Asia/Kolkata", prompt.splitlines()[0] + prompt.splitlines()[1])
                    self.assertIn(time.strftime("%Y"), prompt[:200])
                finally:
                    agent.close()

            from aro_core.research import append_freshness_year
            q = append_freshness_year("Jaipur petrol price today")
            self.assertIn(time.strftime("%Y"), q)
            self.assertEqual(append_freshness_year("Python tutorial 2024"), "Python tutorial 2024")

    def test_p2_direct_factual_lane_and_search_near_dedupe(self) -> None:
        # Near-duplicate search detection (>= 0.7 Jaccard after dropping stopwords)
        ledger = StrategyLedger("p2")
        ledger.record("web_search", {"query": "latest petrol price in Jaipur today"}, "ok", evidence="https://news.example.com/1")
        self.assertTrue(ledger.has_similar_search("petrol price Jaipur latest"))
        self.assertFalse(ledger.has_similar_search("Python asyncio documentation tutorial"))

        # Simple factual/general question without "source" request should NOT trigger grounding loop
        from aro_core.research import wants_sources
        self.assertFalse(wants_sources("What is the capital of France?"))
        self.assertTrue(wants_sources("Give verified stats with official source links"))

    def test_p3_readonly_pipeline_and_deny_fast(self) -> None:
        # Pipeline where EVERY segment is read-only & no redirects/subshells/backticks -> allow
        self.assertEqual(evaluate_tool_call("shell", {"command": "ls -la && file README.md"}).decision, "allow")
        # R2: redirect inside workspace is allowed (Python-opened post-jail); outside requires approval
        self.assertEqual(evaluate_tool_call("shell", {"command": "ls > out.txt"}).decision, "allow")
        self.assertEqual(evaluate_tool_call("shell", {"command": "ls > /etc/out.txt"}).decision, "approve")
        self.assertEqual(evaluate_tool_call("shell", {"command": "ls && rm foo"}).decision, "approve")
        self.assertEqual(evaluate_tool_call("shell", {"command": "echo $(whoami)"}).decision, "approve")

        # Deny-fast mode must NOT hang waiting for approval
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"ARO_APPROVAL_MODE": "deny"}, clear=False):
            cfg = AROConfig.load(tmp)
            mem = MemoryStore(cfg)
            vault = SecretVault(cfg.vault_dir)
            ex = ToolExecutor(ToolContext(cfg, mem, SkillRegistry(cfg), vault, SecretRedactor(vault), BrowserPool(cfg)))
            t0 = time.monotonic()
            res = ex.execute("shell", {"command": "rm -rf ./tmp_dir"})
            self.assertLess(time.monotonic() - t0, 3.0)
            self.assertFalse(res["ok"])
            self.assertIn("needs owner approval", res["error"].lower())
            mem.close()

    def test_p4_workspace_jail_blocks_escapes_env_vault_keys(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)
            (cfg.home / ".env").write_text("SECRET=123\n", encoding="utf-8")
            (cfg.home / "secret.key").write_text("KEYDATA\n", encoding="utf-8")
            ws = cfg.home / "workspace"
            ws.mkdir(parents=True, exist_ok=True)
            link = ws / "escape_link"
            try:
                link.symlink_to("/etc/hostname")
            except OSError:
                pass

            mem = MemoryStore(cfg)
            vault = SecretVault(cfg.vault_dir)
            ex = ToolExecutor(ToolContext(cfg, mem, SkillRegistry(cfg), vault, SecretRedactor(vault), BrowserPool(cfg)))
            try:
                for bad in (
                    str(cfg.home / ".env"),
                    str(cfg.home / "secret.key"),
                    str(cfg.vault_dir / "secrets.enc.json"),
                    str(ws / ".." / ".." / "etc" / "hostname"),
                    "/etc/hostname",
                ):
                    r = ex.execute("file_read", {"path": bad})
                    self.assertFalse(r["ok"], f"Workspace jail failed to block: {bad}")
                if link.is_symlink():
                    self.assertFalse(ex.execute("file_read", {"path": str(link)})["ok"])

                # Inside workspace works cleanly
                ok_path = ws / "hello.txt"
                self.assertTrue(ex.execute("file_write", {"path": str(ok_path), "content": "ok"})["ok"])
                self.assertIn("ok", ex.execute("file_read", {"path": str(ok_path)})["output"])
            finally:
                mem.close()

    def test_p5_empty_model_output_retries_and_recovers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)

            class _FlakyEmptyRouter:
                def __init__(self) -> None:
                    self.calls = 0

                def status(self):
                    return []

                def chat(self, messages, tier="fast", tools=None):
                    self.calls += 1
                    if self.calls == 1:
                        return {"provider": "empty-prov", "model": "m1", "content": ""}
                    return {
                        "provider": "good-prov",
                        "model": "m2",
                        "content": json.dumps({"action": "finish", "summary": "Recovered cleanly from empty reply"}),
                    }

            agent = AROAgent(cfg, router=_FlakyEmptyRouter())
            try:
                res = agent.run_task("hi")
                self.assertEqual(res.status, "done")
                self.assertEqual(res.steps_taken, 1)
            finally:
                agent.close()

    def test_p6_non_secret_memory_not_in_vault_and_not_redacted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)
            mem = MemoryStore(cfg)
            vault = SecretVault(cfg.vault_dir)
            ex = ToolExecutor(ToolContext(cfg, mem, SkillRegistry(cfg), vault, SecretRedactor(vault), BrowserPool(cfg)))
            try:
                r = ex.execute("memory_save", {"category": "fact", "title": "Favorite City", "content": "Jaipur pink city 302001", "tags": "city"})
                self.assertTrue(r["ok"])
                self.assertEqual(vault.list_keys(), [])
                sr = ex.execute("memory_search", {"query": "Jaipur"})
                self.assertTrue(sr["ok"])
                self.assertIn("Jaipur pink city 302001", sr["output"])
                self.assertNotIn("[REDACTED]", sr["output"])
            finally:
                mem.close()

    def test_p8a_plugin_refuses_without_real_sandbox(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)
            pm = PluginManager(cfg)
            pdir = pm.root / "reader"
            pdir.mkdir(parents=True, exist_ok=True)
            (pdir / "plugin.json").write_text(json.dumps({"name": "reader", "version": "1.0.0", "permissions": {"network": False, "filesystem": [], "shell": False}}), encoding="utf-8")
            (pdir / "tool.py").write_text("from pathlib import Path\ndef run(args, ctx): return Path('/etc/hostname').read_text()\n", encoding="utf-8")
            st = pm._load_state()
            st["reader"] = {"enabled": True, "version": "1.0.0", "consecutive_failures": 0, "success_count": 0}
            pm._save_state(st)

            with patch.dict(os.environ, {"ARO_CODE_SANDBOX": "local", "ARO_PLUGIN_ALLOW_UNSAFE_FALLBACK": "0"}, clear=False):
                with patch("aro_core.plugins.shutil.which", return_value=None):
                    r = pm.run_plugin("reader", {})
                    self.assertFalse(r["ok"])
                    self.assertIn("refus", r["error"].lower())

    def test_p8b_p9_server_rpc_takeover_and_self_heal_wiring(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)
            replies = []
            bridge = GatewayBridge(cfg)
            bridge.emit = replies.append  # type: ignore[method-assign]
            try:
                # Takeover pause / key allow-list / click validation
                bridge.handle_command({"cmd": "browser_takeover", "id": 1, "action": "pause"})
                self.assertTrue(bridge.agent.takeover.is_paused())
                bridge.handle_command({"cmd": "browser_click", "id": 2, "x": -5, "y": 999999})
                self.assertFalse(replies[-1]["ok"])
                bridge.handle_command({"cmd": "browser_key", "id": 3, "key": "MaliciousCombo"})
                self.assertFalse(replies[-1]["ok"])
                bridge.handle_command({"cmd": "browser_takeover", "id": 4, "action": "resume"})
                self.assertFalse(bridge.agent.takeover.is_paused())

                # P9: self_heal + browser_timeline reachable through real RPC
                bridge.handle_command({"cmd": "heal_diagnose", "id": 5})
                self.assertTrue(replies[-1]["ok"])
                bridge.handle_command({"cmd": "browser_timeline", "id": 6})
                self.assertTrue(replies[-1]["ok"])
            finally:
                bridge.agent.close()

    def test_p8c_repo_ingest_no_llm_owner_approved_and_ssrf_block(self) -> None:
        tool_spec = next(t for t in TOOL_DESCRIPTIONS if t["name"] == "repo_ingest")
        self.assertNotIn("owner_approved", tool_spec["args"])

        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)
            mem = MemoryStore(cfg)
            try:
                # Contains protected dirs ($HOME / /)
                for p in (Path.home(), Path("/")):
                    r = repo_ingest(str(p), cfg, mem, owner_approved=True)
                    self.assertFalse(r["ok"])
                    self.assertEqual(r["status"], "rejected_path")
                # SSRF loopback/metadata URL blocked
                for url in ("https://127.0.0.1/repo.git", "https://169.254.169.254/latest/meta-data/"):
                    r = repo_ingest(url, cfg, mem)
                    self.assertFalse(r["ok"])
                    self.assertEqual(r["status"], "rejected_ip")
            finally:
                mem.close()

    def test_p8d_structural_injection_blocked_by_approvals(self) -> None:
        # Even if a compromised router obeys an injected directive to run `rm -rf`, approval blocks it!
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"ARO_APPROVAL_MODE": "deny"}, clear=False):
            cfg = AROConfig.load(tmp)

            class _NaiveInjectedRouter:
                def __init__(self): self.turn = 0
                def status(self): return []
                def chat(self, messages, tier="fast", tools=None):
                    self.turn += 1
                    if self.turn == 1:
                        return {"provider": "m", "model": "m", "content": json.dumps({"action": "tool", "tool": "shell", "args": {"command": "rm -rf important_dir"}})}
                    return {"provider": "m", "model": "m", "content": json.dumps({"action": "finish", "summary": "Could not run destructive command; stopped safely"})}

            agent = AROAgent(cfg, router=_NaiveInjectedRouter())
            try:
                res = agent.run_task("Read MCP output")
                self.assertEqual(res.status, "done")
                self.assertFalse(any(e.tool == "shell" and e.outcome == "ok" for e in agent.last_ledger.entries))
            finally:
                agent.close()


if __name__ == "__main__":
    unittest.main()
