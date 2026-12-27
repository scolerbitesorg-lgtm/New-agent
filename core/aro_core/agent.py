"""ARO autonomous agent loop: Plan -> Skill Check -> Act -> Verify -> Critic -> Prove -> Learn.

Combines:
- Agent Zero (`agent0ai/agent-zero`, MIT): DirtyJson repair, parallel subagents, steering queue
- Hermes Agent (`NousResearch/hermes-agent`, MIT): skill-first lookup, trajectory export, backoff
- OpenClaw (`openclaw/openclaw`, MIT): Markdown-as-config persona & proactive goal queue
"""

from __future__ import annotations

import inspect
import json
import os
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from aro_core.automation import CronStore, HeartbeatRunner
from aro_core.bots import BotManager
from aro_core.browser import BrowserPool
from aro_core.browser_live import TakeoverController
from aro_core.channels_core import ChannelSecurity, IdentityHub
from aro_core.config import AROConfig
from aro_core.context_mgr import summarize_old_steps
from aro_core.dirty_json import parse_agent_json
from aro_core.lanes import LANE_SCHEMAS, classify_lane, execute_deterministic_lane, triage_goal, validate_action_schema
from aro_core.multi_agent import (
    Blackboard,
    DAGNode,
    GoalBudget,
    OrchestratorDAG,
    build_lens_prompt,
    load_role_specs,
    resolve_role,
)
from aro_core.model_caps import ModelCapabilityRegistry
from aro_core.undo import UndoJournal
from aro_core.memory import MemoryStore
from aro_core.memory_enhanced import UserModel, ai_filter_memories, hybrid_rank_memories, propose_memory_nudges
from aro_core.monitor import run_self_check
from aro_core.pipeline import run_parallel_tasks
from aro_core.projects import ProjectManager, load_project_context
from aro_core.research import classify_intent, validate_research_answer, wants_sources
from aro_core.router import ModelRouter
from aro_core.safety import resolve_approval_mode
from aro_core.skills import SkillRegistry
from aro_core.strategy import StrategyLedger, jittered_strategy_backoff
from aro_core.tools import TOOL_DESCRIPTIONS, ToolContext, ToolExecutor, build_tool_schemas
from aro_core.toolsets import ToolsetManager, get_tool_meta, select_toolsets_for_goal
from aro_core.vault import SecretRedactor, SecretVault


class LoopDetector:
    """Detects stuck repeated or oscillating tool calls (replacing arbitrary step limits)."""

    def __init__(self) -> None:
        self._history: list[str] = []
        self._nudged = False

    def record(self, tool_name: str, args: dict[str, Any]) -> str:
        """Return 'ok', 'nudge' (force strategy change), or 'stuck' (ask owner)."""
        sig = f"{tool_name}:{json.dumps(args, sort_keys=True, ensure_ascii=False)}"
        self._history.append(sig)
        if len(self._history) > 12:
            self._history = self._history[-12:]

        repeated = len(self._history) >= 3 and self._history[-1] == self._history[-2] == self._history[-3]
        oscillating = (
            len(self._history) >= 4
            and self._history[-1] == self._history[-3]
            and self._history[-2] == self._history[-4]
            and self._history[-1] != self._history[-2]
        )
        if repeated or oscillating:
            if not self._nudged:
                self._nudged = True
                return "nudge"
            return "stuck"
        self._nudged = False
        return "ok"


def extract_json_object(text: str) -> dict[str, Any]:
    """Parse structured JSON from raw/dirty LLM output using Agent Zero's DirtyJson."""
    return parse_agent_json(text)


@dataclass
class TaskResult:
    """Final outcome of an ARO task execution."""

    task_id: str
    status: str  # "done" | "failed" | "needs_input"
    summary: str
    proof: dict[str, Any] = field(default_factory=dict)
    steps_taken: int = 0
    provider_used: str = ""


class SteeringQueue:
    """Thread-safe queue for mid-task owner messages and live steering without blocking."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._queues: dict[str, list[str]] = {}

    def push(self, task_id: str, message: str) -> None:
        with self._lock:
            self._queues.setdefault(task_id, []).append(message.strip())

    def drain(self, task_id: str) -> list[str]:
        with self._lock:
            msgs = self._queues.pop(task_id, [])
            return [m for m in msgs if m]


class GoalQueue:
    """Persistent proactive goal backlog stored in /agent/tasks/goal_queue.json."""

    def __init__(self, queue_path: Path) -> None:
        self.queue_path = queue_path
        self._lock = threading.Lock()

    def _load(self) -> list[dict[str, Any]]:
        if not self.queue_path.is_file():
            return []
        try:
            return json.loads(self.queue_path.read_text(encoding="utf-8"))
        except Exception:
            return []

    def _save(self, items: list[dict[str, Any]]) -> None:
        self.queue_path.parent.mkdir(parents=True, exist_ok=True)
        self.queue_path.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")

    def add(self, goal: str, priority: int = 5, source: str = "owner") -> dict[str, Any]:
        with self._lock:
            items = self._load()
            entry = {
                "id": f"goal-{uuid.uuid4().hex[:8]}",
                "goal": goal.strip(),
                "priority": priority,
                "source": source,
                "status": "pending",
                "created_at": time.time(),
            }
            items.append(entry)
            items.sort(key=lambda x: int(x.get("priority", 5)))
            self._save(items)
            return entry

    def pop_next(self) -> dict[str, Any] | None:
        with self._lock:
            items = self._load()
            for item in items:
                if item.get("status") == "pending":
                    item["status"] = "running"
                    self._save(items)
                    return item
            return None

    def mark_done(self, goal_id: str, status: str = "done") -> None:
        with self._lock:
            items = self._load()
            for item in items:
                if item.get("id") == goal_id:
                    item["status"] = status
            self._save(items)

    def list_all(self) -> list[dict[str, Any]]:
        with self._lock:
            return self._load()


def normalize_proof(raw: Any) -> dict[str, list[str]]:
    """Defensively normalize arbitrary model `proof` field into safe dict-of-string-lists (R4)."""
    if not isinstance(raw, dict):
        return {"files": [], "screenshots": [], "checks": []}
    def _one(x: Any) -> str:
        # Models sometimes emit proof entries as dicts ({"path": "a.txt"}) or as a
        # stringified dict ("{'path': 'a.txt'}"). Reduce those to the path itself so
        # the deliverable gate checks a real file instead of failing on formatting.
        if isinstance(x, dict):
            for key in ("path", "file", "name", "url"):
                if x.get(key):
                    return str(x[key]).strip()
            return ""
        text = str(x).strip()
        if text.startswith("{") and ("'path'" in text or '"path"' in text):
            m = re.search(r"['\"]path['\"]\s*:\s*['\"]([^'\"]+)['\"]", text)
            if m:
                return m.group(1).strip()
        return text

    out: dict[str, list[str]] = {}
    for key in ("files", "screenshots", "checks", "sources"):
        val = raw.get(key)
        if isinstance(val, list):
            out[key] = [v for v in (_one(x) for x in val if x is not None) if v]
        elif isinstance(val, (str, dict)) and val:
            one = _one(val)
            out[key] = [one] if one else []
        else:
            out[key] = []
    return out


class ApprovalBroker:
    """Thread-safe coordinator for owner approvals via Web UI, Telegram, or interactive TTY (R1).

    Never hangs when no approver is connected: immediately denies with clear reason so the agent
    can pivot to an alternative or finish as `needs_input`.
    """

    def __init__(self, has_approver_fn: Callable[[], bool] | None = None) -> None:
        self._lock = threading.Lock()
        self._waiters: dict[str, dict[str, Any]] = {}
        self.has_approver_fn = has_approver_fn
        self._external_connected: bool | None = None
        self._external_via: list[str] = []

    def set_external_status(self, connected: bool, via: list[str] | None = None) -> dict[str, Any]:
        """Update approver connectivity from Gateway RPC; deny all pending waiters if disconnected mid-wait."""
        to_cancel: list[dict[str, Any]] = []
        with self._lock:
            self._external_connected = bool(connected)
            self._external_via = [str(v) for v in (via or [])]
            if not connected:
                to_cancel = list(self._waiters.values())
                self._waiters.clear()
        for entry in to_cancel:
            entry["approved"] = False
            entry["event"].set()
        return {"connected": self._external_connected, "via": list(self._external_via), "cancelled": len(to_cancel)}

    def approver_connected(self) -> bool:
        if self.has_approver_fn is not None:
            return bool(self.has_approver_fn())
        if self._external_connected is not None:
            return bool(self._external_connected)
        env_flag = os.environ.get("ARO_APPROVER_CONNECTED", "").strip().lower()
        if env_flag in ("1", "true", "yes"):
            return True
        if env_flag in ("0", "false", "no"):
            return False
        import sys as _sys
        return bool(getattr(_sys.stdin, "isatty", lambda: False)())

    def request(
        self,
        emit: Callable[[dict[str, Any]], None],
        task_id: str,
        tool: str,
        args: dict[str, Any],
        reason: str,
        timeout: int | None = None,
    ) -> bool:
        if not self.approver_connected():
            emit(
                {
                    "type": "approval_skipped_no_approver",
                    "task_id": task_id,
                    "tool": tool,
                    "reason": f"No approver connected; denied immediately: {reason}",
                }
            )
            return False
        wait_sec = int(timeout if timeout is not None else os.environ.get("ARO_APPROVAL_TIMEOUT", "120"))
        req_id = f"apr-{uuid.uuid4().hex[:8]}"
        ev = threading.Event()
        with self._lock:
            self._waiters[req_id] = {"event": ev, "approved": False}
        emit(
            {
                "type": "approval_request",
                "request_id": req_id,
                "task_id": task_id,
                "tool": tool,
                "args": args,
                "reason": reason,
            }
        )
        ev.wait(timeout=max(1, wait_sec))
        with self._lock:
            entry = self._waiters.pop(req_id, {"approved": False})
            return bool(entry["approved"])

    def resolve(self, request_id: str, approved: bool) -> bool:
        with self._lock:
            entry = self._waiters.get(request_id)
            if not entry:
                return False
            entry["approved"] = approved
            entry["event"].set()
            return True


class AROAgent:
    """Master universal autonomous agent uniting Hermes, OpenClaw, and Agent Zero."""

    def __init__(
        self,
        cfg: AROConfig,
        router: ModelRouter | None = None,
        emit_event: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.cfg = cfg
        self.vault = SecretVault(cfg.vault_dir)
        self.redactor = SecretRedactor(self.vault)
        self.memory = MemoryStore(cfg)
        self.skills = SkillRegistry(cfg)
        self.browsers = BrowserPool(cfg)
        self.router = router or ModelRouter(self.vault, usage_path=cfg.logs_dir / "usage.json")
        self.emit_event = emit_event or (lambda _ev: None)
        self.approvals = ApprovalBroker()
        self.steering = SteeringQueue()
        self.goal_queue = GoalQueue(cfg.tasks_dir / "goal_queue.json")
        self.projects = ProjectManager(cfg)
        self.user_model = UserModel(cfg.memory_dir / "user_model.json")
        self.cron_store = CronStore(cfg.tasks_dir / "cron_jobs.json")
        self.heartbeat = HeartbeatRunner(enabled=os.environ.get("ARO_HEARTBEAT_ENABLED", "0").strip().lower() in ("1", "true", "yes"))
        self.identity = IdentityHub()
        self.channel_security = ChannelSecurity()
        # Bootstrap owner identities from env if set
        if os.environ.get("TELEGRAM_OWNER_CHAT_ID", "").strip():
            self.identity.add_owner("telegram", os.environ["TELEGRAM_OWNER_CHAT_ID"].strip())
            self.channel_security.set_allow_list("telegram", [os.environ["TELEGRAM_OWNER_CHAT_ID"].strip()])
        if os.environ.get("WHATSAPP_OWNER_TO", "").strip():
            wa_ids = [x.strip() for x in (os.environ.get("WHATSAPP_ALLOWED_NUMBERS") or os.environ["WHATSAPP_OWNER_TO"]).split(",") if x.strip()]
            self.identity.add_owner("whatsapp", os.environ["WHATSAPP_OWNER_TO"].strip())
            self.channel_security.set_allow_list("whatsapp", wa_ids)
        self.identity.add_owner("webui", "local-owner")
        self.channel_security.set_allow_list("webui", ["local-owner"])
        self._stop_flags: set[str] = set()
        self._stop_lock = threading.Lock()
        self._skill_cache: tuple[float, list] | None = None
        self.last_ledger: StrategyLedger | None = None
        self.takeover = TakeoverController()
        self.toolsets = ToolsetManager(cfg.home)
        self.blackboard = Blackboard(cfg.memory_dir / "blackboard.db", redactor=self.redactor)
        self.roles = load_role_specs(cfg.repo_root / "agents")
        self.bots = BotManager(cfg, blackboard=self.blackboard)
        self.model_caps = ModelCapabilityRegistry(cfg.logs_dir / "model_caps.json")
        self.undo = UndoJournal(cfg.home / "undo")
        self.last_triage: dict[str, Any] = {}
        self.last_budget: dict[str, Any] = {}

    def _load_prompt_template(self, name: str, fallback: str) -> str:
        path = self.cfg.repo_root / "prompts" / f"{name}.md"
        if not path.is_file():
            return fallback
        text = path.read_text(encoding="utf-8", errors="replace").strip()
        text = re.sub(r"^<!--.*?-->\s*", "", text, count=1, flags=re.S).strip()
        return text or fallback

    def _write_blackboard(
        self,
        goal_id: str,
        kind: str,
        key: str,
        content: str,
        author: str = "master",
        scope: str = "master",
    ) -> int:
        entry_id = self.blackboard.write(goal_id, kind, key, content, author=author, scope=scope)
        self._emit(
            {
                "type": "blackboard_write",
                "task_id": goal_id,
                "id": entry_id,
                "kind": kind,
                "key": key,
                "author": author,
                "scope": scope,
                "content": self.redactor.redact(content)[:400],
            }
        )
        return entry_id

    def master_status(self) -> dict[str, Any]:
        """Unified Master Agent overview for /api/status and the Inspector Evidence tab."""
        return {
            "lenses": [
                {
                    "name": r.name,
                    "tier": r.tier,
                    "tools_count": len(r.allowed_tools),
                }
                for r in self.roles.values()
            ],
            "last_triage": dict(self.last_triage),
            "last_budget": dict(self.last_budget),
            "recent_blackboard": self.blackboard.recent(limit=25),
        }

    def run_dag(
        self,
        goal_id: str,
        nodes: list[dict[str, Any] | DAGNode],
        *,
        max_llm_calls: int = 24,
        max_parallel: int = 3,
        require_files: list[Path] | None = None,
        require_tests_passed: bool = False,
    ) -> dict[str, Any]:
        """Execute a dependency-ordered parallel DAG through the unified Master Agent and shared Blackboard."""
        parsed_nodes: list[DAGNode] = []
        for idx, item in enumerate(nodes):
            if isinstance(item, DAGNode):
                canonical = resolve_role(self.roles, item.role)
                parsed_nodes.append(
                    DAGNode(
                        node_id=item.node_id,
                        role=canonical.name if canonical else item.role,
                        goal=item.goal,
                        depends_on=list(item.depends_on),
                    )
                )
            else:
                raw_role = str(item.get("role", "orchestrator"))
                canonical = resolve_role(self.roles, raw_role)
                parsed_nodes.append(
                    DAGNode(
                        node_id=str(item.get("node_id") or f"n{idx + 1}"),
                        role=canonical.name if canonical else raw_role,
                        goal=str(item.get("goal") or ""),
                        depends_on=[str(d) for d in (item.get("depends_on") or [])],
                    )
                )
        budget = GoalBudget(max_llm_calls=max_llm_calls, max_parallel=max_parallel)
        dag = OrchestratorDAG(self.roles, self.blackboard, budget=budget)

        def _worker(node: DAGNode, role, ctx_entries: list[dict[str, Any]], _b: GoalBudget) -> dict[str, Any]:
            shared_ctx = "\n".join(f"- [{e['kind']}] {e['key']}: {e['content'][:200]}" for e in ctx_entries[-8:])
            enriched = f"[LENS: {role.name}] {node.goal}"
            if shared_ctx:
                enriched += f"\n\nShared Blackboard Context:\n{shared_ctx}"
            res = self.run_task(enriched, parent_id=goal_id, depth=1)
            return {
                "task_id": res.task_id,
                "status": res.status,
                "summary": res.summary,
                "proof": res.proof,
                "tests_passed": res.status == "done" and bool(res.proof.get("checks")),
            }

        out = dag.run(
            goal_id,
            parsed_nodes,
            _worker,
            require_files=require_files,
            require_tests_passed=require_tests_passed,
        )
        self.last_budget = budget.snapshot()
        self._emit({"type": "review_verdict", "task_id": goal_id, "ok": out.get("status") == "done", "reason": out.get("reason", "Verified")})
        return out

    def persistence_status(self) -> dict[str, Any]:
        """Return latest task persistence metrics (internal visibility for /api/status & logs)."""
        return self.last_ledger.summary() if self.last_ledger is not None else {}

    def stop(self, task_id: str) -> None:
        """Request clean owner-initiated stop for an active task."""
        with self._stop_lock:
            self._stop_flags.add(task_id)
        self._emit({"type": "stop_requested", "task_id": task_id})

    def _is_stopped(self, task_id: str) -> bool:
        with self._stop_lock:
            if task_id in self._stop_flags:
                self._stop_flags.discard(task_id)
                return True
            return False

    def close(self) -> None:
        self.browsers.close_all()
        self.bots.close()
        self.blackboard.close()
        self.memory.close()

    def steer(self, task_id: str, message: str) -> None:
        """Inject a mid-task owner message/steering instruction without aborting."""
        self.steering.push(task_id, message)
        self._emit({"type": "steer_queued", "task_id": task_id, "message": message})

    def _emit(self, payload: dict[str, Any]) -> None:
        if "text" in payload and isinstance(payload["text"], str):
            payload["text"] = self.redactor.redact(payload["text"])
        if "message" in payload and isinstance(payload["message"], str):
            payload["message"] = self.redactor.redact(payload["message"])
        self._append_jsonl_log(payload)
        self.emit_event(payload)

    def _append_jsonl_log(self, payload: dict[str, Any]) -> None:
        log_path = self.cfg.logs_dir / "aro-events.jsonl"
        record = {"ts": time.time(), **payload}
        line = self.redactor.redact(json.dumps(record, ensure_ascii=False)) + "\n"
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(line)
        tid = str(payload.get("task_id") or "").strip()
        if tid and "/" not in tid and ".." not in tid:
            tdir = self.cfg.home / "trace"
            tdir.mkdir(parents=True, exist_ok=True)
            with (tdir / f"{tid}.jsonl").open("a", encoding="utf-8") as tfh:
                tfh.write(line)

    def _checkpoint_path(self, task_id: str) -> Path:
        task_dir = self.cfg.tasks_dir / task_id
        task_dir.mkdir(parents=True, exist_ok=True)
        return task_dir / "checkpoint.json"

    def _save_checkpoint(self, task_id: str, data: dict[str, Any]) -> None:
        self._checkpoint_path(task_id).write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def _verify_deliverable_gate(
        self,
        goal: str,
        summary: str,
        proof: dict[str, Any],
        tools_executed: list[str],
    ) -> tuple[bool, str]:
        """Critic gate: verify real execution, deliverables, and research grounding before finish."""
        norm_proof = normalize_proof(proof)
        claimed_files = norm_proof.get("files") or []
        for fp in claimed_files:
            # Resolve relative deliverables against workspace
            p_raw = str(fp)
            if p_raw.startswith(("workspace/", "/workspace/")):
                rel = p_raw.split("workspace/", 1)[1]
                p = (self.cfg.home / "workspace" / rel).expanduser()
            else:
                cand = Path(p_raw).expanduser()
                p = cand if cand.is_absolute() else (self.cfg.home / "workspace" / cand)
            if not p.is_file() or p.stat().st_size == 0:
                return False, f"Claimed deliverable '{fp}' is missing or empty."

        intent = classify_intent(goal)
        if intent == "creation" and not tools_executed:
            return False, "Creation task cannot finish at plan-only stage; create and verify the deliverable first."

        if summary and intent not in ("greeting", "browser"):
            check = validate_research_answer(
                summary,
                sources=norm_proof.get("sources"),
                require_grounding=(intent == "research" and wants_sources(goal)),
            )
            if not check["ok"]:
                return False, " ".join(check["issues"])

        return True, ""

    def _realtime_context_header(self) -> str:
        from datetime import datetime
        tz_name = os.environ.get("ARO_TZ", "Asia/Kolkata").strip() or "Asia/Kolkata"
        try:
            from zoneinfo import ZoneInfo
            tz = ZoneInfo(tz_name)
        except Exception:
            tz = None
        now_dt = datetime.now(tz) if tz is not None else datetime.now().astimezone()
        return f"Current date/time: {now_dt.strftime('%Y-%m-%d %H:%M:%S')} ({tz_name})"

    def _select_toolset_names(
        self,
        goal: str,
        *,
        is_owner: bool = True,
        bot_name: str = "",
        channel: str = "",
        allowed_toolsets: list[str] | None = None,
    ) -> list[str] | None:
        """Pick a small toolset subset for this goal so prompt + tool schemas stay under provider token limits."""
        mode = os.environ.get("ARO_TOOLSET_ROUTING", "1").strip().lower()
        if mode in ("0", "false", "no", "all"):
            return None
        available_names = [
            d["name"]
            for d in self.toolsets.filter_descriptions(
                TOOL_DESCRIPTIONS,
                is_owner=is_owner,
                project=self.projects.active_slug(),
                bot=bot_name,
                channel=channel,
                allowed_override=allowed_toolsets,
            )
        ]
        available_sets = sorted({get_tool_meta(n).toolset for n in available_names})
        if not available_sets:
            return None
        picked = self._classify_toolsets(goal, available_sets)
        if not picked:
            picked = select_toolsets_for_goal(goal, available_sets)
        return picked or None

    def _classify_toolsets(self, goal: str, available_sets: list[str]) -> list[str]:
        """One tiny no-tools call (~100 tokens) that decides which toolsets this task needs."""
        if os.environ.get("ARO_TOOLSET_CLASSIFIER", "1").strip().lower() in ("0", "false", "no"):
            return []
        # The classifier is one extra LLM call: only worth it on a real router (scripted/test
        # routers would burn a scripted turn). Fall back to the deterministic picker otherwise.
        if not hasattr(self.router, "key_pool"):
            return []
        try:
            system = (
                "Pick the toolsets needed for the user task. Reply with ONLY JSON: "
                '{"toolsets": ["name", ...]} with 1-3 names from: ' + ", ".join(available_sets)
            )
            reply = self.router.chat(
                [
                    {"role": "system", "content": system},
                    {"role": "user", "content": (goal or "")[:600]},
                ],
                tier="fast",
                max_tokens=60,
            )
            data = extract_json_object(str(reply.get("content") or ""))
            raw = data.get("toolsets") if isinstance(data, dict) else None
            if not isinstance(raw, list):
                return []
            picked = [str(t) for t in raw if str(t) in available_sets]
            return picked[:3]
        except Exception:
            return []

    def _build_system_prompt(
        self,
        goal: str,
        *,
        is_owner: bool = True,
        bot_name: str = "",
        channel: str = "",
        allowed_toolsets: list[str] | None = None,
        budget_sec: float | None = None,
        toolsets: list[str] | None = None,
        active_lens: str = "",
    ) -> str:
        rt_header = self._realtime_context_header()
        sys_header = self._load_prompt_template(
            "system",
            "You are ARO, an autonomous personal AI operator. Verify every action with evidence, use relative paths inside the workspace root, never invent facts, and match the owner's language (English or Hinglish).",
        )
        tools_note = self._load_prompt_template(
            "tools",
            "When calling tools, supply exact valid JSON arguments matching the schema. Never mention internal step/token/budget limits.",
        )
        lens_spec = resolve_role(self.roles, active_lens) if active_lens else None
        lens_block = f"\n\n=== MASTER CAPABILITY LENS ===\n{build_lens_prompt(lens_spec)}" if lens_spec else ""
        persona = self.memory.build_persona_prompt(max_chars=2200)
        now = time.time()
        if self._skill_cache is None or now - self._skill_cache[0] > 30.0:
            self._skill_cache = (now, self.skills.list_skills(include_vault=False))
        matched_skills = self.skills.search(goal, limit=3)
        skills_text = "\n".join(
            f"- {s.name}: {s.description}\n  Recipe: {s.content[:500]}" for s in matched_skills
        ) or "(no matching saved skills)"
        # Phase 1.2/1.3: Hybrid BM25+recency+importance ranking + token-budgeted AI filter (never secrets)
        raw_mems = self.memory.search_memory(goal, limit=12)
        ranked_mems = hybrid_rank_memories(goal, raw_mems, limit=8)
        filtered_mems = ai_filter_memories(ranked_mems, goal, token_budget=350, redactor=self.redactor)
        mem_text = "\n".join(f"- [{m['category']}] {m['title']}: {m['content'][:250]}" for m in filtered_mems) or "(none)"

        active_slug = self.projects.active_slug()
        proj_dir = (self.projects.root / active_slug) if (active_slug != "default" and (self.projects.root / active_slug).is_dir()) else self.cfg.home
        proj_ctx = load_project_context(proj_dir, max_chars=1800)
        proj_block = f"\n\n=== ACTIVE PROJECT ({active_slug}) ===\n{proj_ctx}" if proj_ctx else ""
        active_tools = self.toolsets.filter_descriptions(
            TOOL_DESCRIPTIONS,
            is_owner=is_owner,
            project=active_slug,
            bot=bot_name,
            channel=channel,
            allowed_override=allowed_toolsets,
        )
        if toolsets:
            keep_sets = set(toolsets)
            active_tools = [t for t in active_tools if get_tool_meta(t["name"]).toolset in keep_sets]
        tools_text = "\n".join(f"- {t['name']} {t['args']}: {t['desc']}" for t in active_tools)

        ws_dir = (self.cfg.home / "workspace").resolve(strict=False)
        budget_line = (
            f"Time budget for this task: {budget_sec:.0f}s. "
            if budget_sec
            else "Time budget: owner-configured (see /api/status budgets). "
        )
        return (
            f"{rt_header}\n"
            f"{sys_header}\n"
            f"Workspace root: {ws_dir} (use relative paths like 'smoke.txt' or 'app.html' for file tools).\n\n"
            f"{persona}{proj_block}{lens_block}\n\n"
            f"=== RELEVANT SKILLS ===\n{skills_text}\n\n"
            f"=== RELEVANT MEMORY ===\n{mem_text}\n\n"
            f"=== AVAILABLE TOOLS ===\n{tools_text}\n{tools_note}\n\n"
            "=== RESPONSE PROTOCOL ===\n"
            "Respond ONLY with a single valid JSON object:\n"
            "{\n"
            '  "thought": "short reasoning",\n'
            '  "plan": ["step 1", "step 2"],\n'
            '  "tier": "fast" | "heavy",\n'
            '  "action": "tool" | "finish" | "needs_input",\n'
            '  "tool": "tool_name_when_action_is_tool",\n'
            '  "args": {},\n'
            '  "summary": "final concise answer when action is finish/needs_input",\n'
            '  "proof": {"files": [], "screenshots": [], "checks": []},\n'
            '  "lesson": ["lesson line 1", "lesson line 2", "lesson line 3"],\n'
            '  "save_skill": {"slug": "", "description": "", "instructions": "", "tags": []}\n'
            "}\n"
            f"{budget_line}"
            "Tell the owner when the budget runs out and what is left; never pretend a task finished when it did not. "
            "Rules: Verify after every action. On failure, try alternate approaches without giving up. "
            "Never fake outputs. Match the owner's language (English or Hinglish)."
        )

    def run_task(
        self,
        goal: str,
        task_id: str | None = None,
        parent_id: str | None = None,
        depth: int = 0,
        resume_state: dict[str, Any] | None = None,
        model_override: str | None = None,
        is_owner: bool = True,
        channel: str = "",
        bot_name: str = "",
        allowed_toolsets: list[str] | None = None,
        send_message_hook: Callable[[str, str, str], dict[str, Any]] | None = None,
        budget_sec: float | None = None,
    ) -> TaskResult:
        """Execute a task end-to-end with DirtyJson, steering, critic gate, parallel subagents, and learning."""
        tid = task_id or f"task-{uuid.uuid4().hex[:8]}"
        start_ts = time.time()
        mono_start = time.monotonic()
        triage = triage_goal(goal)
        lane = triage.lane
        active_lens = triage.primary_lens
        scope = f"bot:{bot_name}" if bot_name else "master"
        task_budget = GoalBudget(max_llm_calls=int(os.environ.get("ARO_MAX_GOAL_CALLS", "24")), max_parallel=3)
        self.last_triage = {"task_id": tid, **triage.to_dict()}
        self.last_budget = task_budget.snapshot()
        default_budget = float(os.environ.get("ARO_TASK_BUDGET_SIMPLE", "120")) if lane != "general" else float(os.environ.get("ARO_TASK_BUDGET_GENERAL", "300"))
        max_budget = float(budget_sec if budget_sec is not None else default_budget)
        last_heartbeat = mono_start
        run_self_check(self.cfg, auto_remediate=True)
        # Ensure fresh non-resumed tasks never inherit stale stop signals
        if resume_state is None:
            self.steering.drain(tid)
        self._emit({"type": "lane_selected", "task_id": tid, "lane": lane, "budget_sec": max_budget})
        self._emit({"type": "lens_selected", "task_id": tid, "lens": active_lens, **triage.to_dict()})
        self._write_blackboard(
            tid,
            "decision",
            "triage",
            json.dumps(triage.to_dict(), ensure_ascii=False),
            author="master",
            scope=scope,
        )

        selected_toolsets = self._select_toolset_names(
            goal,
            is_owner=is_owner,
            bot_name=bot_name,
            channel=channel,
            allowed_toolsets=allowed_toolsets,
        )
        self._emit({"type": "toolsets_selected", "task_id": tid, "toolsets": selected_toolsets})
        system_prompt = self._build_system_prompt(
            goal,
            is_owner=is_owner,
            bot_name=bot_name,
            channel=channel,
            allowed_toolsets=allowed_toolsets,
            budget_sec=max_budget,
            toolsets=selected_toolsets,
            active_lens=active_lens,
        )
        messages: list[dict[str, str]] = (
            list(resume_state["messages"])
            if resume_state and resume_state.get("messages")
            else [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": f"Owner Goal: {goal}"},
            ]
        )
        plan: list[str] = list(resume_state.get("plan", [])) if resume_state else []
        start_step = int(resume_state.get("step", 0)) if resume_state else 0
        tools_executed: list[str] = list(resume_state.get("tools_executed", [])) if resume_state else []
        ledger = (
            StrategyLedger.from_dict(resume_state["strategy_ledger"])
            if resume_state and isinstance(resume_state.get("strategy_ledger"), dict)
            else StrategyLedger(tid)
        )
        self.last_ledger = ledger
        consecutive_failures = 0
        critic_rejections = 0
        last_provider = ""
        seen_search_urls: set[str] = set()
        stale_search_rounds = 0

        self.memory.upsert_task(tid, goal, "running", parent_id=parent_id, depth=depth, plan=plan, current_step=start_step)
        self._emit({"type": "task_start", "task_id": tid, "parent_id": parent_id, "depth": depth, "goal": goal})

        def _spawn_subagent(role: str, subgoal: str) -> str:
            if depth >= self.cfg.max_subagent_depth:
                raise RuntimeError(f"Max subagent depth ({self.cfg.max_subagent_depth}) reached")
            canonical = resolve_role(self.roles, role)
            role_label = canonical.name if canonical else role
            if not task_budget.consume_llm_call():
                self.last_budget = task_budget.snapshot()
                return json.dumps({"subtask_id": "", "status": "needs_input", "summary": "Goal budget reached before spawning subagent.", "proof": {}})
            self.last_budget = task_budget.snapshot()
            sub = self.run_task(f"[{role_label}] {subgoal}", parent_id=tid, depth=depth + 1, model_override=model_override)
            self._write_blackboard(
                tid,
                "handoff",
                f"sub:{sub.task_id}",
                f"{role_label} -> {sub.status}: {sub.summary[:240]}",
                author=role_label,
                scope=scope,
            )
            return json.dumps({"subtask_id": sub.task_id, "role": role_label, "status": sub.status, "summary": sub.summary, "proof": sub.proof})

        def _spawn_subagents_parallel(tasks: list[dict[str, str]]) -> list[dict[str, Any]]:
            if depth >= self.cfg.max_subagent_depth:
                raise RuntimeError(f"Max subagent depth ({self.cfg.max_subagent_depth}) reached")
            jobs = []
            for idx, spec in enumerate(tasks):
                role = str(spec.get("role", f"worker-{idx+1}"))
                subgoal = str(spec.get("goal", ""))
                jobs.append(
                    (
                        f"{role}#{idx+1}",
                        lambda r=role, g=subgoal: json.loads(_spawn_subagent(r, g)),
                    )
                )
            outcomes = run_parallel_tasks(jobs, max_workers=min(task_budget.max_parallel, len(jobs)))
            return [{"worker": k, **v} for k, v in outcomes.items()]

        ctx = ToolContext(
            cfg=self.cfg,
            memory=self.memory,
            skills=self.skills,
            vault=self.vault,
            redactor=self.redactor,
            browsers=self.browsers,
            emit_event=lambda ev: self._emit({"task_id": tid, **ev}),
            approval_hook=lambda tool, args, reason: self.approvals.request(self._emit, tid, tool, args, reason),
            subagent_hook=_spawn_subagent,
            parallel_subagent_hook=_spawn_subagents_parallel,
            takeover=self.takeover,
            is_owner=is_owner,
            channel=channel,
            bot_name=bot_name,
            allowed_toolsets=allowed_toolsets,
            send_message_hook=send_message_hook,
            router=self.router,
            channel_allow_check=lambda c, t: self.channel_security.is_allowed(c, t),
            undo_journal=self.undo,
            task_id=tid,
        )
        executor = ToolExecutor(ctx)
        tool_mode = os.environ.get("ARO_TOOL_MODE", "auto").strip().lower()
        active_descs = self.toolsets.filter_descriptions(
            TOOL_DESCRIPTIONS,
            is_owner=is_owner,
            project=self.projects.active_slug(),
            bot=bot_name,
            channel=channel,
            allowed_override=allowed_toolsets,
        )
        if selected_toolsets:
            keep_sets = set(selected_toolsets)
            active_descs = [d for d in active_descs if get_tool_meta(d["name"]).toolset in keep_sets]
        active_names = {d["name"] for d in active_descs}
        tool_schemas = [s for s in build_tool_schemas() if s["name"] in active_names] if tool_mode in ("native", "auto") else None

        def _accepts_tools(fn: Callable[..., Any]) -> bool:
            try:
                sig = inspect.signature(fn)
            except (TypeError, ValueError):
                return False
            return "tools" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            )

        # L1: Try real deterministic lane first (fresh tasks only, falls back cleanly on any failure).
        prefetched_general: list[tuple[dict[str, Any], str]] = []
        det_enabled = os.environ.get("ARO_DETERMINISTIC_LANES", "1").strip().lower() not in ("0", "false", "no")
        if det_enabled and resume_state is None and lane in LANE_SCHEMAS:
            def _lane_chat(msgs: list[dict[str, str]]) -> dict[str, Any]:
                extra_l = {"tools": tool_schemas} if (tool_schemas and _accepts_tools(self.router.chat)) else {}
                if model_override:
                    return self.router.chat(msgs, tier="fast", model_override=model_override, **extra_l)
                return self.router.chat(msgs, tier="fast", **extra_l)

            ok, lane_out, lane_prov, lane_tools, lane_proof = execute_deterministic_lane(
                lane,
                goal,
                _lane_chat,
                executor,
                lambda ev: self._emit({"task_id": tid, **ev}),
                general_out=prefetched_general,
            )
            if ok:
                gate_ok, gate_reason = self._verify_deliverable_gate(goal, lane_out, lane_proof, lane_tools)
                if gate_ok:
                    summary = self.redactor.redact(lane_out)
                    self.memory.upsert_task(tid, goal, "done", parent_id=parent_id, depth=depth, plan=[f"lane:{lane}"], current_step=1, result_summary=summary)
                    self._save_checkpoint(tid, {"task_id": tid, "goal": goal, "status": "done", "step": 1, "plan": [f"lane:{lane}"], "tools_executed": lane_tools, "messages": messages})
                    self._emit({"type": "lane_completed", "task_id": tid, "lane": lane, "tools": lane_tools})
                    self._emit({"type": "task_end", "task_id": tid, "status": "done", "summary": summary, "proof": lane_proof})
                    return TaskResult(task_id=tid, status="done", summary=summary, proof=lane_proof, steps_taken=1, provider_used=lane_prov)
                lane_out = f"critic_rejected: {gate_reason}"
            self._emit({"type": "lane_fallback", "task_id": tid, "lane": lane, "reason": lane_out})

        step = start_step
        while True:
            step += 1
            now_mono = time.monotonic()
            if now_mono - last_heartbeat >= 10.0:
                last_heartbeat = now_mono
                self._emit({"type": "heartbeat", "task_id": tid, "elapsed_sec": round(now_mono - mono_start, 1), "step": step})
            if max_budget > 0 and (now_mono - mono_start) >= max_budget:
                partial_msg = f"Task reached time budget ({max_budget:.0f}s) after {step - 1} steps. Tools tried: {', '.join(tools_executed) or 'none'}."
                self._emit({"type": "task_budget_exhausted", "task_id": tid, "elapsed_sec": round(now_mono - mono_start, 1)})
                self.memory.upsert_task(tid, goal, "needs_input", parent_id=parent_id, depth=depth, plan=plan, current_step=step - 1, result_summary=partial_msg)
                self._save_checkpoint(tid, {"task_id": tid, "goal": goal, "status": "needs_input", "step": step - 1, "plan": plan, "tools_executed": tools_executed, "strategy_ledger": ledger.to_dict(), "messages": messages})
                self._emit({"type": "task_end", "task_id": tid, "status": "needs_input", "summary": partial_msg})
                return TaskResult(task_id=tid, status="needs_input", summary=partial_msg, steps_taken=step - 1, provider_used=last_provider)
            if not self.takeover.wait_while_paused(
                timeout=300.0,
                notify=lambda msg: self._emit({"type": "notify", "task_id": tid, "message": msg}),
            ):
                msg = "Paused for owner Takeover; timed out waiting for Resume."
                self.memory.upsert_task(tid, goal, "needs_input", parent_id=parent_id, depth=depth, plan=plan, current_step=step - 1, result_summary=msg)
                self._emit({"type": "task_end", "task_id": tid, "status": "needs_input", "summary": msg})
                return TaskResult(task_id=tid, status="needs_input", summary=msg, steps_taken=step - 1, provider_used=last_provider)
            if self._is_stopped(tid):
                msg = "Stopped at owner request. Checkpoint saved so you can resume anytime."
                self.memory.upsert_task(tid, goal, "stopped", parent_id=parent_id, depth=depth, plan=plan, current_step=step - 1, result_summary=msg)
                self._emit({"type": "task_end", "task_id": tid, "status": "stopped", "summary": msg})
                return TaskResult(task_id=tid, status="stopped", summary=msg, steps_taken=step - 1, provider_used=last_provider)

            # Inject any mid-task owner steering messages immediately
            for steer_msg in self.steering.drain(tid):
                messages.append({"role": "user", "content": f"[MID-TASK OWNER MESSAGE] {steer_msg}"})
                self._emit({"type": "steer_applied", "task_id": tid, "message": steer_msg})

            messages = summarize_old_steps(messages, goal=goal, plan=plan, keep_last=8, max_chars=12000)
            tier = "heavy" if consecutive_failures >= 1 or step == 1 else "fast"
            try:
                if prefetched_general:
                    decision, last_provider = prefetched_general.pop(0)
                else:
                    if consecutive_failures >= 2 and hasattr(self.router, "race_chat"):
                        extra = {"tools": tool_schemas} if (tool_schemas and _accepts_tools(self.router.race_chat)) else {}
                        reply = self.router.race_chat(messages, tier="heavy", **extra)
                    else:
                        extra = {"tools": tool_schemas} if (tool_schemas and _accepts_tools(self.router.chat)) else {}
                        if model_override:
                            reply = self.router.chat(messages, tier=tier, model_override=model_override, **extra)
                        else:
                            reply = self.router.chat(messages, tier=tier, **extra)
                    last_provider = f"{reply['provider']}/{reply['model']}"
                    native_calls = reply.get("tool_calls") or []
                    if native_calls:
                        first = native_calls[0]
                        decision = {"action": "tool", "tool": first["name"], "args": first.get("args") or {}}
                    else:
                        raw_content = str(reply.get("content") or "").strip()
                        if not raw_content:
                            self.memory.log_failure(tid, f"step-{step}", f"empty_reply:{last_provider}", "Model returned empty content")
                            self._emit({"type": "empty_model_reply", "task_id": tid, "provider": last_provider})
                            repair_msgs = messages + [{"role": "user", "content": "Your previous reply was empty. Return ONLY one valid JSON object matching the protocol."}]
                            extra_r = {"tools": tool_schemas} if (tool_schemas and _accepts_tools(self.router.chat)) else {}
                            retry_reply = self.router.chat(repair_msgs, tier=tier, **extra_r)
                            last_provider = f"{retry_reply['provider']}/{retry_reply['model']}"
                            retry_native = retry_reply.get("tool_calls") or []
                            if retry_native:
                                first = retry_native[0]
                                decision = {"action": "tool", "tool": first["name"], "args": first.get("args") or {}}
                            else:
                                decision = extract_json_object(str(retry_reply.get("content") or ""))
                        else:
                            decision = extract_json_object(raw_content)
            except Exception as exc:
                consecutive_failures += 1
                self.memory.log_failure(tid, f"step-{step}", "llm-json", str(exc))
                if consecutive_failures >= 4:
                    err = f"Unable to complete after switching reasoning routes: {exc}"
                    self.memory.upsert_task(tid, goal, "failed", parent_id=parent_id, depth=depth, plan=plan, current_step=step, error=err)
                    self._emit({"type": "task_end", "task_id": tid, "status": "failed", "summary": err})
                    return TaskResult(task_id=tid, status="failed", summary=err, steps_taken=step, provider_used=last_provider)
                messages.append({"role": "user", "content": "Output was malformed. Return ONLY one valid JSON object matching the schema."})
                continue

            if decision.get("plan"):
                plan = [str(p) for p in decision["plan"]]
            schema_ok, schema_err = validate_action_schema(decision)
            if not schema_ok:
                consecutive_failures += 1
                self.model_caps.record(last_provider or "unknown", json_ok=False)
                # Toggle tool mode hint on retry for weak models (L2)
                if consecutive_failures == 2 and tool_schemas:
                    tool_schemas = None
                repair_file = self.cfg.repo_root / "prompts" / "repair.md"
                repair_tpl = repair_file.read_text(encoding="utf-8").strip() if repair_file.is_file() else "[SCHEMA REPAIR] {error}"
                messages.append({"role": "user", "content": repair_tpl.format(error=schema_err)})
                if consecutive_failures >= 4:
                    err = f"Unable to parse valid action schema after retries: {schema_err}"
                    self.memory.upsert_task(tid, goal, "needs_input", parent_id=parent_id, depth=depth, plan=plan, current_step=step, result_summary=err)
                    self._emit({"type": "task_end", "task_id": tid, "status": "needs_input", "summary": err})
                    return TaskResult(task_id=tid, status="needs_input", summary=err, steps_taken=step, provider_used=last_provider)
                continue
            self.model_caps.record(last_provider or "unknown", json_ok=True)
            action = str(decision.get("action", "tool")).lower()
            thought = str(decision.get("thought", ""))

            self._emit(
                {
                    "type": "step",
                    "task_id": tid,
                    "step": step,
                    "provider": last_provider,
                    "plan": plan,
                    "action": action,
                    "tool": decision.get("tool", ""),
                }
            )
            messages.append({"role": "assistant", "content": json.dumps(decision, ensure_ascii=False)})

            if action in ("finish", "needs_input"):
                raw_proof = decision.get("proof")
                proof = normalize_proof(raw_proof)
                if raw_proof is not None and not isinstance(raw_proof, dict):
                    consecutive_failures += 1
                    messages.append({"role": "user", "content": "[SCHEMA ERROR] 'proof' must be a JSON object with lists: {\"files\":[], \"screenshots\":[], \"checks\":[]}. Retry."})
                    if consecutive_failures < 4:
                        continue
                summary = self.redactor.redact(str(decision.get("summary") or "Completed."))
                if action == "finish":
                    gate_ok, gate_reason = self._verify_deliverable_gate(goal, summary, proof, tools_executed)
                    self._emit({"type": "review_verdict", "task_id": tid, "ok": gate_ok, "reason": gate_reason or "Verified"})
                    if not gate_ok:
                        critic_rejections += 1
                        self._write_blackboard(tid, "open_question", f"critic-{critic_rejections}", gate_reason, author="reviewer", scope=scope)
                        if critic_rejections >= 3:
                            msg = f"Paused after repeated verification issues: {gate_reason}"
                            self.memory.upsert_task(tid, goal, "needs_input", parent_id=parent_id, depth=depth, plan=plan, current_step=step, result_summary=msg)
                            self._save_checkpoint(tid, {"task_id": tid, "goal": goal, "status": "needs_input", "step": step, "plan": plan, "tools_executed": tools_executed, "strategy_ledger": ledger.to_dict(), "messages": messages})
                            self._emit({"type": "task_end", "task_id": tid, "status": "needs_input", "summary": msg})
                            return TaskResult(task_id=tid, status="needs_input", summary=msg, proof=proof, steps_taken=step, provider_used=last_provider)
                        consecutive_failures += 1
                        critic_tpl = self._load_prompt_template(
                            "critic",
                            "[CRITIC GATE REJECTED FINISH] {reason} Complete and verify the actual deliverable first.",
                        )
                        messages.append({"role": "user", "content": critic_tpl.format(reason=gate_reason)})
                        continue
                    critic_rejections = 0

                status = "done" if action == "finish" else "needs_input"
                summary = self.redactor.redact(str(decision.get("summary") or "Completed."))
                lesson = decision.get("lesson") or []
                if isinstance(lesson, list) and lesson:
                    self.memory.append_lesson(tid, goal, [str(x) for x in lesson])
                # Phase 1.4: Persist reviewable post-task memory nudges (redacted, never secrets)
                if status == "done":
                    try:
                        nudges = propose_memory_nudges(goal, summary, tools_executed)
                        if nudges:
                            nfile = self.cfg.memory_dir / "pending_nudges.json"
                            existing = json.loads(nfile.read_text(encoding="utf-8")) if nfile.is_file() else []
                            safe_nudges = [{**n, "content": self.redactor.redact(n["content"])} for n in nudges]
                            nfile.write_text(json.dumps((existing + safe_nudges)[-30:], indent=2, ensure_ascii=False), encoding="utf-8")
                    except Exception:
                        pass
                skill_spec = decision.get("save_skill") or {}
                if isinstance(skill_spec, dict) and skill_spec.get("slug") and skill_spec.get("instructions"):
                    try:
                        self.skills.save_skill(
                            str(skill_spec["slug"]),
                            str(skill_spec.get("description", goal)),
                            str(skill_spec["instructions"]),
                            list(skill_spec.get("tags") or []),
                        )
                    except Exception:
                        pass
                self.memory.export_trajectory(tid, messages)
                self._write_blackboard(
                    tid,
                    "artifact" if status == "done" else "open_question",
                    f"result:{tid}",
                    summary[:350],
                    author=active_lens,
                    scope=scope,
                )
                self.memory.upsert_task(tid, goal, status, parent_id=parent_id, depth=depth, plan=plan, current_step=step, result_summary=summary)
                self._save_checkpoint(tid, {"task_id": tid, "goal": goal, "status": status, "step": step, "plan": plan, "tools_executed": tools_executed, "strategy_ledger": ledger.to_dict(), "messages": messages})
                self._emit({"type": "task_end", "task_id": tid, "status": status, "summary": summary, "proof": proof})
                return TaskResult(task_id=tid, status=status, summary=summary, proof=proof, steps_taken=step, provider_used=last_provider)

            tool_name = str(decision.get("tool", ""))
            tool_args = dict(decision.get("args") or {})

            # Phase 1.1: Refuse repeating any approach whose (tool, args_signature) already failed.
            if ledger.has_failed(tool_name, tool_args):
                rec = ledger.record(tool_name, tool_args, "refused_repeat", error_msg="Repeated previously failed approach")
                self._emit({"type": "strategy_repeat_refused", "task_id": tid, "tool": tool_name, "level": rec["escalation_level"]})
                strat_hint = f" Suggested alternative: {rec['suggested_strategy']}." if rec.get("suggested_strategy") else ""
                messages.append({
                    "role": "user",
                    "content": (
                        f"[STRATEGY LEDGER REFUSED REPEAT] '{tool_name}' with these same arguments already failed earlier."
                        f"{strat_hint} Pick a genuinely different approach or tool."
                    ),
                })
                self._save_checkpoint(tid, {"task_id": tid, "goal": goal, "status": "running", "step": step, "plan": plan, "tools_executed": tools_executed, "strategy_ledger": ledger.to_dict(), "messages": messages})
                if rec["escalation_level"] == "L6_needs_input":
                    msg = ledger.build_l6_report(goal, "All safe automated approaches stalled (repeated looping action refused). Which direction or approval should I take?")
                    self.memory.upsert_task(tid, goal, "needs_input", parent_id=parent_id, depth=depth, plan=plan, current_step=step, result_summary=msg)
                    self._save_checkpoint(tid, {"task_id": tid, "goal": goal, "status": "needs_input", "step": step, "plan": plan, "tools_executed": tools_executed, "strategy_ledger": ledger.to_dict(), "messages": messages})
                    self._emit({"type": "task_end", "task_id": tid, "status": "needs_input", "summary": msg})
                    return TaskResult(task_id=tid, status="needs_input", summary=msg, steps_taken=step, provider_used=last_provider)
                continue

            loop_state = ledger.record_loop_check(tool_name, tool_args)
            if loop_state == "nudge":
                messages.append({"role": "user", "content": f"[LOOP DETECTED] Repeating '{tool_name}' with identical arguments is stuck. Switch to a completely different approach or tool."})
                self._emit({"type": "loop_detected", "task_id": tid, "tool": tool_name, "action": "strategy_shift"})
                self._save_checkpoint(tid, {"task_id": tid, "goal": goal, "status": "running", "step": step, "plan": plan, "tools_executed": tools_executed, "strategy_ledger": ledger.to_dict(), "messages": messages})
                continue
            if loop_state == "stuck":
                msg = ledger.build_l6_report(goal, f"'{tool_name}' kept looping even after switching strategy. How should I proceed?")
                self.memory.upsert_task(tid, goal, "needs_input", parent_id=parent_id, depth=depth, plan=plan, current_step=step, result_summary=msg)
                self._save_checkpoint(tid, {"task_id": tid, "goal": goal, "status": "needs_input", "step": step, "plan": plan, "tools_executed": tools_executed, "strategy_ledger": ledger.to_dict(), "messages": messages})
                self._emit({"type": "task_end", "task_id": tid, "status": "needs_input", "summary": msg})
                return TaskResult(task_id=tid, status="needs_input", summary=msg, steps_taken=step, provider_used=last_provider)

            self._emit({"type": "tool_call", "task_id": tid, "step": step, "tool": tool_name, "args": tool_args})
            try:
                tool_res = executor.execute(tool_name, tool_args)
            except Exception as unexpected_exc:
                self.memory.log_failure(tid, f"step-{step}", f"unexpected:{tool_name}", str(unexpected_exc))
                tool_res = {"ok": False, "output": "", "error": self.redactor.redact(f"Unexpected tool error: {type(unexpected_exc).__name__}: {unexpected_exc}")}
            self._emit({"type": "tool_result", "task_id": tid, "step": step, "tool": tool_name, "ok": tool_res["ok"], "output": tool_res["output"][:1200], "error": tool_res["error"]})

            if tool_res["ok"] and tool_name == "web_search":
                import re as _re
                found_urls = set(_re.findall(r"https?://[^\s\"'>)\]]+", tool_res["output"]))
                new_urls = found_urls - seen_search_urls
                seen_search_urls.update(found_urls)
                stale_search_rounds = 0 if new_urls else (stale_search_rounds + 1)
                if stale_search_rounds >= 2:
                    messages.append({
                        "role": "user",
                        "content": (
                            "[RESEARCH STOP RULE] 3 searches produced no new URLs or evidence. "
                            "Stop searching now and answer honestly with caveats about what is missing, "
                            "or ask the owner ONE specific question. Never invent figures or cite Wikipedia as a current-event/price source."
                        ),
                    })

            if tool_res["ok"]:
                consecutive_failures = 0
                tools_executed.append(tool_name)
                ledger.record(tool_name, tool_args, "ok", evidence=tool_res["output"][:300])
                if tool_name == "ask_user":
                    try:
                        qdata = json.loads(tool_res["output"])
                        q_text = str(qdata.get("question") or "Owner input required")
                    except Exception:
                        q_text = tool_res["output"][:300]
                    self.memory.upsert_task(tid, goal, "needs_input", parent_id=parent_id, depth=depth, plan=plan, current_step=step, result_summary=q_text)
                    self._save_checkpoint(tid, {"task_id": tid, "goal": goal, "status": "needs_input", "pending_question": q_text, "step": step, "plan": plan, "tools_executed": tools_executed, "strategy_ledger": ledger.to_dict(), "messages": messages})
                    self._emit({"type": "task_end", "task_id": tid, "status": "needs_input", "summary": q_text})
                    return TaskResult(task_id=tid, status="needs_input", summary=q_text, proof={"question": q_text}, steps_taken=step, provider_used=last_provider)
                obs = f"Tool '{tool_name}' succeeded. Verify result carefully:\n{tool_res['output'][:6000]}"
            else:
                consecutive_failures += 1
                rec = ledger.record(tool_name, tool_args, "fail", error_msg=tool_res["error"], evidence="")
                self.memory.log_failure(tid, f"step-{step}", tool_name, tool_res["error"])
                if rec["hard_safety_stop"]:
                    if rec["error_class"] == "captcha":
                        self.takeover.pause("captcha")
                        self._emit({"type": "notify", "task_id": tid, "message": "Captcha detected — Takeover paused. Please solve it and click Resume."})
                    q = (
                        "A captcha or human verification appeared (screenshot saved if browser). Please complete it and tell me to resume."
                        if rec["error_class"] == "captcha"
                        else "Authentication is required. Please sign in or store credentials in the vault, then tell me to resume."
                    )
                    msg = ledger.build_l6_report(goal, q)
                    self.memory.upsert_task(tid, goal, "needs_input", parent_id=parent_id, depth=depth, plan=plan, current_step=step, result_summary=msg)
                    self._save_checkpoint(tid, {"task_id": tid, "goal": goal, "status": "needs_input", "step": step, "plan": plan, "tools_executed": tools_executed, "strategy_ledger": ledger.to_dict(), "messages": messages})
                    self._emit({"type": "task_end", "task_id": tid, "status": "needs_input", "summary": msg})
                    return TaskResult(task_id=tid, status="needs_input", summary=msg, steps_taken=step, provider_used=last_provider)

                if rec["escalation_level"] == "L6_needs_input":
                    msg = ledger.build_l6_report(goal, "All automated recovery levels exhausted. Which option should I try next?")
                    self.memory.upsert_task(tid, goal, "needs_input", parent_id=parent_id, depth=depth, plan=plan, current_step=step, result_summary=msg)
                    self._save_checkpoint(tid, {"task_id": tid, "goal": goal, "status": "needs_input", "step": step, "plan": plan, "tools_executed": tools_executed, "strategy_ledger": ledger.to_dict(), "messages": messages})
                    self._emit({"type": "task_end", "task_id": tid, "status": "needs_input", "summary": msg})
                    return TaskResult(task_id=tid, status="needs_input", summary=msg, steps_taken=step, provider_used=last_provider)

                strat_text = f" Try this different strategy next: {rec['suggested_strategy']}." if rec.get("suggested_strategy") else ""
                obs = (
                    f"Tool '{tool_name}' failed [{rec['error_class']}]: {tool_res['error']}."
                    f"{strat_text} Do not repeat the same failing call — try a genuinely different approach."
                )

            messages.append({"role": "user", "content": obs})
            self.memory.upsert_task(tid, goal, "running", parent_id=parent_id, depth=depth, plan=plan, current_step=step)
            self._save_checkpoint(tid, {"task_id": tid, "goal": goal, "status": "running", "step": step, "plan": plan, "tools_executed": tools_executed, "strategy_ledger": ledger.to_dict(), "messages": messages})

    def run_proactive_backlog(self) -> list[TaskResult]:
        """Execute pending goals from the persistent GoalQueue."""
        done: list[TaskResult] = []
        while (item := self.goal_queue.pop_next()) is not None:
            res = self.run_task(item["goal"])
            self.goal_queue.mark_done(item["id"], res.status)
            done.append(res)
        return done

    def resume_interrupted_tasks(self) -> list[TaskResult]:
        """Resume any tasks left in 'running' state after a crash or restart."""
        results: list[TaskResult] = []
        for row in self.memory.get_incomplete_tasks():
            ckpt = self._checkpoint_path(row["task_id"])
            state = json.loads(ckpt.read_text(encoding="utf-8")) if ckpt.is_file() else None
            results.append(
                self.run_task(
                    goal=row["goal"],
                    task_id=row["task_id"],
                    parent_id=row.get("parent_id"),
                    depth=int(row.get("depth", 0)),
                    resume_state=state,
                )
            )
        return results
