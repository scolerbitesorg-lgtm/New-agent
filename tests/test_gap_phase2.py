"""Phase 2 Gap Tests: English/Hinglish NL cron + confirmation, silent Heartbeat,
programmatic tool bridge approval enforcement, SSH known_hosts rejection, Bot @mention & dispute round.
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "core"))

from aro_core.automation import (
    BotProfile,
    BotRegistry,
    CronStore,
    HeartbeatRunner,
    ProgrammaticToolBridge,
    build_ssh_command,
    parse_nl_cron,
    run_with_dispute_round,
)
from aro_core.browser import BrowserPool
from aro_core.config import AROConfig
from aro_core.memory import MemoryStore
from aro_core.skills import SkillRegistry
from aro_core.tools import ToolContext, ToolExecutor
from aro_core.vault import SecretRedactor, SecretVault


class TestGapPhase2(unittest.TestCase):
    def test_nl_cron_english_hinglish_confirmation_and_history(self) -> None:
        p1 = parse_nl_cron("every weekday 9am send me a summary of tech news on telegram")
        self.assertTrue(p1["ok"])
        self.assertEqual(p1["schedule_expr"], "0 9 * * 1-5")
        self.assertEqual(p1["delivery_target"], "telegram")
        self.assertEqual(p1["status"], "pending_confirmation")

        p2 = parse_nl_cron("har roz subah 9 baje Jaipur weather batao")
        self.assertTrue(p2["ok"])
        self.assertEqual(p2["schedule_expr"], "0 9 * * *")

        with tempfile.TemporaryDirectory() as tmp:
            cs = CronStore(Path(tmp) / "cron.json")
            prop = cs.propose("every 30 minutes check disk")
            jid = prop["job"]["id"]
            self.assertEqual(cs.list_jobs()[0]["status"], "pending_confirmation")
            cs.confirm(jid)
            self.assertEqual(cs.list_jobs()[0]["status"], "active")
            cs.record_run(jid, True, "disk 40%")
            self.assertEqual(len(cs.list_jobs()[0]["history"]), 1)
            cs.pause(jid)
            self.assertEqual(cs.list_jobs()[0]["status"], "paused")
            self.assertTrue(cs.delete(jid))
            self.assertEqual(cs.list_jobs(), [])

    def test_heartbeat_silent_when_ok_and_rate_capped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hb_file = Path(tmp) / "HEARTBEAT.md"
            hb_file.write_text("# Checklist\n- Check disk space\n- Check gateway\n", encoding="utf-8")
            # Default OFF
            self.assertEqual(HeartbeatRunner().tick(hb_file, lambda _: {"needs_attention": True})["status"], "disabled")
            hb = HeartbeatRunner(enabled=True, max_runs_per_hour=1)
            r_ok = hb.tick(hb_file, lambda _: {"needs_attention": False}, now=100.0)
            self.assertFalse(r_ok["notify"])
            # 2nd tick within same hour is capped
            self.assertEqual(hb.tick(hb_file, lambda _: {"needs_attention": True}, now=200.0)["status"], "rate_capped")
            # After 1 hour, attention item notifies!
            r_alert = hb.tick(hb_file, lambda i: {"needs_attention": "disk" in i, "detail": "95% full"}, now=3800.0)
            self.assertTrue(r_alert["notify"])
            self.assertEqual(len(r_alert["alerts"]), 1)

    def test_programmatic_bridge_cannot_bypass_approvals(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"ARO_APPROVAL_MODE": "deny"}, clear=False):
            cfg = AROConfig.load(tmp)
            mem = MemoryStore(cfg)
            vault = SecretVault(cfg.vault_dir)
            ex = ToolExecutor(ToolContext(cfg, mem, SkillRegistry(cfg), vault, SecretRedactor(vault), BrowserPool(cfg)))
            try:
                bridge = ProgrammaticToolBridge(ex, max_calls=5)
                out = bridge.run_script("result = aro_call('shell', {'command': 'rm -rf victim'})")
                self.assertTrue(out["ok"])
                self.assertFalse(out["result"]["ok"])
                self.assertIn("needs owner approval", out["result"]["error"].lower())
                self.assertEqual(len(out["audit"]), 1)
                # Forbidden import rejected before exec
                bad = bridge.run_script("import os\nresult = os.listdir('.')")
                self.assertFalse(bad["ok"])
                self.assertEqual(bad["status"], "rejected_ast")
            finally:
                mem.close()

    def test_ssh_rejects_unknown_host_and_passwords(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            kh = Path(tmp) / "known_hosts"
            kh.write_text("myvps.example.com ssh-ed25519 AAAAC3...\n", encoding="utf-8")
            self.assertFalse(build_ssh_command("evil.example.com", "aro", "ls", kh)["ok"])
            self.assertFalse(build_ssh_command("myvps.example.com", "aro", "ls", kh, password="pw")["ok"])
            ok = build_ssh_command("myvps.example.com", "aro", "ls", kh)
            self.assertTrue(ok["ok"])
            self.assertTrue(ok["needs_approval"])
            self.assertIn("StrictHostKeyChecking=yes", ok["argv"])

    def test_bot_mentions_and_dispute_rerun(self) -> None:
        reg = BotRegistry()
        reg.register(BotProfile("CoderBot", "coder", "heavy", "proj:main"))
        self.assertEqual(reg.resolve_mention("@CoderBot fix tests").role, "coder")

        seen = []
        def _worker(obj):
            seen.append(obj)
            return {"text": "v2" if obj else "v1"}
        def _reviewer(out):
            return {"verdict": "approve"} if out["text"] == "v2" else {"verdict": "dispute", "objection": "add proof"}

        res = run_with_dispute_round(_worker, _reviewer)
        self.assertEqual(res["status"], "done")
        self.assertEqual(res["rounds"], 2)
        self.assertEqual(seen, [None, "add proof"])


if __name__ == "__main__":
    unittest.main()
