"""Unified multi-provider LLM router (21 source-verified providers / 137 models + custom endpoints, key race).

Combines patterns from:
- Hermes Agent (`NousResearch/hermes-agent`, MIT): retry/backoff & key rotation
- OpenClaw (`openclaw/openclaw`, MIT): unified provider/clawrouter registry
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Any, Callable

from aro_core.ecosystem import UsageTracker
from aro_core.provider_catalog import CATALOG
from aro_core.retry_utils import KeyBudgetPool, parse_retry_after_seconds
from aro_core.vault import SecretVault



def _is_retryable(error_message: str) -> bool:
    """Throttling and transient upstream failures deserve a backoff retry; auth/payment errors do not."""
    for code in ("HTTP 413", "HTTP 429", "HTTP 400", "HTTP 408", "HTTP 500", "HTTP 502", "HTTP 503", "HTTP 504"):
        if code in error_message:
            return True
    low = error_message.lower()
    return "timed out" in low or "timeout" in low or "connection reset" in low


@dataclass
class ProviderEndpoint:
    """Configuration for a single LLM provider route."""

    name: str
    kind: str  # "gemini" | "openai_compat" | "anthropic"
    base_url: str
    model: str
    env_key: str
    vault_key: str
    tier: str  # "fast" | "heavy"


# Built from verified 100+ model / 36-provider MIT catalog (`provider_catalog.py`).
DEFAULT_ROUTES: tuple[ProviderEndpoint, ...] = tuple(
    ProviderEndpoint(
        name=f"{cm.provider}:{cm.model}",
        kind=cm.kind,
        base_url=cm.base_url,
        model=cm.model,
        env_key=cm.env_key,
        vault_key=cm.env_key,
        tier=cm.tier,
    )
    for cm in CATALOG
)


class ModelRouter:
    """Unified multi-provider LLM router with key pool rotation, local fallback, and multi-key racing."""

    def __init__(self, vault: SecretVault | None = None, usage_path: Any = None) -> None:
        self.vault = vault
        self.key_pool = KeyBudgetPool()
        self._errors: dict[str, str] = {}
        self.usage = UsageTracker(usage_path)

    def usage_summary(self) -> dict[str, dict[str, int]]:
        """Expose provider/model usage stats (calls, tokens, 429s, rotations) for /status & /api/status."""
        return self.usage.summary()

    def _custom_routes(self) -> list[ProviderEndpoint]:
        """Load extra OpenAI-compatible provider routes from ARO_CUSTOM_PROVIDERS_JSON."""
        raw = os.environ.get("ARO_CUSTOM_PROVIDERS_JSON", "").strip()
        if not raw:
            return []
        try:
            items = json.loads(raw)
            out: list[ProviderEndpoint] = []
            for item in items:
                out.append(
                    ProviderEndpoint(
                        name=str(item["name"]),
                        kind=str(item.get("kind", "openai_compat")),
                        base_url=str(item["base_url"]),
                        model=str(item["model"]),
                        env_key=str(item.get("env_key", "")),
                        vault_key=str(item.get("vault_key", "")),
                        tier=str(item.get("tier", "fast")),
                    )
                )
            return out
        except Exception:
            return []

    def _disabled_model_ids(self) -> set[str]:
        """Read explicitly quarantined dead model IDs written by `validate_catalog`."""
        override_file = os.environ.get("ARO_CATALOG_OVERRIDES", "").strip()
        path = None
        if override_file:
            from pathlib import Path as _P
            path = _P(override_file).expanduser()
        else:
            from pathlib import Path as _P
            candidate = _P.home() / ".aro" / "catalog_overrides.json"
            if candidate.is_file():
                path = candidate
        if path is None or not path.is_file():
            return set()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return set(str(x) for x in data.get("disabled_routes", []))
        except Exception:
            return set()

    def _all_routes(self) -> list[ProviderEndpoint]:
        disabled = self._disabled_model_ids()
        routes = self._custom_routes() + list(DEFAULT_ROUTES)
        return [r for r in routes if r.name not in disabled]

    def _resolve_raw_keys(self, ep: ProviderEndpoint) -> str:
        val = os.environ.get(ep.env_key, "").strip() if ep.env_key else ""
        if val:
            return val
        if self.vault is not None and ep.vault_key:
            v = self.vault.get(ep.vault_key)
            if v:
                return v.strip()
        return ""

    def _candidate_calls(self, tier: str, model_override: str | None = None) -> list[tuple[ProviderEndpoint, str, str]]:
        """Build ordered list of (endpoint, key_id, api_key) candidates."""
        routes = self._all_routes()

        def _free_first(r: Any) -> int:
            return 0 if str(getattr(r, "model", "")).endswith(":free") else 1

        def _order(rows: list[Any]) -> list[Any]:
            # Keep provider order exactly as configured, but inside one provider put
            # ":free" models first: on a free key a paid model answers HTTP 402 and
            # burns a round trip before failover.
            buckets: dict[str, list[Any]] = {}
            for row in rows:
                buckets.setdefault(str(getattr(row, "name", "")), []).append(row)
            out: list[Any] = []
            for bucket in buckets.values():
                out.extend(sorted(bucket, key=_free_first))
            return out

        preferred = _order([r for r in routes if r.tier == tier])
        secondary = _order([r for r in routes if r.tier != tier])
        ordered: list[tuple[ProviderEndpoint, str, str]] = []

        for ep in preferred + secondary:
            raw = self._resolve_raw_keys(ep)
            if not raw:
                continue
            target_ep = (
                ProviderEndpoint(ep.name, ep.kind, ep.base_url, model_override, ep.env_key, ep.vault_key, ep.tier)
                if model_override
                else ep
            )
            for kid, key in self.key_pool.available_keys(ep.name, raw):
                ordered.append((target_ep, kid, key))

        ollama_url = os.environ.get("OLLAMA_BASE_URL", "").strip()
        ollama_model = model_override or os.environ.get("OLLAMA_MODEL", "qwen2.5:7b").strip()
        if ollama_url:
            for kid, key in self.key_pool.available_keys("ollama-local", "ollama"):
                ordered.append(
                    (
                        ProviderEndpoint("ollama-local", "openai_compat", ollama_url.rstrip("/"), ollama_model, "", "", tier),
                        kid,
                        key,
                    )
                )
        return ordered

    def status(self, configured_only: bool = False) -> list[dict[str, Any]]:
        """Return provider availability (never exposing keys or internal quota numbers)."""
        items: list[dict[str, Any]] = []
        for ep in self._all_routes():
            raw = self._resolve_raw_keys(ep)
            keys = self.key_pool.split_keys(raw)
            if configured_only and not keys:
                continue
            items.append(
                {
                    "name": ep.name,
                    "tier": ep.tier,
                    "model": ep.model,
                    "configured": len(keys) > 0,
                    "keys_count": len(keys),
                    "cooldown_sec": self.key_pool.cooldown_remaining(ep.name),
                    "last_error": self._errors.get(ep.name, ""),
                }
            )
        return items

    @staticmethod
    def compact_messages(messages: list[dict[str, str]], max_chars: int = 16000) -> list[dict[str, str]]:
        total = sum(len(m.get("content", "")) for m in messages)
        if total <= max_chars:
            return messages
        if len(messages) <= 4:
            # Few but oversized messages: shrink each one, keeping the tail of the system
            # prompt (the response protocol lives there).
            budget = max(400, max_chars // max(1, len(messages)))
            out: list[dict[str, str]] = []
            for m in messages:
                content = m.get("content") or ""
                if len(content) <= budget:
                    out.append(m)
                    continue
                if m.get("role") == "system":
                    head = int(budget * 0.55)
                    tail = budget - head
                    content = content[:head] + "\n...[truncated]...\n" + content[-tail:]
                else:
                    content = content[:budget] + "\n...[truncated]"
                out.append({**m, "content": content})
            return out
        system = [m for m in messages if m.get("role") == "system"][:1]
        tail = [m for m in messages if m.get("role") != "system"][-8:]
        return system + [
            {
                "role": m["role"],
                "content": m["content"][:3500] + ("\n...[truncated]" if len(m["content"]) > 3500 else ""),
            }
            for m in tail
        ]

    def _invoke_single(
        self,
        ep: ProviderEndpoint,
        kid: str,
        api_key: str,
        messages: list[dict[str, str]],
        temperature: float,
        max_tokens: int,
        tools: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        if ep.name.startswith("groq"):
            cap = int(os.environ.get("ARO_GROQ_MAX_TOKENS", "1500") or 1500)
            max_tokens = min(max_tokens, cap)
        try:
            extra = {"tools": tools} if tools else {}
            if ep.kind == "gemini":
                res = self._call_gemini(ep, api_key, messages, temperature, max_tokens, **extra)
            elif ep.kind == "anthropic":
                res = self._call_anthropic(ep, api_key, messages, temperature, max_tokens, **extra)
            else:
                res = self._call_openai_compat(ep, api_key, messages, temperature, max_tokens, **extra)
            if isinstance(res, tuple):
                text, tool_calls = res
            else:
                text, tool_calls = str(res), []
            self.key_pool.record_success(kid)
            self.usage.record(ep.name, ep.model, ok=True)
            self._errors.pop(ep.name, None)
            out: dict[str, Any] = {"provider": ep.name, "model": ep.model, "content": text}
            if tool_calls:
                out["tool_calls"] = tool_calls
            return out
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read().decode("utf-8", errors="replace")[:350]
                retry_after = parse_retry_after_seconds(getattr(exc, "headers", None))
            finally:
                try:
                    exc.close()
                except Exception:
                    pass
            is_429 = exc.code == 429
            self.usage.record(ep.name, ep.model, ok=False, is_429=is_429, rotated=is_429)
            self.key_pool.record_failure(kid, body, retry_after=retry_after)
            self._errors[ep.name] = f"HTTP {exc.code}: {body[:160]}"
            raise RuntimeError(f"{ep.name} (HTTP {exc.code})") from exc
        except Exception as exc:
            self.usage.record(ep.name, ep.model, ok=False)
            self.key_pool.record_failure(kid, str(exc))
            self._errors[ep.name] = str(exc)[:160]
            raise RuntimeError(f"{ep.name} ({exc})") from exc

    def chat(
        self,
        messages: list[dict[str, str]],
        tier: str = "fast",
        temperature: float = 0.2,
        max_tokens: int = 2000,
        model_override: str | None = None,
        tools: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Execute chat completion across healthy keys/providers with automatic failover and native tool calling."""
        compact = self.compact_messages(messages)
        candidates = self._candidate_calls(tier, model_override=model_override)
        if not candidates:
            raise RuntimeError(
                "No healthy LLM provider available right now. Configure at least one key or local Ollama endpoint."
            )
        errors: list[str] = []
        retry_list: list[tuple[ProviderEndpoint, str, str]] = []
        for ep, kid, key in candidates:
            try:
                return self._invoke_single(ep, kid, key, compact, temperature, max_tokens, tools=tools)
            except Exception as exc:
                msg = str(exc)
                errors.append(msg)
                if _is_retryable(msg):
                    retry_list.append((ep, kid, key))
                if "HTTP 413" in msg:
                    # Payload too large for this provider: retry once with a trimmed request.
                    try:
                        return self._invoke_single(
                            ep,
                            kid,
                            key,
                            self.compact_messages(messages, 4000),
                            temperature,
                            min(max_tokens, 800),
                            tools=(tools[:8] if tools else None),
                        )
                    except Exception as exc2:
                        errors.append(str(exc2))
        for attempt in range(2):
            if not retry_list:
                break
            delay = float(os.environ.get("ARO_LLM_BACKOFF_SEC", "20") or 0) * (attempt + 1)
            if delay > 0:
                time.sleep(delay)
            still: list[tuple[ProviderEndpoint, str, str]] = []
            for ep, kid, key in retry_list:
                try:
                    return self._invoke_single(
                        ep,
                        kid,
                        key,
                        self.compact_messages(messages, 6000),
                        temperature,
                        min(max_tokens, 1200),
                        tools=(tools[:12] if tools else None),
                    )
                except Exception as exc:
                    errors.append(str(exc))
                    if _is_retryable(str(exc)):
                        still.append((ep, kid, key))
            retry_list = still
        raise RuntimeError(f"All providers failed: {'; '.join(errors)}")

    def race_chat(
        self,
        messages: list[dict[str, str]],
        tier: str = "fast",
        max_racers: int = 3,
        validator: Callable[[str], bool] | None = None,
        temperature: float = 0.2,
        max_tokens: int = 2000,
        tools: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Race multiple keys/providers concurrently; first valid answer wins."""
        compact = self.compact_messages(messages)
        candidates = self._candidate_calls(tier)[:max(1, max_racers)]
        if not candidates:
            raise RuntimeError("No healthy LLM candidates available to race.")
        if len(candidates) == 1:
            ep, kid, key = candidates[0]
            return self._invoke_single(ep, kid, key, compact, temperature, max_tokens, tools=tools)

        errors: list[str] = []
        retry_list: list[tuple[ProviderEndpoint, str, str]] = []
        with ThreadPoolExecutor(max_workers=len(candidates)) as pool:
            futures = [
                pool.submit(self._invoke_single, ep, kid, key, compact, temperature, max_tokens, tools=tools)
                for ep, kid, key in candidates
            ]
            by_future = {fut: cand for fut, cand in zip(futures, candidates)}
            for fut in as_completed(futures):
                try:
                    res = fut.result()
                    if validator is None or res.get("tool_calls") or validator(res["content"]):
                        for other in futures:
                            if other is not fut:
                                other.cancel()
                        return res
                    errors.append(f"{res['provider']} failed validation")
                except Exception as exc:
                    errors.append(str(exc))
                    if _is_retryable(str(exc)):
                        retry_list.append(by_future[fut])
        for attempt in range(2):
            if not retry_list:
                break
            delay = float(os.environ.get("ARO_LLM_BACKOFF_SEC", "20") or 0) * (attempt + 1)
            if delay > 0:
                time.sleep(delay)
            still = []
            for ep, kid, key in retry_list:
                try:
                    return self._invoke_single(
                        ep,
                        kid,
                        key,
                        self.compact_messages(messages, 6000),
                        temperature,
                        min(max_tokens, 1200),
                        tools=(tools[:12] if tools else None),
                    )
                except Exception as exc:
                    errors.append(str(exc))
                    if _is_retryable(str(exc)):
                        still.append((ep, kid, key))
            retry_list = still
        raise RuntimeError(f"All raced candidates failed: {'; '.join(errors)}")

    def _call_openai_compat(
        self,
        ep: ProviderEndpoint,
        api_key: str,
        messages: list[dict[str, str]],
        temperature: float,
        max_tokens: int,
        tools: list[dict[str, Any]] | None = None,
    ) -> tuple[str, list[dict[str, Any]]]:
        url = f"{ep.base_url.rstrip('/')}/chat/completions"
        payload: dict[str, Any] = {"model": ep.model, "messages": messages, "temperature": temperature, "max_tokens": max_tokens}
        if tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t["name"],
                        "description": t.get("description", ""),
                        "parameters": t.get("parameters", {"type": "object", "properties": {}}),
                    },
                }
                for t in tools
            ]
            payload["tool_choice"] = "auto"
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {api_key}", "User-Agent": "aro-agent/1.0"}
        if "openrouter.ai" in ep.base_url:
            headers["HTTP-Referer"] = "https://github.com/aro-agent/aro"
            headers["X-Title"] = "ARO Agent"
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        choices = data.get("choices") or []
        if not choices:
            raise ValueError(f"Empty choices in response: {data}")
        msg = choices[0]["message"]
        text = str(msg.get("content") or "")
        calls: list[dict[str, Any]] = []
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function") or {}
            raw_args = fn.get("arguments", "{}")
            parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args or {})
            calls.append({"name": str(fn.get("name", "")), "args": parsed_args})
        return text, calls

    def _call_gemini(
        self,
        ep: ProviderEndpoint,
        api_key: str,
        messages: list[dict[str, str]],
        temperature: float,
        max_tokens: int,
        tools: list[dict[str, Any]] | None = None,
    ) -> tuple[str, list[dict[str, Any]]]:
        url = f"{ep.base_url}/models/{ep.model}:generateContent?key={api_key}"
        system_parts = [m["content"] for m in messages if m.get("role") == "system"]
        contents = []
        for msg in messages:
            if msg.get("role") == "system":
                continue
            role = "model" if msg.get("role") == "assistant" else "user"
            contents.append({"role": role, "parts": [{"text": msg["content"]}]})
        if not contents:
            contents.append({"role": "user", "parts": [{"text": "Proceed."}]})

        payload: dict[str, Any] = {
            "contents": contents,
            "generationConfig": {"temperature": temperature, "maxOutputTokens": max_tokens},
        }
        if system_parts:
            payload["systemInstruction"] = {"parts": [{"text": "\n\n".join(system_parts)}]}
        if tools:
            payload["tools"] = [
                {
                    "functionDeclarations": [
                        {
                            "name": t["name"],
                            "description": t.get("description", ""),
                            "parameters": t.get("parameters", {"type": "OBJECT", "properties": {}}),
                        }
                        for t in tools
                    ]
                }
            ]
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        candidates = data.get("candidates") or []
        if not candidates:
            raise ValueError(f"Empty Gemini candidates: {data}")
        parts = candidates[0].get("content", {}).get("parts", [])
        text = "".join(str(p.get("text", "")) for p in parts if "text" in p)
        calls: list[dict[str, Any]] = []
        for p in parts:
            fc = p.get("functionCall")
            if isinstance(fc, dict) and fc.get("name"):
                calls.append({"name": str(fc["name"]), "args": dict(fc.get("args") or {})})
        return text, calls

    def _call_anthropic(
        self,
        ep: ProviderEndpoint,
        api_key: str,
        messages: list[dict[str, str]],
        temperature: float,
        max_tokens: int,
        tools: list[dict[str, Any]] | None = None,
    ) -> tuple[str, list[dict[str, Any]]]:
        url = f"{ep.base_url.rstrip('/')}/messages"
        system_parts = [m["content"] for m in messages if m.get("role") == "system"]
        msgs = [{"role": m["role"], "content": m["content"]} for m in messages if m.get("role") != "system"]
        payload: dict[str, Any] = {"model": ep.model, "max_tokens": max_tokens, "temperature": temperature, "messages": msgs}
        if system_parts:
            payload["system"] = "\n\n".join(system_parts)
        if tools:
            payload["tools"] = [
                {
                    "name": t["name"],
                    "description": t.get("description", ""),
                    "input_schema": t.get("parameters", {"type": "object", "properties": {}}),
                }
                for t in tools
            ]
        headers = {
            "Content-Type": "application/json",
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
        }
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        blocks = data.get("content") or []
        text = "".join(str(b.get("text", "")) for b in blocks if b.get("type") == "text")
        calls: list[dict[str, Any]] = []
        for b in blocks:
            if b.get("type") == "tool_use" and b.get("name"):
                calls.append({"name": str(b["name"]), "args": dict(b.get("input") or {})})
        return text, calls
