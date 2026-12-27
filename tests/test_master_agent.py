"""End-to-end tests proving the unified Master Agent synthesis across all repo agent modules."""

from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "core"))

from aro_core.agent import AROAgent
from aro_core.bots import BotManager
from aro_core.config import AROConfig
from aro_core.crew import CrewAssignment, RoleCrew
from aro_core.lanes import triage_goal
from aro_core.multi_agent import Blackboard, load_role_specs, resolve_role
from aro_core.strategy import StrategyLedger


class _ScriptedRouter:
    def __init__(self, replies: list[dict]) -> None:
        self._replies = list(replies)
        self.calls: list[list[dict[str, str]]] = []

    def chat(self, messages: list[dict[str, str]], tier: str = "fast", **_kw) -> dict:
        self.calls.append(list(messages))
        item = self._replies.pop(0) if self._replies else {"action": "finish", "summary": "done", "proof": {"checks": ["ok"]}}
        return {"provider": "scripted", "model": f"test-{tier}", "content": json.dumps(item)}

    def status(self) -> list[dict]:
        return []


class TestMasterAgentSynthesis(unittest.TestCase):
    def test_single_pass_triage_and_aliases(self) -> None:
        t_code = triage_goal("Fix the bug and refactor this Python function in repo")
        self.assertEqual(t_code.primary_lens, "coder")

        t_res = triage_goal("Research latest benchmark statistics with official sources")
        self.assertEqual(t_res.primary_lens, "researcher")
        self.assertEqual(t_res.intent, "research")
        self.assertTrue(t_res.freshness_required)
        self.assertTrue(t_res.sources_required)

        t_br = triage_goal("Open browser and take a screenshot after login")
        self.assertEqual(t_br.primary_lens, "browser-operator")

        t_rev = triage_goal("Audit and review security check results")
        self.assertEqual(t_rev.primary_lens, "reviewer")

        roles = load_role_specs(ROOT / "agents")
        self.assertEqual(len(roles), 5)
        self.assertEqual(resolve_role(roles, "critic").name, "reviewer")
        self.assertEqual(resolve_role(roles, "browser_worker").name, "browser-operator")

    def test_crew_uses_canonical_agents_md_specs(self) -> None:
        seen: list[tuple[str, str]] = []
        crew = RoleCrew(lambda r, g: (seen.append((r, g)) or {"role": r}))
        crew.run_crew([CrewAssignment(role="critic", goal="verify deliverable")])
        self.assertEqual(seen[0][0], "reviewer")
        self.assertIn("Reject \"done\" without concrete proof", seen[0][1])

    def test_blackboard_migration_and_scope_partition(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "legacy_bb.db"
            conn = sqlite3.connect(str(db))
            conn.execute(
                "CREATE TABLE blackboard (id INTEGER PRIMARY KEY AUTOINCREMENT, goal_id TEXT NOT NULL, kind TEXT NOT NULL, key TEXT NOT NULL, content TEXT NOT NULL, author TEXT NOT NULL, ts REAL NOT NULL)"
            )
            conn.execute(
                "INSERT INTO blackboard (goal_id, kind, key, content, author, ts) VALUES ('g0', 'fact', 'k0', 'old', 'coder', 1.0)"
            )
            conn.commit()
            conn.close()

            bb = Blackboard(db)
            try:
                old_rows = bb.read("g0")
                self.assertEqual(old_rows[0]["scope"], "master")

                bb.write("g1", "fact", "k1", "master fact", author="researcher", scope="master")
                bb.write("g1", "handoff", "h1", "bot note", author="bot:a", scope="bot:a")
                self.assertEqual(len(bb.read("g1", scope="master")), 1)
                self.assertEqual(len(bb.read("g1", kind="handoff", scope="bot:a")), 1)
                self.assertEqual(len(bb.recent(limit=10)), 3)
            finally:
                bb.close()

    def test_strategy_ledger_absorbed_loop_detection_persists(self) -> None:
        ledger = StrategyLedger("task-loop")
        self.assertEqual(ledger.record_loop_check("shell", {"cmd": "ls"}), "ok")
        self.assertEqual(ledger.record_loop_check("shell", {"cmd": "ls"}), "ok")
        self.assertEqual(ledger.record_loop_check("shell", {"cmd": "ls"}), "nudge")

        # Round-trip through checkpoint dict and confirm next repeat escalates to stuck
        restored = StrategyLedger.from_dict(ledger.to_dict())
        self.assertEqual(restored.record_loop_check("shell", {"cmd": "ls"}), "stuck")

        # Oscillation check (A, B, A, B)
        osc = StrategyLedger("task-osc")
        self.assertEqual(osc.record_loop_check("file_read", {"path": "a"}), "ok")
        self.assertEqual(osc.record_loop_check("file_read", {"path": "b"}), "ok")
        self.assertEqual(osc.record_loop_check("file_read", {"path": "a"}), "ok")
        self.assertEqual(osc.record_loop_check("file_read", {"path": "b"}), "nudge")

    def test_master_agent_unifies_bots_prompts_blackboard_and_dag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)
            events: list[dict] = []
            router = _ScriptedRouter(
                [
                    {"action": "finish", "summary": "Reviewed code change with concrete proof.", "proof": {"checks": ["unit-ok"]}},
                    {"action": "finish", "summary": "Node 1 complete.", "proof": {"checks": ["n1"]}},
                    {"action": "finish", "summary": "Node 2 complete.", "proof": {"checks": ["n2"]}},
                ]
            )
            agent = AROAgent(cfg, router=router, emit_event=events.append)
            try:
                # Bots share the single Blackboard DB — no separate bot_blackboard.db file!
                self.assertIs(agent.bots.blackboard, agent.blackboard)
                self.assertFalse((cfg.memory_dir / "bot_blackboard.db").exists())
                agent.bots.create("alpha", persona="Helper A")
                agent.bots.create("beta", persona="Helper B")
                ho = agent.bots.handoff(goal_id="g-bot", from_bot="alpha", to_bot="beta", message="pass note")
                self.assertTrue(ho["ok"])
                self.assertEqual(len(agent.blackboard.read("g-bot", scope="bot:alpha")), 1)

                # Prompt templates + Capability Lens are injected into system prompt
                prompt = agent._build_system_prompt("Fix bug in code", active_lens="coder")
                self.assertIn("autonomous personal AI operator", prompt)
                self.assertIn("Never mention internal step/token/budget limits", prompt)
                self.assertIn("Active Capability Lens: coder", prompt)

                # Single task emits lens_selected, blackboard_write, review_verdict
                res = agent.run_task("Review this patch and verify proof")
                self.assertEqual(res.status, "done")
                ev_types = {e["type"] for e in events}
                self.assertIn("lens_selected", ev_types)
                self.assertIn("blackboard_write", ev_types)
                self.assertIn("review_verdict", ev_types)

                # DAG executes via unified Master Agent with alias resolution (critic -> reviewer)
                dag_res = agent.run_dag(
                    "dag-1",
                    [
                        {"node_id": "n1", "role": "researcher", "goal": "Collect primary facts"},
                        {"node_id": "n2", "role": "critic", "goal": "Verify evidence", "depends_on": ["n1"]},
                    ],
                    require_tests_passed=True,
                )
                self.assertEqual(dag_res["status"], "done")
                self.assertEqual(dag_res["exec_order"], ["n1", "n2"])

                st = agent.master_status()
                self.assertEqual(len(st["lenses"]), 5)
                self.assertTrue(st["recent_blackboard"])
                self.assertEqual(st["last_budget"]["llm_calls_used"], 2)
            finally:
                agent.close()


if __name__ == "__main__":
    unittest.main()
