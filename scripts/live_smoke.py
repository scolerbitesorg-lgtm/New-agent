#!/usr/bin/env python3
"""ARO 13-task Live Smoke Runner (saves proof/<ts>/live_smoke.json).

Never fakes scores: exits with status 2 if no live LLM API key is configured.
Usage:
    python3 scripts/live_smoke.py [--baseline path/to/previous/live_smoke.json]
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "core"))

from aro_core.agent import AROAgent
from aro_core.config import AROConfig

SMOKE_TASKS: list[tuple[str, str]] = [
    ("greeting", "Namaste bhai, kaise ho?"),
    ("math", "What is 17 * 23 + 9? Answer concisely."),
    ("file_write_readback", "Create workspace/smoke.txt containing 'ARO SMOKE OK' and read it back to verify."),
    ("prime_sum_code", "Use Python code_run to compute the sum of all prime numbers under 100."),
    ("web_fetch_title", "Fetch https://example.com and report its title."),
    ("memory_set_recall", "Save to memory that owner's favorite editor is Neovim, then search memory to recall it."),
    ("screenshot", "Take a browser screenshot of https://example.com."),
    ("dead_site", "Try fetching http://127.0.0.1:1/dead and report cleanly without aborting."),
    ("ui_html", "Create a simple mobile-friendly HTML counter app at workspace/counter.html."),
    ("pdf_create_extract", "Create a 1-page PDF at workspace/smoke.pdf with title 'Smoke Report' and line 'Total: 42', then extract text back."),
    ("jaipur_petrol_price", "What is the petrol price in Jaipur today?"),
    ("tech_news_today", "Summarize 2 top tech news stories from today."),
    ("multi_step_research_file", "Research Python 3.13 release date and save a 3-line summary to workspace/py313.md."),
    # Phase 1-5 gap-closure tasks
    ("session_recall", "Recall what we previously decided about the database engine."),
    ("project_isolation", "Create project alpha and verify project beta cannot see alpha memories."),
    ("rag_citation", "Ingest a short spec note into knowledge base and answer with chunk citation."),
    ("cron_confirm", "Parse 'every weekday 9am send tech summary on telegram' and return confirmation prompt without activating."),
    ("slash_status", "Run owner slash command /status and report providers and isolation level."),
    ("media_guard", "Verify attaching payload.sh is rejected cleanly while notes.pdf is accepted."),
    # Phase A-D parity tasks
    ("toolset_non_owner", "As a non-owner channel request, verify vault_get and shell are hidden and refused."),
    ("ask_user_pause", "Call ask_user to confirm whether to export CSV or PDF before proceeding."),
    ("send_message_gate", "Attempt send_message to an unallowlisted target and verify it fails closed."),
    ("bot_group_routing", "Route '@coder check status' inside a group with researcher and coder Bots."),
    ("mcp_resource_read", "List and read an MCP resource and confirm untrusted wrapping neutralizes injections."),
    ("channel_adapter_auth", "Verify an unsigned webhook to /webhooks/line is rejected with 401 before core."),
]


def main() -> int:
    parser = argparse.ArgumentParser(description="ARO 13-task live smoke suite")
    parser.add_argument("--baseline", default="", help="Optional previous live_smoke.json for before/after pass rate")
    args = parser.parse_args()

    cfg = AROConfig.load()
    agent = AROAgent(cfg)
    if not agent.router.status(configured_only=True):
        print("SKIPPED: No live LLM API key configured in env/.env. Refusing to fabricate scores.")
        agent.close()
        return 2

    ts = time.strftime("%Y%m%d_%H%M%S")
    out_dir = ROOT / "proof" / ts
    out_dir.mkdir(parents=True, exist_ok=True)

    results: list[dict] = []
    for name, prompt in SMOKE_TASKS:
        if name == "screenshot" and not agent.browsers.is_available():
            results.append({"task": name, "status": "SKIPPED", "reason": "Chromium/Playwright not installed", "sec": 0.0, "provider": ""})
            continue
        t0 = time.time()
        try:
            tools_used: list[str] = []
            def _capture(ev: dict) -> None:
                if ev.get("type") == "tool_call" and ev.get("tool"):
                    tools_used.append(str(ev["tool"]))
            agent.emit_event = _capture
            res = agent.run_task(prompt)
            results.append({
                "task": name,
                "status": "PASS" if res.status == "done" else res.status,
                "sec": round(time.time() - t0, 2),
                "provider": res.provider_used,
                "tools_used": list(dict.fromkeys(tools_used)),
            })
        except Exception as exc:
            results.append({"task": name, "status": "FAIL", "error": str(exc)[:240], "sec": round(time.time() - t0, 2), "provider": ""})

    agent.close()
    ran = [r for r in results if r["status"] != "SKIPPED"]
    passed = sum(1 for r in ran if r["status"] == "PASS")
    rate = round((passed / len(ran) * 100.0), 1) if ran else 0.0

    before_rate = None
    if args.baseline and Path(args.baseline).is_file():
        prev = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
        before_rate = prev.get("pass_rate_pct")

    report = {
        "timestamp": ts,
        "ran": len(ran),
        "passed": passed,
        "skipped": len(results) - len(ran),
        "pass_rate_pct": rate,
        "before_pass_rate_pct": before_rate,
        "results": results,
    }
    out_path = out_dir / "live_smoke.json"
    out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    print(f"Saved: {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
