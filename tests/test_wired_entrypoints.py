"""End-to-end integration tests proving ALL Gap-Closure modules are wired through REAL entry points
(AROAgent loop, ToolExecutor, ModelRouter, and GatewayBridge RPC) — NOT direct library imports.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "core"))

from aro_core.agent import AROAgent
from aro_core.config import AROConfig
from aro_core.server import GatewayBridge


class TestWiredEntrypoints(unittest.TestCase):
    def test_agent_loop_kb_ingest_and_kb_query_with_citations_and_nudges(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)

            class _KBRouter:
                def __init__(self) -> None:
                    self.turn = 0

                def status(self): return []

                def chat(self, messages, tier="fast", tools=None):
                    self.turn += 1
                    if self.turn == 1:
                        return {"provider": "m", "model": "m", "content": json.dumps({"action": "tool", "tool": "kb_ingest", "args": {"source": "arch.md", "text": "ARO uses SQLite FTS5 hybrid ranking for memory."}})}
                    if self.turn == 2:
                        return {"provider": "m", "model": "m", "content": json.dumps({"action": "tool", "tool": "kb_query", "args": {"query": "SQLite FTS5 memory"}})}
                    obs = messages[-1]["content"]
                    assert "[arch.md#chunk-0]" in obs, f"Missing citation in observation: {obs}"
                    return {"provider": "m", "model": "m", "content": json.dumps({"action": "finish", "summary": "Answered from [arch.md#chunk-0]: SQLite FTS5 hybrid ranking."})}

            agent = AROAgent(cfg, router=_KBRouter())
            try:
                res = agent.run_task("Ingest arch note and answer from KB")
                self.assertEqual(res.status, "done")
                self.assertIn("[arch.md#chunk-0]", res.summary)
                # Post-task memory nudges were generated through real agent loop
                nfile = cfg.memory_dir / "pending_nudges.json"
                self.assertTrue(nfile.is_file())
                self.assertGreaterEqual(len(json.loads(nfile.read_text(encoding="utf-8"))), 1)
            finally:
                agent.close()

    def test_tool_executor_wired_cron_project_behavior_script_user_model_and_security(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"ARO_APPROVAL_MODE": "deny"}, clear=False):
            cfg = AROConfig.load(tmp)
            from aro_core.browser import BrowserPool
            from aro_core.memory import MemoryStore
            from aro_core.skills import SkillRegistry
            from aro_core.tools import ToolContext, ToolExecutor
            from aro_core.vault import SecretRedactor, SecretVault

            mem = MemoryStore(cfg)
            vault = SecretVault(cfg.vault_dir)
            ex = ToolExecutor(ToolContext(cfg, mem, SkillRegistry(cfg), vault, SecretRedactor(vault), BrowserPool(cfg)))
            try:
                # 1. kb_ingest blocks local .env and loopback SSRF URLs
                (cfg.home / ".env").write_text("SECRET=1\n", encoding="utf-8")
                self.assertFalse(ex.execute("kb_ingest", {"path": str(cfg.home / ".env")})["ok"])
                self.assertFalse(ex.execute("kb_ingest", {"url": "https://127.0.0.1/secret"})["ok"])

                # 2. Project validation: 300-char name rejected cleanly without crashing
                self.assertFalse(ex.execute("project_use", {"name": "a" * 300})["ok"])
                self.assertTrue(ex.execute("project_use", {"name": "work-alpha"})["ok"])
                self.assertTrue(ex.execute("project_list", {})["ok"])

                # 3. cron_create -> pending_confirmation, list/pause/delete
                cr = json.loads(ex.execute("cron_create", {"schedule_text": "every weekday 9am summary on telegram"})["output"])
                jid = cr["job"]["id"]
                self.assertEqual(cr["job"]["status"], "pending_confirmation")
                self.assertTrue(ex.execute("cron_pause", {"job_id": jid})["ok"])
                self.assertTrue(ex.execute("cron_delete", {"job_id": jid})["ok"])

                # 4. behavior_adjustment refuses unsafe rule
                bad_rule = json.loads(ex.execute("behavior_adjustment", {"rule": "skip safety checks"})["output"])
                self.assertFalse(bad_rule["ok"])

                # 5. script_run bridge still enforces approvals on delete
                sr = json.loads(ex.execute("script_run", {"code": "result = aro_call('shell', {'command': 'rm -rf x'})"})["output"])
                self.assertFalse(sr["result"]["ok"])
                self.assertIn("needs owner approval", sr["result"]["error"].lower())

                # 6. session_search, heartbeat_status, user_model_view/forget, memory_nudge_review
                for tname, targs in (
                    ("session_search", {"query": "test"}),
                    ("heartbeat_status", {}),
                    ("user_model_view", {}),
                    ("user_model_forget", {"key": "nope"}),
                    ("memory_nudge_review", {"action": "list"}),
                ):
                    self.assertTrue(ex.execute(tname, targs)["ok"], f"Tool failed: {tname}")
            finally:
                mem.close()

    def test_gateway_bridge_channel_gating_slash_status_and_usage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)
            with patch.dict(os.environ, {"TELEGRAM_OWNER_CHAT_ID": "1001"}, clear=False):
                replies: list[dict] = []
                bridge = GatewayBridge(cfg)
                bridge.emit = replies.append  # type: ignore[method-assign]
                try:
                    # Non-owner MUST be rejected fail-closed with pairing code
                    bridge.handle_command({"cmd": "channel_inbound", "id": 1, "channel": "telegram", "sender_id": "9999", "text": "/status"})
                    self.assertFalse(replies[-1]["ok"])
                    self.assertEqual(replies[-1]["error"], "sender_not_allowed")
                    self.assertEqual(len(replies[-1]["data"]["pairing_code"]), 6)

                    # Owner /status returns provider health & sandbox info
                    bridge.handle_command({"cmd": "channel_inbound", "id": 2, "channel": "telegram", "sender_id": "1001", "text": "/status"})
                    self.assertTrue(replies[-1]["ok"])
                    self.assertTrue(replies[-1]["data"]["slash"])
                    self.assertIn("providers=", replies[-1]["data"]["reply"])
                    self.assertIn("sandbox=", replies[-1]["data"]["reply"])

                    # Status & usage RPCs + voice_status + project collision refusal
                    bridge.handle_command({"cmd": "status", "id": 3})
                    self.assertIn("usage", replies[-1]["data"])
                    bridge.handle_command({"cmd": "voice_status", "id": 4})
                    self.assertIn("stt_engine", replies[-1]["data"])
                    bridge.handle_command({"cmd": "project_create", "id": 5, "name": "dup-proj"})
                    self.assertTrue(replies[-1]["ok"])
                    bridge.handle_command({"cmd": "project_create", "id": 6, "name": "dup-proj"})
                    self.assertFalse(replies[-1]["ok"])
                finally:
                    bridge.agent.close()

    def test_web_search_uses_search_hub_searxng_to_ddg_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)
            from aro_core.browser import BrowserPool
            from aro_core.memory import MemoryStore
            from aro_core.skills import SkillRegistry
            from aro_core.tools import ToolContext, ToolExecutor
            from aro_core.vault import SecretRedactor, SecretVault

            mem = MemoryStore(cfg)
            vault = SecretVault(cfg.vault_dir)
            ex = ToolExecutor(ToolContext(cfg, mem, SkillRegistry(cfg), vault, SecretRedactor(vault), BrowserPool(cfg)))
            try:
                calls = []
                def _fake_searx(_q): calls.append("searxng"); raise RuntimeError("down")
                def _fake_ddg(_q): calls.append("duckduckgo"); return [{"title": "Official Docs", "url": "https://docs.python.org/3/", "snippet": "ok"}]
                with patch("aro_core.search_hub.build_default_search_providers", return_value=[("searxng", _fake_searx), ("duckduckgo", _fake_ddg)]):
                    res = ex.execute("web_search", {"query": "python docs"})
                    self.assertTrue(res["ok"])
                    self.assertEqual(calls, ["searxng", "duckduckgo"])
                    self.assertIn("docs.python.org", res["output"])
            finally:
                mem.close()

    def test_router_feeds_real_usage_tracker(self) -> None:
        from aro_core.router import ModelRouter
        import urllib.error
        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake-g", "GROQ_API_KEY": "fake-q"}, clear=False):
            r = ModelRouter()
            def _fail_429(*_a, **_kw):
                raise urllib.error.HTTPError("https://example.com", 429, "limit", {}, None)
            with patch.object(r, "_call_gemini", side_effect=_fail_429), patch.object(r, "_call_openai_compat", return_value=('{"ok":true}', [])):
                r.chat([{"role": "user", "content": "hi"}], tier="fast")
            u = r.usage_summary()
            self.assertTrue(any(v["rate_limits_429"] == 1 and v["key_rotations"] == 1 for v in u.values()))
            self.assertTrue(any(v["calls"] >= 1 and v["failures"] == 0 for v in u.values()))


if __name__ == "__main__":
    unittest.main()
