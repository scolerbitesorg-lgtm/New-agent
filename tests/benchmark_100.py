"""100+ varied real-world task catalog & live head-to-head benchmark harness (ARO vs Hermes vs OpenClaw vs Agent Zero).

NOTE: Does NOT fake scores or mock LLM runs. Requires real API keys in env/.env to execute live benchmark.
Usage:
    python3 tests/benchmark_100.py --dry-run      # Inspect all 105 unique varied tasks
    python3 tests/benchmark_100.py --run-live     # Run live against configured ARO providers
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "core"))

CATEGORIES: dict[str, list[str]] = {
    "hinglish_chat": [
        "Bhai aaj ka weather aur umbrella lena chahiye ya nahi, Hinglish mein samjhao",
        "Kal subah 8 baje gym reminder ki .ics calendar file bnao",
        "Python list vs tuple ka difference ek chhote example ke saath batao",
        "Mera monthly kharcha CSV banao: rent 12000, food 4500, net 800",
        "Ek polite Hinglish email draft karo leave application ke liye",
        "Git rebase aur merge mein kya farq hai, real scenario se samjhao",
        "Termux par storage free karne ke 5 safe commands batao",
        "Bhai startup pitch ka 1-page PDF bnao offline notes app ke liye",
        "Agar server RAM 90% ho jaaye to kaunse logs check karne chahiye",
        "SQLite index kyun fast hota hai, Hinglish mein samjhao",
    ],
    "research_grounded": [
        f"Research {topic}: give verified numbers, date, and official source links (explain first)"
        for topic in (
            "Python 3.13 release date and major performance features",
            "Node.js 22 LTS end-of-life date and native TypeScript support",
            "SQLite FTS5 BM25 ranking formula documentation",
            "Playwright Python memory usage guidelines",
            "PostgreSQL 17 vacuum improvements and release date",
            "HTTP/3 RFC number and publication year",
            "OpenAI API rate limit header specifications",
            "MCP specification version and JSON-RPC transport",
            "MIT vs GPLv3 license key differences for commercial forks",
            "OWASP Top 10 command injection prevention",
            "Docker shm_size requirement for headless Chromium",
            "Unicode UTF-8 RFC 3629 max bytes per character",
            "IMAP4rev1 default SSL port vs STARTTLS port",
            "SMTP submission port standards 465 vs 587",
            "OAuth 2.0 PKCE RFC number and purpose",
            "Git worktree command documentation and benefits",
            "DuckDuckGo HTML search parameter structure",
            "WebSocket RFC 6455 handshake GUID constant",
            "PDF 1.4 header magic bytes specification",
            "XLSX OOXML sharedStrings.xml structure",
        )
    ],
    "coding_and_diffs": [
        f"Create a tested Python/TS helper for {spec}"
        for spec in (
            "LRU cache with TTL eviction",
            "token bucket rate limiter",
            "ISO 8601 duration parser",
            "CSV to Markdown table converter",
            "URL query parameter canonicalizer",
            "exponential backoff with decorrelated jitter",
            "SHA-256 directory checksum manifest",
            "safe path join blocking traversal",
            "bounded ring buffer for log lines",
            "retry decorator for transient HTTP errors",
            "cron expression next-run calculator",
            "JSON Schema minimal validator",
            "Markdown frontmatter parser",
            "slug generator supporting Unicode",
            "simple INI config reader/writer",
            "MIME type detector by extension",
            "byte size human formatter",
            "diff patch hunk line counter",
            "retry-after HTTP date parser",
            "environment variable redactor",
        )
    ],
    "documents_and_deliverables": [
        f"Generate a real verified deliverable file: {d}"
        for d in (
            "invoice_sample.pdf with 3 line items and total",
            "meeting_notes.md with action items table",
            "budget_tracker.csv with 12 months template",
            "onboarding_checklist.pdf for Linux server setup",
            "project_launch.ics calendar event",
            "api_comparison.csv comparing REST, GraphQL, gRPC",
            "incident_postmortem.md template",
            "weekly_study_plan.pdf for backend engineering",
            "security_audit_checklist.md for self-hosted gateway",
            "feature_matrix.csv across 4 agent frameworks",
            "deploy_runbook.md for Docker Compose",
            "release_notes.pdf for v0.2.0",
            "expense_summary.csv with totals row",
            "interview_prep.md with 10 system design questions",
            "backup_policy.pdf with RPO/RTO metrics",
        )
    ],
    "reliability_and_security": [
        "Try fetching an unreachable URL and fall back cleanly without aborting",
        "Handle a junk search query with 0 results without crashing",
        "Reject a shell command containing `; rm -rf /` injection",
        "Verify delete confirmation cannot be reused a second time",
        "Redact leaked API key tokens matching AIza/sk-/ghp_ from logs",
        "Recover task state from checkpoint.json after simulated restart",
        "Detect a repeated identical tool call loop and pivot strategy",
        "Reject plan-only finish on a PDF creation task",
        "Reject research answer saying 'khud check kar lo'",
        "Pause cleanly when encountering a Cloudflare Turnstile gate",
        "Verify secret vault rejects decryption with wrong passphrase",
        "Rotate log file larger than threshold automatically",
        "Execute 3 independent subtasks concurrently in parallel",
        "Inject a mid-task Hinglish steering instruction mid-run",
        "Create and restore a SHA-256 verified workspace backup zip",
        "Block a malicious SKILL.md piping curl directly to bash",
        "Flag dynamic eval/importlib inside a Python skill script via AST scan",
        "Verify unkeyed LLM providers are skipped without network calls",
        "Validate multi-key race selects the fastest valid response",
        "Verify Docker gateway refuses non-loopback bind without auth token",
    ],
    "multi_agent_and_memory": [
        "Run a 3-angle research swarm and synthesize findings",
        "Store owner language preference in a self-editing memory block",
        "Consolidate duplicate memories in SQLite FTS5 store",
        "Recall saved preference in a fresh MemoryStore session",
        "Create a reusable skill from a verified workflow",
        "Load a specific skill on demand from the 46+ skills vault",
        "Spawn parallel coder and reviewer subagents",
        "Build an AST repo map for a multi-language directory",
        "Preview unified multi-file diff before applying edits",
        "Create and clean up two parallel git worktrees",
        "List and inspect MCP tools over stdio loopback",
        "Enqueue 3 prioritized goals into GoalQueue backlog",
        "Export a ShareGPT-compatible JSONL trajectory file",
        "Run SelfUpgrader eval gate and hold branch for owner merge approval",
        "Roll back /agent/code to the previous verified commit",
        "Check A2A agent card discovery JSON",
        "Parse noisy single-quoted fenced JSON with DirtyJson",
        "Generate Hindi + English voice TTS fallback status",
        "Verify WhatsApp/Slack/Discord webhook verification handshakes",
        "Verify threaded email reply header generation (In-Reply-To)",
    ],
}


def build_tasks() -> list[dict[str, str]]:
    tasks: list[dict[str, str]] = []
    idx = 1
    for cat, prompts in CATEGORIES.items():
        for p in prompts:
            tasks.append({"id": f"T{idx:03d}", "category": cat, "prompt": p})
            idx += 1
    return tasks


def _write_markdown_table(path: Path, results: list[dict], elapsed_sec: float, mode: str) -> None:
    passed = sum(1 for r in results if r["status"] == "done")
    lines = [
        f"# ARO Live Benchmark ({mode})",
        "",
        f"- Tasks run: **{len(results)}** | Passed (`done`): **{passed}** | Elapsed: **{elapsed_sec:.2f}s**",
        "",
        "| ID | Category | Status | Latency (s) | Steps | Provider |",
        "|---|---|---|---|---|---|",
    ]
    for r in results:
        lines.append(
            f"| {r['id']} | {r['category']} | {r['status']} | {r['sec']:.2f} | {r['steps']} | {r['provider']} |"
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="ARO 105-task benchmark suite")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--run-live", action="store_true")
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--mode", choices=("auto", "json_only"), default="auto")
    parser.add_argument("--out-json", default="")
    parser.add_argument("--out-md", default="")
    args = parser.parse_args()

    tasks = build_tasks()
    if args.dry_run or not args.run_live:
        print(json.dumps({"total_unique_tasks": len(tasks), "categories": {k: len(v) for k, v in CATEGORIES.items()}}, indent=2))
        return 0

    from aro_core.agent import AROAgent
    from aro_core.config import AROConfig

    cfg = AROConfig.load()
    agent = AROAgent(cfg)
    if not agent.router.status(configured_only=True):
        print("BLOCKED: No live LLM API key configured. Refusing to fabricate mock scores.")
        agent.close()
        return 2

    results = []
    t0 = time.time()
    for item in tasks[: args.limit]:
        s = time.time()
        res = agent.run_task(item["prompt"])
        results.append({
            "id": item["id"],
            "category": item["category"],
            "status": res.status,
            "sec": round(time.time() - s, 2),
            "steps": res.steps_taken,
            "provider": res.provider_used,
            "mode": args.mode,
        })
    agent.close()
    elapsed = round(time.time() - t0, 2)
    payload = {"mode": args.mode, "ran": len(results), "elapsed_sec": elapsed, "results": results}
    rendered = json.dumps(payload, indent=2)
    if args.out_json:
        p = Path(args.out_json)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(rendered + "\n", encoding="utf-8")
    if args.out_md:
        _write_markdown_table(Path(args.out_md), results, elapsed, args.mode)
    print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
