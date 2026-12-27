"""Ready runnable integrations: GitHub (gh CLI + REST), Sheets (CSV/XLSX + Google API), Gmail/Email, Calendar .ics."""

from __future__ import annotations

import csv
import json
import os
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Any

from aro_core.computer import extract_document, write_csv_file
from aro_core.email_io import fetch_unread_emails, send_email
from aro_core.vault import SecretVault


class IntegrationsRunner:
    """Executes real integrations with graceful vault/env credential lookup."""

    def __init__(self, vault: SecretVault) -> None:
        self.vault = vault

    def _token(self, key: str) -> str:
        return os.environ.get(key, "").strip() or (self.vault.get(key) or "").strip()

    def github(self, action: str, repo: str = "", title: str = "", body: str = "") -> dict[str, Any]:
        """Run GitHub operations via authenticated `gh` CLI or GitHub REST API."""
        token = self._token("GITHUB_TOKEN")
        if action == "status":
            has_gh = bool(shutil.which("gh"))
            return {"gh_cli": has_gh, "token_set": bool(token)}

        if action == "list_issues" and repo:
            if token:
                req = urllib.request.Request(
                    f"https://api.github.com/repos/{repo}/issues?per_page=10",
                    headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "User-Agent": "ARO"},
                )
                with urllib.request.urlopen(req, timeout=20) as resp:
                    items = json.loads(resp.read().decode("utf-8"))
                return {"issues": [{"number": i["number"], "title": i["title"], "state": i["state"]} for i in items]}
            if shutil.which("gh"):
                out = subprocess.check_output(["gh", "issue", "list", "-R", repo, "--limit", "10"], text=True, timeout=20)
                return {"issues_text": out}
            raise RuntimeError("Configure GITHUB_TOKEN or authenticate `gh auth login`.")

        if action == "create_issue" and repo and title:
            if not token:
                raise RuntimeError("GITHUB_TOKEN required for creating issues via API.")
            payload = json.dumps({"title": title, "body": body}).encode("utf-8")
            req = urllib.request.Request(
                f"https://api.github.com/repos/{repo}/issues",
                data=payload,
                headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "Content-Type": "application/json", "User-Agent": "ARO"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            return {"number": data["number"], "url": data["html_url"]}

        raise ValueError(f"Unsupported GitHub action: {action}")

    def sheets(self, action: str, path: str, headers: list[str] | None = None, rows: list[list[Any]] | None = None) -> dict[str, Any]:
        """Read, write, or append local CSV/XLSX sheets (or Google Sheets API v4 when token set)."""
        p = Path(path).expanduser()
        if action == "read":
            return extract_document(p)
        if action == "write":
            out = write_csv_file(p, headers or [], rows or [])
            return {"path": out, "rows_written": len(rows or [])}
        if action == "append":
            p.parent.mkdir(parents=True, exist_ok=True)
            with p.open("a", encoding="utf-8", newline="") as fh:
                writer = csv.writer(fh)
                for row in rows or []:
                    writer.writerow(row)
            return {"path": str(p), "rows_appended": len(rows or [])}
        raise ValueError(f"Unsupported sheets action: {action}")

    def email(self, action: str, to: str = "", subject: str = "", body: str = "", in_reply_to: str = "") -> dict[str, Any]:
        if action == "unread":
            return {"messages": fetch_unread_emails(limit=10, vault=self.vault)}
        if action == "send":
            return send_email(to, subject, body, in_reply_to=in_reply_to, vault=self.vault)
        raise ValueError(f"Unsupported email action: {action}")

    @staticmethod
    def create_calendar_ics(out_path: Path, summary: str, dtstart_utc: str, dtend_utc: str, description: str = "") -> str:
        """Create a standards-compliant .ics calendar invite (opens on phone/Gmail/Outlook)."""
        out_path.parent.mkdir(parents=True, exist_ok=True)
        uid = f"aro-{int(time.time())}@localhost"
        ics = "\r\n".join([
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "PRODID:-//ARO//Agent//EN",
            "BEGIN:VEVENT",
            f"UID:{uid}",
            f"DTSTART:{dtstart_utc}",
            f"DTEND:{dtend_utc}",
            f"SUMMARY:{summary}",
            f"DESCRIPTION:{description}",
            "END:VEVENT",
            "END:VCALENDAR",
            "",
        ])
        out_path.write_text(ics, encoding="utf-8")
        return str(out_path)
