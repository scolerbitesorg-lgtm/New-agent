"""Dynamic provider management for Max (Rule 9: never hardcode API keys/providers in source)."""

from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import time
import urllib.parse
from pathlib import Path
from typing import Any

from aro_core.audit import AuditLog
from aro_core.vault import SecretVault

_VALID_KINDS = frozenset({"openai_compat", "gemini", "anthropic"})
_VALID_TIERS = frozenset({"fast", "heavy"})
_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._:-]{1,63}$")


def _safe_key_token(name: str) -> str:
    return re.sub(r"[^A-Z0-9]+", "_", name.upper()).strip("_")[:40]


def _validate_base_url(base_url: str, *, allow_local: bool = False) -> tuple[bool, str]:
    parsed = urllib.parse.urlparse(base_url.strip())
    if parsed.scheme not in ("https", "http"):
        return False, "base_url must use https:// or http://"
    if not parsed.hostname:
        return False, "base_url must include a hostname"
    if parsed.scheme == "http" and not allow_local:
        return False, "Use https:// for remote providers (or set allow_local=true for local Ollama/LAN servers)"
    if not allow_local:
        host = parsed.hostname.strip()
        try:
            addrs = [ipaddress.ip_address(host)]
        except ValueError:
            try:
                infos = socket.getaddrinfo(host, parsed.port or 443, type=socket.SOCK_STREAM)
                addrs = [ipaddress.ip_address(info[4][0]) for info in infos]
            except Exception:
                # Defer unreachable DNS validation to runtime call if offline, but block obvious loopback names.
                if host.lower() in ("localhost", "localhost.localdomain"):
                    return False, "Refusing loopback host without allow_local=true"
                return True, ""
        for ip in addrs:
            if ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
                return False, f"Refusing non-public IP {ip} without allow_local=true"
    return True, ""


class DynamicProviderManager:
    """Stores custom provider endpoints in JSON and API keys encrypted in SecretVault."""

    def __init__(self, home_dir: Path, vault: SecretVault, audit: AuditLog) -> None:
        self.home_dir = Path(home_dir)
        self.max_dir = self.home_dir / "max"
        self.registry_path = self.max_dir / "custom_providers.json"
        self.vault = vault
        self.audit = audit
        self._base_env_items: list[dict[str, Any]] = self._read_env_items()
        self._sync_env()

    @staticmethod
    def _read_env_items() -> list[dict[str, Any]]:
        raw = os.environ.get("ARO_CUSTOM_PROVIDERS_JSON", "").strip()
        if not raw:
            return []
        try:
            data = json.loads(raw)
            return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []
        except Exception:
            return []

    def _load(self) -> list[dict[str, Any]]:
        if not self.registry_path.is_file():
            return []
        try:
            data = json.loads(self.registry_path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def _save(self, items: list[dict[str, Any]]) -> None:
        self.max_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.registry_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.registry_path)
        self._sync_env(items)

    def _sync_env(self, items: list[dict[str, Any]] | None = None) -> None:
        """Merge dynamic provider metadata (never secret values) with existing ARO_CUSTOM_PROVIDERS_JSON."""
        rows = items if items is not None else self._load()
        router_payload = [
            {
                "name": str(r["name"]),
                "kind": str(r.get("kind", "openai_compat")),
                "base_url": str(r["base_url"]),
                "model": str(r["model"]),
                "env_key": str(r.get("env_key", "")),
                "vault_key": str(r.get("vault_key", "")),
                "tier": str(r.get("tier", "fast")),
            }
            for r in rows
            if r.get("name") and r.get("base_url") and r.get("model")
        ]
        dynamic_names = {r["name"] for r in router_payload}
        for base_item in self._base_env_items:
            bname = str(base_item.get("name") or "")
            if bname and bname not in dynamic_names:
                router_payload.append(base_item)
        if router_payload:
            os.environ["ARO_CUSTOM_PROVIDERS_JSON"] = json.dumps(router_payload, ensure_ascii=False)
        elif not self._base_env_items:
            os.environ.pop("ARO_CUSTOM_PROVIDERS_JSON", None)

    def add_provider(
        self,
        name: str,
        base_url: str,
        model: str,
        api_key: str = "",
        *,
        kind: str = "openai_compat",
        tier: str = "fast",
        env_key: str = "",
        allow_local: bool = False,
    ) -> dict[str, Any]:
        """Register or update a provider dynamically; encrypt API key in SecretVault."""
        clean_name = (name or "").strip()
        clean_url = (base_url or "").strip().rstrip("/")
        clean_model = (model or "").strip()
        clean_kind = (kind or "openai_compat").strip().lower()
        clean_tier = (tier or "fast").strip().lower()

        if not _NAME_RE.match(clean_name):
            return {"ok": False, "error": "Invalid provider name (use 2-64 alphanumeric, dot, dash, underscore, or colon chars)."}
        if not clean_model:
            return {"ok": False, "error": "Model identifier is required."}
        if clean_kind not in _VALID_KINDS:
            return {"ok": False, "error": f"Unsupported kind '{clean_kind}'. Use one of: {sorted(_VALID_KINDS)}"}
        if clean_tier not in _VALID_TIERS:
            return {"ok": False, "error": f"Unsupported tier '{clean_tier}'. Use one of: {sorted(_VALID_TIERS)}"}

        url_ok, url_err = _validate_base_url(clean_url, allow_local=allow_local)
        if not url_ok:
            return {"ok": False, "error": url_err}

        clean_env_key = (env_key or "").strip()
        if clean_env_key and not re.match(r"^[A-Z][A-Z0-9_]{1,63}$", clean_env_key):
            return {"ok": False, "error": "env_key must be UPPER_SNAKE_CASE."}

        vault_key = f"MAX_PROV_{_safe_key_token(clean_name)}"
        clean_secret = (api_key or "").strip()
        if clean_secret:
            self.vault.set(vault_key, clean_secret)

        has_vault_key = bool(self.vault.get(vault_key))
        if not has_vault_key and not clean_env_key and not allow_local:
            return {"ok": False, "error": "Provide api_key (stored encrypted in vault) or env_key reference."}

        items = self._load()
        entry = {
            "name": clean_name,
            "kind": clean_kind,
            "base_url": clean_url,
            "model": clean_model,
            "tier": clean_tier,
            "env_key": clean_env_key,
            "vault_key": vault_key if has_vault_key else "",
            "allow_local": bool(allow_local),
            "added_at": time.time(),
        }
        updated = False
        for i, existing in enumerate(items):
            if existing.get("name") == clean_name:
                items[i] = entry
                updated = True
                break
        if not updated:
            items.append(entry)
        self._save(items)

        self.audit.record(
            "max_provider_add",
            provider=clean_name,
            provider_kind=clean_kind,
            model=clean_model,
            tier=clean_tier,
            base_url=clean_url,
            stored_in_vault=has_vault_key,
            updated=updated,
        )
        return {
            "ok": True,
            "action": "updated" if updated else "added",
            "provider": {
                "name": clean_name,
                "kind": clean_kind,
                "base_url": clean_url,
                "model": clean_model,
                "tier": clean_tier,
                "env_key": clean_env_key,
                "has_key": has_vault_key or bool(clean_env_key and os.environ.get(clean_env_key)),
            },
        }

    def list_providers(self) -> list[dict[str, Any]]:
        """Return configured dynamic providers without ever exposing secret values."""
        out: list[dict[str, Any]] = []
        for r in self._load():
            vk = str(r.get("vault_key") or "")
            ek = str(r.get("env_key") or "")
            out.append(
                {
                    "name": str(r.get("name", "")),
                    "kind": str(r.get("kind", "openai_compat")),
                    "base_url": str(r.get("base_url", "")),
                    "model": str(r.get("model", "")),
                    "tier": str(r.get("tier", "fast")),
                    "env_key": ek,
                    "has_key": bool((vk and self.vault.get(vk)) or (ek and os.environ.get(ek))),
                    "allow_local": bool(r.get("allow_local", False)),
                    "added_at": r.get("added_at"),
                }
            )
        return out

    def remove_provider(self, name: str, *, approved: bool = False) -> dict[str, Any]:
        """Remove a dynamically registered provider (Rule 10: requires owner approval)."""
        clean_name = (name or "").strip()
        if not clean_name:
            return {"ok": False, "error": "Provider name is required."}
        if not approved:
            self.audit.record("max_provider_remove_blocked", provider=clean_name, reason="approval_required")
            return {
                "ok": False,
                "status": "approval_required",
                "reason": "Removing a provider requires owner approval (Rule 10).",
            }
        items = self._load()
        kept = [r for r in items if r.get("name") != clean_name]
        if len(kept) == len(items):
            return {"ok": False, "error": f"Provider '{clean_name}' not found."}
        self._save(kept)
        self.audit.record("max_provider_remove", provider=clean_name, ok=True)
        return {"ok": True, "removed": clean_name}
