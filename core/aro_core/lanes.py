"""L1 Real Deterministic Intent Lanes & L2 Schema Validation.

In a deterministic lane, the model returns ONLY structured parameters matching the lane's JSON schema.
ARO validates (with one repair attempt), executes through `ToolExecutor` (keeping ALL safety/jail/
approval/SSRF/undo gates intact), runs the critic check, and falls back to the general loop on any failure.
`factual` is intentionally NOT a deterministic lane because open-ended factual Q&A requires reasoning/web search.
"""

from __future__ import annotations

import ast
import json
from dataclasses import dataclass
import operator
import re
from typing import Any, Callable

from aro_core.dirty_json import parse_agent_json

_LANE_PATTERNS: tuple[tuple[str, str], ...] = (
    ("cron", r"\b(every\s+(day|weekday|hour|\d+\s*(min|hour))|har\s+roz|reminder|cron|schedule)\b"),
    ("code_run", r"\b(run\s+python|code_run|execute\s+code|compute\s+fib|sum\s+primes)\b"),
    ("math", r"(\b\d+\s*[\+\-\*/%]\s*\d+|\bconvert\s+\d+\s*(km|m|cm|kg|g|c|f)\b|\bpercent\b|\b\d+%\s+of\s+\d+)"),
    ("docs", r"\b(create|write|make|generate|export|save|extract)\b.*\b(pdf|csv|report\.pdf|sales\.csv)\b"),
    ("memory", r"\b(remember|recall|yaad\s+rakh|favorite\s+\w+|what\s+did\s+we\s+decide)\b"),
    ("file_ops", r"\b(create|write|edit|read)\b.*\b[a-zA-Z0-9_./-]+\.(txt|md|html|json|py)\b"),
    ("web_fetch", r"\bfetch\s+https?://|\btitle\s+of\s+https?://"),
)

LANE_SCHEMAS: dict[str, dict[str, Any]] = {
    "math": {"required": ["expression"], "desc": '{"expression": "17 * 23 + 9"}'},
    "file_ops": {"required": ["op", "path"], "desc": '{"op": "write|read|edit", "path": "smoke.txt", "content": "...", "target": "", "replacement": ""}'},
    "memory": {"required": ["op"], "desc": '{"op": "save|search", "title": "", "content": "", "query": ""}'},
    "docs": {"required": ["kind", "path"], "desc": '{"kind": "pdf|csv", "path": "report.pdf", "title": "", "lines": [], "headers": [], "rows": []}'},
    "web_fetch": {"required": ["url"], "desc": '{"url": "https://example.com"}'},
    "code_run": {"required": ["language", "code"], "desc": '{"language": "python", "code": "print(1+1)"}'},
    "cron": {"required": ["schedule_text"], "desc": '{"schedule_text": "every weekday 9am summary on telegram", "delivery_target": "webui"}'},
}


def classify_lane(goal: str) -> str:
    """Rules-first intent router returning one of 7 deterministic lanes or 'general'."""
    text = (goal or "").strip()
    if not text:
        return "general"
    for lane, pat in _LANE_PATTERNS:
        if re.search(pat, text, flags=re.I):
            return lane
    return "general"


@dataclass(frozen=True)
class TriageDecision:
    """Single-pass Master Agent triage uniting lane, intent, freshness, grounding, and Capability Lens."""

    lane: str
    intent: str
    primary_lens: str
    freshness_required: bool
    sources_required: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "lane": self.lane,
            "intent": self.intent,
            "primary_lens": self.primary_lens,
            "freshness_required": self.freshness_required,
            "sources_required": self.sources_required,
        }


def triage_goal(goal: str) -> TriageDecision:
    """Classify goal once for lane, intent, freshness, citation requirement, and primary Capability Lens."""
    from aro_core.multi_agent import select_lens
    from aro_core.research import classify_intent, is_freshness_query, wants_sources

    lane = classify_lane(goal)
    intent = classify_intent(goal)
    lens = select_lens(goal, intent=intent, lane=lane)
    fresh = is_freshness_query(goal)
    sources = wants_sources(goal)
    return TriageDecision(
        lane=lane,
        intent=intent,
        primary_lens=lens,
        freshness_required=fresh,
        sources_required=sources,
    )


def validate_action_schema(decision: Any) -> tuple[bool, str]:
    """Validate structured model action JSON; return (ok, precise_repair_hint)."""
    if not isinstance(decision, dict):
        return False, "Action must be a JSON object."
    action = str(decision.get("action") or "").strip().lower()
    if action not in ("tool", "finish", "needs_input"):
        return False, f"Field 'action' must be one of 'tool', 'finish', or 'needs_input' (got {action!r})."
    if action == "tool":
        tool = decision.get("tool")
        if not isinstance(tool, str) or not tool.strip():
            return False, "When action='tool', field 'tool' must be a non-empty string."
        args = decision.get("args")
        if args is not None and not isinstance(args, dict):
            return False, "Field 'args' must be a JSON object."
    if action in ("finish", "needs_input"):
        if "proof" in decision and decision["proof"] is not None and not isinstance(decision["proof"], dict):
            return False, "Field 'proof' must be a JSON object with list fields: files, screenshots, checks."
    return True, ""


def validate_lane_params(lane: str, params: Any) -> tuple[bool, str]:
    """Strictly validate extracted parameter dict for a deterministic lane."""
    if lane not in LANE_SCHEMAS:
        return False, f"Unknown lane: {lane}"
    if not isinstance(params, dict):
        return False, "Lane parameters must be a JSON object."
    for key in LANE_SCHEMAS[lane]["required"]:
        if key not in params or params[key] is None or str(params[key]).strip() == "":
            return False, f"Missing required field '{key}' for lane '{lane}'."
    if lane == "file_ops":
        op = str(params["op"]).lower()
        if op not in ("write", "read", "edit"):
            return False, "file_ops.op must be 'write', 'read', or 'edit'."
        if op == "write" and "content" not in params:
            return False, "file_ops write requires 'content'."
        if op == "edit" and ("target" not in params or "replacement" not in params):
            return False, "file_ops edit requires 'target' and 'replacement'."
    if lane == "memory":
        op = str(params["op"]).lower()
        if op not in ("save", "search"):
            return False, "memory.op must be 'save' or 'search'."
        if op == "save" and not str(params.get("content", "")).strip():
            return False, "memory save requires 'content'."
        if op == "search" and not str(params.get("query", "")).strip():
            return False, "memory search requires 'query'."
    if lane == "docs":
        kind = str(params["kind"]).lower()
        if kind not in ("pdf", "csv"):
            return False, "docs.kind must be 'pdf' or 'csv'."
    if lane == "web_fetch":
        url = str(params["url"]).strip()
        if not url.startswith(("http://", "https://")):
            return False, "web_fetch.url must start with http:// or https://."
    if lane == "code_run":
        if str(params["language"]).lower() not in ("python", "py", "python3"):
            return False, "Deterministic code_run lane supports Python only."
    return True, ""


_SAFE_OPS: dict[type, Any] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}


def safe_eval_math(expr: str) -> float | int:
    """Pure-AST arithmetic evaluator (zero eval/exec, rejects names, calls, attributes)."""
    cleaned = str(expr or "").strip().replace("%", "/100")
    if len(cleaned) > 120:
        raise ValueError("Expression too long")
    tree = ast.parse(cleaned, mode="eval")

    def _ev(node: ast.AST) -> float | int:
        if isinstance(node, ast.Expression):
            return _ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            return node.value
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            val = _ev(node.operand)
            return +val if isinstance(node.op, ast.UAdd) else -val
        if isinstance(node, ast.BinOp) and type(node.op) in _SAFE_OPS:
            left = _ev(node.left)
            right = _ev(node.right)
            if isinstance(node.op, ast.Pow) and abs(float(right)) > 100:
                raise ValueError("Exponent too large")
            return _SAFE_OPS[type(node.op)](left, right)
        raise ValueError(f"Unsupported math node: {type(node).__name__}")

    result = _ev(tree)
    if isinstance(result, float) and result.is_integer():
        return int(result)
    return round(result, 6) if isinstance(result, float) else result


def execute_deterministic_lane(
    lane: str,
    goal: str,
    router_chat: Callable[[list[dict[str, str]]], dict[str, Any]],
    executor: Any,
    emit: Callable[[dict[str, Any]], None],
    general_out: list[tuple[dict[str, Any], str]] | None = None,
) -> tuple[bool, str, str, list[str], dict[str, Any]]:
    """Run one deterministic lane: extract params -> validate (+1 repair) -> ToolExecutor.

    Returns (succeeded, summary_or_fallback_reason, provider_used, tools_used, proof).
    """
    if lane not in LANE_SCHEMAS:
        return False, "not_a_deterministic_lane", "", [], {}

    schema_desc = LANE_SCHEMAS[lane]["desc"]
    prompt = [
        {"role": "system", "content": f"Extract ONLY structured JSON parameters for lane '{lane}': {schema_desc}. No prose."},
        {"role": "user", "content": goal},
    ]
    provider_used = ""
    params: Any = None
    last_err = ""
    for attempt in range(2):  # Initial extract + 1 repair attempt
        try:
            reply = router_chat(prompt)
            provider_used = f"{reply.get('provider', '')}/{reply.get('model', '')}"
            if reply.get("tool_calls"):
                first_tc = reply["tool_calls"][0]
                if general_out is not None:
                    general_out.append(({"action": "tool", "tool": first_tc["name"], "args": first_tc.get("args") or {}}, provider_used))
                return False, "model_returned_native_tool_call", provider_used, [], {}
            params = parse_agent_json(str(reply.get("content") or ""))
            if isinstance(params, dict) and "action" in params:
                if general_out is not None:
                    general_out.append((params, provider_used))
                return False, "model_returned_general_action", provider_used, [], {}
            ok, err = validate_lane_params(lane, params)
            if ok:
                last_err = ""
                break
            last_err = err
        except Exception as exc:
            last_err = str(exc)
        if attempt == 0:
            emit({"type": "lane_repair", "lane": lane, "error": last_err})
            prompt.append({"role": "user", "content": f"[PARAM REPAIR] {last_err}. Return ONLY JSON matching {schema_desc}."})
    if last_err or not isinstance(params, dict):
        return False, f"param_validation_failed: {last_err}", provider_used, [], {}

    # Execute deterministically through ToolExecutor (keeps ALL safety/jail/approval/SSRF/undo gates!)
    tools_used: list[str] = []
    proof: dict[str, Any] = {"files": [], "screenshots": [], "checks": [f"lane:{lane}"]}

    if lane == "math":
        expr = str(params["expression"])
        # The model may only transcribe the owner's expression, never invent one.
        # "what is 17*23" once produced "17 * 23 + 9" and the lane printed 400 as fact.
        goal_nums = {float(n) for n in re.findall(r"\d+(?:\.\d+)?", goal)}
        expr_nums = {float(n) for n in re.findall(r"\d+(?:\.\d+)?", expr)}
        if not expr_nums <= goal_nums:
            return False, f"math_expression_not_grounded: {expr!r} has numbers not in the goal", provider_used, [], {}
        try:
            val = safe_eval_math(expr)
            return True, f"{expr} = {val}", provider_used, [], proof
        except Exception as exc:
            return False, f"math_eval_failed: {exc}", provider_used, [], {}

    if lane == "file_ops":
        op = str(params["op"]).lower()
        tname = f"file_{op}"
        targs = {k: params[k] for k in ("path", "content", "target", "replacement") if k in params}
        res = executor.execute(tname, targs)
        tools_used.append(tname)
        if not res["ok"]:
            return False, f"{tname}_failed: {res['error']}", provider_used, tools_used, {}
        if op in ("write", "edit"):
            proof["files"] = [str(params["path"])]
        return True, f"{tname} succeeded on {params['path']}: {res['output'][:400]}", provider_used, tools_used, proof

    if lane == "memory":
        op = str(params["op"]).lower()
        if op == "save":
            res = executor.execute("memory_save", {
                "category": str(params.get("category", "fact")),
                "title": str(params.get("title") or "note"),
                "content": str(params["content"]),
            })
            tools_used.append("memory_save")
        else:
            res = executor.execute("memory_search", {"query": str(params["query"])})
            tools_used.append("memory_search")
        if not res["ok"]:
            return False, f"memory_{op}_failed: {res['error']}", provider_used, tools_used, {}
        return True, f"memory_{op} result: {res['output'][:600]}", provider_used, tools_used, proof

    if lane == "docs":
        kind = str(params["kind"]).lower()
        if kind == "pdf":
            tname = "pdf_write"
            targs = {"path": str(params["path"]), "title": str(params.get("title") or "Document"), "lines": list(params.get("lines") or [])}
        else:
            tname = "csv_write"
            targs = {"path": str(params["path"]), "headers": list(params.get("headers") or []), "rows": list(params.get("rows") or [])}
        res = executor.execute(tname, targs)
        tools_used.append(tname)
        if not res["ok"]:
            return False, f"{tname}_failed: {res['error']}", provider_used, tools_used, {}
        proof["files"] = [str(params["path"])]
        return True, f"Created {params['path']} via {tname}.", provider_used, tools_used, proof

    if lane == "web_fetch":
        res = executor.execute("web_fetch", {"url": str(params["url"])})
        tools_used.append("web_fetch")
        if not res["ok"]:
            return False, f"web_fetch_failed: {res['error']}", provider_used, tools_used, {}
        return True, f"Fetched {params['url']}: {res['output'][:600]}", provider_used, tools_used, proof

    if lane == "code_run":
        res = executor.execute("code_run", {"language": "python", "code": str(params["code"])})
        tools_used.append("code_run")
        if not res["ok"]:
            return False, f"code_run_failed: {res['error']}", provider_used, tools_used, {}
        return True, f"code_run output: {res['output'][:600]}", provider_used, tools_used, proof

    if lane == "cron":
        res = executor.execute("cron_create", {"schedule_text": str(params["schedule_text"]), "delivery_target": str(params.get("delivery_target", "webui"))})
        tools_used.append("cron_create")
        if not res["ok"]:
            return False, f"cron_create_failed: {res['error']}", provider_used, tools_used, {}
        return True, f"Cron proposal awaiting confirmation: {res['output'][:600]}", provider_used, tools_used, proof

    return False, "unhandled_lane", provider_used, tools_used, {}
