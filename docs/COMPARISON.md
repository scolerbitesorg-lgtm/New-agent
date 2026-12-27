# ARO vs OpenClaw — same-task comparison (20 Dec 2026)

Method: five identical tasks were run against ARO on this host (Linux, Python 3.10.12,
Node 22, real Chrome via Playwright, one OpenRouter free-tier key from the owner's vault).
OpenClaw is **not installed on this host**, so its column is "not run here" — it is not a
score. Nothing in this file claims OpenClaw failed anything.

## 1. Same tasks, ARO measured

| # | Task | ARO result on this host | Evidence |
|---|---|---|---|
| 1 | Answer a factual question | "William Shakespeare wrote the play Hamlet." (15.9s) | `./aro run "Who wrote the play Hamlet?..."` |
| 2 | Write a file, read it back | `proof.txt` = `ARO live proof 2026-12-20`, read back OK (11.1s) | `/tmp/aro-home-live/workspace/proof.txt` |
| 3 | HTTP fetch | `web_fetch https://api.github.com/zen` -> "Anything added dilutes everything else." (5.8s) | task output |
| 4 | Browser click | opened example.com, clicked "More information...", landed on IANA Example Domains (29.5s) | screenshot `/tmp/aro-home-live/artifacts/default_click_1797761649200.png` |
| 5 | Git repo + commit | repo `proofrepo`, README.md, commit `0badf3c initial proof commit` (42.1s) | `git log` in `/tmp/aro-home-live/workspace/proofrepo` |

| | ARO | OpenClaw |
|---|---|---|
| same 5 tasks | 5/5 completed, outputs above | not run on this host (not installed) |
| wiring regression bench (`aro bench --offline`) | 38/38 passed, 2 skipped (scripted router, not model quality) | n/a |
| unit/integration suite | 147 python + 14 node, all green | n/a |

Caveat that matters: ARO's answers above came from a **free-tier** OpenRouter model. Paid
models on the same key returned HTTP 402, which is why the router now prefers `:free`
models inside each provider.

## 2. Feature comparison (OpenClaw columns from the supplied table)

Status is what this host could actually check. "tested" = a test in `tests/` exercises it
and passes here; "ran" = executed live in this session.

| Feature | OpenClaw | ARO status here | Proof |
|---|---|---|---|
| agent loop | `src/agents/` | tested | `tests/test_phases_1_to_5.py`, `agent.py` |
| model providers + failover | 30+ extensions | tested + ran | `router.py`, `provider_catalog.py` (21 providers / 137 models), 402 failover observed |
| model catalog / picker | `src/model-catalog`, `model-picker` | tested | `aro models stats|validate`, `provider_catalog.py` |
| tool set | `src/agents/*tools*` | tested | 92 tools in `tools.py` + `tools_extra.py` |
| browser automation | `extensions/browser` | tested + ran | `browser.py`, `browser_backends.py` (Playwright + CDP), click task above |
| web search / fetch | `src/web-search`, `web-fetch` | tested + ran | `search_hub.py`, `web_extract.py`, task 3 above |
| channels | 100+ extensions | tested | 12 adapters in `gateway/src/channels*.ts` |
| gateway http/ws | `src/gateway` | tested | `gateway/src/index.ts`, `ws.ts`, `tests/test_gateway.mjs` |
| MCP host/client | `src/mcp` | tested + ran | `mcp.py`, `./aro mcp-serve` returns 32 tools |
| plugins | `src/plugins` | tested | `plugins.py` (staged, AST-gated, rollback) |
| memory | `src/memory` | tested | `memory.py`, `memory_enhanced.py` (SQLite FTS5) |
| sessions | `src/sessions` | tested | `memstore`-style session store in `memory.py` |
| scheduler / cron | `src/cron` | tested | `automation.py`, `gateway/src/cron.ts` |
| multi-agent / subagents | `src/agents/*` | tested | `multi_agent.py`, `crew.py`, `lanes.py` |
| context engine / compaction | `src/context-engine` | tested | `context_mgr.py` |
| skills | `src/skills` | tested | `skills.py`, 50 SKILL.md templates |
| code tools | `extensions/codex` | tested | `coding.py`, `code_guard.py`, `worktrees.py` |
| boards / decisions | `src/{boards,decisions}` | **added + tested** | `boards.py`, `aro board`, `tests/test_hooks_audit_boards.py` |
| hooks | `src/hooks` | **added + tested** | `hooks.py` wired into `ToolExecutor`, same test file |
| audit | `src/audit` | **added + tested** | `audit.py` (hash-chained JSONL), `aro audit verify` |
| secrets / vault | `src/secrets` | tested | `vault.py` (Fernet + stdlib AEAD, tamper test) |
| web UI | `ui/` | tested | `webui/`, escaped renderers, CSP |
| desktop / mobile apps | apps/ | not present | — |
| media generation (image/video/music) | `src/image-generation` etc. | not present | needs paid APIs; left out on purpose |
| media understanding / transcription | `src/media-understanding` | partial | `duplex_voice.py` STT hooks, no local model tested |
| TUI | `src/tui` | not present | `aro chat` is the REPL |
| update / wizard | `src/{update,wizard}` | tested | `ecosystem.py`, `aro setup|update|doctor` |
| usage tracking / status | `src/status` | tested | `monitor.py`, `/api/status` |
| trajectory / transcripts | `src/trajectory` | tested | ShareGPT trajectories in `memory.py` |

## 3. Where ARO is ahead (claims that a test or a live run backs)

1. **Fail-closed script sandbox**: `script_run` refuses to run at all when docker/podman/bwrap
   is missing (`tests/test_script_sandbox_failclosed.py`). A silent unsandboxed fallback is gone.
2. **Tamper-evident audit chain**: every tool call is hash-chained; editing a line is detected
   and reported with the first bad sequence number.
3. **Owner-visible budget**: 120s/300s budgets are in `/api/status` and in the agent's prompt;
   the old "never mention limits" instruction is removed.
4. **Idempotent webhook retries**: authentic duplicate WhatsApp deliveries get 200 without
   re-running the work, instead of a 401 that makes the provider retry forever.

## 4. What this does NOT show

- No OpenClaw run on the same tasks on this host, so no head-to-head score exists.
- Live model quality (`aro bench --live`) was not run here; only the offline wiring bench.
- Desktop app, mobile apps, media generation, and a TUI remain missing; they are listed, not faked.
