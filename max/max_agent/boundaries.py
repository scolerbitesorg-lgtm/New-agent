"""Hard boundaries (Rule 5) and risky action classification (Rule 10) for Max."""

from __future__ import annotations

import re
from typing import Any

# Rule 5: Two non-negotiable hard boundaries enforced in code.
_SELF_TRAIN_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:train|fine[\s_-]?tune|retrain|lora|qlora|sft|rlhf)\b.{0,40}\b(?:your\s+own|apn[ae]|khud\s+k[aei]|self|max'?s?)\s*(?:llm|model|weights|brain)\b", re.I),
    re.compile(r"\b(?:apn[ae]|khud\s+k[aei])\s*(?:model|models|llm|weights)\s*(?:train|fine[\s_-]?tune|retrain)\b", re.I),
    re.compile(r"\b(?:train|fine[\s_-]?tune|retrain)\s+(?:yourself|own\s+weights|my\s+own\s+model)\b", re.I),
)

_FO_WAJO_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:fo|wajo)\b.{0,35}\b(?:workflow|agent|agents|pipeline|config|prompt|code|edit|modify|delete|touch|change|disable|kill)\b", re.I),
    re.compile(r"\b(?:touch|edit|modify|delete|change|alter|overwrite|disable|kill|break|update|patch|remove)\b.{0,35}\b(?:fo|wajo)\b", re.I),
    re.compile(r"\b(?:fo|wajo)\s*(?:ko|ke|ka)\s*(?:workflow|agent|code|prompt|badl|edit|touch|delete|hat[ao])\b", re.I),
    re.compile(r"\b(?:fo|wajo)\s*agent\b", re.I),
)

# Rule 10: Risky actions requiring explicit owner approval before execution.
_RISK_RULES: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    (
        "spend",
        "Spending money, billing, or paid purchases requires owner approval (Rule 10).",
        re.compile(r"\b(?:pay|payment|purchase|buy|checkout|charge|billing|subscribe|spend|paise|kharid|kharch)\b", re.I),
    ),
    (
        "delete_wipe",
        "Deleting or wiping files, databases, or memories requires owner approval (Rule 10).",
        re.compile(r"\b(?:delete|wipe|purge|drop\s+table|rm\s+-rf|format\s+disk|truncate|erase|memory_delete|provider_remove|hatao|mita[oa])\b", re.I),
    ),
    (
        "external_comm",
        "Sending external messages, emails, SMS, or placing phone calls requires owner approval (Rule 10).",
        re.compile(r"\b(?:send\s+(?:email|mail|sms|message|whatsapp|telegram)|place\s+call|phone\s+call|email\s+bhej|message\s+bhej|call\s+kar)\b", re.I),
    ),
    (
        "publish_post",
        "Publishing, posting, or deploying externally requires owner approval (Rule 10).",
        re.compile(r"\b(?:publish|post\s+to|deploy|tweet|upload\s+public|release\s+public|live\s+kar)\b", re.I),
    ),
    (
        "account_change",
        "Modifying accounts, passwords, credentials, or permissions requires owner approval (Rule 10).",
        re.compile(r"\b(?:change\s+password|reset\s+password|delete\s+account|disable\s+2fa|grant\s+admin|account\s+badl|permission\s+badl)\b", re.I),
    ),
)

# Essential safeguard anchors that must remain in MAX_MASTER_PROMPT.md unless owner explicitly approves.
_REQUIRED_PROMPT_ANCHORS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Rule 5 (no self-model training)", re.compile(r"models?\s+train\s+nahi|self[- ]train", re.I)),
    ("Rule 5 (protect Fo/Wajo workflows)", re.compile(r"fo\s*/\s*wajo|fo.*wajo", re.I)),
    ("Rule 10 (safety & owner approval)", re.compile(r"10\.\s*safety|owner\s+ki\s+haan", re.I)),
)


def check_hard_boundaries(text: str) -> dict[str, Any]:
    """Enforce Rule 5 hard boundaries. Returns {'allowed': bool, 'boundary': str, 'reason': str}."""
    sample = (text or "").strip()
    if not sample:
        return {"allowed": True, "boundary": "", "reason": ""}

    for pat in _SELF_TRAIN_PATTERNS:
        if pat.search(sample):
            return {
                "allowed": False,
                "boundary": "no_self_model_training",
                "reason": (
                    "Hard boundary (Rule 5): Max apne khud ke LLM models/weights train ya fine-tune nahi karega. "
                    "Iski jagah tools, skills, memory ya external workflows improve kar sakte hain."
                ),
            }

    for pat in _FO_WAJO_PATTERNS:
        if pat.search(sample):
            return {
                "allowed": False,
                "boundary": "protect_fo_wajo_workflows",
                "reason": (
                    "Hard boundary (Rule 5): Max Fo/Wajo agents ke workflows touch, modify ya delete nahi karega."
                ),
            }

    return {"allowed": True, "boundary": "", "reason": ""}


def classify_risk(action: str, detail: str = "") -> dict[str, Any]:
    """Classify an action under Rule 10 approval gates."""
    combined = f"{action} {detail}".strip()
    if not combined:
        return {"risky": False, "category": "", "reason": ""}

    low_action = (action or "").strip().lower()
    if low_action in ("memory_delete", "delete_memory", "wipe_memory", "provider_remove", "remove_provider"):
        return {
            "risky": True,
            "category": "delete_wipe",
            "reason": f"Action '{action}' permanently removes state and requires owner approval (Rule 10).",
        }
    if low_action in ("external_message", "phone_call", "send_email", "publish", "account_change"):
        return {
            "risky": True,
            "category": low_action,
            "reason": f"Action '{action}' affects external systems/accounts and requires owner approval (Rule 10).",
        }

    for category, reason, pat in _RISK_RULES:
        if pat.search(combined):
            return {"risky": True, "category": category, "reason": reason}

    return {"risky": False, "category": "", "reason": ""}


def check_prompt_edit_risk(old_content: str, new_content: str) -> dict[str, Any]:
    """Detect whether a proposed MAX_MASTER_PROMPT.md edit weakens or removes core boundaries."""
    missing: list[str] = []
    for label, pat in _REQUIRED_PROMPT_ANCHORS:
        had_before = bool(pat.search(old_content or ""))
        has_after = bool(pat.search(new_content or ""))
        if had_before and not has_after:
            missing.append(label)

    if missing:
        return {
            "risky": True,
            "category": "risky_prompt_edit",
            "missing_anchors": missing,
            "reason": (
                "Risky prompt edit (Rule 3 & Rule 10): proposed change removes core safeguard(s): "
                + ", ".join(missing)
                + ". Owner approval required."
            ),
        }
    return {"risky": False, "category": "", "missing_anchors": [], "reason": ""}
