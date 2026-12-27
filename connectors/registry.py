"""Standard connector registry (Gmail read-only default, Google Calendar, GitHub, Notion).

All OAuth tokens live exclusively in SecretVault (never hardcoded or committed in repo).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from aro_core.vault import SecretVault


@dataclass
class ConnectorSpec:
    """Metadata and vault token requirements for a standard external connector."""

    name: str
    display_name: str
    vault_token_key: str
    default_mode: str  # "read_only" | "read_write"
    scopes: list[str] = field(default_factory=list)
    docs_section: str = ""


CONNECTORS: dict[str, ConnectorSpec] = {
    "gmail": ConnectorSpec(
        name="gmail",
        display_name="Gmail",
        vault_token_key="GMAIL_OAUTH_TOKEN",
        default_mode="read_only",
        scopes=["https://www.googleapis.com/auth/gmail.readonly"],
        docs_section="gmail-setup",
    ),
    "google_calendar": ConnectorSpec(
        name="google_calendar",
        display_name="Google Calendar",
        vault_token_key="GCAL_OAUTH_TOKEN",
        default_mode="read_only",
        scopes=["https://www.googleapis.com/auth/calendar.readonly"],
        docs_section="gcal-setup",
    ),
    "github": ConnectorSpec(
        name="github",
        display_name="GitHub",
        vault_token_key="GITHUB_TOKEN",
        default_mode="read_only",
        scopes=["repo:status", "public_repo"],
        docs_section="github-setup",
    ),
    "notion": ConnectorSpec(
        name="notion",
        display_name="Notion",
        vault_token_key="NOTION_API_KEY",
        default_mode="read_only",
        scopes=["read_content"],
        docs_section="notion-setup",
    ),
}


def list_connectors_status(vault: SecretVault | None = None) -> list[dict[str, Any]]:
    """Return status of all built-in connectors without exposing token values."""
    out: list[dict[str, Any]] = []
    stored_keys = set(vault.list_keys()) if vault is not None else set()
    for spec in CONNECTORS.values():
        out.append(
            {
                "name": spec.name,
                "display_name": spec.display_name,
                "mode": spec.default_mode,
                "vault_key": spec.vault_token_key,
                "configured": spec.vault_token_key in stored_keys,
                "scopes": spec.scopes,
            }
        )
    return out
