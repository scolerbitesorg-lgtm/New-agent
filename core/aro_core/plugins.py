"""Phase 3 Plugin System: staged creation, AST scan, sandboxed self-tests, owner approval,
git versioning, rollback, and auto-disable after 3 consecutive failures.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

from aro_core.code_guard import scan_python_code_safety
from aro_core.config import AROConfig


def describe_permissions(perms: dict[str, Any] | None) -> str:
    """Explain requested plugin permissions in plain language for owner approval."""
    p = perms or {}
    parts: list[str] = []
    if p.get("network"):
        parts.append("access the internet")
    else:
        parts.append("no network access")
    fs_paths = p.get("filesystem") or []
    if fs_paths:
        parts.append(f"read/write paths: {', '.join(str(x) for x in fs_paths)}")
    else:
        parts.append("no extra filesystem paths")
    if p.get("shell"):
        parts.append("run shell commands (gated by owner approval)")
    else:
        parts.append("no shell access")
    return "; ".join(parts)


class PluginManager:
    """Manages staged and enabled plugins inside `<ARO_HOME>/plugins` with git versioning."""

    def __init__(self, cfg: AROConfig) -> None:
        self.cfg = cfg
        self.root = cfg.home / "plugins"
        self.staging = self.root / "_staging"
        self.state_path = self.root / ".state.json"
        self.root.mkdir(parents=True, exist_ok=True)
        self.staging.mkdir(parents=True, exist_ok=True)
        self._ensure_git()

    def _git(self, *args: str, check: bool = True) -> str:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(self.root),
            text=True,
            capture_output=True,
            check=check,
        )
        return proc.stdout.strip()

    def _ensure_git(self) -> None:
        if not (self.root / ".git").exists():
            self._git("init", "-b", "main")
            self._git("config", "user.email", "aro-plugins@localhost")
            self._git("config", "user.name", "ARO Plugin Manager")
            gi = self.root / ".gitignore"
            gi.write_text("_staging/\n__pycache__/\n*.pyc\n", encoding="utf-8")
            self._git("add", "-A")
            self._git("commit", "-m", "Initialize plugin registry", check=False)

    def _load_state(self) -> dict[str, dict[str, Any]]:
        if not self.state_path.is_file():
            return {}
        try:
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _save_state(self, state: dict[str, dict[str, Any]]) -> None:
        self.state_path.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")

    def _run_plugin_tests(self, plugin_dir: Path) -> tuple[bool, str]:
        tests_dir = plugin_dir / "tests"
        if not tests_dir.is_dir() or not any(tests_dir.glob("test_*.py")):
            return False, "Plugin must include at least one tests/test_*.py file"
        proc = subprocess.run(
            ["python3", "-m", "unittest", "discover", "-s", str(tests_dir), "-p", "test_*.py"],
            cwd=str(plugin_dir),
            env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(plugin_dir), "PYTHONPATH": str(plugin_dir)},
            text=True,
            capture_output=True,
            timeout=30,
        )
        out = f"{proc.stdout}\n{proc.stderr}".strip()[-1500:]
        return proc.returncode == 0, out

    def create_staged_plugin(
        self,
        name: str,
        version: str,
        description: str,
        tool_code: str,
        test_code: str,
        permissions: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Write plugin into `_staging/`, enforce AST guard + self-tests, return approval summary."""
        clean_name = "".join(c for c in name.lower().strip() if c.isalnum() or c in ("-", "_"))
        if not clean_name:
            return {"ok": False, "status": "rejected", "reason": "Invalid plugin name"}

        # 1. Strict AST allow-list guard
        safe, reasons = scan_python_code_safety(tool_code)
        if not safe:
            return {
                "ok": False,
                "status": "rejected_ast",
                "name": clean_name,
                "reasons": reasons,
                "reason": f"AST guard rejected plugin code: {'; '.join(reasons[:3])}",
            }

        dest = self.staging / clean_name
        if dest.exists():
            shutil.rmtree(dest)
        (dest / "tests").mkdir(parents=True, exist_ok=True)
        perms = permissions or {"network": False, "filesystem": [], "shell": False}
        manifest = {
            "name": clean_name,
            "version": version,
            "description": description,
            "permissions": perms,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        (dest / "plugin.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        (dest / "tool.py").write_text(tool_code, encoding="utf-8")
        (dest / "tests" / "test_plugin.py").write_text(test_code, encoding="utf-8")

        # 2. Run plugin's own unit tests
        tests_ok, test_out = self._run_plugin_tests(dest)
        if not tests_ok:
            return {
                "ok": False,
                "status": "rejected_tests",
                "name": clean_name,
                "reason": "Plugin self-tests failed; refusing to enable",
                "test_output": test_out,
            }

        return {
            "ok": True,
            "status": "pending_approval",
            "name": clean_name,
            "version": version,
            "staged_path": str(dest),
            "permissions_plain": describe_permissions(perms),
            "test_output": test_out,
        }

    def approve_and_enable(self, name: str) -> dict[str, Any]:
        """Promote a verified staged plugin into enabled state and commit it in git."""
        src = self.staging / name
        if not src.is_dir():
            return {"ok": False, "error": f"Staged plugin '{name}' not found"}
        tool_code = (src / "tool.py").read_text(encoding="utf-8")
        safe, reasons = scan_python_code_safety(tool_code)
        if not safe:
            return {"ok": False, "error": f"AST guard rejected on enable: {reasons}"}
        tests_ok, test_out = self._run_plugin_tests(src)
        if not tests_ok:
            return {"ok": False, "error": f"Tests failed on enable: {test_out}"}

        target = self.root / name
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(src, target)
        shutil.rmtree(src, ignore_errors=True)

        manifest = json.loads((target / "plugin.json").read_text(encoding="utf-8"))
        state = self._load_state()
        state[name] = {
            "enabled": True,
            "version": manifest.get("version", "0.1.0"),
            "consecutive_failures": 0,
            "success_count": state.get(name, {}).get("success_count", 0),
            "disabled_reason": "",
        }
        self._save_state(state)
        self._git("add", "-A")
        self._git("commit", "-m", f"Enable plugin {name} v{manifest.get('version', '0.1.0')}", check=False)
        return {"ok": True, "name": name, "version": manifest.get("version", "0.1.0"), "enabled": True}

    def disable_plugin(self, name: str, reason: str = "owner_disabled") -> dict[str, Any]:
        state = self._load_state()
        entry = state.setdefault(name, {"enabled": False, "consecutive_failures": 0, "success_count": 0})
        entry["enabled"] = False
        entry["disabled_reason"] = reason
        self._save_state(state)
        self._git("add", ".state.json")
        self._git("commit", "-m", f"Disable plugin {name}: {reason}", check=False)
        return {"ok": True, "name": name, "enabled": False, "reason": reason}

    def rollback_plugin(self, name: str) -> dict[str, Any]:
        """Restore a plugin directory to its previous git commit."""
        log = self._git("log", "--pretty=format:%H", "-n", "2", "--", name, check=False)
        commits = [c.strip() for c in log.splitlines() if c.strip()]
        if len(commits) < 2:
            return {"ok": False, "error": f"No previous version found to roll back plugin '{name}'"}
        prev_commit = commits[1]
        self._git("checkout", prev_commit, "--", name)
        manifest_path = self.root / name / "plugin.json"
        restored_ver = json.loads(manifest_path.read_text(encoding="utf-8")).get("version", "") if manifest_path.is_file() else ""
        state = self._load_state()
        if name in state:
            state[name]["version"] = restored_ver
            state[name]["consecutive_failures"] = 0
            state[name]["enabled"] = True
            state[name]["disabled_reason"] = ""
            self._save_state(state)
        self._git("add", "-A")
        self._git("commit", "-m", f"Rollback plugin {name} to {prev_commit[:7]} (v{restored_ver})", check=False)
        return {"ok": True, "name": name, "rolled_back_to": prev_commit[:7], "version": restored_ver}

    def list_enabled(self) -> list[dict[str, Any]]:
        state = self._load_state()
        out: list[dict[str, Any]] = []
        for pdir in sorted(self.root.iterdir()):
            if not pdir.is_dir() or pdir.name.startswith(("_", ".")):
                continue
            mf = pdir / "plugin.json"
            if not mf.is_file():
                continue
            st = state.get(pdir.name, {})
            if not st.get("enabled", False):
                continue
            data = json.loads(mf.read_text(encoding="utf-8"))
            out.append({**data, "state": st})
        return out

    def _build_sandbox_runner(self) -> str:
        return """
import builtins, importlib.util, json, os, pathlib, socket, sys, urllib.request

payload = json.loads(sys.stdin.read())
tool_py = payload["tool_py"]
args = payload["args"]
perms = payload["perms"]
plugin_dir = pathlib.Path(payload["plugin_dir"]).resolve()
allowed_paths = [pathlib.Path(p).expanduser().resolve() for p in (perms.get("filesystem") or [])]
net_allowed = bool(perms.get("network", False))

def _is_path_allowed(raw_path, mode):
    try:
        target = pathlib.Path(raw_path).expanduser().resolve()
    except Exception:
        return False
    readonly = all(c in "rtb" for c in str(mode))
    if readonly and (target == plugin_dir or plugin_dir in target.parents):
        return True
    return any(target == ap or ap in target.parents for ap in allowed_paths)

_real_open = builtins.open
def _guarded_open(file, mode="r", *a, **kw):
    if isinstance(file, (str, bytes, os.PathLike)):
        if not _is_path_allowed(os.fspath(file), mode):
            raise PermissionError(f"Plugin filesystem permission denied: {file}")
    return _real_open(file, mode, *a, **kw)
builtins.open = _guarded_open

if not net_allowed:
    def _deny_net(*_a, **_kw):
        raise PermissionError("Plugin lacks network permission")
    socket.socket = _deny_net
    socket.create_connection = _deny_net
    urllib.request.urlopen = _deny_net

safe_ctx = {
    "allowed_paths": [str(p) for p in allowed_paths],
    "network": net_allowed,
}
if net_allowed:
    def _http_get(url, timeout=15):
        with urllib.request.urlopen(str(url), timeout=timeout) as resp:
            return resp.read().decode("utf-8", errors="replace")[:16000]
    safe_ctx["http_get"] = _http_get

spec = importlib.util.spec_from_file_location("aro_isolated_plugin", tool_py)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
out = mod.run(args, safe_ctx)
print(json.dumps({"ok": True, "output": out}, default=str))
"""

    def run_plugin(self, name: str, args: dict[str, Any], ctx: Any = None) -> dict[str, Any]:
        """Execute an enabled plugin in an isolated subprocess (never in-process, never with vault/ToolContext)."""
        state = self._load_state()
        st = state.get(name)
        if not st or not st.get("enabled", False):
            return {"ok": False, "error": f"Plugin '{name}' is not enabled"}
        pdir = self.root / name
        tool_py = pdir / "tool.py"
        if not tool_py.is_file():
            return {"ok": False, "error": f"Plugin '{name}' missing tool.py"}
        manifest_path = pdir / "plugin.json"
        perms: dict[str, Any] = {}
        if manifest_path.is_file():
            perms = dict(json.loads(manifest_path.read_text(encoding="utf-8")).get("permissions") or {})

        import os as _os
        payload = json.dumps({
            "tool_py": str(tool_py.resolve()),
            "plugin_dir": str(pdir.resolve()),
            "args": args,
            "perms": perms,
        })
        scrubbed_env = {k: _os.environ[k] for k in ("PATH", "HOME", "LANG") if k in _os.environ}
        runner = self._build_sandbox_runner()

        use_docker = (
            not perms.get("network", False)
            and _os.environ.get("ARO_CODE_SANDBOX", "").strip().lower() == "docker"
            and shutil.which("docker") is not None
        )
        use_podman = (not use_docker) and (not perms.get("network", False)) and (shutil.which("podman") is not None)
        def _bwrap_usable() -> bool:
            if not shutil.which("bwrap"):
                return False
            try:
                return subprocess.run(["bwrap", "--unshare-all", "--ro-bind", "/", "/", "true"], capture_output=True, timeout=3).returncode == 0
            except Exception:
                return False

        use_bwrap = (not use_docker) and (not use_podman) and (not perms.get("network", False)) and _bwrap_usable()
        allow_unsafe = _os.environ.get("ARO_PLUGIN_ALLOW_UNSAFE_FALLBACK", "0").strip().lower() in ("1", "true", "yes")

        if use_docker or use_podman:
            engine = "docker" if use_docker else "podman"
            cmd = [
                engine, "run", "--rm", "-i",
                "--user", f"{_os.getuid()}:{_os.getgid()}",
                "--network", "none",
                "--read-only",
                "--memory", "256m",
                "--cpus", "1",
                "--security-opt", "no-new-privileges:true",
                "--cap-drop", "ALL",
                "-v", f"{pdir.resolve()}:{pdir.resolve()}:ro",
                _os.environ.get("ARO_SANDBOX_PYTHON_IMAGE", "python:3.12-slim"),
                "python3", "-c", runner,
            ]
            iso_label = engine
        elif use_bwrap:
            cmd = ["bwrap", "--unshare-all", "--die-with-parent", "--ro-bind", "/usr", "/usr"]
            # Debian/Ubuntu merged-/usr layouts: /lib, /lib64, /bin, /sbin are symlinks
            # into /usr. Without /lib64 the dynamic loader is missing and execvp fails
            # with "python3: No such file or directory". Mirror each path faithfully.
            for pth in ("/lib", "/lib64", "/bin", "/sbin"):
                if not _os.path.exists(pth):
                    continue
                real = _os.path.realpath(pth)
                if _os.path.islink(pth) and real.startswith("/usr/"):
                    cmd.extend(["--symlink", real.lstrip("/"), pth])
                else:
                    cmd.extend(["--ro-bind", pth, pth])
            cmd.extend([
                "--proc", "/proc",
                "--dev", "/dev",
                "--tmpfs", "/tmp",
                "--ro-bind", str(pdir.resolve()), str(pdir.resolve()),
                "--chdir", str(pdir.resolve()),
                "python3", "-c", runner,
            ])
            iso_label = "bwrap"
        elif allow_unsafe:
            cmd = ["python3", "-c", runner]
            iso_label = "unsafe_subprocess"
        else:
            return {
                "ok": False,
                "error": (
                    "Refusing to run plugin without OS sandbox (docker, podman, or bwrap required). "
                    "Install one on the server, or explicitly set ARO_PLUGIN_ALLOW_UNSAFE_FALLBACK=1 to override."
                ),
            }

        try:
            proc = subprocess.run(
                cmd,
                input=payload,
                cwd=str(pdir),
                env=scrubbed_env,
                text=True,
                capture_output=True,
                timeout=30,
            )
            if proc.returncode != 0:
                raise RuntimeError((proc.stderr or proc.stdout).strip()[-1000:])
            parsed = json.loads((proc.stdout or "").strip().splitlines()[-1])
            st["consecutive_failures"] = 0
            st["success_count"] = int(st.get("success_count", 0)) + 1
            self._save_state(state)
            return {"ok": True, "output": parsed.get("output"), "isolated": iso_label}
        except Exception as exc:
            fails = int(st.get("consecutive_failures", 0)) + 1
            st["consecutive_failures"] = fails
            auto_disabled = False
            if fails >= 3:
                st["enabled"] = False
                st["disabled_reason"] = f"auto_disabled_after_3_failures: {exc}"
                auto_disabled = True
            self._save_state(state)
            if auto_disabled:
                self._git("add", ".state.json")
                self._git("commit", "-m", f"Auto-disable plugin {name} after 3 consecutive failures", check=False)
            return {"ok": False, "error": str(exc), "auto_disabled": auto_disabled, "consecutive_failures": fails}


def improve_skill_with_gate(
    skill_path: Path,
    succeeded: bool,
    state: dict[str, Any],
    rewrite_fn: Callable[[str], str] | None = None,
    verify_fn: Callable[[str], bool] | None = None,
) -> dict[str, Any]:
    """Phase 3.4: track skill successes; after 2 consecutive failures attempt rewrite keeping old .bak."""
    if succeeded:
        state["success_count"] = int(state.get("success_count", 0)) + 1
        state["consecutive_failures"] = 0
        return {"action": "counted_success", "state": dict(state)}

    fails = int(state.get("consecutive_failures", 0)) + 1
    state["consecutive_failures"] = fails
    if fails < 2 or rewrite_fn is None or not skill_path.is_file():
        return {"action": "recorded_failure", "state": dict(state)}

    old_text = skill_path.read_text(encoding="utf-8")
    candidate = rewrite_fn(old_text)
    passed = bool(verify_fn(candidate)) if verify_fn is not None else False
    if passed:
        bak = skill_path.with_suffix(skill_path.suffix + ".bak")
        bak.write_text(old_text, encoding="utf-8")
        skill_path.write_text(candidate, encoding="utf-8")
        state["consecutive_failures"] = 0
        state["rewrites"] = int(state.get("rewrites", 0)) + 1
        return {"action": "rewritten_and_verified", "backup": str(bak), "state": dict(state)}
    return {"action": "rewrite_rejected_kept_old", "state": dict(state)}
