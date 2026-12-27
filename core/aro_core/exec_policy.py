"""Single authoritative execution policy & safe pipeline parser (R2, R6, R7).

Used by EVERY exec-class entry point: `shell`, `process_start`, `code_run` bash,
`script_run` bridge calls, MCP stdio spawn, SSH backend, and plugin runners.
"""

from __future__ import annotations

import os
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aro_core.safety import (
    APPROVAL_SHELL_PATTERNS,
    HARD_BLOCK_PATTERNS,
    SAFE_READONLY_BINS,
    _has_dangerous_readonly_flags,
)

# Workspace-local non-destructive write commands allowed ONLY when every path stays inside workspace jail.
SAFE_WORKSPACE_WRITE_BINS = frozenset({"mkdir", "touch", "cp"})
READONLY_PATH_BINS = frozenset({"ls", "cat", "head", "tail", "wc", "grep", "find", "stat", "file", "du"})
SENSITIVE_ENV_BINS = frozenset({"env", "printenv", "set", "export"})
SENSITIVE_NET_BINS = frozenset({"curl", "wget", "nc", "ncat", "netcat", "ssh", "scp", "ftp"})


@dataclass
class PipelineSegment:
    argv: list[str]
    op_before: str = ""  # "" | "&&" | "||" | "|"
    redirect_path: str = ""
    redirect_mode: str = ""  # "" | "w" | "a"


@dataclass
class ExecPolicyResult:
    decision: str  # "allow" | "approve" | "block"
    reason: str = ""
    segments: list[PipelineSegment] = field(default_factory=list)


def resolve_workspace_path(
    raw_path: str,
    cfg_home: Path,
    artifacts_dir: Path | None = None,
    *,
    allow_env_extra: bool = True,
) -> Path:
    """Resolve relative, `workspace/...`, and `/workspace/...` paths inside the workspace jail.

    Always denies `../` escapes, symlinks escaping the jail, `.env`, vault, `*.key`,
    `~/.ssh`, `~/.config`, `/proc/*/environ`, and `/etc/shadow`.
    """
    ws_root = (cfg_home / "workspace").resolve(strict=False)
    ws_root.mkdir(parents=True, exist_ok=True)
    art_root = (artifacts_dir or (cfg_home / "artifacts")).resolve(strict=False)

    s = str(raw_path or "").strip()
    if not s:
        return ws_root
    # Map leading /workspace/ or workspace/ onto real workspace dir
    if s == "/workspace" or s == "workspace":
        target = ws_root
    elif s.startswith("/workspace/"):
        target = (ws_root / s[len("/workspace/"):]).resolve(strict=False)
    elif s.startswith("workspace/"):
        target = (ws_root / s[len("workspace/"):]).resolve(strict=False)
    else:
        expanded = os.path.expandvars(os.path.expanduser(s))
        p = Path(expanded)
        target = (p if p.is_absolute() else (ws_root / p)).resolve(strict=False)

    vault_root = (cfg_home / "vault").resolve(strict=False)
    env_file = (cfg_home / ".env").resolve(strict=False)
    rs = str(target)

    if re.match(r"^/proc/[^/]+/environ$", rs) or rs in ("/etc/shadow", "/etc/passwd"):
        raise PermissionError(
            f"Workspace jail denied sensitive system path: {raw_path}. Use relative paths inside workspace ({ws_root})."
        )
    for home_sub in (Path.home() / ".ssh", Path.home() / ".config"):
        hs = home_sub.resolve(strict=False)
        if target == hs or hs in target.parents:
            raise PermissionError(
                f"Workspace jail denied protected path: {raw_path}. Use relative paths inside workspace ({ws_root})."
            )
    if target == env_file or target == vault_root or vault_root in target.parents:
        raise PermissionError(
            f"Workspace jail denied protected path: {raw_path}. Use relative paths inside workspace ({ws_root})."
        )
    if target.name in (".env", ".master.key", "secrets.enc.json") or target.suffix == ".key":
        raise PermissionError(
            f"Workspace jail denied sensitive file: {target.name}. Use relative paths inside workspace ({ws_root})."
        )

    allowed_roots = [ws_root, art_root]
    if allow_env_extra:
        extra = os.environ.get("ARO_FILE_ALLOWED_DIRS", "").strip()
        if extra:
            for item in extra.split(os.pathsep):
                if item.strip():
                    allowed_roots.append(Path(item.strip()).expanduser().resolve(strict=False))

    if not any(target == r or r in target.parents for r in allowed_roots):
        raise PermissionError(
            f"Workspace jail denied path outside allowed workspace: {raw_path}. "
            f"Use relative paths (e.g. 'notes.txt') inside workspace ({ws_root})."
        )
    return target


def _check_segment_paths(argv: list[str], cfg_home: Path, cwd: Path, artifacts_dir: Path | None) -> str | None:
    """Return error string if any path arg in a read-only or workspace-write segment escapes the jail."""
    if not argv:
        return None
    bin_name = argv[0].split("/")[-1].lower()
    if bin_name not in (READONLY_PATH_BINS | SAFE_WORKSPACE_WRITE_BINS):
        return None
    args = argv[1:]
    path_args: list[str] = []
    skip_next = False
    saw_pattern_flag = False
    for i, tok in enumerate(args):
        if skip_next:
            skip_next = False
            continue
        if bin_name == "grep":
            if tok == "-e":
                saw_pattern_flag = True
                skip_next = True
                continue
            if tok == "-f":
                if i + 1 < len(args):
                    path_args.append(args[i + 1])
                skip_next = True
                continue
            if tok.startswith("-"):
                continue
            path_args.append(tok)
        elif bin_name == "find":
            if tok.startswith("-") or tok in ("(", ")", "!", ","):
                break
            path_args.append(tok)
        else:
            if tok == "--":
                path_args.extend(args[i + 1:])
                break
            if tok.startswith("-"):
                continue
            path_args.append(tok)

    if bin_name == "grep" and not saw_pattern_flag and path_args:
        path_args = path_args[1:]

    if not path_args:
        # Check cwd itself when bin scans implicit cwd
        if bin_name in READONLY_PATH_BINS and bin_name != "echo":
            try:
                resolve_workspace_path(str(cwd), cfg_home, artifacts_dir)
                if cwd.resolve(strict=False) == cfg_home.resolve(strict=False):
                    return f"Workspace jail denied scanning ARO_HOME root (contains .env/vault)"
            except PermissionError as exc:
                return str(exc)
        return None

    import glob as _glob
    for raw in path_args:
        if raw.startswith(("http://", "https://")):
            continue
        expanded = os.path.expandvars(os.path.expanduser(raw))
        matches = _glob.glob(expanded) if any(ch in expanded for ch in "*?[") else [expanded]
        for m in (matches or [expanded]):
            # Map workspace/ or /workspace/ before joining with cwd
            candidate = m if (Path(m).is_absolute() or m.startswith(("workspace/", "/workspace/"))) else str(cwd / m)
            try:
                resolved = resolve_workspace_path(candidate, cfg_home, artifacts_dir)
                if resolved == cfg_home.resolve(strict=False):
                    return f"Workspace jail denied scanning ARO_HOME root (contains .env/vault): {raw}"
            except PermissionError as exc:
                return str(exc)
    return None


def parse_safe_pipeline(cmd: str) -> tuple[bool, list[PipelineSegment], str]:
    """Parse `&&`, `||`, `|`, and simple `>`/`>>` redirects using shlex (rejecting `;`, backticks, `$()`, subshells, heredocs, `&`)."""
    raw = (cmd or "").strip()
    if not raw:
        return False, [], "Empty command"
    if any(ch in raw for ch in ("`", ";", "$(", "(", ")", "\n", "<<", "<")):
        return False, [], "Shell separator, subshell, backtick, or heredoc requires owner approval"
    try:
        lexer = shlex.shlex(raw, posix=True, punctuation_chars="|&>")
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError as exc:
        return False, [], f"Unparseable shell command: {exc}"
    if not tokens:
        return False, [], "Empty command"

    segments: list[PipelineSegment] = []
    cur_argv: list[str] = []
    op_before = ""
    redir_path = ""
    redir_mode = ""
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in ("&&", "||", "|"):
            if not cur_argv:
                return False, [], f"Empty segment around '{tok}'"
            segments.append(PipelineSegment(cur_argv, op_before, redir_path, redir_mode))
            cur_argv, op_before, redir_path, redir_mode = [], tok, "", ""
        elif tok == "&":
            return False, [], "Background operator '&' requires owner approval"
        elif tok in (">", ">>"):
            if i + 1 >= len(tokens):
                return False, [], "Redirect missing target path"
            if redir_path:
                return False, [], "Multiple redirects require owner approval"
            redir_mode = "a" if tok == ">>" else "w"
            redir_path = tokens[i + 1]
            i += 1
        else:
            cur_argv.append(tok)
        i += 1
    if not cur_argv:
        return False, [], "Trailing pipeline operator"
    segments.append(PipelineSegment(cur_argv, op_before, redir_path, redir_mode))
    return True, segments, ""


def evaluate_exec_command(
    cmd: str | list[str],
    cfg_home: Path | None = None,
    cwd: Path | None = None,
    artifacts_dir: Path | None = None,
) -> ExecPolicyResult:
    """Single authoritative policy check for EVERY exec-class entry point."""
    cmd_str = shlex.join(cmd) if isinstance(cmd, list) else str(cmd or "").strip()
    if not cmd_str:
        return ExecPolicyResult("block", "Empty command")

    # 1. Hard blocks (always refused even with approval)
    for pat, reason in HARD_BLOCK_PATTERNS:
        if re.search(pat, cmd_str, flags=re.IGNORECASE):
            return ExecPolicyResult("block", reason)

    # 2. Parse safe pipeline (&&, ||, |, > / >>)
    ok, segments, parse_err = parse_safe_pipeline(cmd_str)
    if not ok:
        return ExecPolicyResult("approve", parse_err)

    ws_root = (cfg_home / "workspace").resolve(strict=False) if cfg_home else None
    eff_cwd = (cwd or ws_root or Path.cwd()).resolve(strict=False)

    # 3. Validate every segment
    for seg in segments:
        first_bin = seg.argv[0].split("/")[-1].lower()
        # Sensitive env/network/shell-exec binaries always need approval
        if first_bin in SENSITIVE_ENV_BINS:
            return ExecPolicyResult("approve", f"Environment dump command '{first_bin}' requires owner approval")
        if first_bin in SENSITIVE_NET_BINS:
            return ExecPolicyResult("approve", f"Network binary '{first_bin}' requires owner approval")
        if first_bin in ("bash", "sh", "zsh", "dash", "python", "python3", "node", "perl", "ruby"):
            return ExecPolicyResult("approve", f"Interpreter/subshell '{first_bin}' requires owner approval")
        flag_err = _has_dangerous_readonly_flags(seg.argv)
        if flag_err:
            return ExecPolicyResult("approve", flag_err)
        if first_bin not in (SAFE_READONLY_BINS | SAFE_WORKSPACE_WRITE_BINS):
            return ExecPolicyResult("approve", f"Shell command '{first_bin}' is not on the allowlist and requires owner approval")
        # Check approval regexes
        seg_str = " ".join(seg.argv)
        for pat, reason in APPROVAL_SHELL_PATTERNS:
            if re.search(pat, seg_str, flags=re.IGNORECASE):
                return ExecPolicyResult("approve", reason)
        # Check sensitive path patterns even when cfg_home is None (static callers like evaluate_tool_call)
        for tok in seg.argv[1:]:
            if re.search(r"(^|/)(\.env|\.ssh|\.config|vault|secrets\.enc\.json|shadow$|passwd$|environ$)", tok, flags=re.I) or tok.endswith(".key"):
                return ExecPolicyResult("approve", f"Sensitive path reference '{tok}' requires owner approval")
            if ".." in Path(tok).parts:
                return ExecPolicyResult("approve", f"Parent traversal '{tok}' requires owner approval")
        # Full workspace jail check when cfg_home is available
        if cfg_home is not None:
            path_err = _check_segment_paths(seg.argv, cfg_home, eff_cwd, artifacts_dir)
            if path_err:
                return ExecPolicyResult("approve", path_err)
            if seg.redirect_path:
                cand = seg.redirect_path if (Path(seg.redirect_path).is_absolute() or seg.redirect_path.startswith(("workspace/", "/workspace/"))) else str(eff_cwd / seg.redirect_path)
                try:
                    resolve_workspace_path(cand, cfg_home, artifacts_dir)
                except PermissionError as exc:
                    return ExecPolicyResult("approve", f"Redirect outside workspace requires owner approval: {exc}")
        elif seg.redirect_path:
            # Without cfg_home, only approve relative simple filenames inside workspace
            rp = seg.redirect_path
            if Path(rp).is_absolute() and not rp.startswith("/workspace/"):
                return ExecPolicyResult("approve", f"Redirect to absolute path '{rp}' requires owner approval")
            if ".." in Path(rp).parts or re.search(r"(\.env|\.ssh|vault|\.key$)", rp, flags=re.I):
                return ExecPolicyResult("approve", f"Redirect to protected path '{rp}' requires owner approval")

    return ExecPolicyResult("allow", segments=segments)
