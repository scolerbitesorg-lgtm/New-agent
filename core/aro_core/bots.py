"""Phase B: Hermes-style Bot Mode (`bots/<name>.md`) with strict per-Bot isolation,
channel/group routing, and hop-limited / loop-detected bot-to-bot handoff via Blackboard.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aro_core.config import AROConfig
from aro_core.mcp import sanitize_untrusted_result
from aro_core.multi_agent import Blackboard
from aro_core.projects import ProjectManager


def _clean_name(raw: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "-", (raw or "").strip().lower()).strip("-")
    if not slug or len(slug) > 40:
        raise ValueError(f"Invalid bot name: {raw!r}")
    return slug


@dataclass
class BotDefinition:
    name: str
    persona: str
    enabled: bool = True
    model_preset: str = ""
    toolsets: list[str] = field(default_factory=lambda: ["core", "memory", "web"])
    memory_scope: str = ""
    skills: list[str] = field(default_factory=list)
    routines: list[str] = field(default_factory=list)
    allowed_channels: list[str] = field(default_factory=list)
    allowed_groups: list[str] = field(default_factory=list)
    is_default_for: list[str] = field(default_factory=list)

    def to_markdown(self) -> str:
        meta = {
            "name": self.name,
            "enabled": self.enabled,
            "model_preset": self.model_preset,
            "toolsets": self.toolsets,
            "memory_scope": self.memory_scope or f"bot-{self.name}",
            "skills": self.skills,
            "routines": self.routines,
            "allowed_channels": self.allowed_channels,
            "allowed_groups": self.allowed_groups,
            "is_default_for": self.is_default_for,
        }
        lines = ["---"]
        for k, v in meta.items():
            lines.append(f"{k}: {json.dumps(v)}")
        lines.append("---")
        lines.append("")
        lines.append(self.persona.strip() or f"You are {self.name}, a focused ARO Bot.")
        return "\n".join(lines) + "\n"

    @classmethod
    def from_markdown(cls, path: Path) -> "BotDefinition":
        raw = path.read_text(encoding="utf-8", errors="replace")
        meta: dict[str, Any] = {}
        body = raw.strip()
        if raw.startswith("---"):
            parts = raw.split("---", 2)
            if len(parts) == 3:
                for line in parts[1].splitlines():
                    if ":" not in line:
                        continue
                    k, v = line.split(":", 1)
                    key = k.strip()
                    val = v.strip()
                    try:
                        meta[key] = json.loads(val)
                    except Exception:
                        meta[key] = val
                body = parts[2].strip()
        name = _clean_name(str(meta.get("name") or path.stem))
        return cls(
            name=name,
            persona=body or f"You are {name}.",
            enabled=bool(meta.get("enabled", True)),
            model_preset=str(meta.get("model_preset") or ""),
            toolsets=list(meta.get("toolsets") or ["core", "memory"]),
            memory_scope=str(meta.get("memory_scope") or f"bot-{name}"),
            skills=list(meta.get("skills") or []),
            routines=list(meta.get("routines") or []),
            allowed_channels=[str(x).lower() for x in (meta.get("allowed_channels") or [])],
            allowed_groups=[str(x) for x in (meta.get("allowed_groups") or [])],
            is_default_for=[str(x).lower() for x in (meta.get("is_default_for") or [])],
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "enabled": self.enabled,
            "model_preset": self.model_preset,
            "toolsets": self.toolsets,
            "memory_scope": self.memory_scope or f"bot-{self.name}",
            "skills": self.skills,
            "routines": self.routines,
            "allowed_channels": self.allowed_channels,
            "allowed_groups": self.allowed_groups,
            "is_default_for": self.is_default_for,
            "persona": self.persona,
        }


class BotManager:
    """Loads/saves `bots/<name>.md` definitions, isolates each Bot via ProjectManager,
    routes inbound channel messages, and coordinates hop-limited Blackboard handoffs.
    """

    def __init__(self, cfg: AROConfig, blackboard: Blackboard | None = None) -> None:
        self.cfg = cfg
        self.bots_dir = cfg.home / "bots"
        self.bots_dir.mkdir(parents=True, exist_ok=True)
        self.projects = ProjectManager(cfg)
        self._owns_blackboard = blackboard is None
        self.blackboard = blackboard if blackboard is not None else Blackboard(cfg.memory_dir / "blackboard.db")

    def close(self) -> None:
        if self._owns_blackboard:
            self.blackboard.close()

    def _bot_path(self, name: str) -> Path:
        return self.bots_dir / f"{_clean_name(name)}.md"

    def _ensure_project(self, bot: BotDefinition) -> str:
        slug = _clean_name(bot.memory_scope or f"bot-{bot.name}")
        if not (self.projects.root / slug / "project.json").is_file():
            self.projects.create(slug, model_preset=bot.model_preset)
        return slug

    def create(
        self,
        name: str,
        *,
        persona: str = "",
        model_preset: str = "",
        toolsets: list[str] | None = None,
        allowed_channels: list[str] | None = None,
        allowed_groups: list[str] | None = None,
        is_default_for: list[str] | None = None,
        enabled: bool = True,
    ) -> dict[str, Any]:
        slug = _clean_name(name)
        bot = BotDefinition(
            name=slug,
            persona=persona or f"You are {slug}, an isolated ARO Bot.",
            enabled=enabled,
            model_preset=model_preset,
            toolsets=list(toolsets or ["core", "memory", "web"]),
            memory_scope=f"bot-{slug}",
            allowed_channels=[c.lower() for c in (allowed_channels or [])],
            allowed_groups=list(allowed_groups or []),
            is_default_for=[c.lower() for c in (is_default_for or [])],
        )
        self._bot_path(slug).write_text(bot.to_markdown(), encoding="utf-8")
        self._ensure_project(bot)
        return {"ok": True, "bot": bot.to_dict(), "path": str(self._bot_path(slug))}

    def list_bots(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for p in sorted(self.bots_dir.glob("*.md")):
            try:
                out.append(BotDefinition.from_markdown(p).to_dict())
            except Exception:
                continue
        return out

    def get(self, name: str) -> BotDefinition | None:
        p = self._bot_path(name)
        if not p.is_file():
            return None
        return BotDefinition.from_markdown(p)

    def set_enabled(self, name: str, enabled: bool) -> dict[str, Any]:
        bot = self.get(name)
        if bot is None:
            return {"ok": False, "error": f"Bot '{name}' not found"}
        bot.enabled = enabled
        self._bot_path(bot.name).write_text(bot.to_markdown(), encoding="utf-8")
        return {"ok": True, "name": bot.name, "enabled": enabled}

    def open_memory(self, name: str):
        bot = self.get(name)
        if bot is None:
            raise FileNotFoundError(f"Bot '{name}' not found")
        slug = self._ensure_project(bot)
        return self.projects.open_memory(slug)

    def vault_key(self, name: str, key: str) -> str:
        bot = self.get(name)
        if bot is None:
            raise FileNotFoundError(f"Bot '{name}' not found")
        slug = self._ensure_project(bot)
        return self.projects.vault_key(slug, key)

    def workspace_dir(self, name: str) -> Path:
        bot = self.get(name)
        if bot is None:
            raise FileNotFoundError(f"Bot '{name}' not found")
        slug = self._ensure_project(bot)
        return self.projects.workspace_dir(slug)

    def route_inbound(
        self,
        channel: str,
        text: str,
        *,
        is_group: bool = False,
        group_id: str = "",
        reply_to_bot: str = "",
    ) -> BotDefinition | None:
        """Select enabled Bot by @mention, reply-to, or per-channel default. Group requires mention/reply/handoff."""
        ch = (channel or "").lower()
        bots = [BotDefinition.from_markdown(p) for p in sorted(self.bots_dir.glob("*.md"))]
        enabled = [b for b in bots if b.enabled]
        if not enabled:
            return None

        def _allowed(b: BotDefinition) -> bool:
            if b.allowed_channels and ch not in b.allowed_channels:
                return False
            if is_group and group_id and b.allowed_groups and group_id not in b.allowed_groups:
                return False
            return True

        # 1. Explicit reply_to_bot
        if reply_to_bot:
            target = next((b for b in enabled if b.name == reply_to_bot.lower() and _allowed(b)), None)
            if target is not None:
                return target

        # 2. Explicit @mention in message
        for m in re.finditer(r"@([a-zA-Z0-9_-]+)", text or ""):
            candidate = m.group(1).lower()
            target = next((b for b in enabled if b.name == candidate and _allowed(b)), None)
            if target is not None:
                return target

        # 3. Group messages without @mention or reply-to do NOT wake a default Bot
        if is_group:
            return None

        # 4. Direct message fallback: channel default Bot
        return next((b for b in enabled if ch in b.is_default_for and _allowed(b)), None)

    def handoff(
        self,
        *,
        goal_id: str,
        from_bot: str,
        to_bot: str,
        message: str,
        trail: list[str] | None = None,
        max_hops: int = 3,
        max_budget_calls: int = 6,
    ) -> dict[str, Any]:
        """Bot-to-bot handoff via SQLite Blackboard with hop limit, loop detection, budget, and untrusted wrapping."""
        src = _clean_name(from_bot)
        dst = _clean_name(to_bot)
        if self.get(dst) is None or not self.get(dst).enabled:  # type: ignore[union-attr]
            return {"ok": False, "error": f"Target bot '{dst}' missing or disabled"}
        chain = list(trail or [src])
        # Check ping-pong / cycle
        if dst in chain:
            return {"ok": False, "status": "loop_detected", "error": f"Bot handoff loop detected: {' -> '.join(chain)} -> {dst}"}
        # Check hop limit
        hops = len(chain)
        if hops > max_hops:
            return {"ok": False, "status": "hop_limit_reached", "error": f"Handoff hop limit ({max_hops}) exceeded"}
        # Check per-goal budget stored in Blackboard
        existing = [r for r in self.blackboard.read(goal_id=goal_id, kind="artifact") if str(r.get("key", "")).startswith("handoff-")]
        if len(existing) >= max_budget_calls:
            return {"ok": False, "status": "budget_exhausted", "error": f"Bot handoff budget ({max_budget_calls}) exhausted"}

        safe_msg = sanitize_untrusted_result(message, max_chars=4000)
        new_chain = chain + [dst]
        record = {"from": src, "to": dst, "trail": new_chain, "message": safe_msg, "ts": time.time()}
        self.blackboard.write(goal_id, "artifact", f"handoff-{len(existing)+1}", json.dumps(record), f"bot:{src}", scope=f"bot:{src}")
        return {"ok": True, "status": "handed_off", "to_bot": dst, "trail": new_chain, "wrapped_message": safe_msg}
