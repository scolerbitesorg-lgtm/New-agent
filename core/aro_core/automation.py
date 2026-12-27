"""Phase 2 Automation: natural-language cron (English/Hinglish + confirmation + history),
opt-in Heartbeat, sandboxed programmatic tool bridge, verified-known_hosts SSH backend,
named Bots, and dispute re-run helper.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

from aro_core.code_guard import scan_python_code_safety


def parse_nl_cron(text: str, default_target: str = "webui") -> dict[str, Any]:
    """Parse English/Hinglish natural-language schedule into a structured job awaiting confirmation."""
    raw = (text or "").strip()
    low = raw.lower()
    schedule = ""
    task = raw
    target = default_target

    for ch in ("telegram", "whatsapp", "discord", "slack", "email", "webui"):
        if f"on {ch}" in low or f"via {ch}" in low or f"{ch} par" in low:
            target = ch
            break

    m_min = re.search(r"(?:every|har)\s+(\d+)\s*(?:min|mins|minutes?)", low)
    m_time = re.search(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm|baje)?", low)
    if m_min:
        schedule = f"*/{int(m_min.group(1))} * * * *"
        task = re.sub(r"^(?:every|har)\s+\d+\s*(?:min|mins|minutes?)\s*", "", raw, flags=re.I).strip()
    elif "weekday" in low:
        hr, mn = _extract_hm(m_time, low)
        schedule = f"{mn} {hr} * * 1-5"
        task = re.sub(r"^every\s+weekday\s+(?:at\s+)?\d{1,2}(?::\d{2})?\s*(?:am|pm)?\s*", "", raw, flags=re.I).strip()
    elif "every day" in low or "daily" in low or "har roz" in low:
        hr, mn = _extract_hm(m_time, low)
        schedule = f"{mn} {hr} * * *"
        task = re.sub(r"^(?:every\s+day|daily|har\s+roz)\s*(?:subah|shaam|raat|at)?\s*\d{1,2}(?::\d{2})?\s*(?:am|pm|baje)?\s*", "", raw, flags=re.I).strip()
    else:
        return {"ok": False, "error": f"Could not parse schedule from: {raw!r}"}

    return {
        "ok": True,
        "schedule_expr": schedule,
        "task_prompt": task or raw,
        "delivery_target": target,
        "status": "pending_confirmation",
        "confirmation_prompt": f"Confirm schedule `{schedule}` -> run `{task or raw}` -> deliver to `{target}`?",
    }


def _extract_hm(m: re.Match[str] | None, low: str) -> tuple[int, int]:
    if not m:
        return 9, 0
    hr = int(m.group(1))
    mn = int(m.group(2) or 0)
    suf = (m.group(3) or "").lower()
    if suf == "pm" and hr < 12:
        hr += 12
    elif suf == "am" and hr == 12:
        hr = 0
    elif suf == "baje" and ("shaam" in low or "raat" in low) and hr < 12:
        hr += 12
    return hr % 24, mn % 60


class CronStore:
    """Confirmation-gated cron store with pause, delete, and run history."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _load(self) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return []

    def _save(self, items: list[dict[str, Any]]) -> None:
        self.path.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")

    def propose(self, nl_text: str, default_target: str = "webui") -> dict[str, Any]:
        parsed = parse_nl_cron(nl_text, default_target=default_target)
        if not parsed.get("ok"):
            return parsed
        job = {
            "id": f"cron-{uuid.uuid4().hex[:6]}",
            "schedule_expr": parsed["schedule_expr"],
            "task_prompt": parsed["task_prompt"],
            "delivery_target": parsed["delivery_target"],
            "status": "pending_confirmation",
            "history": [],
            "created_at": time.time(),
        }
        items = self._load()
        items.append(job)
        self._save(items)
        return {"ok": True, "job": job, "confirmation_prompt": parsed["confirmation_prompt"]}

    def confirm(self, job_id: str) -> dict[str, Any]:
        items = self._load()
        for j in items:
            if j["id"] == job_id:
                j["status"] = "active"
                self._save(items)
                return {"ok": True, "job": j}
        return {"ok": False, "error": f"Job '{job_id}' not found"}

    def pause(self, job_id: str) -> dict[str, Any]:
        items = self._load()
        for j in items:
            if j["id"] == job_id:
                j["status"] = "paused"
                self._save(items)
                return {"ok": True, "job": j}
        return {"ok": False, "error": f"Job '{job_id}' not found"}

    def delete(self, job_id: str) -> bool:
        items = self._load()
        kept = [j for j in items if j["id"] != job_id]
        if len(kept) == len(items):
            return False
        self._save(kept)
        return True

    def record_run(self, job_id: str, ok: bool, detail: str = "") -> None:
        items = self._load()
        for j in items:
            if j["id"] == job_id:
                j.setdefault("history", []).append({"ts": time.time(), "ok": ok, "detail": detail[:200]})
                j["history"] = j["history"][-20:]
                self._save(items)
                return

    def list_jobs(self) -> list[dict[str, Any]]:
        return self._load()


class HeartbeatRunner:
    """Optional periodic checklist runner (default OFF). Silent when nothing needs attention."""

    def __init__(self, enabled: bool = False, max_runs_per_hour: int = 4) -> None:
        self.enabled = enabled
        self.max_runs_per_hour = max(1, int(max_runs_per_hour))
        self._runs: list[float] = []

    def tick(
        self,
        checklist_path: Path,
        check_fn: Callable[[str], dict[str, Any]],
        now: float | None = None,
    ) -> dict[str, Any]:
        if not self.enabled:
            return {"status": "disabled", "notify": False, "alerts": []}
        ts = time.time() if now is None else now
        self._runs = [t for t in self._runs if ts - t < 3600.0]
        if len(self._runs) >= self.max_runs_per_hour:
            return {"status": "rate_capped", "notify": False, "alerts": []}
        if not checklist_path.is_file():
            return {"status": "no_checklist", "notify": False, "alerts": []}

        self._runs.append(ts)
        alerts: list[str] = []
        for line in checklist_path.read_text(encoding="utf-8", errors="replace").splitlines():
            item = line.strip().lstrip("-* ").strip()
            if not item or item.startswith("#"):
                continue
            res = check_fn(item)
            if res.get("needs_attention"):
                alerts.append(f"{item}: {res.get('detail', 'needs attention')}")
        return {"status": "ok", "notify": len(alerts) > 0, "alerts": alerts}


_CHILD_BRIDGE_RUNNER = r"""
def _aro_bootstrap():
    import io, json, sys
    _in = sys.stdin
    _out = sys.stdout
    sys.stdout = io.StringIO()
    first = json.loads(_in.readline())
    code = str(first.get("code", ""))

    def _aro_call(tool_name, args=None):
        _out.write(json.dumps({"rpc": "call", "tool": str(tool_name), "args": args if isinstance(args, dict) else {}}) + "\n")
        _out.flush()
        line = _in.readline()
        if not line:
            raise RuntimeError("Parent RPC closed")
        return json.loads(line)

    safe_builtins = {
        "len": len, "sum": sum, "min": min, "max": max, "str": str,
        "int": int, "float": float, "bool": bool, "dict": dict, "list": list,
        "tuple": tuple, "set": set, "range": range, "sorted": sorted,
        "enumerate": enumerate, "zip": zip, "abs": abs, "round": round,
        "any": any, "all": all, "repr": repr, "print": print,
    }
    ns = {"aro_call": _aro_call, "result": None}
    # aro_call must live in globals too: comprehensions, lambdas and nested
    # functions resolve names from __globals__, so locals-only raised NameError.
    glob = {"__builtins__": safe_builtins, "aro_call": _aro_call}
    try:
        exec(compile(code, "<aro_bridge>", "exec"), glob, ns)
        payload = {"rpc": "done", "result": ns.get("result")}
    except Exception as exc:
        payload = {"rpc": "error", "error": f"{type(exc).__name__}: {exc}"}
    _out.write(json.dumps(payload, default=str) + "\n")
    _out.flush()

_aro_bootstrap()
"""


def _build_script_subprocess_cmd(tmpdir: str) -> tuple[list[str] | None, str]:
    """Select the strongest available OS sandbox for the script_run subprocess.

    Fail-closed: docker -> podman -> bwrap. When none is usable the caller gets
    ``None`` and must refuse to run the script; it never degrades to an unsandboxed
    local python process.
    """
    pref = os.environ.get("ARO_CODE_SANDBOX", "auto").strip().lower()
    if pref in ("auto", "docker") and shutil.which("docker"):
        try:
            if subprocess.run(["docker", "info"], capture_output=True, timeout=3).returncode == 0:
                uid_gid = f"{os.getuid()}:{os.getgid()}" if hasattr(os, "getuid") else "1000:1000"
                return (
                    [
                        "docker", "run", "--rm", "-i", "--network", "none", "--read-only",
                        "--memory", "256m", "--cpus", "1", "--user", uid_gid,
                        "python:3.12-slim", "python3", "-I", "-u", "-c", _CHILD_BRIDGE_RUNNER,
                    ],
                    "docker",
                )
        except Exception:
            pass
    if pref in ("auto", "podman") and shutil.which("podman"):
        try:
            if subprocess.run(["podman", "info"], capture_output=True, timeout=3).returncode == 0:
                return (
                    [
                        "podman", "run", "--rm", "-i", "--network", "none", "--read-only",
                        "--memory", "256m", "--cpus", "1",
                        "python:3.12-slim", "python3", "-I", "-u", "-c", _CHILD_BRIDGE_RUNNER,
                    ],
                    "podman",
                )
        except Exception:
            pass
    if pref in ("auto", "bwrap") and shutil.which("bwrap"):
        try:
            probe = subprocess.run(["bwrap", "--unshare-all", "--ro-bind", "/", "/", "true"], capture_output=True, timeout=3)
        except Exception:
            probe = None
        if probe is not None and probe.returncode == 0:
            cmd = ["bwrap", "--unshare-net", "--die-with-parent", "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
            for p in ("/usr", "/lib", "/lib64", "/bin"):
                if os.path.exists(p):
                    cmd.extend(["--ro-bind", p, p])
            cmd.extend(["python3", "-I", "-u", "-c", _CHILD_BRIDGE_RUNNER])
            return cmd, "bwrap"
    return None, "none"


class ProgrammaticToolBridge:
    """Call-capped subprocess JSON-RPC bridge letting allow-listed Python scripts invoke ARO tools.

    Executes the script in a separate isolated child process (docker/podman/bwrap when available,
    else isolated `-I` Python subprocess with scrubbed env). The child NEVER receives references to
    `executor`, `ctx`, `vault`, or `cfg`; every tool call crosses stdin/stdout JSON-RPC and is
    re-checked by the parent through real safety/approval/jail gates.
    """

    def __init__(self, executor: Any, max_calls: int = 10, timeout: float = 15.0) -> None:
        self.executor = executor
        self.max_calls = max(1, int(max_calls))
        self.timeout = max(1.0, float(timeout))
        self.calls_made = 0
        self.audit_log: list[dict[str, Any]] = []

    def _redact(self, value: Any) -> Any:
        redactor = getattr(getattr(self.executor, "ctx", None), "redactor", None)
        if redactor is None:
            return value
        if isinstance(value, str):
            return redactor.redact(value)
        if isinstance(value, dict):
            return {k: self._redact(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self._redact(v) for v in value]
        return value

    def call(self, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        if self.calls_made >= self.max_calls:
            return {"ok": False, "error": f"Bridge call cap ({self.max_calls}) reached"}
        self.calls_made += 1
        res = self.executor.execute(tool_name, args)
        safe_res = self._redact(res)
        self.audit_log.append({"tool": tool_name, "ok": bool(safe_res.get("ok")), "ts": time.time()})
        return safe_res

    def run_script(self, script_code: str) -> dict[str, Any]:
        safe, reasons = scan_python_code_safety(script_code)
        if not safe:
            return {"ok": False, "status": "rejected_ast", "reasons": reasons}
        tmpdir = tempfile.mkdtemp(prefix="aro-script-")
        cmd, isolation = _build_script_subprocess_cmd(tmpdir)
        if cmd is None:
            shutil.rmtree(tmpdir, ignore_errors=True)
            return {
                "ok": False,
                "status": "sandbox_unavailable",
                "error": (
                    "Refusing to run script: no OS sandbox available (install docker, podman or bwrap). "
                    "script_run never falls back to an unsandboxed local python process."
                ),
                "isolation": isolation,
            }
        scrubbed_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": tmpdir, "LANG": "C.UTF-8"}
        proc: subprocess.Popen[str] | None = None
        timer: threading.Timer | None = None
        timed_out = False

        def _kill() -> None:
            nonlocal timed_out
            timed_out = True
            if proc is not None and proc.poll() is None:
                try:
                    proc.kill()
                except OSError:
                    pass

        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=tmpdir,
                env=scrubbed_env,
                text=True,
                bufsize=1,
            )
            timer = threading.Timer(self.timeout, _kill)
            timer.daemon = True
            timer.start()
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(json.dumps({"cmd": "run", "code": script_code}) + "\n")
            proc.stdin.flush()

            final_result: Any = None
            err_msg = ""
            while True:
                line = proc.stdout.readline()
                if not line:
                    if timed_out:
                        err_msg = f"script_run timed out after {self.timeout}s"
                    elif proc.returncode not in (0, None):
                        stderr_text = proc.stderr.read() if proc.stderr is not None else ""
                        err_msg = f"script subprocess exited {proc.returncode}: {stderr_text[-400:]}"
                    break
                msg = json.loads(line)
                kind = msg.get("rpc")
                if kind == "call":
                    tool_name = str(msg.get("tool", ""))
                    raw_args = msg.get("args")
                    tool_args = raw_args if isinstance(raw_args, dict) else {}
                    reply = self.call(tool_name, tool_args)
                    proc.stdin.write(json.dumps(reply, default=str) + "\n")
                    proc.stdin.flush()
                elif kind == "done":
                    final_result = self._redact(msg.get("result"))
                    break
                elif kind == "error":
                    err_msg = str(self._redact(str(msg.get("error", "script error"))))
                    break
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=1.0)
            if err_msg:
                return {"ok": False, "status": "script_error", "error": err_msg, "isolation": isolation, "calls_made": self.calls_made, "audit": self.audit_log}
            return {"ok": True, "result": final_result, "isolation": isolation, "calls_made": self.calls_made, "audit": self.audit_log}
        finally:
            if timer is not None:
                timer.cancel()
            if proc is not None and proc.poll() is None:
                try:
                    proc.kill()
                except OSError:
                    pass
            for pipe in (proc.stdin, proc.stdout, proc.stderr) if proc is not None else ():
                if pipe is not None:
                    try:
                        pipe.close()
                    except OSError:
                        pass
            shutil.rmtree(tmpdir, ignore_errors=True)


def build_ssh_command(
    host: str,
    user: str,
    remote_cmd: str,
    known_hosts_path: Path,
    *,
    password: str | None = None,
    port: int = 22,
) -> dict[str, Any]:
    """Build key-only SSH command requiring verified known_hosts (rejects passwords & unknown hosts)."""
    if password:
        return {"ok": False, "error": "Passwords are forbidden in SSH args; use SSH keys only."}
    if not known_hosts_path.is_file():
        return {"ok": False, "error": f"known_hosts file missing: {known_hosts_path} (refusing unverified host key)"}
    known_text = known_hosts_path.read_text(encoding="utf-8", errors="replace")
    if host not in known_text:
        return {"ok": False, "error": f"Host '{host}' not found in known_hosts (rejecting unknown host key)"}
    from aro_core.exec_policy import evaluate_exec_command
    pol = evaluate_exec_command(remote_cmd)
    if pol.decision == "block":
        return {"ok": False, "error": f"Blocked by exec policy: {pol.reason}"}
    argv = [
        "ssh",
        "-o", "StrictHostKeyChecking=yes",
        "-o", f"UserKnownHostsFile={known_hosts_path}",
        "-o", "BatchMode=yes",
        "-p", str(int(port)),
        f"{user}@{host}",
        remote_cmd,
    ]
    return {"ok": True, "needs_approval": True, "argv": argv}


@dataclass
class BotProfile:
    """Named Bot combining role file + model preset + isolated memory scope + routines."""

    name: str
    role: str
    model_preset: str
    memory_scope: str
    routines: list[str] = field(default_factory=list)


class BotRegistry:
    """Registry of named Bots addressable via @mention."""

    def __init__(self) -> None:
        self._bots: dict[str, BotProfile] = {}

    def register(self, bot: BotProfile) -> None:
        self._bots[bot.name.lower()] = bot

    def resolve_mention(self, text: str) -> BotProfile | None:
        m = re.search(r"@([a-zA-Z0-9_-]+)", text or "")
        if not m:
            return None
        return self._bots.get(m.group(1).lower())


def run_with_dispute_round(
    worker_fn: Callable[[str | None], dict[str, Any]],
    reviewer_fn: Callable[[dict[str, Any]], dict[str, Any]],
) -> dict[str, Any]:
    """Run worker -> reviewer; if reviewer returns 'dispute', re-run once with objection attached."""
    out1 = worker_fn(None)
    rev1 = reviewer_fn(out1)
    if rev1.get("verdict") != "dispute":
        return {"status": "done" if rev1.get("verdict") == "approve" else "needs_input", "rounds": 1, "output": out1, "review": rev1}
    objection = str(rev1.get("objection", "Clarify evidence"))
    out2 = worker_fn(objection)
    rev2 = reviewer_fn(out2)
    return {
        "status": "done" if rev2.get("verdict") == "approve" else "needs_input",
        "rounds": 2,
        "output": out2,
        "review": rev2,
    }
