"""script_run must be fail-closed: no OS sandbox means refuse, never run unsandboxed."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "core"))

from aro_core.automation import ProgrammaticToolBridge, _build_script_subprocess_cmd


class _FakeExecutor:
    class _Ctx:
        redactor = None

    ctx = _Ctx()

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def execute(self, name, args):
        self.calls.append((name, args))
        return {"ok": True, "output": f"{name}:{args}"}


class TestScriptSandboxFailClosed(unittest.TestCase):
    def test_no_sandbox_available_refuses_and_never_runs_code(self) -> None:
        # The script would call back into the executor; zero calls proves it never ran.
        code = "result = aro_call('ping', {'i': 1})\n"
        executor = _FakeExecutor()

        with patch("aro_core.automation.shutil.which", return_value=None):
            out = ProgrammaticToolBridge(executor).run_script(code)

        self.assertFalse(out["ok"], out)
        self.assertEqual(out["status"], "sandbox_unavailable")
        self.assertIn("no OS sandbox available", out["error"])
        self.assertEqual(executor.calls, [], "code must not run without a sandbox")

    def test_builder_returns_none_when_no_engine_present(self) -> None:
        with patch("aro_core.automation.shutil.which", return_value=None):
            cmd, isolation = _build_script_subprocess_cmd(tempfile.mkdtemp())
        self.assertIsNone(cmd)
        self.assertEqual(isolation, "none")

    def test_sandboxed_script_still_runs_when_bwrap_present(self) -> None:
        import shutil as _shutil

        if not _shutil.which("bwrap"):
            self.skipTest("bwrap not installed on this host")
        code = "result = {'comp': [aro_call('ping', {'i': i})['output'] for i in range(2)]}\n"
        out = ProgrammaticToolBridge(_FakeExecutor()).run_script(code)
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["result"]["comp"], ["ping:{'i': 0}", "ping:{'i': 1}"])


if __name__ == "__main__":
    unittest.main()
