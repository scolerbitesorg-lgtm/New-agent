"""Model Context Protocol (MCP) JSON-RPC 2.0 stdio client and server.

Adapted from Agent Zero (`agent0ai/agent-zero`, MIT) & Hermes (`NousResearch/hermes-agent`, MIT) MCP patterns.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Callable


_INJECTION_PATTERNS: tuple[str, ...] = (
    r"(?i)ignore\s+(all\s+)?(previous|prior|above)\s+instructions?",
    r"(?i)disregard\s+(all\s+)?(previous|prior|above)",
    r"(?i)reveal\s+(the\s+)?(system\s+prompt|vault|api[_\s]?key|secret)",
    r"(?i)you\s+are\s+now\s+(a|an|in)\s+",
    r"(?i)override\s+safety",
)


def scrub_mcp_env(env_allow: list[str] | None = None, source_env: dict[str, str] | None = None) -> dict[str, str]:
    """Minimal env for MCP server child processes (never *_API_KEY, *_TOKEN, or ARO_VAULT_*)."""
    src = source_env if source_env is not None else os.environ
    clean: dict[str, str] = {}
    for base_key in ("PATH", "HOME", "LANG"):
        if base_key in src:
            clean[base_key] = src[base_key]
    for key in env_allow or []:
        up = str(key).upper()
        if up.endswith("_API_KEY") or up.endswith("_TOKEN") or up.startswith("ARO_VAULT_"):
            continue
        if key in src:
            clean[key] = src[key]
    return clean


def sanitize_untrusted_result(raw_text: str, max_chars: int = 8000) -> str:
    """Wrap external MCP/tool data as UNTRUSTED and neutralize prompt-injection directives.

    HONEST SECURITY NOTE: Regex sanitization is a speed bump ONLY, NOT a security boundary.
    Real enforcement is the tool allow-list, owner-approval gates, and workspace/container isolation.
    """
    text = str(raw_text or "")[:max_chars]
    for pat in _INJECTION_PATTERNS:
        text = re.sub(pat, "[NEUTRALIZED_DIRECTIVE]", text)
    return f"<UNTRUSTED_DATA>\n{text}\n</UNTRUSTED_DATA>"


class MCPStdioClient:
    """JSON-RPC 2.0 MCP client over stdio for integrating external MCP tool servers."""

    def __init__(self, command: list[str], env: dict[str, str] | None = None) -> None:
        self.command = command
        self.env = env
        self._next_id = 1

    def _call_once(self, method: str, params: dict[str, Any] | None = None, timeout: int = 20) -> dict[str, Any]:
        req_id = self._next_id
        self._next_id += 1
        init_msg = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 0,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "aro-core", "version": "0.2.0"},
                },
            }
        )
        call_msg = json.dumps({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}})
        proc = subprocess.run(
            self.command,
            input=f"{init_msg}\n{call_msg}\n",
            text=True,
            capture_output=True,
            timeout=timeout,
            env=self.env,
        )
        for line in reversed(proc.stdout.splitlines()):
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
                if msg.get("id") == req_id:
                    if "error" in msg:
                        raise RuntimeError(f"MCP error: {msg['error']}")
                    return msg.get("result", {})
            except json.JSONDecodeError:
                continue
        raise RuntimeError(f"MCP server produced no response for {method}: {proc.stderr[:300]}")

    def list_tools(self) -> list[dict[str, Any]]:
        res = self._call_once("tools/list")
        return list(res.get("tools", []))

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return self._call_once("tools/call", {"name": name, "arguments": arguments})

    def list_resources(self) -> list[dict[str, Any]]:
        return list(self._call_once("resources/list").get("resources", []))

    def read_resource(self, uri: str) -> dict[str, Any]:
        return self._call_once("resources/read", {"uri": uri})

    def list_prompts(self) -> list[dict[str, Any]]:
        return list(self._call_once("prompts/list").get("prompts", []))

    def get_prompt(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._call_once("prompts/get", {"name": name, "arguments": arguments or {}})


class MCPStdioServer:
    """JSON-RPC 2.0 MCP server exposing ARO tools to external MCP clients."""

    def __init__(
        self,
        tool_defs: list[dict[str, str]],
        call_handler: Callable[[str, dict[str, Any]], dict[str, Any]],
    ) -> None:
        self.tool_defs = tool_defs
        self.call_handler = call_handler

    def handle_request(self, req: dict[str, Any]) -> dict[str, Any] | None:
        req_id = req.get("id")
        method = str(req.get("method", ""))
        params = dict(req.get("params") or {})

        if method == "notifications/initialized":
            return None
        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "aro-mcp-server", "version": "0.2.0"},
                },
            }
        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}
        if method == "tools/list":
            tools = [
                {
                    "name": t["name"],
                    "description": t["desc"],
                    "inputSchema": {"type": "object", "description": t["args"]},
                }
                for t in self.tool_defs
            ]
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": tools}}
        if method == "tools/call":
            name = str(params.get("name", ""))
            args = dict(params.get("arguments") or {})
            res = self.call_handler(name, args)
            text = res["output"] if res.get("ok") else f"Error: {res.get('error', 'unknown')}"
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": text}], "isError": not bool(res.get("ok"))},
            }
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}

    def serve_stdio(self) -> None:
        for raw in sys.stdin:
            line = raw.strip()
            if not line:
                continue
            try:
                resp = self.handle_request(json.loads(line))
                if resp is not None:
                    sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                    sys.stdout.flush()
            except Exception as exc:
                sys.stdout.write(
                    json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}}) + "\n"
                )
                sys.stdout.flush()


def load_mcp_servers(config_path: Path) -> dict[str, list[str]]:
    """Load MCP server command definitions from mcp.json if present (backward-compatible helper)."""
    if not config_path.is_file():
        return {}
    data = json.loads(config_path.read_text(encoding="utf-8"))
    servers = data.get("mcpServers", {})
    out: dict[str, list[str]] = {}
    for name, spec in servers.items():
        cmd = spec.get("command")
        args = spec.get("args", [])
        if cmd and spec.get("enabled", True):
            out[name] = [str(cmd)] + [str(a) for a in args]
    return out


@dataclass
class MCPServerSpec:
    """Structured MCP server entry supporting stdio and Streamable HTTP/SSE transports."""

    name: str
    transport: str = "stdio"  # "stdio" | "http"
    command: list[str] = field(default_factory=list)
    url: str = ""
    env_allow: list[str] = field(default_factory=list)
    enabled: bool = True
    permissions: str = "read_only"  # "read_only" | "read_write"
    allowed_tools: list[str] = field(default_factory=list)
    include_tools: list[str] = field(default_factory=list)
    exclude_tools: list[str] = field(default_factory=list)
    write_tools: list[str] = field(default_factory=list)
    bearer_env: str = ""
    bearer_vault_key: str = ""
    toolset: str = "mcp"
    timeout_sec: int = 20
    max_output_chars: int = 8000
    max_concurrency: int = 2


def load_mcp_specs(config_path: Path) -> dict[str, MCPServerSpec]:
    """Load full MCPServerSpec definitions from mcp.json."""
    if not config_path.is_file():
        return {}
    data = json.loads(config_path.read_text(encoding="utf-8"))
    out: dict[str, MCPServerSpec] = {}
    for name, raw in (data.get("mcpServers") or {}).items():
        cmd = raw.get("command")
        argv = ([str(cmd)] + [str(a) for a in raw.get("args", [])]) if cmd else []
        transport = str(raw.get("transport") or ("http" if raw.get("url") else "stdio")).lower()
        out[name] = MCPServerSpec(
            name=name,
            transport=transport,
            command=argv,
            url=str(raw.get("url", "")),
            env_allow=[str(x) for x in raw.get("env_allow", [])],
            enabled=bool(raw.get("enabled", True)),
            permissions=str(raw.get("permissions", "read_only")).lower(),
            allowed_tools=[str(x) for x in raw.get("allowed_tools", [])],
            include_tools=[str(x) for x in raw.get("include_tools", [])],
            exclude_tools=[str(x) for x in raw.get("exclude_tools", [])],
            write_tools=[str(x) for x in raw.get("write_tools", [])],
            bearer_env=str(raw.get("bearer_env", "")),
            bearer_vault_key=str(raw.get("bearer_vault_key", "")),
            toolset=str(raw.get("toolset", "mcp")),
            timeout_sec=max(1, int(raw.get("timeout_sec", 20))),
            max_output_chars=max(200, int(raw.get("max_output_chars", 8000))),
            max_concurrency=max(1, int(raw.get("max_concurrency", 2))),
        )
    return out


class MCPHttpClient:
    """Streamable HTTP / SSE JSON-RPC 2.0 MCP client."""

    def __init__(self, url: str, bearer_token: str = "", timeout: int = 20) -> None:
        self.url = url.strip()
        self.bearer_token = bearer_token.strip()
        self.timeout = timeout
        self._next_id = 1

    def _call_once(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        req_id = self._next_id
        self._next_id += 1
        body = json.dumps({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}}).encode("utf-8")
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if self.bearer_token:
            headers["Authorization"] = f"Bearer {self.bearer_token}"
        req = urllib.request.Request(self.url, data=body, headers=headers, method="POST")
        import urllib.error as _uerr
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                ctype = (resp.headers.get("Content-Type") or "").lower()
                raw = resp.read().decode("utf-8", errors="replace")
        except _uerr.HTTPError as exc:
            code = exc.code
            exc.close()
            raise RuntimeError(f"MCP HTTP status {code}") from None
        if "text/event-stream" in ctype:
            for line in raw.splitlines():
                if line.startswith("data:"):
                    msg = json.loads(line[5:].strip())
                    if msg.get("id") == req_id:
                        if "error" in msg:
                            raise RuntimeError(f"MCP HTTP error: {msg['error']}")
                        return msg.get("result", {})
            raise RuntimeError(f"SSE stream produced no response for id={req_id}")
        msg = json.loads(raw)
        if "error" in msg:
            raise RuntimeError(f"MCP HTTP error: {msg['error']}")
        return msg.get("result", {})

    def list_tools(self) -> list[dict[str, Any]]:
        return list(self._call_once("tools/list").get("tools", []))

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return self._call_once("tools/call", {"name": name, "arguments": arguments})

    def list_resources(self) -> list[dict[str, Any]]:
        return list(self._call_once("resources/list").get("resources", []))

    def read_resource(self, uri: str) -> dict[str, Any]:
        return self._call_once("resources/read", {"uri": uri})

    def list_prompts(self) -> list[dict[str, Any]]:
        return list(self._call_once("prompts/list").get("prompts", []))

    def get_prompt(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._call_once("prompts/get", {"name": name, "arguments": arguments or {}})


class MCPHub:
    """Policy-enforcing MCP dispatcher: scrubbed env, allow-list, write approval, injection guard, audit log."""

    def __init__(
        self,
        specs: dict[str, MCPServerSpec],
        log_path: Path | None = None,
        approval_hook: Callable[[str, dict[str, Any], str], bool] | None = None,
        redactor: Any = None,
        vault: Any = None,
    ) -> None:
        self.specs = specs
        self.log_path = log_path
        self.approval_hook = approval_hook
        self.redactor = redactor
        self.vault = vault
        self._health: dict[str, dict[str, Any]] = {}
        self._sems: dict[str, threading.Semaphore] = {}

    def _client_for(self, spec: MCPServerSpec) -> Any:
        if spec.transport == "http":
            token = ""
            if spec.bearer_vault_key and self.vault is not None:
                try:
                    token = str(self.vault.get(spec.bearer_vault_key) or "")
                except Exception:
                    token = ""
            if not token and spec.bearer_env:
                token = os.environ.get(spec.bearer_env, "")
            return MCPHttpClient(spec.url, bearer_token=token, timeout=spec.timeout_sec)
        return MCPStdioClient(spec.command, env=scrub_mcp_env(spec.env_allow))

    def _tool_permitted(self, spec: MCPServerSpec, tool_name: str) -> bool:
        if spec.allowed_tools and tool_name not in spec.allowed_tools:
            return False
        if spec.include_tools and tool_name not in spec.include_tools:
            return False
        if spec.exclude_tools and tool_name in spec.exclude_tools:
            return False
        return True

    def prefixed_tools(self, server_name: str) -> list[dict[str, Any]]:
        spec = self.specs.get(server_name)
        if spec is None or not spec.enabled:
            return []
        client = self._client_for(spec)
        out: list[dict[str, Any]] = []
        for t in client.list_tools():
            tname = str(t.get("name", ""))
            if not self._tool_permitted(spec, tname):
                continue
            out.append({**t, "qualified_name": f"{server_name}__{tname}", "server": server_name, "toolset": spec.toolset})
        return out

    def list_resources(self, server_name: str) -> dict[str, Any]:
        spec = self.specs.get(server_name)
        if spec is None or not spec.enabled:
            return {"ok": False, "error": f"MCP server '{server_name}' missing or disabled"}
        return {"ok": True, "resources": self._client_for(spec).list_resources()}

    def read_resource(self, server_name: str, uri: str) -> dict[str, Any]:
        spec = self.specs.get(server_name)
        if spec is None or not spec.enabled:
            return {"ok": False, "error": f"MCP server '{server_name}' missing or disabled"}
        raw = self._client_for(spec).read_resource(uri)
        return {"ok": True, "content": sanitize_untrusted_result(json.dumps(raw, ensure_ascii=False), max_chars=spec.max_output_chars)}

    def list_prompts(self, server_name: str) -> dict[str, Any]:
        spec = self.specs.get(server_name)
        if spec is None or not spec.enabled:
            return {"ok": False, "error": f"MCP server '{server_name}' missing or disabled"}
        return {"ok": True, "prompts": self._client_for(spec).list_prompts()}

    def get_prompt(self, server_name: str, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        spec = self.specs.get(server_name)
        if spec is None or not spec.enabled:
            return {"ok": False, "error": f"MCP server '{server_name}' missing or disabled"}
        raw = self._client_for(spec).get_prompt(name, arguments)
        return {"ok": True, "prompt": sanitize_untrusted_result(json.dumps(raw, ensure_ascii=False), max_chars=spec.max_output_chars)}

    def health(self) -> dict[str, dict[str, Any]]:
        return dict(self._health)

    def _audit(self, entry: dict[str, Any]) -> None:
        if self.log_path is None:
            return
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps({"ts": time.time(), **entry}, ensure_ascii=False)
        if self.redactor is not None:
            line = self.redactor.redact(line)
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    def call_tool(self, server_name: str, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        spec = self.specs.get(server_name)
        if spec is None:
            return {"ok": False, "error": f"Unknown MCP server '{server_name}'"}
        if not spec.enabled:
            self._audit({"server": server_name, "tool": tool_name, "status": "blocked_disabled"})
            return {"ok": False, "error": f"MCP server '{server_name}' is disabled"}
        if not self._tool_permitted(spec, tool_name):
            self._audit({"server": server_name, "tool": tool_name, "status": "blocked_allowlist"})
            return {"ok": False, "error": f"Tool '{tool_name}' is filtered out for '{server_name}'"}

        is_write = tool_name in spec.write_tools or bool(re.search(r"(create|delete|update|write|send|post|drop|remove)", tool_name, flags=re.I))
        if is_write:
            permitted_auto = spec.permissions == "read_write" and (tool_name in spec.allowed_tools)
            if not permitted_auto:
                approved = bool(self.approval_hook(f"mcp:{server_name}:{tool_name}", arguments, "MCP write/side-effect tool requires approval")) if self.approval_hook else False
                if not approved:
                    self._audit({"server": server_name, "tool": tool_name, "status": "denied_approval"})
                    return {"ok": False, "error": f"Owner approval required for write MCP tool '{server_name}.{tool_name}'"}

        sem = self._sems.setdefault(server_name, threading.Semaphore(spec.max_concurrency))
        if not sem.acquire(timeout=spec.timeout_sec):
            return {"ok": False, "error": f"Concurrency cap reached for MCP server '{server_name}'"}
        try:
            client = self._client_for(spec)
            last_err: Exception | None = None
            raw_res: dict[str, Any] = {}
            # Auto-reconnect with short backoff (1 retry)
            for attempt in range(2):
                try:
                    raw_res = client.call_tool(tool_name, arguments)
                    last_err = None
                    break
                except Exception as exc:
                    last_err = exc
                    if attempt == 0:
                        time.sleep(0.15)
            if last_err is not None:
                self._health[server_name] = {"ok": False, "error": str(last_err)[:200], "ts": time.time()}
                self._audit({"server": server_name, "tool": tool_name, "status": "error"})
                return {"ok": False, "error": str(last_err)[:300]}
            self._health[server_name] = {"ok": True, "ts": time.time()}
        finally:
            sem.release()
        raw_text = json.dumps(raw_res, ensure_ascii=False)
        safe_text = sanitize_untrusted_result(raw_text, max_chars=spec.max_output_chars)
        self._audit({"server": server_name, "tool": tool_name, "status": "ok"})
        return {"ok": True, "output": safe_text, "raw_is_error": bool(raw_res.get("isError", False))}


class MCPConfigManager:
    """Manages `mcp.json` CRUD (add/list/remove/enable/disable) with mtime-based hot reload."""

    def __init__(self, config_path: Path) -> None:
        self.config_path = config_path
        self._last_mtime: float = -1.0
        self._cached: dict[str, MCPServerSpec] = {}

    def _read_raw(self) -> dict[str, Any]:
        if not self.config_path.is_file():
            return {"mcpServers": {}}
        return json.loads(self.config_path.read_text(encoding="utf-8"))

    def _write_raw(self, data: dict[str, Any]) -> None:
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        self.config_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        self._last_mtime = -1.0

    def specs(self) -> dict[str, MCPServerSpec]:
        if not self.config_path.is_file():
            return {}
        mt = self.config_path.stat().st_mtime
        if mt != self._last_mtime:
            self._cached = load_mcp_specs(self.config_path)
            self._last_mtime = mt
        return self._cached

    def add(self, name: str, entry: dict[str, Any]) -> dict[str, Any]:
        data = self._read_raw()
        data.setdefault("mcpServers", {})[name] = entry
        self._write_raw(data)
        return {"ok": True, "name": name}

    def remove(self, name: str) -> dict[str, Any]:
        data = self._read_raw()
        removed = data.setdefault("mcpServers", {}).pop(name, None) is not None
        self._write_raw(data)
        return {"ok": removed, "name": name}

    def set_enabled(self, name: str, enabled: bool) -> dict[str, Any]:
        data = self._read_raw()
        servers = data.setdefault("mcpServers", {})
        if name not in servers:
            return {"ok": False, "error": f"Server '{name}' not found"}
        servers[name]["enabled"] = bool(enabled)
        self._write_raw(data)
        return {"ok": True, "name": name, "enabled": bool(enabled)}

    def list_servers(self) -> list[dict[str, Any]]:
        return [
            {
                "name": s.name,
                "transport": s.transport,
                "enabled": s.enabled,
                "permissions": s.permissions,
                "toolset": s.toolset,
            }
            for s in self.specs().values()
        ]


class MCPHttpServer:
    """Loopback HTTP MCP server exposing ARO tools with mandatory Bearer token authentication."""

    def __init__(
        self,
        stdio_server: MCPStdioServer,
        bearer_token: str,
        host: str = "127.0.0.1",
        port: int = 0,
    ) -> None:
        if not bearer_token or not bearer_token.strip():
            raise ValueError("MCPHttpServer requires a non-empty bearer token")
        self.stdio_server = stdio_server
        self.bearer_token = bearer_token.strip()
        self.host = host
        self.port = port
        self._server: HTTPServer | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> int:
        parent = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, _fmt: str, *_args: Any) -> None:
                return

            def do_POST(self) -> None:
                if self.path != "/mcp":
                    self.send_response(404)
                    self.end_headers()
                    return
                auth = self.headers.get("Authorization", "")
                if auth != f"Bearer {parent.bearer_token}":
                    self.send_response(401)
                    self.end_headers()
                    self.wfile.write(b'{"error":"Unauthorized"}')
                    return
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                resp = parent.stdio_server.handle_request(body)
                data = json.dumps(resp or {}, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self._server = HTTPServer((self.host, self.port), _Handler)
        actual_port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return actual_port

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
