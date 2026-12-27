"""Phase 3 Gap Tests: cross-channel owner continuity, non-owner isolation, owner-only slash commands,
DM pairing flow, fail-closed allow-lists, mention gating, attachment rejection, and optional STT detection.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "core"))

from aro_core.channels_core import (
    ChannelSecurity,
    IdentityHub,
    detect_optional_channels_and_stt,
    dispatch_slash_command,
    validate_attachment,
)


class TestGapPhase3(unittest.TestCase):
    def test_owner_continuity_and_non_owner_isolation(self) -> None:
        hub = IdentityHub({"telegram": {"100"}, "whatsapp": {"91999"}, "webui": {"local-owner"}})
        self.assertEqual(hub.session_scope("telegram", "100"), "owner")
        self.assertEqual(hub.session_scope("whatsapp", "91999"), "owner")
        self.assertEqual(hub.session_scope("webui", "local-owner"), "owner")
        # Non-owners never share owner scope or each other's scope
        self.assertNotEqual(hub.session_scope("telegram", "999"), "owner")
        self.assertNotEqual(hub.session_scope("telegram", "999"), hub.session_scope("whatsapp", "999"))

    def test_slash_commands_owner_only(self) -> None:
        r_guest = dispatch_slash_command("/status", is_owner=False)
        self.assertTrue(r_guest["handled"])
        self.assertFalse(r_guest["ok"])

        r_ok = dispatch_slash_command("/status", is_owner=True, handlers={"/status": lambda _a: "providers=ready isolation=docker"})
        self.assertTrue(r_ok["ok"])
        self.assertIn("isolation=docker", r_ok["reply"])

        for cmd in ("/new", "/reset", "/stop", "/model gem", "/skills", "/project a", "/usage", "/approve 1", "/deny 1", "/cron", "/heartbeat"):
            self.assertTrue(dispatch_slash_command(cmd, is_owner=True)["ok"])

    def test_fail_closed_pairing_mention_gating_and_rate_limit(self) -> None:
        sec = ChannelSecurity(rate_limit_per_min=2)
        # Empty allow-list MUST FAIL CLOSED
        self.assertFalse(sec.is_allowed("telegram", "anyone"))
        code = sec.request_pairing_code("telegram", "555")
        self.assertEqual(len(code), 6)
        self.assertFalse(sec.is_allowed("telegram", "555"))
        self.assertTrue(sec.approve_pairing_code(code)["ok"])
        self.assertTrue(sec.is_allowed("telegram", "555"))
        self.assertFalse(sec.approve_pairing_code(code)["ok"])

        # Group mention gating
        self.assertFalse(sec.check_group_gate("random chat", is_group=True))
        self.assertTrue(sec.check_group_gate("@aro check status", is_group=True))
        self.assertTrue(sec.check_group_gate("follow up", is_group=True, is_reply=True))

        # Rate limit
        self.assertTrue(sec.allow_rate("telegram", "555", now=1.0))
        self.assertTrue(sec.allow_rate("telegram", "555", now=2.0))
        self.assertFalse(sec.allow_rate("telegram", "555", now=3.0))

    def test_attachment_guard_and_optional_stt_check(self) -> None:
        self.assertFalse(validate_attachment("payload.sh", 100)["ok"])
        self.assertFalse(validate_attachment("malware.exe", 500)["ok"])
        self.assertFalse(validate_attachment("huge.pdf", 50 * 1024 * 1024)["ok"])
        self.assertTrue(validate_attachment("notes.pdf", 4096)["ok"])
        info = detect_optional_channels_and_stt()
        self.assertIn("stt_backend", info)
        self.assertIn("signal_skipped", info)


if __name__ == "__main__":
    unittest.main()
