"""Allow-list AST guard for `code_run` (second-layer speed bump — NOT a security sandbox!).

HONEST SECURITY NOTE:
Python AST inspection cannot provide true isolation against determined code execution.
It exists only as a fast pre-execution speed bump to route risky Python snippets to
owner approval. Real isolation is the Docker throwaway container (`ARO_CODE_SANDBOX=docker`).
"""

from __future__ import annotations

import ast
import re

# Only pure-computation / safe-data stdlib modules are auto-allowed without owner approval.
SAFE_IMPORTS = frozenset({
    "math",
    "json",
    "re",
    "csv",
    "datetime",
    "collections",
    "itertools",
    "statistics",
    "decimal",
    "fractions",
    "functools",
    "operator",
    "string",
    "textwrap",
    "hashlib",
    "hmac",
    "base64",
    "bisect",
    "heapq",
    "typing",
    "dataclasses",
    "enum",
    "copy",
    "pprint",
    "uuid",
    "time",
    "zoneinfo",
    "pathlib",
})

# Restrict `from pathlib import ...` to path classes only.
SAFE_PATHLIB_NAMES = frozenset({"Path", "PurePath", "PurePosixPath", "PureWindowsPath"})

# Builtins/names that allow dynamic code execution, reflection, or bypassing static checks.
FORBIDDEN_NAMES = frozenset({
    "getattr",
    "setattr",
    "delattr",
    "globals",
    "locals",
    "vars",
    "compile",
    "eval",
    "exec",
    "__import__",
    "__builtins__",
    "breakpoint",
    "input",
    "memoryview",
})

# Attribute calls that mutate the filesystem, execute commands, perform I/O, or load modules.
FORBIDDEN_ATTR_CALLS = frozenset({
    "write_text",
    "write_bytes",
    "write",
    "writelines",
    "unlink",
    "rmdir",
    "removedirs",
    "mkdir",
    "makedirs",
    "touch",
    "rename",
    "renames",
    "replace",
    "symlink_to",
    "hardlink_to",
    "chmod",
    "chown",
    "rmtree",
    "remove",
    "move",
    "copy",
    "copy2",
    "copytree",
    "open",
    "system",
    "popen",
    "urlopen",
    "urlretrieve",
    "run",
    "Popen",
    "call",
    "check_call",
    "check_output",
    "import_module",
    "execv",
    "execl",
    "execve",
    "spawnl",
})

VAULT_PATH_RE = re.compile(r"vault|\.master\.key|secrets\.enc\.json|/etc/shadow|/etc/passwd", flags=re.I)
_READONLY_MODES = frozenset({"r", "rt", "rb"})


def _check_open_call(node: ast.Call) -> list[str]:
    """Allow `open()` only for literal relative non-vault paths with explicit read-only mode."""
    issues: list[str] = []
    if not node.args:
        return ["Dynamic or empty open() call requires owner approval"]
    arg0 = node.args[0]
    if not (isinstance(arg0, ast.Constant) and isinstance(arg0.value, str)):
        return ["open() with non-literal/dynamic path requires owner approval"]
    path_str = arg0.value
    if VAULT_PATH_RE.search(path_str):
        issues.append("Attempted file access to protected vault/system path")
    if path_str.startswith("/") or ".." in path_str.replace("\\", "/").split("/"):
        issues.append("open() on absolute or parent-traversal path requires owner approval")

    mode = "r"
    if len(node.args) >= 2:
        arg1 = node.args[1]
        if isinstance(arg1, ast.Constant) and isinstance(arg1.value, str):
            mode = arg1.value
        else:
            issues.append("open() with dynamic mode requires owner approval")
            return issues
    for kw in node.keywords:
        if kw.arg == "mode":
            if isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                mode = kw.value.value
            else:
                issues.append("open() with dynamic mode requires owner approval")
                return issues
    if mode not in _READONLY_MODES:
        issues.append(f"open() with non-read-only mode '{mode}' requires owner approval")
    return issues


def scan_python_code_safety(code: str) -> tuple[bool, list[str]]:
    """Allow-list AST inspection for Python source.

    Returns (is_auto_allowed, reasons).
    Note: This is a speed bump ONLY, not a sandbox. Use Docker (`ARO_CODE_SANDBOX=docker`)
    for real process/filesystem/network isolation.
    """
    reasons: list[str] = []
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return False, [f"Unparseable Python code cannot pass allow-list scan: {exc}"]

    class _AllowListGuard(ast.NodeVisitor):
        def visit_Import(self, node: ast.Import) -> None:
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root not in SAFE_IMPORTS:
                    reasons.append(f"Import '{alias.name}' is outside the safe allow-list")
            self.generic_visit(node)

        def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
            if node.level and node.level > 0:
                reasons.append("Relative import requires owner approval")
                return
            mod = (node.module or "").split(".")[0]
            if mod not in SAFE_IMPORTS:
                reasons.append(f"From-import '{node.module}' is outside the safe allow-list")
            elif mod == "pathlib":
                for alias in node.names:
                    if alias.name == "*" or alias.name not in SAFE_PATHLIB_NAMES:
                        reasons.append(f"pathlib import '{alias.name}' requires owner approval")
            else:
                for alias in node.names:
                    if alias.name == "*":
                        reasons.append(f"Wildcard import from '{node.module}' requires owner approval")
            self.generic_visit(node)

        def visit_Name(self, node: ast.Name) -> None:
            if node.id in FORBIDDEN_NAMES:
                reasons.append(f"Restricted reflection/exec name: '{node.id}'")
            self.generic_visit(node)

        def visit_Attribute(self, node: ast.Attribute) -> None:
            if node.attr.startswith("__") and node.attr.endswith("__"):
                reasons.append(f"Restricted dunder attribute access: '.{node.attr}'")
            elif node.attr in FORBIDDEN_ATTR_CALLS:
                reasons.append(f"Restricted attribute/method access: '.{node.attr}'")
            self.generic_visit(node)

        def visit_Call(self, node: ast.Call) -> None:
            f = node.func
            if isinstance(f, ast.Name) and f.id == "open":
                reasons.extend(_check_open_call(node))
            elif isinstance(f, ast.Attribute) and f.attr in FORBIDDEN_ATTR_CALLS:
                reasons.append(f"Restricted call: '.{f.attr}()'")
            self.generic_visit(node)

        def visit_Constant(self, node: ast.Constant) -> None:
            if isinstance(node.value, str) and (
                ".master.key" in node.value or "secrets.enc.json" in node.value or "/etc/shadow" in node.value
            ):
                reasons.append("Reference to protected vault/system file")
            self.generic_visit(node)

    _AllowListGuard().visit(tree)
    unique = list(dict.fromkeys(reasons))
    return (len(unique) == 0, unique)
