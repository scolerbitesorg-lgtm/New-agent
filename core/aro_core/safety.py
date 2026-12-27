"""Tirith-style safety classifier and human-in-the-loop approval guardrails."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import threading
from dataclasses import dataclass

HARD_BLOCK_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"rm\s+-[a-zA-Z]*r[a-zA-Z]*f?\s+/(?:\s|$|\*)", "Refusing catastrophic root filesystem wipe"),
    (r"\b(mkfs|dd\s+if=.*of=/dev/sd|wipefs|fdisk|parted)\b", "Refusing raw disk destruction command"),
    (r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:", "Refusing fork bomb"),
)

APPROVAL_SHELL_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"\b(rm|unlink|shred|rmdir|truncate)\b", "File deletion or truncation requires single-use owner approval"),
    (r"\b(git\s+push\s+--force|git\s+reset\s+--hard)\b", "Destructive git history rewrite"),
    (r"\b(shutdown|reboot|poweroff|systemctl\s+stop|killall)\b", "Host power or critical service interruption"),
    (r"\b(apt|apt-get|pkg|pip|npm|pnpm)\s+(install|remove|uninstall|purge)\b", "System or package modification requires owner approval"),
    (r"\b(sudo|su|chmod\s+777|chown)\b", "Privilege or permission escalation requires owner approval"),
    (r"vault/\.master\.key|secrets\.enc\.json", "Accessing encrypted vault internals"),
)

SHELL_CHAINING_RE = re.compile(r"[;&|`$]|\$\(")

SAFE_READONLY_BINS = frozenset({
    "ls", "cat", "head", "tail", "wc", "grep", "find", "pwd", "echo", "stat", "file", "which", "date", "uname", "df", "du",
})

APPROVAL_TOOLS = frozenset({"send_external_message", "financial_transaction", "delete_owner_data"})


def action_fingerprint(tool_name: str, args: dict) -> str:
    """Stable hash of an exact tool invocation for single-use delete/danger approval."""
    payload = json.dumps({"tool": tool_name, "args": args}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


class OneTimeApprovalStore:
    """Stores single-use owner approvals bound to an exact action fingerprint."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tokens: set[str] = set()

    def grant_once(self, tool_name: str, args: dict) -> str:
        fp = action_fingerprint(tool_name, args)
        with self._lock:
            self._tokens.add(fp)
        return fp

    def consume(self, tool_name: str, args: dict) -> bool:
        """Consume approval for this exact action once; returns False if missing or already used."""
        fp = action_fingerprint(tool_name, args)
        with self._lock:
            if fp in self._tokens:
                self._tokens.remove(fp)
                return True
            return False


@dataclass
class SafetyDecision:
    """Outcome of evaluating a proposed tool call."""

    decision: str  # "allow" | "approve" | "block"
    reason: str = ""


def _is_docker_sandbox_reachable() -> bool:
    """Return True only when ARO_CODE_SANDBOX=docker is explicitly active and Docker responds."""
    if os.environ.get("ARO_CODE_SANDBOX", "").strip().lower() != "docker":
        return False
    if not shutil.which("docker"):
        return False
    try:
        return subprocess.run(["docker", "info"], capture_output=True, timeout=3).returncode == 0
    except Exception:
        return False


def resolve_approval_mode(interactive: bool = False) -> str:
    """Resolve ARO_APPROVAL_MODE=ask|deny|auto_readonly (default deny when non-interactive)."""
    raw = os.environ.get("ARO_APPROVAL_MODE", "").strip().lower()
    if raw in ("ask", "deny", "auto_readonly"):
        return raw
    return "ask" if interactive else "deny"


_FIND_ACTION_FLAGS = frozenset({
    "-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls",
})


def _has_dangerous_readonly_flags(tokens: list[str]) -> str | None:
    """Reject dangerous flags on otherwise allow-listed binaries."""
    if not tokens:
        return None
    bin_name = tokens[0].split("/")[-1].lower()
    if bin_name == "find":
        for t in tokens[1:]:
            tl = t.lower()
            if tl in _FIND_ACTION_FLAGS or tl.startswith("-fprint"):
                return f"find action flag '{t}' requires owner approval"
    if bin_name == "sed" and any(t == "-i" or t.startswith("-i") or t.startswith("--in-place") for t in tokens[1:]):
        return "sed in-place edit (-i) requires owner approval"
    if bin_name in ("tee", "dd", "xargs"):
        return f"Command '{bin_name}' requires owner approval"
    if bin_name in ("awk", "gawk", "mawk") and "system(" in " ".join(tokens[1:]).lower():
        return "awk system() requires owner approval"
    return None


def _is_safe_readonly_pipeline(cmd: str) -> bool:
    """Allow `ls -la && file foo` style chains when EVERY segment is on SAFE_READONLY_BINS
    and there are NO redirects, subshells, backticks, semicolons, background '&', or action flags.
    """
    if any(ch in cmd for ch in (">", "<", "`", ";", "$(", "(", ")", "\n")):
        return False
    try:
        lexer = shlex.shlex(cmd, posix=True, punctuation_chars="|&")
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return False
    if not tokens:
        return False
    segments: list[list[str]] = [[]]
    for tok in tokens:
        if tok in ("&&", "||", "|"):
            if not segments[-1]:
                return False
            segments.append([])
        elif tok == "&":
            return False
        else:
            segments[-1].append(tok)
    if not segments[-1]:
        return False
    for seg in segments:
        first_bin = seg[0].split("/")[-1].lower()
        if not first_bin or first_bin not in SAFE_READONLY_BINS:
            return False
        if _has_dangerous_readonly_flags(seg) is not None:
            return False
    return True


def evaluate_tool_call(tool_name: str, args: dict) -> SafetyDecision:
    """Classify a tool call as allow, approve (owner confirmation), or block."""
    if tool_name in APPROVAL_TOOLS:
        return SafetyDecision(
            decision="approve",
            reason=f"Tool '{tool_name}' performs an external or irreversible action",
        )

    if tool_name == "code_run":
        lang = str(args.get("language", "python")).lower()
        code = str(args.get("code") or "").strip()
        for pat, reason in HARD_BLOCK_PATTERNS:
            if re.search(pat, code, flags=re.IGNORECASE):
                return SafetyDecision(decision="block", reason=reason)
        if lang in ("python", "py", "python3"):
            from aro_core.code_guard import scan_python_code_safety
            safe, reasons = scan_python_code_safety(code)
            if not safe:
                return SafetyDecision(
                    decision="approve",
                    reason=f"Python AST allow-list guard (speed bump, not a sandbox): {'; '.join(reasons[:3])}",
                )
            return SafetyDecision(decision="allow")
        if lang in ("node", "js", "javascript", "ts", "typescript"):
            if _is_docker_sandbox_reachable():
                return SafetyDecision(decision="allow")
            return SafetyDecision(
                decision="approve",
                reason=f"'{lang}' code_run has no static guard and requires owner approval unless ARO_CODE_SANDBOX=docker is active and reachable",
            )
        if lang in ("bash", "sh"):
            return evaluate_tool_call("shell", {"command": code})

    if tool_name in ("shell", "process_start"):
        from aro_core.exec_policy import evaluate_exec_command
        res = evaluate_exec_command(args.get("command") or "")
        return SafetyDecision(decision=res.decision, reason=res.reason)

    if tool_name == "email_action" and str(args.get("action", "")).lower() == "send":
        return SafetyDecision(decision="approve", reason="Sending email in owner's name requires approval")

    if tool_name == "github_action" and str(args.get("action", "")).lower() == "create_issue":
        return SafetyDecision(decision="approve", reason="Creating public GitHub issue requires approval")

    if tool_name == "file_write":
        path_str = str(args.get("path", ""))
        if "/vault/" in path_str or path_str.endswith("secrets.enc.json"):
            return SafetyDecision(decision="block", reason="Use vault tools instead of writing vault files directly")

    if tool_name == "http_request":
        method = str(args.get("method", "GET")).upper()
        url = str(args.get("url", "")).lower()
        if method in ("POST", "PUT", "DELETE") and any(
            kw in url for kw in ("stripe.com", "paypal.com", "razorpay", "checkout", "payment", "transfer")
        ):
            return SafetyDecision(
                decision="approve",
                reason="Potential payment or financial API mutation requires owner approval",
            )

    return SafetyDecision(decision="allow")
