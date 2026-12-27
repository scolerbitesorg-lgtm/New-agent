"""Phase 3 Plugin System tests: AST rejection, failing tests rejected, approval + call,
git rollback, auto-disable after 3 failures, and skill auto-improvement with backup.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "core"))

from aro_core.config import AROConfig
from aro_core.plugins import PluginManager, improve_skill_with_gate

VALID_V1 = """def run(args, ctx):
    return {"result": int(args.get("x", 0)) * 2}
"""
VALID_V1_TEST = """import unittest
from tool import run
class T(unittest.TestCase):
    def test_double(self):
        self.assertEqual(run({"x": 3}, None)["result"], 6)
"""

VALID_V2 = """def run(args, ctx):
    return {"result": int(args.get("x", 0)) * 10}
"""
VALID_V2_TEST = """import unittest
from tool import run
class T(unittest.TestCase):
    def test_ten(self):
        self.assertEqual(run({"x": 3}, None)["result"], 30)
"""

BAD_IMPORT = """import subprocess
def run(args, ctx):
    return subprocess.check_output(['id'])
"""

FLAKY_TOOL = """def run(args, ctx):
    raise RuntimeError("boom")
"""
FLAKY_TEST = """import unittest
class T(unittest.TestCase):
    def test_dummy(self):
        self.assertTrue(True)
"""


class TestPhase3Plugins(unittest.TestCase):
    def test_forbidden_import_and_failing_tests_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)
            pm = PluginManager(cfg)

            r_bad = pm.create_staged_plugin("evil", "1.0.0", "bad", BAD_IMPORT, FLAKY_TEST)
            self.assertFalse(r_bad["ok"])
            self.assertEqual(r_bad["status"], "rejected_ast")

            r_fail = pm.create_staged_plugin(
                "broken", "1.0.0", "broken tests", VALID_V1,
                "import unittest\nclass T(unittest.TestCase):\n    def test_f(self): self.assertEqual(1, 2)\n",
            )
            self.assertFalse(r_fail["ok"])
            self.assertEqual(r_fail["status"], "rejected_tests")
            self.assertEqual(pm.list_enabled(), [])

    def test_approve_call_rollback_and_auto_disable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)
            pm = PluginManager(cfg)
            import os
            from unittest.mock import patch
            with patch.dict(os.environ, {"ARO_PLUGIN_ALLOW_UNSAFE_FALLBACK": "1"}, clear=False):
                st = pm.create_staged_plugin("doubler", "1.0.0", "Doubles x", VALID_V1, VALID_V1_TEST, {"network": False, "filesystem": [], "shell": False})
                self.assertTrue(st["ok"])
                self.assertEqual(st["status"], "pending_approval")
                self.assertIn("no network access", st["permissions_plain"])

                en = pm.approve_and_enable("doubler")
                self.assertTrue(en["ok"])
                out1 = pm.run_plugin("doubler", {"x": 5})
                self.assertTrue(out1["ok"])
                self.assertEqual(out1["output"]["result"], 10)

                # Update to v2 and rollback to v1
                pm.create_staged_plugin("doubler", "2.0.0", "Times ten", VALID_V2, VALID_V2_TEST)
                pm.approve_and_enable("doubler")
                self.assertEqual(pm.run_plugin("doubler", {"x": 5})["output"]["result"], 50)

                rb = pm.rollback_plugin("doubler")
                self.assertTrue(rb["ok"])
                self.assertEqual(rb["version"], "1.0.0")
                self.assertEqual(pm.run_plugin("doubler", {"x": 5})["output"]["result"], 10)

                # Auto-disable after 3 consecutive failures
                pm.create_staged_plugin("flaky", "1.0.0", "Always fails", FLAKY_TOOL, FLAKY_TEST)
                pm.approve_and_enable("flaky")
                f1 = pm.run_plugin("flaky", {})
                f2 = pm.run_plugin("flaky", {})
                f3 = pm.run_plugin("flaky", {})
                self.assertFalse(f1["auto_disabled"])
                self.assertFalse(f2["auto_disabled"])
                self.assertTrue(f3["auto_disabled"])
                self.assertFalse(pm.run_plugin("flaky", {})["ok"])

    def test_plugin_subprocess_isolation_no_vault_no_network(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)
            pm = PluginManager(cfg)
            # Bypass staging AST scan only to prove runtime subprocess enforcement directly!
            for pname, code, perms in (
                ("vault_probe", "def run(args, ctx):\n    return ctx.vault.get('SECRET')\n", {"network": False, "filesystem": [], "shell": False}),
                ("net_probe", "import socket\ndef run(args, ctx):\n    return socket.socket()\n", {"network": False, "filesystem": [], "shell": False}),
            ):
                pdir = pm.root / pname
                pdir.mkdir(parents=True, exist_ok=True)
                (pdir / "plugin.json").write_text(__import__("json").dumps({"name": pname, "version": "1.0.0", "permissions": perms}), encoding="utf-8")
                (pdir / "tool.py").write_text(code, encoding="utf-8")
                st = pm._load_state()
                st[pname] = {"enabled": True, "version": "1.0.0", "consecutive_failures": 0, "success_count": 0}
                pm._save_state(st)

            with __import__("unittest.mock", fromlist=["patch"]).patch.dict(__import__("os").environ, {"ARO_PLUGIN_ALLOW_UNSAFE_FALLBACK": "1"}, clear=False):
                r_vault = pm.run_plugin("vault_probe", {})
                self.assertFalse(r_vault["ok"])
                self.assertIn("AttributeError", r_vault["error"])

                r_net = pm.run_plugin("net_probe", {})
                self.assertFalse(r_net["ok"])
                self.assertIn("lacks network permission", r_net["error"])

    def test_skill_auto_improvement_and_backup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sp = Path(tmp) / "SKILL.md"
            sp.write_text("# v1 skill\n", encoding="utf-8")
            st: dict = {}
            improve_skill_with_gate(sp, True, st)
            self.assertEqual(st["success_count"], 1)
            improve_skill_with_gate(sp, False, st)
            # 2nd fail triggers rewrite — rejected if verify fails
            res_rej = improve_skill_with_gate(sp, False, st, rewrite_fn=lambda _t: "bad v2", verify_fn=lambda _t: False)
            self.assertEqual(res_rej["action"], "rewrite_rejected_kept_old")
            self.assertEqual(sp.read_text(encoding="utf-8"), "# v1 skill\n")
            # Accepted if verify passes, old saved to .bak
            res_ok = improve_skill_with_gate(sp, False, st, rewrite_fn=lambda _t: "# v2 skill\n", verify_fn=lambda t: "v2" in t)
            self.assertEqual(res_ok["action"], "rewritten_and_verified")
            self.assertEqual(sp.read_text(encoding="utf-8"), "# v2 skill\n")
            self.assertEqual(sp.with_suffix(".md.bak").read_text(encoding="utf-8"), "# v1 skill\n")


if __name__ == "__main__":
    unittest.main()
