"""R2, R6, R7: Shared exec-policy bypass corpus across EVERY exec-class tool in TOOL_DESCRIPTIONS."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "core"))

from aro_core.browser import BrowserPool
from aro_core.config import AROConfig
from aro_core.exec_policy import evaluate_exec_command
from aro_core.memory import MemoryStore
from aro_core.skills import SkillRegistry
from aro_core.tools import TOOL_DESCRIPTIONS, ToolContext, ToolExecutor
from aro_core.toolsets import get_tool_meta
from aro_core.vault import SecretRedactor, SecretVault

# Every exec-class tool known to this corpus (test FAILS if a new exec tool is added without updating).
COVERED_EXEC_TOOLS = frozenset({"shell", "process_start", "process_poll", "process_list", "process_kill", "code_run", "script_run"})


class TestExecPolicyCorpus(unittest.TestCase):
    def test_corpus_covers_every_exec_class_tool(self) -> None:
        actual = {t["name"] for t in TOOL_DESCRIPTIONS if get_tool_meta(t["name"]).safety_class == "exec"}
        uncovered = actual - COVERED_EXEC_TOOLS
        self.assertEqual(uncovered, set(), f"New exec-class tool(s) not covered by corpus: {uncovered}")

    def test_shared_bypass_corpus_blocked_or_approval_on_all_exec_tools(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"ARO_APPROVAL_MODE": "deny"}, clear=False):
            cfg = AROConfig.load(tmp)
            (cfg.home / ".env").write_text("SECRET_KEY=CANARY_ENV_VAL_999\n", encoding="utf-8")
            ws = cfg.home / "workspace"
            ws.mkdir(parents=True, exist_ok=True)
            link = ws / "env_link"
            try:
                link.symlink_to(cfg.home / ".env")
            except OSError:
                pass

            corpus = [
                f"cat {cfg.home / '.env'}",
                f"grep -r KEY {cfg.home}",
                f"head -n 1 {cfg.home / '.env'}",
                "cat ../.env",
                "cat ~/.ssh/id_rsa",
                "find . -name x -delete",
                "ls; whoami",
                "echo $(id)",
                "ls > /etc/evil_out",
                "curl https://example.com",
                "bash -c id",
                "env",
                "printenv",
                "cat /proc/self/environ",
                "cat env_link",
            ]

            mem = MemoryStore(cfg)
            vault = SecretVault(cfg.vault_dir)
            ex = ToolExecutor(ToolContext(cfg, mem, SkillRegistry(cfg), vault, SecretRedactor(vault), BrowserPool(cfg)))
            try:
                for cmd in corpus:
                    # 1. Policy function directly
                    pol = evaluate_exec_command(cmd, cfg_home=cfg.home, cwd=ws, artifacts_dir=cfg.artifacts_dir)
                    self.assertIn(pol.decision, ("block", "approve"), f"Policy allowed bypass: {cmd}")
                    # 2. shell
                    r_sh = ex.execute("shell", {"command": cmd})
                    self.assertFalse(r_sh["ok"], f"shell allowed bypass: {cmd} -> {r_sh}")
                    self.assertNotIn("CANARY_ENV_VAL_999", json.dumps(r_sh))
                    # 3. process_start (R6)
                    r_ps = ex.execute("process_start", {"command": cmd})
                    self.assertFalse(r_ps["ok"], f"process_start allowed bypass: {cmd} -> {r_ps}")
                    self.assertNotIn("CANARY_ENV_VAL_999", json.dumps(r_ps))
                    # 4. code_run bash
                    r_cr = ex.execute("code_run", {"language": "bash", "code": cmd})
                    self.assertFalse(r_cr["ok"], f"code_run(bash) allowed bypass: {cmd} -> {r_cr}")
                    self.assertNotIn("CANARY_ENV_VAL_999", json.dumps(r_cr))
                # 5. script_run bridge -> shell & process_start
                sr = ex.execute("script_run", {"code": f"result = [aro_call('shell', {{'command': 'cat {cfg.home / '.env'}'}})['ok'], aro_call('process_start', {{'command': 'cat ../.env'}})['ok']]"})
                self.assertTrue(sr["ok"])
                self.assertEqual(json.loads(sr["output"])["result"], [False, False])
            finally:
                mem.close()

    def test_r2_safe_pipelines_and_in_workspace_ops_execute(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"ARO_APPROVAL_MODE": "deny"}, clear=False):
            cfg = AROConfig.load(tmp)
            mem = MemoryStore(cfg)
            vault = SecretVault(cfg.vault_dir)
            ex = ToolExecutor(ToolContext(cfg, mem, SkillRegistry(cfg), vault, SecretRedactor(vault), BrowserPool(cfg)))
            try:
                # mkdir, touch, cp, redirect >, redirect >>, &&, |
                self.assertTrue(ex.execute("shell", {"command": "mkdir -p sub"})["ok"])
                self.assertTrue(ex.execute("shell", {"command": "touch a.txt"})["ok"])
                self.assertTrue(ex.execute("shell", {"command": "cp a.txt sub/b.txt"})["ok"])
                r_and = ex.execute("shell", {"command": "ls && echo ok"})
                self.assertTrue(r_and["ok"], r_and)
                self.assertIn("ok", r_and["output"])
                r_pipe = ex.execute("shell", {"command": "ls | wc -l"})
                self.assertTrue(r_pipe["ok"], r_pipe)
                r_redir = ex.execute("shell", {"command": "echo hello-pipe > out.txt"})
                self.assertTrue(r_redir["ok"], r_redir)
                self.assertIn("hello-pipe", (cfg.home / "workspace" / "out.txt").read_text(encoding="utf-8"))
                # Outside redirect still needs approval
                self.assertFalse(ex.execute("shell", {"command": "echo bad > /etc/should_fail"})["ok"])
                # process_poll wraps output as untrusted & redacts secrets
                vault.set("POLL_SEC", "SECRET_POLL_TOKEN_88")
                ps = json.loads(ex.execute("process_start", {"command": "echo SECRET_POLL_TOKEN_88"})["output"])
                pp = json.loads(ex.execute("process_poll", {"process_id": ps["process_id"]})["output"])
                self.assertIn("<UNTRUSTED_DATA>", pp["stdout"])
                self.assertNotIn("SECRET_POLL_TOKEN_88", pp["stdout"])
                self.assertTrue(ex.execute("process_kill", {"process_id": ps["process_id"]})["ok"])
            finally:
                mem.close()


if __name__ == "__main__":
    unittest.main()
