"""Phase 1 Persistence Engine: StrategyLedger, Failure Classifier, Escalation Ladder (L1-L6), and Resource Sanity.

Philosophy: "Never give up, never loop blindly."
Hard safety boundaries (captcha, auth brute-force, bypassing site limits, owner approvals)
ALWAYS stop and escalate to L6 (`needs_input`) instead of retrying or bypassing.
"""

from __future__ import annotations

import hashlib
import json
import random
import re
import time
from dataclasses import asdict, dataclass, field
from typing import Any

ESCALATION_LADDER: tuple[str, ...] = (
    "L1_retry_backoff",
    "L2_alternative_tool",
    "L3_alternative_plan",
    "L4_parallel_subagents",
    "L5_research_mode",
    "L6_needs_input",
)

RECOVERY_STRATEGIES: dict[str, list[str]] = {
    "element_not_found": [
        "refresh DOM snapshot",
        "scroll viewport and re-snapshot",
        "search by visible text / aria-label / role",
        "switch to vision coordinate click",
        "check iframes and shadow DOM",
        "try keyboard navigation (Tab/Enter)",
    ],
    "blocked_403": [
        "try different tool path (web_fetch vs browser)",
        "use a different search engine",
        "check cached or archive copy",
        "check official API or documentation endpoint",
        "check RSS feed or sitemap.xml",
    ],
    "timeout": [
        "retry with jittered backoff and longer timeout",
        "switch to lighter endpoint (web_fetch vs full browser)",
        "split request into smaller chunks",
    ],
    "rate_limit": [
        "wait with jittered Retry-After backoff",
        "rotate to another configured key/provider",
        "batch or reduce request frequency",
    ],
    "dependency_missing": [
        "use a pure-stdlib alternative",
        "use a different installed CLI binary",
        "use a Python-only fallback",
        "request owner approval to install the missing package",
    ],
    "tool_bug": [
        "write a small helper script via code_run",
        "try an alternate tool with simpler arguments",
        "propose a new plugin via plugin_create (staging + tests + approval)",
    ],
    "wrong_assumption": [
        "inspect actual file/API output before retrying",
        "re-plan from scratch with verified facts",
    ],
    "site_changed": [
        "re-read DOM snapshot and locate updated selectors",
        "check site navigation menu or search box",
        "check official API/RSS alternative",
    ],
    "captcha": [
        "PAUSE and notify owner with screenshot (NO bypass allowed)",
    ],
    "auth_required": [
        "PAUSE and ask owner to sign in or provide vault reference (NO credential guessing)",
    ],
    "unknown": [
        "inspect raw error and try an alternative tool",
        "re-plan from scratch with ledger context",
        "research official docs/web for a solution",
    ],
}

# Classes that MUST escalate directly to owner without retrying or attempting workarounds.
HARD_SAFETY_STOP_CLASSES = frozenset({"captcha", "auth_required"})

_HARD_SAFETY_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"\b(captcha|recaptcha|hcaptcha|turnstile|anti-bot|verify you are human|cloudflare challenge)\b", "captcha"),
    (r"\b(brute[- ]?force|credential guess|bypass login|bypass auth|evade rate limit)\b", "auth_required"),
)


def classify_error(error_msg: str) -> str:
    """Classify a tool or runtime error string into a structured failure class."""
    low = (error_msg or "").lower()
    if any(k in low for k in ("captcha", "recaptcha", "hcaptcha", "turnstile", "verify you are human", "anti-bot")):
        return "captcha"
    if any(k in low for k in ("401", "unauthorized", "login required", "sign in required", "auth required", "2fa", "mfa", "otp required")):
        return "auth_required"
    if any(k in low for k in ("429", "rate limit", "too many requests", "quota exceeded")):
        return "rate_limit"
    if any(k in low for k in ("403", "forbidden", "access denied", "blocked")):
        return "blocked_403"
    if any(k in low for k in ("timed out", "timeout", "deadline exceeded")):
        return "timeout"
    if any(k in low for k in ("no such element", "element not found", "selector not found", "stale element", "locator")):
        return "element_not_found"
    if any(k in low for k in ("modulenotfounderror", "no module named", "command not found", "not installed", "importerror", "filenotfounderror: [errno 2] no such file")):
        return "dependency_missing"
    if any(k in low for k in ("dom changed", "layout changed", "unexpected page", "redirected")):
        return "site_changed"
    if any(k in low for k in ("traceback", "syntaxerror", "typeerror", "keyerror", "attributeerror", "indexerror", "assertionerror")):
        return "tool_bug"
    if any(k in low for k in ("not found", "does not exist", "invalid argument", "wrong path", "expected ")):
        return "wrong_assumption"
    return "unknown"


def is_hard_safety_stop(error_class: str, error_msg: str = "") -> tuple[bool, str]:
    """Check whether persistence MUST stop and escalate to the owner immediately."""
    if error_class in HARD_SAFETY_STOP_CLASSES:
        return True, error_class
    for pat, label in _HARD_SAFETY_PATTERNS:
        if re.search(pat, error_msg or "", flags=re.IGNORECASE):
            return True, label
    return False, ""


def _canonicalize_value(val: Any) -> Any:
    if isinstance(val, str):
        return re.sub(r"\s+", " ", val.strip())
    if isinstance(val, dict):
        return {str(k): _canonicalize_value(val[k]) for k in sorted(val.keys()) if str(k) not in ("_ts", "request_id", "timestamp")}
    if isinstance(val, list):
        return [_canonicalize_value(v) for v in val]
    return val


def args_signature(tool: str, args: dict[str, Any] | None) -> str:
    """Deterministic hash representing a materially identical tool+args invocation."""
    canon = {"tool": tool.strip().lower(), "args": _canonicalize_value(args or {})}
    blob = json.dumps(canon, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def jittered_strategy_backoff(round_num: int, base: float = 0.25, cap: float = 8.0) -> float:
    """Bounded jittered backoff between persistence rounds to avoid hot loops."""
    exp = min(cap, base * (2 ** max(0, round_num - 1)))
    return round(random.uniform(exp * 0.5, exp), 3)


@dataclass
class LedgerEntry:
    """Single recorded approach attempt inside a task's StrategyLedger."""

    approach_id: str
    tool: str
    args_signature: str
    outcome: str  # "ok" | "fail" | "blocked_safety" | "refused_repeat"
    error_class: str = ""
    evidence: str = ""
    strategy: str = ""
    ts: float = field(default_factory=time.time)


_SEARCH_STOPWORDS = frozenset({
    "the", "a", "an", "in", "of", "on", "for", "to", "and", "or", "is", "are", "was", "what", "how", "why", "today", "current", "now", "me", "my",
})


def search_tokens(query: str) -> frozenset[str]:
    cleaned = re.sub(r"[^a-z0-9\s]", " ", (query or "").lower())
    return frozenset(t for t in cleaned.split() if t and t not in _SEARCH_STOPWORDS)


def search_similarity(q1: str, q2: str) -> float:
    """Jaccard token-set similarity (dropping stopwords) for near-duplicate search detection."""
    t1, t2 = search_tokens(q1), search_tokens(q2)
    if not t1 or not t2:
        return 0.0
    return len(t1 & t2) / len(t1 | t2)


class StrategyLedger:
    """Per-task persistent record preventing duplicate failing strategies and driving L1->L6 escalation."""

    def __init__(self, task_id: str) -> None:
        self.task_id = task_id
        self.entries: list[LedgerEntry] = []
        self.escalation_index: int = 0
        self.progress_score: int = 0
        self.zero_progress_rounds: int = 0
        self._seen_evidence_hashes: set[str] = set()
        self._tried_strategies: dict[str, list[str]] = {}
        self.search_queries: list[str] = []
        self.no_new_url_searches: int = 0
        self._seen_urls: set[str] = set()
        self._call_history: list[str] = []
        self._loop_nudged: bool = False

    def record_loop_check(self, tool_name: str, args: dict[str, Any] | None) -> str:
        """Unified loop/oscillation detector inside StrategyLedger: returns 'ok', 'nudge', or 'stuck'."""
        sig = f"{(tool_name or '').strip().lower()}:{args_signature(tool_name, args)}"
        self._call_history.append(sig)
        if len(self._call_history) > 12:
            self._call_history = self._call_history[-12:]
        repeated = len(self._call_history) >= 3 and self._call_history[-1] == self._call_history[-2] == self._call_history[-3]
        oscillating = (
            len(self._call_history) >= 4
            and self._call_history[-1] == self._call_history[-3]
            and self._call_history[-2] == self._call_history[-4]
            and self._call_history[-1] != self._call_history[-2]
        )
        if repeated or oscillating:
            if not self._loop_nudged:
                self._loop_nudged = True
                return "nudge"
            return "stuck"
        self._loop_nudged = False
        return "ok"

    def has_similar_search(self, query: str, threshold: float = 0.7) -> bool:
        """Return True if a materially identical search query (Jaccard >= threshold) was already run."""
        return any(search_similarity(query, prev) >= threshold for prev in self.search_queries)

    def record_search_urls(self, query: str, urls: list[str]) -> dict[str, Any]:
        """Track search query + novel URL count; signals stop after 3 searches with zero new URLs."""
        self.search_queries.append(query)
        new_urls = [u for u in urls if u and u not in self._seen_urls]
        self._seen_urls.update(new_urls)
        if new_urls:
            self.no_new_url_searches = 0
        else:
            self.no_new_url_searches += 1
        return {
            "new_url_count": len(new_urls),
            "no_new_url_searches": self.no_new_url_searches,
            "should_stop_searching": self.no_new_url_searches >= 3,
        }

    def has_failed(self, tool: str, args: dict[str, Any] | None) -> bool:
        """Return True if this exact (tool, args_signature) already failed in this task."""
        sig = args_signature(tool, args)
        return any(e.tool == tool.strip().lower() and e.args_signature == sig and e.outcome in ("fail", "blocked_safety") for e in self.entries)

    def current_level(self) -> str:
        idx = min(max(0, self.escalation_index), len(ESCALATION_LADDER) - 1)
        return ESCALATION_LADDER[idx]

    def _record_evidence_gain(self, evidence: str) -> bool:
        cleaned = re.sub(r"\s+", " ", (evidence or "").strip())
        if not cleaned or len(cleaned) < 5:
            return False
        eh = hashlib.sha256(cleaned[:500].encode("utf-8")).hexdigest()[:12]
        if eh in self._seen_evidence_hashes:
            return False
        self._seen_evidence_hashes.add(eh)
        self.progress_score += 1
        return True

    def next_recovery_strategy(self, error_class: str) -> str | None:
        """Pick the next untried recovery strategy for an error class, or None if exhausted."""
        options = RECOVERY_STRATEGIES.get(error_class, RECOVERY_STRATEGIES["unknown"])
        tried = self._tried_strategies.setdefault(error_class, [])
        for opt in options:
            if opt not in tried:
                tried.append(opt)
                return opt
        return None

    def escalate(self, reason: str = "") -> str:
        """Advance to the next escalation level (max L6_needs_input)."""
        if self.escalation_index < len(ESCALATION_LADDER) - 1:
            self.escalation_index += 1
        self.zero_progress_rounds = 0
        return self.current_level()

    def record(
        self,
        tool: str,
        args: dict[str, Any] | None,
        outcome: str,
        error_msg: str = "",
        evidence: str = "",
        strategy: str = "",
    ) -> dict[str, Any]:
        """Record an attempt, update progress score, classify failure, and compute next action guidance."""
        sig = args_signature(tool, args)
        aid = f"A{len(self.entries) + 1:03d}"
        err_class = classify_error(error_msg) if outcome in ("fail", "blocked_safety") else ""
        hard_stop, stop_reason = is_hard_safety_stop(err_class, error_msg) if outcome in ("fail", "blocked_safety") else (False, "")

        if hard_stop:
            outcome = "blocked_safety"
            err_class = stop_reason
            self.escalation_index = len(ESCALATION_LADDER) - 1  # Immediate L6

        entry = LedgerEntry(
            approach_id=aid,
            tool=tool.strip().lower(),
            args_signature=sig,
            outcome=outcome,
            error_class=err_class,
            evidence=evidence[:300],
            strategy=strategy,
        )
        self.entries.append(entry)
        if tool.strip().lower() == "web_search" and isinstance(args, dict) and args.get("query"):
            self.search_queries.append(str(args["query"]))

        gained = self._record_evidence_gain(evidence if outcome == "ok" else (error_msg if evidence == "" and outcome == "fail" and False else evidence))
        if outcome == "ok" and gained:
            self.zero_progress_rounds = 0
        elif outcome in ("fail", "refused_repeat") and not gained:
            self.zero_progress_rounds += 1
            if self.zero_progress_rounds >= 3:
                self.escalate("3 consecutive rounds with zero new evidence")

        next_strat = None
        if hard_stop:
            next_strat = RECOVERY_STRATEGIES.get(stop_reason, [None])[0]
        elif outcome in ("fail", "refused_repeat"):
            next_strat = self.next_recovery_strategy(err_class or "unknown")

        return {
            "entry": asdict(entry),
            "hard_safety_stop": hard_stop,
            "error_class": err_class,
            "escalation_level": self.current_level(),
            "progress_score": self.progress_score,
            "zero_progress_rounds": self.zero_progress_rounds,
            "suggested_strategy": next_strat,
            "gained_evidence": gained,
        }

    def build_l6_report(self, goal: str, question: str) -> str:
        """Build a concise L6 needs_input report listing tried approaches and ONE specific question."""
        lines = [f"Goal paused (needs your input): {goal}", "", "Approaches already tried:"]
        for e in self.entries[-12:]:
            detail = f" [{e.error_class}]" if e.error_class else ""
            strat = f" ({e.strategy})" if e.strategy else ""
            lines.append(f"- {e.approach_id}: {e.tool}{strat} -> {e.outcome}{detail}")
        lines.append("")
        lines.append(f"Question for you: {question}")
        return "\n".join(lines)

    def summary(self) -> dict[str, Any]:
        """Status snapshot suitable for /api/status and logs."""
        return {
            "task_id": self.task_id,
            "attempts": len(self.entries),
            "failed_attempts": sum(1 for e in self.entries if e.outcome == "fail"),
            "refused_repeats": sum(1 for e in self.entries if e.outcome == "refused_repeat"),
            "escalation_level": self.current_level(),
            "progress_score": self.progress_score,
            "zero_progress_rounds": self.zero_progress_rounds,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "entries": [asdict(e) for e in self.entries],
            "escalation_index": self.escalation_index,
            "progress_score": self.progress_score,
            "zero_progress_rounds": self.zero_progress_rounds,
            "seen_evidence_hashes": sorted(self._seen_evidence_hashes),
            "tried_strategies": self._tried_strategies,
            "call_history": list(self._call_history),
            "loop_nudged": self._loop_nudged,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "StrategyLedger":
        ledger = cls(str(data.get("task_id", "unknown")))
        ledger.entries = [LedgerEntry(**e) for e in data.get("entries", [])]
        ledger.escalation_index = int(data.get("escalation_index", 0))
        ledger.progress_score = int(data.get("progress_score", 0))
        ledger.zero_progress_rounds = int(data.get("zero_progress_rounds", 0))
        ledger._seen_evidence_hashes = set(data.get("seen_evidence_hashes", []))
        ledger._tried_strategies = {str(k): list(v) for k, v in data.get("tried_strategies", {}).items()}
        ledger._call_history = [str(x) for x in data.get("call_history", [])][-12:]
        ledger._loop_nudged = bool(data.get("loop_nudged", False))
        return ledger
