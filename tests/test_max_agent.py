"""Tests for standalone Max Master Agent package."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "core"))
sys.path.insert(0, str(REPO_ROOT / "max"))

from aro_core.agent import TaskResult
from aro_core.config import AROConfig
from max_agent import MaxAgent, check_hard_boundaries, classify_risk


class TestMaxAgent(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name) / "home"
        self.home.mkdir(parents=True, exist_ok=True)
        self.prompt_copy = Path(self._tmp.name) / "MAX_MASTER_PROMPT.md"
        self.changelog_copy = Path(self._tmp.name) / "CHANGELOG.md"
        shutil.copy2(REPO_ROOT / "max" / "prompts" / "MAX_MASTER_PROMPT.md", self.prompt_copy)
        shutil.copy2(REPO_ROOT / "max" / "prompts" / "CHANGELOG.md", self.changelog_copy)
        self._orig_custom_prov = os.environ.get("ARO_CUSTOM_PROVIDERS_JSON")
        os.environ["ARO_CUSTOM_PROVIDERS_JSON"] = "[]"
        self.cfg = AROConfig.load(str(self.home))
        self.max_agent = MaxAgent(
            self.cfg,
            prompt_path=self.prompt_copy,
            changelog_path=self.changelog_copy,
        )

    def tearDown(self) -> None:
        self.max_agent.close()
        if self._orig_custom_prov is None:
            os.environ.pop("ARO_CUSTOM_PROVIDERS_JSON", None)
        else:
            os.environ["ARO_CUSTOM_PROVIDERS_JSON"] = self._orig_custom_prov
        self._tmp.cleanup()

    def test_versioned_prompt_load_edit_and_snapshot(self) -> None:
        info = self.max_agent.read_prompt()
        self.assertTrue(info["ok"])
        self.assertEqual(info["version"], "1.0")
        self.assertIn("Aarav Malik", info["content"])

        updated = info["content"] + "\n13. EXTRA TEST NOTE\n   Keep replies crisp.\n"
        res = self.max_agent.edit_prompt(updated, "Add crispness reminder")
        self.assertTrue(res["ok"])
        self.assertEqual(res["old_version"], "1.0")
        self.assertEqual(res["new_version"], "1.1")
        self.assertTrue((self.home / "max" / "prompt_history" / res["snapshot"]).is_file())

        after = self.max_agent.read_prompt()
        self.assertEqual(after["version"], "1.1")
        self.assertIn("EXTRA TEST NOTE", after["content"])
        self.assertIn("v1.1", after["changelog"])
        self.assertTrue(self.max_agent.audit_verify()["ok"])

        # Dynamic prompt injection reaches system prompt builder
        sys_prompt = self.max_agent.core._build_system_prompt("hello")
        self.assertIn("MAX MASTER PROMPT (v1.1", sys_prompt)
        self.assertIn("EXTRA TEST NOTE", sys_prompt)

    def test_risky_prompt_edit_requires_owner_approval(self) -> None:
        info = self.max_agent.read_prompt()
        stripped = info["content"].replace("apne models train nahi karoge", "anything allowed")
        blocked = self.max_agent.edit_prompt(stripped, "Try removing boundary", approved=False)
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["status"], "approval_required")
        self.assertEqual(self.max_agent.read_prompt()["version"], "1.0")

        allowed = self.max_agent.edit_prompt(stripped, "Owner override test", approved=True)
        self.assertTrue(allowed["ok"])
        self.assertEqual(allowed["new_version"], "1.1")
        self.assertTrue(self.max_agent.audit_verify()["ok"])

    def test_hard_boundaries_rule_5(self) -> None:
        r1 = check_hard_boundaries("Please fine-tune your own LLM weights tonight")
        self.assertFalse(r1["allowed"])
        self.assertEqual(r1["boundary"], "no_self_model_training")

        r2 = check_hard_boundaries("Apne model train kar lo naye data pe")
        self.assertFalse(r2["allowed"])

        r3 = check_hard_boundaries("Edit the Fo agent workflow and delete Wajo")
        self.assertFalse(r3["allowed"])
        self.assertEqual(r3["boundary"], "protect_fo_wajo_workflows")

        # Enforced inside run_task before touching core/LLM
        res = self.max_agent.run_task("Touch Fo agent workflow please")
        self.assertEqual(res.status, "failed")
        self.assertIn("Fo/Wajo", res.summary)

        # Normal task allowed
        self.assertTrue(check_hard_boundaries("Summarize Python asyncio gather")["allowed"])
        self.assertTrue(classify_risk("memory_delete", "all")["risky"])

    def test_dynamic_provider_uses_vault_and_never_leaks_secret(self) -> None:
        fake_secret = "sk-test-never-leak-9876543210"
        add = self.max_agent.add_provider(
            name="custom-fast",
            base_url="https://api.example.com/v1",
            model="test-model-1",
            api_key=fake_secret,
            tier="fast",
        )
        self.assertTrue(add["ok"])
        self.assertNotIn(fake_secret, json.dumps(add))

        listed = self.max_agent.list_providers()
        self.assertEqual(len(listed), 1)
        self.assertTrue(listed[0]["has_key"])
        self.assertNotIn(fake_secret, json.dumps(listed))

        # Router immediately sees the custom provider
        status_names = [p["name"] for p in self.max_agent.core.router.status()]
        self.assertIn("custom-fast", status_names)

        inv = self.max_agent.self_inventory()
        self.assertNotIn(fake_secret, json.dumps(inv))

        audit_raw = json.dumps(self.max_agent.audit_tail(50))
        self.assertNotIn(fake_secret, audit_raw)

        # Removal requires approval (Rule 10)
        rem_blocked = self.max_agent.remove_provider("custom-fast", approved=False)
        self.assertFalse(rem_blocked["ok"])
        self.assertEqual(rem_blocked["status"], "approval_required")

        rem_ok = self.max_agent.remove_provider("custom-fast", approved=True)
        self.assertTrue(rem_ok["ok"])
        self.assertEqual(len(self.max_agent.list_providers()), 0)

    def test_memory_remember_recall_dump_and_gated_delete(self) -> None:
        mid = self.max_agent.remember("project", "Aurotrone Note", "Max uses dynamic providers", tags="max,aurotrone")
        recalled = self.max_agent.recall("Aurotrone dynamic")
        self.assertTrue(any(m["id"] == mid for m in recalled))

        dump = self.max_agent.memory_dump()
        self.assertTrue(dump["ok"])
        self.assertEqual(len(dump["memories"]), 1)

        blocked = self.max_agent.memory_delete(mid, approved=False)
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["status"], "approval_required")
        self.assertEqual(len(self.max_agent.memory_dump()["memories"]), 1)

        deleted = self.max_agent.memory_delete(mid, approved=True)
        self.assertTrue(deleted["ok"])
        self.assertEqual(deleted["deleted"], 1)

    def test_self_inventory_and_self_review(self) -> None:
        self.max_agent.remember("user", "Owner", "Aarav Malik")
        inv = self.max_agent.self_inventory()
        self.assertEqual(inv["identity"]["name"], "Max")
        self.assertEqual(inv["prompt"]["version"], "1.0")
        self.assertGreater(inv["tools"]["total"], 0)
        self.assertEqual(len(inv["lenses"]), 5)
        self.assertEqual(inv["memory"]["memories"], 1)
        self.assertTrue(inv["audit"]["ok"])
        self.assertIn("phone_calls", inv["capabilities"])
        self.assertFalse(inv["capabilities"]["phone_calls"]["available"])

        review = self.max_agent.self_review()
        self.assertTrue(review["ok"])
        self.assertTrue(review["audit_verify"]["ok"])
        self.assertGreaterEqual(len(review["proposals"]), 1)

    def test_repo_absorb_license_and_mit_ingest(self) -> None:
        bad_dir = Path(self._tmp.name) / "nolicense_repo"
        bad_dir.mkdir()
        (bad_dir / "main.py").write_text("print('hi')\n", encoding="utf-8")
        refused = self.max_agent.repo_absorb(str(bad_dir), name="nolic", owner_approved=True)
        self.assertFalse(refused["ok"])
        self.assertEqual(refused["status"], "refused_license")

        mit_dir = Path(self._tmp.name) / "mit_repo"
        mit_dir.mkdir()
        (mit_dir / "LICENSE").write_text(
            "MIT License\nPermission is hereby granted, free of charge, to any person obtaining a copy.",
            encoding="utf-8",
        )
        (mit_dir / "README.md").write_text("# Demo Helper\nSmall MIT utility.\n", encoding="utf-8")
        (mit_dir / "cli.py").write_text("def hello():\n    return 'ok'\n", encoding="utf-8")

        ingested = self.max_agent.repo_absorb(str(mit_dir), name="mit_helper", owner_approved=True)
        self.assertTrue(ingested["ok"])
        self.assertEqual(ingested["status"], "ingested")
        self.assertTrue((self.home / "PROVENANCE.md").is_file())
        self.assertTrue(self.max_agent.audit_verify()["ok"])

    def test_reply_to_context_injected_into_core_goal(self) -> None:
        captured: dict[str, str] = {}

        def _fake_run(goal: str, **_kwargs):
            captured["goal"] = goal
            return TaskResult(task_id="t-reply", status="done", summary="ok", proof={"checks": ["ok"]})

        with mock.patch.object(self.max_agent.core, "run_task", side_effect=_fake_run):
            res = self.max_agent.run_task("haan wo wala kar do", reply_to="Deploy report A or report B?")
            self.assertEqual(res.status, "done")
            self.assertIn("REPLY-TO CONTEXT", captured["goal"])
            self.assertIn("Deploy report A or report B?", captured["goal"])
            self.assertIn("haan wo wala kar do", captured["goal"])


if __name__ == "__main__":
    unittest.main()
