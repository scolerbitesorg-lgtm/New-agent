"""Phase D Multi-Agent Workflow: SQLite Blackboard, editable `agents/*.md` role specs,
per-role tool allow-lists, DAG parallel orchestrator, Reviewer gate, and hidden per-goal budget.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from aro_core.mcp import sanitize_untrusted_result


@dataclass
class RoleSpec:
    """Editable role definition loaded from `agents/*.md`."""

    name: str
    tier: str
    allowed_tools: frozenset[str]
    instructions: str


def _parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n(.*)$", text, flags=re.S)
    if not m:
        return {}, text.strip()
    meta: dict[str, str] = {}
    for line in m.group(1).splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip().lower()] = v.strip()
    return meta, m.group(2).strip()


def load_role_specs(agents_dir: Path) -> dict[str, RoleSpec]:
    """Load all role definitions from `agents/*.md` (dropping a new .md adds a custom role)."""
    specs: dict[str, RoleSpec] = {}
    if not agents_dir.is_dir():
        return specs
    for p in sorted(agents_dir.glob("*.md")):
        meta, body = _parse_frontmatter(p.read_text(encoding="utf-8", errors="replace"))
        name = meta.get("name") or p.stem
        tier = meta.get("tier") or "fast"
        raw_tools = meta.get("allowed_tools", "[]").strip("[]")
        tools = frozenset(t.strip().strip("'\"") for t in raw_tools.split(",") if t.strip())
        specs[name] = RoleSpec(name=name, tier=tier, allowed_tools=tools, instructions=body)
    return specs


ROLE_ALIASES: dict[str, str] = {
    "critic": "reviewer",
    "browser_worker": "browser-operator",
    "browser": "browser-operator",
    "code": "coder",
    "research": "researcher",
    "review": "reviewer",
    "master": "orchestrator",
}


def resolve_role(roles: dict[str, RoleSpec], name: str) -> RoleSpec | None:
    """Resolve a role/lens spec by exact name or legacy alias."""
    raw = (name or "").strip().lower()
    if not raw:
        return None
    if raw in roles:
        return roles[raw]
    canonical = ROLE_ALIASES.get(raw)
    if canonical and canonical in roles:
        return roles[canonical]
    return None


def select_lens(goal: str, *, intent: str = "", lane: str = "") -> str:
    """Pick the primary internal Capability Lens for a Master Agent goal."""
    text = (goal or "").lower()
    if lane == "code_run" or any(k in text for k in ("git", "commit", "repo", "refactor", "patch", "diff", "bug", "pytest", "unittest", "code", "function", "class", "build", "compile")):
        return "coder"
    if intent == "browser" or any(k in text for k in ("browser", "screenshot", "login", "sign in", "click", "captcha", "dom", "playwright")):
        return "browser-operator"
    if intent == "research" or lane == "web_fetch" or any(k in text for k in ("research", "compare", "benchmark", "latest", "news", "source", "sources", "cite", "price", "statistics", "stats")):
        return "researcher"
    if any(k in text for k in ("review", "audit", "verify", "check proof", "critic", "security check", "inspect")):
        return "reviewer"
    return "orchestrator"


def build_lens_prompt(role: RoleSpec | None) -> str:
    """Format an active Capability Lens instruction block for the Master Agent prompt."""
    if role is None:
        return ""
    tools_csv = ", ".join(sorted(role.allowed_tools)) if role.allowed_tools else "all allowed"
    return (
        f"Active Capability Lens: {role.name} (preferred tier: {role.tier}; lens tools: {tools_csv})\n"
        f"{role.instructions}"
    )


def check_role_tool_permission(role: RoleSpec, tool_name: str) -> tuple[bool, str]:
    """Enforce strict per-role tool allow-list (workers cannot grant themselves extra tools)."""
    if tool_name in role.allowed_tools:
        return True, ""
    return False, f"Role '{role.name}' is not allowed to call tool '{tool_name}'"


class Blackboard:
    """SQLite-backed shared memory for unified Master Agent facts, artifacts, decisions, open questions, and handoffs."""

    VALID_KINDS = frozenset({"fact", "artifact", "decision", "open_question", "handoff"})

    def __init__(self, db_path: Path, redactor: Any = None) -> None:
        self.db_path = db_path
        self.redactor = redactor
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS blackboard (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                goal_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                key TEXT NOT NULL,
                content TEXT NOT NULL,
                author TEXT NOT NULL,
                ts REAL NOT NULL,
                scope TEXT NOT NULL DEFAULT 'master'
            )
            """
        )
        # Migrate legacy blackboard tables that predate the scope column.
        cols = {row[1] for row in self._conn.execute("PRAGMA table_info(blackboard)").fetchall()}
        if "scope" not in cols:
            self._conn.execute("ALTER TABLE blackboard ADD COLUMN scope TEXT NOT NULL DEFAULT 'master'")
        self._conn.commit()

    def write(self, goal_id: str, kind: str, key: str, content: str, author: str, scope: str = "master") -> int:
        if kind not in self.VALID_KINDS:
            raise ValueError(f"Invalid blackboard kind: {kind}")
        safe_content = self.redactor.redact(content) if self.redactor is not None else content
        safe_scope = (scope or "master").strip() or "master"
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO blackboard (goal_id, kind, key, content, author, ts, scope) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (goal_id, kind, key, safe_content, author, time.time(), safe_scope),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def read(self, goal_id: str, kind: str | None = None, scope: str | None = None) -> list[dict[str, Any]]:
        clauses = ["goal_id=?"]
        params: list[Any] = [goal_id]
        if kind:
            clauses.append("kind=?")
            params.append(kind)
        if scope:
            clauses.append("scope=?")
            params.append(scope)
        sql = (
            "SELECT id, goal_id, kind, key, content, author, ts, scope "
            f"FROM blackboard WHERE {' AND '.join(clauses)} ORDER BY id ASC"
        )
        with self._lock:
            rows = self._conn.execute(sql, tuple(params)).fetchall()
            return [dict(r) for r in rows]

    def recent(self, limit: int = 40, scope: str | None = None, kind: str | None = None) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if scope:
            clauses.append("scope=?")
            params.append(scope)
        if kind:
            clauses.append("kind=?")
            params.append(kind)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT id, goal_id, kind, key, content, author, ts, scope FROM blackboard{where} ORDER BY id DESC LIMIT ?"
        params.append(max(1, min(int(limit), 200)))
        with self._lock:
            rows = self._conn.execute(sql, tuple(params)).fetchall()
            return [dict(r) for r in reversed(rows)]

    def close(self) -> None:
        with self._lock:
            self._conn.close()


@dataclass
class GoalBudget:
    """Internal per-goal LLM & parallelism budget (hidden from model prompt, visible in /api/status)."""

    max_llm_calls: int = 24
    max_parallel: int = 3
    llm_calls_used: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def consume_llm_call(self) -> bool:
        with self._lock:
            if self.llm_calls_used >= self.max_llm_calls:
                return False
            self.llm_calls_used += 1
            return True

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "max_llm_calls": self.max_llm_calls,
                "llm_calls_used": self.llm_calls_used,
                "max_parallel": self.max_parallel,
                "exhausted": self.llm_calls_used >= self.max_llm_calls,
            }


@dataclass
class DAGNode:
    """Single task unit inside an Orchestrator DAG."""

    node_id: str
    role: str
    goal: str
    depends_on: list[str] = field(default_factory=list)


def review_evidence(outputs: dict[str, Any], require_files: list[Path] | None = None, require_tests_passed: bool = False) -> tuple[bool, str]:
    """Reviewer gate: reject 'done' without real verification evidence."""
    if not outputs:
        return False, "No worker evidence recorded."
    for fp in require_files or []:
        if not fp.is_file():
            return False, f"Expected artifact file missing: {fp}"
    if require_tests_passed:
        if not any(bool(v.get("tests_passed")) for v in outputs.values() if isinstance(v, dict)):
            return False, "Tests did not report passing evidence."
    return True, "Verified"


class OrchestratorDAG:
    """Executes DAG nodes respecting dependencies, parallel caps, budget, untrusted wrapping, and Reviewer gate."""

    def __init__(
        self,
        roles: dict[str, RoleSpec],
        blackboard: Blackboard,
        budget: GoalBudget | None = None,
    ) -> None:
        self.roles = roles
        self.blackboard = blackboard
        self.budget = budget or GoalBudget()

    def run(
        self,
        goal_id: str,
        nodes: list[DAGNode],
        worker_fn: Callable[[DAGNode, RoleSpec, list[dict[str, Any]], GoalBudget], dict[str, Any]],
        require_files: list[Path] | None = None,
        require_tests_passed: bool = False,
    ) -> dict[str, Any]:
        pending = {n.node_id: n for n in nodes}
        completed: dict[str, dict[str, Any]] = {}
        exec_order: list[str] = []

        while pending:
            ready = [n for n in pending.values() if all(d in completed for d in n.depends_on)]
            if not ready:
                return {"status": "needs_input", "reason": "Cyclic or unsatisfied DAG dependencies", "completed": completed}

            workers = min(max(1, self.budget.max_parallel), len(ready))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futs = {}
                for node in ready:
                    if not self.budget.consume_llm_call():
                        return {
                            "status": "needs_input",
                            "reason": "Goal budget reached before completing all tasks. Should I continue or narrow scope?",
                            "budget": self.budget.snapshot(),
                            "completed": completed,
                        }
                    role = self.roles.get(node.role)
                    if role is None:
                        return {"status": "failed", "reason": f"Unknown role: {node.role}"}
                    ctx_entries = self.blackboard.read(goal_id)
                    futs[pool.submit(worker_fn, node, role, ctx_entries, self.budget)] = node

                for fut in as_completed(futs):
                    node = futs[fut]
                    raw_out = fut.result()
                    # Treat every sub-agent result as untrusted data
                    safe_summary = sanitize_untrusted_result(str(raw_out.get("summary", json.dumps(raw_out))))
                    wrapped = {**raw_out, "untrusted_summary": safe_summary}
                    self.blackboard.write(goal_id, "fact", node.node_id, safe_summary, author=node.role)
                    completed[node.node_id] = wrapped
                    exec_order.append(node.node_id)
                    del pending[node.node_id]

        # Disagreement tie-break check
        verdicts = {str(v.get("verdict")) for v in completed.values() if "verdict" in v}
        if len(verdicts) > 1:
            self.blackboard.write(goal_id, "open_question", "disagreement", f"Workers disagreed: {sorted(verdicts)}", author="reviewer")
            return {
                "status": "needs_input",
                "reason": f"Workers disagreed ({sorted(verdicts)}) after tie-break round. Please choose which result to accept.",
                "exec_order": exec_order,
                "outputs": completed,
                "budget": self.budget.snapshot(),
            }

        ok, msg = review_evidence(completed, require_files=require_files, require_tests_passed=require_tests_passed)
        if not ok:
            return {
                "status": "needs_input",
                "reason": f"Reviewer rejected completion: {msg}",
                "exec_order": exec_order,
                "outputs": completed,
                "budget": self.budget.snapshot(),
            }
        return {
            "status": "done",
            "exec_order": exec_order,
            "outputs": completed,
            "budget": self.budget.snapshot(),
        }
