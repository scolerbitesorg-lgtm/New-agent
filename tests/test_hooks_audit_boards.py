"""Hooks, tamper-evident audit log, and boards/decisions (OpenClaw parity features)."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "core"))

from aro_core.audit import AuditLog, args_digest
from aro_core.boards import BoardStore
from aro_core.config import AROConfig
from aro_core.hooks import HookManager


class TestHooks(unittest.TestCase):
    def test_block_rewrite_and_after_note(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "hooks.json"
            cfg_path.write_text(
                json.dumps(
                    {
                        "hooks": [
                            {"id": "no-push", "event": "before_tool", "tool": "shell", "when": {"args_contains": "git push"}, "action": "block", "reason": "no pushing"},
                            {"id": "force-lang", "event": "before_tool", "tool": "code_run", "action": "rewrite", "when": {"set_args": {"language": "python"}}, "reason": "python only"},
                            {"id": "note-writes", "event": "after_tool", "tool": "file_write", "action": "note", "reason": "write recorded"},
                        ]
                    }
                ),
                encoding="utf-8",
            )
            hooks = HookManager(cfg_path)

            blocked = hooks.before_tool("shell", {"command": "git push origin main"})
            self.assertEqual(blocked.action, "block")
            self.assertIn("no pushing", blocked.reason)

            allowed = hooks.before_tool("shell", {"command": "ls -la"})
            self.assertEqual(allowed.action, "allow")

            rewritten = hooks.before_tool("code_run", {"code": "print(1)", "language": "bash"})
            self.assertEqual(rewritten.action, "rewrite")
            self.assertEqual(rewritten.args["language"], "python")

            self.assertEqual(hooks.after_tool("file_write", {}, {"ok": True}), ["write recorded"])
            self.assertEqual(hooks.after_tool("file_read", {}, {"ok": True}), [])

    def test_broken_hooks_file_is_ignored_not_fatal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "hooks.json"
            p.write_text("{not json", encoding="utf-8")
            hooks = HookManager(p)
            self.assertEqual(hooks.before_tool("shell", {"command": "rm -rf /"}).action, "allow")


class TestAuditLog(unittest.TestCase):
    def test_chain_verifies_and_detects_tampering(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log = AuditLog(Path(tmp) / "logs" / "audit.jsonl")
            log.record_tool_call("file_write", {"path": "a.txt"}, {"ok": True, "output": "ok"})
            log.record_tool_call("shell", {"command": "ls"}, {"ok": False, "error": "boom"})
            log.record("custom", note="hello")

            v = log.verify()
            self.assertTrue(v["ok"], v)
            self.assertEqual(v["entries"], 3)

            rows = [json.loads(l) for l in (Path(tmp) / "logs" / "audit.jsonl").read_text().splitlines()]
            self.assertEqual([r["seq"] for r in rows], [1, 2, 3])
            self.assertNotIn("command", rows[1], "argument keys must not be stored in clear")
            self.assertNotIn("ls", [v for k, v in rows[1].items() if k == "args_sha256"], "arguments must be hashed")
            self.assertEqual(rows[1]["args_sha256"], args_digest({"command": "ls"}))

            # Tamper: change the recorded tool name of entry 2
            rows[1]["tool"] = "file_read"
            path = Path(tmp) / "logs" / "audit.jsonl"
            path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
            v2 = log.verify()
            self.assertFalse(v2["ok"])
            self.assertEqual(v2["first_bad_seq"], 2)

    def test_tail_returns_latest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log = AuditLog(Path(tmp) / "audit.jsonl")
            for i in range(5):
                log.record("t", i=i)
            tail = log.tail(2)
            self.assertEqual([r["i"] for r in tail], [3, 4])


class TestBoards(unittest.TestCase):
    def test_boards_and_decisions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = BoardStore(tmp)
            self.assertTrue(store.create_board("Launch Plan")["ok"])
            self.assertFalse(store.create_board("Launch Plan")["ok"], "duplicate board refused")
            item = store.add_item("launch-plan", "Ship v1", "todo")["item"]
            self.assertEqual(store.list_items("launch-plan")["items"][0]["title"], "Ship v1")
            moved = store.move_item("launch-plan", item["id"], "done")
            self.assertEqual(moved["item"]["status"], "done")
            self.assertFalse(store.move_item("launch-plan", item["id"], "nonsense")["ok"])
            self.assertFalse(store.add_item("ghost", "x")["ok"])

            self.assertTrue(store.log_decision("sandbox", "bwrap default", "no daemon", ["security"])["ok"])
            self.assertFalse(store.log_decision("", "x")["ok"])
            decisions = store.list_decisions()
            self.assertEqual(decisions[0]["decision"], "bwrap default")
            self.assertEqual(decisions[0]["tags"], ["security"])


class TestExecutorWiring(unittest.TestCase):
    def test_hook_blocks_tool_before_it_runs_and_audit_records_every_call(self) -> None:
        from aro_core.agent import AROAgent

        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)
            (cfg.home / "hooks.json").write_text(
                json.dumps(
                    {
                        "hooks": [
                            {"id": "no-txt", "event": "before_tool", "tool": "file_write", "when": {"args_contains": "forbidden.txt"}, "action": "block", "reason": "blocked by test hook"}
                        ]
                    }
                ),
                encoding="utf-8",
            )
            agent = AROAgent(cfg)
            try:
                executor = agent._make_executor() if hasattr(agent, "_make_executor") else None
                if executor is None:
                    from aro_core.tools import ToolContext, ToolExecutor

                    ctx = ToolContext(cfg, agent.memory, agent.skills, agent.vault, agent.redactor, agent.browsers)
                    executor = ToolExecutor(ctx)

                blocked = executor.execute("file_write", {"path": "forbidden.txt", "content": "x"})
                self.assertFalse(blocked["ok"])
                self.assertIn("Blocked by owner hook", blocked["error"])
                self.assertFalse((cfg.home / "workspace" / "forbidden.txt").exists())

                ok = executor.execute("file_write", {"path": "allowed.txt", "content": "hello"})
                self.assertTrue(ok["ok"], ok)

                log = AuditLog(cfg.home / "logs" / "audit.jsonl")
                rows = log.tail(10)
                self.assertEqual(len(rows), 2)
                self.assertEqual(rows[0]["tool"], "file_write")
                self.assertFalse(rows[0]["ok"])
                self.assertTrue(rows[1]["ok"])
                self.assertTrue(log.verify()["ok"])
            finally:
                agent.close()


if __name__ == "__main__":
    unittest.main()
