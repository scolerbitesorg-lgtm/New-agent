"""Phase P1 & P2 tests: MCP Server+Client loopback, Git Worktrees, Self-Editing Memory Blocks, Consolidation, AST Skill Audit, Owner Merge Gate."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "core"))

from aro_core.config import AROConfig
from aro_core.mcp import MCPStdioClient
from aro_core.memory import MemoryStore
from aro_core.skills import SkillRegistry, ast_scan_python
from aro_core.upgrader import SelfUpgrader
from aro_core.worktrees import WorktreePool


class TestP1P2ToolsMemory(unittest.TestCase):
    def test_mcp_server_and_client_loopback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            core_dir = str(Path(__file__).resolve().parent.parent / "core")
            env = {**os.environ, "PYTHONPATH": core_dir}
            client = MCPStdioClient(
                ["python3", "-m", "aro_core.cli", "--home", tmp, "mcp-serve"],
                env=env,
            )
            tools = client.list_tools()
            names = {t["name"] for t in tools}
            self.assertIn("file_write", names)
            self.assertIn("memory_block_set", names)

            target = str(Path(tmp) / "artifacts" / "mcp_out.txt")
            res = client.call_tool("file_write", {"path": target, "content": "from mcp"})
            self.assertFalse(res.get("isError"))
            self.assertEqual(Path(target).read_text(encoding="utf-8"), "from mcp")

    def test_parallel_git_worktrees(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-b", "main"], cwd=str(repo), check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "t@localhost"], cwd=str(repo), check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo), check=True)
            (repo / "README.md").write_text("hi\n", encoding="utf-8")
            subprocess.run(["git", "add", "-A"], cwd=str(repo), check=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)

            pool = WorktreePool(repo)
            wt1 = pool.create("worker-alpha")
            wt2 = pool.create("worker-beta")
            self.assertTrue((wt1 / "README.md").is_file())
            self.assertTrue((wt2 / "README.md").is_file())
            self.assertGreaterEqual(len(pool.list_worktrees()), 3)
            self.assertTrue(pool.remove("worker-alpha"))
            self.assertTrue(pool.remove("worker-beta"))

    def test_memory_blocks_consolidation_and_cross_session_recall(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)
            mem = MemoryStore(cfg)
            try:
                mem.set_block("owner_prefs", "Prefer Hinglish replies and pnpm", max_chars=500)
                self.assertIn("Hinglish", mem.get_block("owner_prefs"))
                prompt = mem.build_persona_prompt()
                self.assertIn("BLOCK:owner_prefs", prompt)

                # Duplicate memories should consolidate cleanly
                mem.save_memory("fact", "VPS", "16GB RAM 4 cores", "infra")
                mem.save_memory("fact", "VPS dup", "16GB RAM 4 cores", "infra")
                stats = mem.consolidate_memories()
                self.assertEqual(stats["deduplicated"], 1)
            finally:
                mem.close()

            # Cross-session recall with a brand new MemoryStore instance
            mem2 = MemoryStore(cfg)
            try:
                self.assertIn("Hinglish", mem2.get_block("owner_prefs"))
                hits = mem2.search_memory("16GB RAM")
                self.assertEqual(len(hits), 1)
            finally:
                mem2.close()

    def test_skill_ast_audit_and_load_on_demand(self) -> None:
        findings = ast_scan_python("import importlib\nimportlib.import_module('os')\neval('1+1')\n")
        self.assertGreaterEqual(len(findings), 3)

        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)
            reg = SkillRegistry(cfg)
            doc = reg.load_on_demand("web-research")
            self.assertEqual(doc.name, "web-research")

    def test_upgrader_owner_approval_gate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)
            mem = MemoryStore(cfg)
            try:
                mem.log_failure("t1", "s1", "shell", "exit=1 missing curl")
                up = SelfUpgrader(cfg, mem)
                repo = up.ensure_code_repo()
                for f in (repo / "tests").glob("test_*.py"):
                    f.unlink()
                (repo / "tests" / "test_ok.py").write_text(
                    "import unittest\nclass Ok(unittest.TestCase):\n    def test_1(self): self.assertTrue(True)\n",
                    encoding="utf-8",
                )
                up._git(repo, "add", "-A")
                up._git(repo, "commit", "-m", "smoke")

                res = up.run_idle_cycle(require_owner_approval=True)
                self.assertEqual(res.status, "pending_approval")
                merged_msg = up.merge_branch(res.branch)
                self.assertIn("Merged", merged_msg)
            finally:
                mem.close()


if __name__ == "__main__":
    unittest.main()
