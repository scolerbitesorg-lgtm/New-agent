"""Rolling context window manager: summarizes old steps while keeping goal, plan, and latest observations."""

from __future__ import annotations

import json
from typing import Any


def summarize_old_steps(
    messages: list[dict[str, Any]],
    goal: str,
    plan: list[str] | None = None,
    keep_last: int = 8,
    max_chars: int = 12000,
) -> list[dict[str, Any]]:
    """Compact conversation history when approaching window limits.

    Always preserves:
    1. System prompt
    2. Original owner goal + active plan
    3. Rolling bullet summary of compacted earlier steps
    4. Latest `keep_last` messages verbatim (clipped if individually huge)
    """
    total = sum(len(str(m.get("content", ""))) for m in messages)
    if total <= max_chars or len(messages) <= keep_last + 2:
        return messages

    system_msgs = [m for m in messages if m.get("role") == "system"][:1]
    non_sys = [m for m in messages if m.get("role") != "system"]
    if len(non_sys) <= keep_last + 1:
        return messages

    older = non_sys[:-keep_last]
    recent = non_sys[-keep_last:]

    bullets: list[str] = []
    for idx, msg in enumerate(older, 1):
        role = msg.get("role", "user")
        content = str(msg.get("content", "")).strip()
        if role == "assistant":
            try:
                obj = json.loads(content)
                tool = obj.get("tool") or obj.get("action") or "turn"
                bullets.append(f"- Step {idx}: assistant -> {tool}")
            except Exception:
                bullets.append(f"- Step {idx}: assistant -> {content[:90]}")
        else:
            first_line = content.splitlines()[0][:110] if content else ""
            bullets.append(f"- Step {idx}: obs -> {first_line}")

    plan_str = "; ".join(plan or []) or "(none)"
    summary_text = (
        f"[CONTEXT SUMMARY OF EARLIER STEPS]\n"
        f"Owner Goal: {goal}\n"
        f"Current Plan: {plan_str}\n"
        + "\n".join(bullets[-30:])
    )

    clipped_recent = [
        {
            **m,
            "content": (
                str(m.get("content", ""))[:2800] + "\n...[clipped]"
                if len(str(m.get("content", ""))) > 2800
                else str(m.get("content", ""))
            ),
        }
        for m in recent
    ]

    result = system_msgs + [{"role": "user", "content": summary_text}] + clipped_recent
    return result
