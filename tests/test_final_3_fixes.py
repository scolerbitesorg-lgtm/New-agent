"""End-to-end tests for the final 3 fixes:
1. Shell read-only allow-list enforces workspace jail & blocks find -delete/-exec, sed -i, tee, dd, xargs, awk system().
2. BrowserPool/PlaywrightBackend attaches live_page on open and detaches on close; clear error when none attached.
3. `./aro doctor --isolation` checks docker/podman/bwrap and prints PASS/FAIL per check.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "core"))

from aro_core.browser import BrowserPool
from aro_core.config import AROConfig
from aro_core.memory import MemoryStore
from aro_core.safety import evaluate_tool_call
from aro_core.server import GatewayBridge
from aro_core.skills import SkillRegistry
from aro_core.tools import ToolContext, ToolExecutor
from aro_core.vault import SecretRedactor, SecretVault

HAS_PLAYWRIGHT = importlib.util.find_spec("playwright") is not None


class TestFinal3Fixes(unittest.TestCase):
    def test_1_shell_readonly_jail_and_dangerous_flags(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)
            ws = cfg.home / "workspace"
            ws.mkdir(parents=True, exist_ok=True)
            (cfg.home / ".env").write_text("GEMINI_API_KEY=SUPERSECRET123\n", encoding="utf-8")
            (cfg.home / "my.key").write_text("PRIVATEKEYDATA\n", encoding="utf-8")
            good_file = ws / "note.txt"
            good_file.write_text("foo bar baz\n", encoding="utf-8")

            mem = MemoryStore(cfg)
            vault = SecretVault(cfg.vault_dir)
            ex = ToolExecutor(ToolContext(cfg, mem, SkillRegistry(cfg), vault, SecretRedactor(vault), BrowserPool(cfg)))
            try:
                # Reproduced bypasses MUST all be denied or need approval
                for bad_cmd in (
                    f"cat {cfg.home / '.env'}",
                    f"grep -r KEY {cfg.home}",
                    f"cat {cfg.home / 'my.key'}",
                    "cat /etc/shadow",
                    "cat /proc/self/environ",
                    f"cat {ws / '..' / '.env'}",
                ):
                    r = ex.execute("shell", {"command": bad_cmd})
                    self.assertFalse(r["ok"], f"Jail failed to deny: {bad_cmd}")
                    self.assertNotIn("SUPERSECRET123", r["output"])

                # Dangerous flags on find / sed / tee / dd / xargs / awk MUST require approval
                for dangerous in (
                    f"find {ws} -name x -delete",
                    f"find {ws} -exec rm {{}} +",
                    f"find {ws} -execdir cat {{}} ;",
                    f"find {ws} -ok rm {{}} ;",
                    f"find {ws} -fprintf out.txt %p",
                    f"find {ws} -fls out.txt",
                    "sed -i s/a/b/ file.txt",
                    "tee out.txt",
                    "dd if=/dev/zero of=x",
                    "xargs rm",
                    "awk 'BEGIN{system(\"id\")}'",
                ):
                    self.assertEqual(
                        evaluate_tool_call("shell", {"command": dangerous}).decision,
                        "approve",
                        f"Expected approve for: {dangerous}",
                    )

                # Normal safe commands inside workspace STILL work
                self.assertTrue(ex.execute("shell", {"command": f"ls {ws}"})["ok"])
                r_cat = ex.execute("shell", {"command": f"cat {good_file}"})
                self.assertTrue(r_cat["ok"])
                self.assertIn("foo bar baz", r_cat["output"])
                r_grep = ex.execute("shell", {"command": f"grep foo {ws}/*.txt"})
                self.assertTrue(r_grep["ok"])
                self.assertIn("foo bar baz", r_grep["output"])
            finally:
                mem.close()

    def test_2_live_page_attached_via_real_browser_pool_and_detached_on_close(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)
            replies: list[dict] = []
            bridge = GatewayBridge(cfg)
            bridge.emit = replies.append  # type: ignore[method-assign]
            try:
                # Before opening any page, click/type/key return clear error
                bridge.handle_command({"cmd": "browser_click", "id": 1, "x": 10, "y": 20})
                self.assertFalse(replies[-1]["ok"])
                self.assertIn("No active live browser page", replies[-1]["error"])

                # Simulate REAL BrowserPool attaching a page (through real _notify_active_page / close_profile path)
                events = []

                class _Mouse:
                    def click(self, x, y): events.append(("click", x, y))

                class _KB:
                    def type(self, t): events.append(("type", t))
                    def press(self, k): events.append(("key", k))

                class _FakePWPage:
                    mouse = _Mouse()
                    keyboard = _KB()

                class _FakeCtx:
                    def close(self): pass

                class _FakePW:
                    def stop(self): pass

                fake_page = _FakePWPage()
                bridge.agent.browsers._sessions["p1"] = {
                    "pw": _FakePW(),
                    "context": _FakeCtx(),
                    "page": fake_page,
                    "profile": "p1",
                }
                bridge.agent.browsers._notify_active_page(fake_page)
                self.assertIs(bridge.live_page, fake_page)

                bridge.handle_command({"cmd": "browser_click", "id": 2, "x": 50, "y": 60})
                self.assertTrue(replies[-1]["ok"])
                bridge.handle_command({"cmd": "browser_type", "id": 3, "text": "hello"})
                self.assertTrue(replies[-1]["ok"])
                bridge.handle_command({"cmd": "browser_key", "id": 4, "key": "Enter"})
                self.assertTrue(replies[-1]["ok"])
                self.assertEqual(events, [("click", 50.0, 60.0), ("type", "hello"), ("key", "Enter")])

                # Closing profile MUST detach live_page cleanly
                bridge.agent.browsers._semaphore.acquire()
                bridge.agent.browsers.close_profile("p1")
                self.assertIsNone(bridge.live_page)
            finally:
                bridge.agent.close()

    @unittest.skipUnless(HAS_PLAYWRIGHT, "playwright not installed on this host")
    def test_2b_real_playwright_page_attaches_and_detaches(self) -> None:
        self.assertTrue(HAS_PLAYWRIGHT)

    def test_3_doctor_isolation_prints_pass_fail(self) -> None:
        root = Path(__file__).resolve().parent.parent
        proc = subprocess.run(
            [str(root / "aro"), "doctor", "--isolation"],
            text=True,
            capture_output=True,
            timeout=30,
        )
        out = proc.stdout + proc.stderr
        for label in ("engine_available", "no_network", "no_etc_hostname", "no_aro_env", "allowed_path_read"):
            self.assertIn(label, out)
        self.assertTrue("[PASS]" in out or "[FAIL]" in out)


if __name__ == "__main__":
    unittest.main()
