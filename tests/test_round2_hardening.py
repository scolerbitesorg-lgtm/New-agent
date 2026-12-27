"""Round 2 hardening & feature verification tests (Items 1, 3, 4, 5, 6, 7, 8)."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "core"))

from aro_core.agent import AROAgent, LoopDetector
from aro_core.computer import extract_document, write_pdf
from aro_core.config import AROConfig
from aro_core.integrations import IntegrationsRunner
from aro_core.provider_catalog import CATALOG, PROVIDER_SPECS
from aro_core.research import classify_intent, filter_junk_results, unwrap_ddg_url, validate_research_answer
from aro_core.router import ModelRouter
from aro_core.safety import OneTimeApprovalStore, evaluate_tool_call
from aro_core.skills import SkillRegistry
from aro_core.tools import ToolContext, ToolExecutor
from aro_core.vault import SecretRedactor, SecretVault


class _Over45StepsRouter:
    """Runs 46 real tool steps before finishing to prove the old 40-step limit is gone."""

    def __init__(self) -> None:
        self.count = 0

    def status(self):
        return []

    def chat(self, messages, tier="fast"):
        self.count += 1
        if self.count <= 45:
            return {
                "provider": "mock",
                "model": "m",
                "content": json.dumps(
                    {
                        "thought": f"Step {self.count}",
                        "action": "tool",
                        "tool": "file_list",
                        "args": {"path": str(Path.cwd()), "tag": self.count},
                    }
                ),
            }
        return {
            "provider": "mock",
            "model": "m",
            "content": json.dumps({"thought": "Finished past step 45", "action": "finish", "summary": "Completed 46 steps cleanly"}),
        }


class _StuckLoopRouter:
    def status(self):
        return []

    def chat(self, messages, tier="fast"):
        return {
            "provider": "mock",
            "model": "m",
            "content": json.dumps({"thought": "Repeating", "action": "tool", "tool": "file_list", "args": {"path": "."}}),
        }


class TestRound2Hardening(unittest.TestCase):
    def test_no_40_step_limit_and_loop_detector(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"ARO_FILE_ALLOWED_DIRS": str(Path.cwd())}, clear=False):
            cfg = AROConfig.load(tmp)
            agent = AROAgent(cfg, router=_Over45StepsRouter())
            try:
                res = agent.run_task("Run multi-step check")
                self.assertEqual(res.status, "done")
                self.assertEqual(res.steps_taken, 46)
            finally:
                agent.close()

        # Loop detector must nudge once then pause on owner input
        with tempfile.TemporaryDirectory() as tmp2:
            cfg2 = AROConfig.load(tmp2)
            agent2 = AROAgent(cfg2, router=_StuckLoopRouter())
            try:
                res2 = agent2.run_task("Repeat forever")
                self.assertEqual(res2.status, "needs_input")
                self.assertIn("looping", res2.summary.lower())
            finally:
                agent2.close()

        ld = LoopDetector()
        self.assertEqual(ld.record("a", {"x": 1}), "ok")
        self.assertEqual(ld.record("b", {"x": 2}), "ok")
        self.assertEqual(ld.record("a", {"x": 1}), "ok")
        self.assertEqual(ld.record("b", {"x": 2}), "nudge")

    def test_owner_stop_halts_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)
            agent = AROAgent(cfg, router=_StuckLoopRouter())
            try:
                agent.stop("task-stop-me")
                res = agent.run_task("Long task", task_id="task-stop-me")
                self.assertEqual(res.status, "stopped")
            finally:
                agent.close()

    def test_research_quality_and_junk_filter(self) -> None:
        raw_ddg = "//duckduckgo.com/l/?uddg=https%3A%2F%2Fdocs.python.org%2F3%2F"
        self.assertEqual(unwrap_ddg_url(raw_ddg), "https://docs.python.org/3/")

        filtered = filter_junk_results(
            [
                {"title": "Spam Pin", "url": "https://pinterest.com/pin/123"},
                {"title": "Python Docs", "url": raw_ddg},
                {"title": "Python Docs Duplicate", "url": "https://docs.python.org/3/"},
                {"title": "", "url": "https://empty.org"},
            ]
        )
        self.assertEqual(len(filtered), 1)
        self.assertEqual(filtered[0]["url"], "https://docs.python.org/3/")

        bad = validate_research_answer("Aap khud check kar lo online.", require_grounding=True)
        self.assertFalse(bad["ok"])
        link_first = validate_research_answer("https://example.org reported 42% in 2026.", require_grounding=True)
        self.assertFalse(link_first["ok"])
        good = validate_research_answer(
            "In 2026, benchmark accuracy reached 94.5% across 100 tasks. Source: https://example.org/report",
            require_grounding=True,
        )
        self.assertTrue(good["ok"])

        # Greetings & browser tasks must NEVER trigger research grounding
        self.assertEqual(classify_intent("Namaste bhai!"), "greeting")
        self.assertEqual(classify_intent("Open site and take screenshot of price"), "browser")
        self.assertEqual(classify_intent("Research latest benchmark stats with source"), "research")

    def test_skills_vault_40_plus_and_integrations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)
            reg = SkillRegistry(cfg)
            all_skills = reg.list_skills(include_vault=True)
            self.assertGreaterEqual(len(all_skills), 40)
            hits = reg.search_vault("github", limit=5)
            self.assertTrue(any("github" in s.name.lower() for s in hits))

            vault = SecretVault(cfg.vault_dir)
            runner = IntegrationsRunner(vault)
            gh_stat = runner.github("status")
            self.assertIn("gh_cli", gh_stat)

            sheet = cfg.artifacts_dir / "items.csv"
            runner.sheets("write", str(sheet), ["name", "qty"], [["pen", 2]])
            runner.sheets("append", str(sheet), rows=[["book", 5]])
            read_back = runner.sheets("read", str(sheet))
            self.assertEqual(read_back["rows_count"], 3)

            ics = runner.create_calendar_ics(cfg.artifacts_dir / "meet.ics", "ARO Sync", "20261220T090000Z", "20261220T093000Z")
            self.assertIn("BEGIN:VCALENDAR", Path(ics).read_text(encoding="utf-8"))

    def test_provider_catalog_100_plus_and_skip_unkeyed(self) -> None:
        self.assertGreaterEqual(len(PROVIDER_SPECS), 20)
        self.assertGreaterEqual(len(CATALOG), 100)

        # Ensure unkeyed providers are NEVER attempted
        with patch.dict(os.environ, {}, clear=True):
            router = ModelRouter()
            self.assertEqual(router._candidate_calls("fast"), [])
            self.assertEqual(router.status(configured_only=True), [])

    def test_security_shell_chaining_one_time_delete_and_token_redaction(self) -> None:
        self.assertEqual(evaluate_tool_call("shell", {"command": "ls; rm -rf /tmp/x"}).decision, "approve")
        self.assertEqual(evaluate_tool_call("shell", {"command": "rm file.txt"}).decision, "approve")
        self.assertEqual(evaluate_tool_call("email_action", {"action": "send", "to": "a@b.com"}).decision, "approve")

        store = OneTimeApprovalStore()
        args = {"command": "rm old.txt"}
        store.grant_once("shell", args)
        self.assertTrue(store.consume("shell", args))
        self.assertFalse(store.consume("shell", args))  # Single-use only!

        redactor = SecretRedactor()
        leaked = "key=AIzaSyAbCdEfGhIjKlMnOpQrStUvWxYz1234 gh=ghp_1234567890abcdefghij123456"
        scrubbed = redactor.redact(leaked)
        self.assertNotIn("AIzaSy", scrubbed)
        self.assertNotIn("ghp_", scrubbed)

        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)
            agent = AROAgent(cfg)
            ctx = ToolContext(cfg, agent.memory, agent.skills, agent.vault, agent.redactor, agent.browsers)
            ex = ToolExecutor(ctx)
            try:
                # Shell chaining must be refused without approval
                blocked = ex.execute("shell", {"command": "echo hi; echo pwned"})
                self.assertFalse(blocked["ok"])
            finally:
                agent.close()

    def test_stdlib_pdf_write_and_read_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "summary.pdf"
            write_pdf(pdf_path, "ARO Live PDF", ["Quarter 4 Revenue: $12,500", "Date: 2026-12-19"])
            self.assertTrue(pdf_path.is_file())
            self.assertTrue(pdf_path.read_bytes().startswith(b"%PDF-1.4"))

            doc = extract_document(pdf_path)
            self.assertEqual(doc["format"], "pdf")
            self.assertIn("ARO Live PDF", doc["text"])
            self.assertIn("12,500", doc["text"])

    def test_no_stale_answer_bleeds_across_tasks(self) -> None:
        class _EchoRouter:
            def status(self):
                return []

            def chat(self, messages, tier="fast"):
                last_goal = messages[1]["content"]
                return {
                    "provider": "mock",
                    "model": "m",
                    "content": json.dumps(
                        {
                            "thought": "fresh turn",
                            "action": "finish",
                            "summary": f"Reply exclusively for: {last_goal}",
                        }
                    ),
                }

        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)
            seen_events = []
            agent = AROAgent(cfg, router=_EchoRouter(), emit_event=seen_events.append)
            try:
                r1 = agent.run_task("First secret topic ALPHA")
                r2 = agent.run_task("Second topic BETA")
                self.assertIn("ALPHA", r1.summary)
                self.assertNotIn("BETA", r1.summary)
                self.assertIn("BETA", r2.summary)
                self.assertNotIn("ALPHA", r2.summary)
                # Ensure internal thought/reasoning is NEVER emitted to user-facing events
                for ev in seen_events:
                    self.assertNotIn("thought", ev)
            finally:
                agent.close()


if __name__ == "__main__":
    unittest.main()
