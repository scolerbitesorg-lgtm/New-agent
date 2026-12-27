# ARO 76-Feature Honest Audit Matrix (Phases 1–6 Hardening)

**Zero-inflation policy:**
- **LIVE_VERIFIED**: Claimed as verified live against real OS/network/HTTP/git/filesystem/PDF runtime on the original Termux host (not this host).
- **LOCAL_TEST_GREEN**: Implementation complete and verified by local automated tests (uses local stub/mock only where external API key or binary is absent).
- **PARTIAL_NEEDS_KEY_OR_BIN**: Code/API implemented, **NOT marked DONE** because required external binary (`chromium`, `Xvfb`, `espeak-ng`, `ollama`, `docker`) or live API key/bot token is absent on this host.

## Honest Summary (76 rows)

These labels are **as claimed by the build that wrote this matrix** (the original Termux host). They are not re-verified here.

Re-verified on **this host** (Linux, Python 3.10.12, Node 22, no API keys, no live channel tokens) by `python3 scripts/verify_audit.py`:

- **test green on this host:** 26
- **code present, behaviour not exercised on this host:** 13
- **unverified on this host:** 37

Per-row verdicts: `docs/AUDIT_STATUS.md`. A row marked `LIVE_VERIFIED` below is **unverified on this host** unless that file says otherwise.

Claimed counts (build's host):
- **LIVE_VERIFIED:** 23
- **LOCAL_TEST_GREEN:** 38
- **PARTIAL_NEEDS_KEY_OR_BIN:** 15
- **MISSING:** 0
- **SUM CHECK:** `23 + 38 + 15 + 0 = 76`

---

## A. Core (10)
| # | Feature | Status | Proof / Gap |
|---|---|---|---|
| 1 | Agent loop (no 40-step limit, LoopDetector, context mgr, native tools) | LOCAL_TEST_GREEN | 46-step + 65-step context summarization (`context_mgr.py`) + `agent.py` builds tool schemas from `TOOL_DESCRIPTIONS` & passes `tools=` to `router.chat()`/`race_chat()` (`ARO_TOOL_MODE=native|json|auto`, default `auto`) verified with fake router (`test_phases_1_to_5.py`) + LoopDetector + OwnerStop + critic rejection cap; live LLM pending keys |
| 2 | Code-as-action (`code_run` + Plugin system) | LIVE_VERIFIED | `code_run` python/node/bash argv execution (`shell=False`, scrubbed env, node/js/ts gated); Phase 3 `plugins.py` staging + AST guard + git versioning + rollback + auto-disable (`test_phase3_plugins.py`) |
| 3 | Planner (dynamic multi-step) | LOCAL_TEST_GREEN | Dynamic plan + re-planning (`test_p0_core.py`) |
| 4 | Checkpoint / resume | LOCAL_TEST_GREEN | `checkpoint.json` persisted per step + `resume_interrupted_tasks` verified (`test_phases_1_to_5.py`); `systemd/aro.service` ready |
| 5 | Plan-act-verify | LOCAL_TEST_GREEN | Tool verification + `test_router_agent.py` |
| 6 | Critic / self-verification gate | LOCAL_TEST_GREEN | Rejects plan-only finish & ungrounded research (`test_p0_core.py`) |
| 7 | Sub-agents parallel | LOCAL_TEST_GREEN | `ThreadPoolExecutor` parallel execution (`test_p0_core.py`) |
| 8 | Deterministic pipeline | LIVE_VERIFIED | `DeterministicPipeline` + `run_parallel_tasks` timing verified |
| 9 | Goals / proactive loop | LOCAL_TEST_GREEN | `GoalQueue` + `CronScheduler` (`test_p0_core.py`, `test_gateway.mjs`) |
| 10 | Sessionless context + steering + no stale bleed | LOCAL_TEST_GREEN | `SteeringQueue` + `/api/steer` + `test_no_stale_answer_bleeds_across_tasks` |

## B. Memory (7)
| # | Feature | Status | Proof / Gap |
|---|---|---|---|
| 11 | Persistent memory (SQLite FTS5) | LIVE_VERIFIED | Real SQLite FTS5 index & query verified |
| 12 | Self-editing memory blocks | LIVE_VERIFIED | Real `memory_blocks` table read/write verified |
| 13 | Extraction / consolidation | LIVE_VERIFIED | Real deduplication verified (`test_p1_p2_tools_memory.py`) |
| 14 | Cross-session recall | LIVE_VERIFIED | Verified across fresh `MemoryStore` instances + 20-query recall test (`test_phases_1_to_5.py`) |
| 15 | Experience -> skill creation | LOCAL_TEST_GREEN | Auto `save_skill` + 3-line lessons |
| 16 | Skill library load-on-demand (cached + auto-retire) | LIVE_VERIFIED | 46 safe MIT skills imported; cold `207.90ms` -> warm `9.85ms` (`21.1x` speedup); usage stats & auto-retire `<35%` after 3+ runs (`test_phases_1_to_5.py`) |
| 17 | Self-train with eval gate | LOCAL_TEST_GREEN | `run_eval_gate` + ShareGPT trajectory export |

## C. Tools (8)
| # | Feature | Status | Proof / Gap |
|---|---|---|---|
| 18 | MCP client (stdio + Streamable HTTP/SSE + security) | LIVE_VERIFIED | Real stdio loopback verified; Phase B adds `MCPHttpClient`, `MCPHub` (scrubbed env, allow-list, write approval, untrusted injection guard, redacted audit log) (`test_phase_b_mcp_connectors.py`) |
| 19 | MCP server (stdio + loopback HTTP Bearer auth) | LIVE_VERIFIED | Real JSON-RPC 2.0 `tools/list` + `tools/call` verified; Phase B adds `MCPHttpServer` (127.0.0.1 + mandatory Bearer token, 401 on unauthorized) (`test_phase_b_mcp_connectors.py`) |
| 20 | Ready integrations + Connectors registry | LOCAL_TEST_GREEN | CSV/XLSX/.ics live verified; Phase B `connectors/registry.py` (Gmail/GCal/GitHub/Notion read-only default, vault-only tokens) + Hinglish docs |
| 21 | Agent CLI tools | LIVE_VERIFIED | `./aro` + `aro_core.cli doctor` verified |
| 22 | Task backlog | LOCAL_TEST_GREEN | `GoalQueue` + `backlog_add/list` |
| 23 | Quota routing | LOCAL_TEST_GREEN | `KeyBudgetPool` rotation & hidden budgets |
| 24 | Parallel git worktrees | LIVE_VERIFIED | Real `git worktree add/list/remove` verified |
| 25 | Shell / file / git | LIVE_VERIFIED | Real argv `shell=False` + file + git ops verified |

## D. Models (6) — Honest Source Verification
| # | Feature | Status | Proof / Gap |
|---|---|---|---|
| 26 | Verified multi-provider catalog (21 providers / 137 models + custom) | LOCAL_TEST_GREEN | Cross-checked verbatim against Hermes/OpenClaw/Agent Zero MIT sources; live 1-token validator script `validate_catalog.py` ready (pending `.env` keys) |
| 27 | Automatic fallback | LOCAL_TEST_GREEN | Mocked HTTP 429 cooldown failover verified |
| 28 | Per-key budget internal (hidden) | LOCAL_TEST_GREEN | `status()` exposes zero keys/limits |
| 29 | Local model (Ollama/llama.cpp/vLLM) | PARTIAL_NEEDS_KEY_OR_BIN | Code ready; `ollama`/`llama-server` not installed on Termux |
| 30 | Per-task model switch | LOCAL_TEST_GREEN | `model_override` + `fast`/`heavy` tiers |
| 31 | Multi-key race (first valid answer wins) | LOCAL_TEST_GREEN | `race_chat` verified (`test_p0_core.py`) |

## E. Browser (7)
| # | Feature | Status | Proof / Gap |
|---|---|---|---|
| 32 | DOM snapshot action (indexed `[1],[2]`) | LOCAL_TEST_GREEN | HTML parser verified (`test_p3_to_p8.py`) |
| 33 | Act / observe / extract + BrowserBackends & pacing | PARTIAL_NEEDS_KEY_OR_BIN | `browser_backends.py` (`PlaywrightBackend`, loopback-only `CDPBackend`/Obscura, `install_obscura.sh` checksum fail-closed, monotonic `HumanPacing`, fallback ledger) (`test_phase_c_browser_backends.py`); live binaries pending server |
| 34 | Page to markdown (live fetch!) | LIVE_VERIFIED | Live Wikipedia fetch -> `10,352 bytes` Markdown in `2.73s` |
| 35 | Free search (DDG + Wikipedia full-text fallback!) | LIVE_VERIFIED | Live search returned **6 results with date+URL+snippet in `1.23s`**; junk search returned **`0` results** |
| 36 | Multi-tab parallel browser | PARTIAL_NEEDS_KEY_OR_BIN | Code ready; Chromium not installed on Termux |
| 37 | Live browser link + tap markers + timeline + Takeover | PARTIAL_NEEDS_KEY_OR_BIN | `browser_live.py` CDP/fallback JPEG WS stream + pulsing marker JS (vault-masked) + timeline + Takeover UI wired in `webui/` & `/api/browser/takeover` (`test_phase2_browser_live.py`); live Chromium stream pending server |
| 38 | Captcha pause -> owner tap -> resume | LOCAL_TEST_GREEN | `detect_captcha` pauses without bypass (`test_p3_to_p8.py`) |

## F. Computer (3)
| # | Feature | Status | Proof / Gap |
|---|---|---|---|
| 39 | Screenshot-vision-click | PARTIAL_NEEDS_KEY_OR_BIN | Coordinate click ready; needs live display/Chromium |
| 40 | Linux desktop (Xvfb/noVNC/Docker) | PARTIAL_NEEDS_KEY_OR_BIN | `Dockerfile` + capability probe ready; no Xvfb/Docker on Termux |
| 41 | Documents / PDF / sheets | LIVE_VERIFIED | Pure-stdlib CSV, XLSX, PDF 1.4 write+read, AND **`/FlateDecode` zlib-compressed PDF reading** verified live (`test_live_protocols.py`) |

## G. Coding (6)
| # | Feature | Status | Proof / Gap |
|---|---|---|---|
| 42 | Repo map + License-checked Repo Ingestion | LIVE_VERIFIED | Real Python AST + JS/TS symbol map verified; Phase 4 `repo_ingest.py` (MIT/Apache/BSD ok, GPL/no-license refused, `PROVENANCE.md`, FTS5 repo card, staged capability extraction) (`test_phase4_repo_ingest.py`) |
| 43 | Auto commit / PR helper | LOCAL_TEST_GREEN | `git_ops` ready |
| 44 | Sandboxed execution (`code_run` allow-list + `script_run` subprocess JSON-RPC + Docker throwaway) | LOCAL_TEST_GREEN | `code_guard.py` strict allow-list speed bump; `script_run` runs in isolated subprocess (`docker`/`podman`/`bwrap`/`python3 -I` scrubbed env, NDJSON RPC, zero parent refs, `test_security_3_holes.py`); Docker throwaway `--network none --read-only` ready for server (`test_docker_sandbox.py` skips on Termux) |
| 45 | Multi-file edit diff review | LIVE_VERIFIED | Unified diff preview + atomic apply + `.bak` backups |
| 46 | Plan / Act modes | LOCAL_TEST_GREEN | Diff preview before apply + Critic gate |
| 47 | Checkpoints rollback | LIVE_VERIFIED | Real `git reset --hard HEAD~1` rollback verified |

## H. Channels & UI (9)
| # | Feature | Status | Proof / Gap |
|---|---|---|---|
| 48 | Telegram (official Bot API + live-view link + inline approvals + voice) | PARTIAL_NEEDS_KEY_OR_BIN | Phase E1 complete (`telegram.ts`: live-view URL token guard, inline `Approve`/`Deny` round-trip, owner chat allow-list, voice `file_id` hook; `test_phase_e.mjs`); live `TELEGRAM_BOT_TOKEN` pending |
| 49 | WhatsApp (official Cloud API + HMAC-SHA256 webhook auth + allow-list) | PARTIAL_NEEDS_KEY_OR_BIN | Phase E2 + `webhook_auth.ts` (`X-Hub-Signature-256` HMAC-SHA256, fail-closed `403` when unset, replay/oversize guards; `test_webhook_auth.mjs`, `test_phase_e.mjs`); live Meta token pending |
| 50 | Discord (Ed25519 webhook auth + Bot REST) | PARTIAL_NEEDS_KEY_OR_BIN | `webhook_auth.ts` Ed25519 verification + fail-closed `403` when unset (`test_webhook_auth.mjs`); live reply needs `DISCORD_BOT_TOKEN`/`DISCORD_PUBLIC_KEY` |
| 51 | Slack (v0 signing-secret webhook auth + `chat.postMessage`) | PARTIAL_NEEDS_KEY_OR_BIN | `webhook_auth.ts` v0 HMAC + 5-min timestamp + replay guard (`test_webhook_auth.mjs`); live reply needs `SLACK_BOT_TOKEN`/`SLACK_SIGNING_SECRET` |
| 52 | iMessage (BlueBubbles bridge) | PARTIAL_NEEDS_KEY_OR_BIN | Needs macOS / BlueBubbles server |
| 53 | MS Teams (shared-secret `/webhooks/teams`) | PARTIAL_NEEDS_KEY_OR_BIN | `webhook_auth.ts` requires `TEAMS_SHARED_SECRET` (fail-closed `403` when unset, `test_webhook_auth.mjs`); live reply needs Teams webhook |
| 54 | Email (real IMAP + SMTP) | PARTIAL_NEEDS_KEY_OR_BIN | SMTP wire protocol + `In-Reply-To`/`References` threading **verified live on local TCP socket** (`test_live_protocols.py`); live IMAP/SMTP needs account creds in `.env` |
| 55 | Web panel + mobile `/preview/<file>` | LIVE_VERIFIED | Live HTTP 200 on `/`, `/preview/demo_note.md`, `/api/status` |
| 56 | Voice TTS/STT + Duplex barge-in (Hindi `hi-IN`) | PARTIAL_NEEDS_KEY_OR_BIN | **Hindi TTS LIVE_VERIFIED** (`espeak-ng 1.52.0`, `188,958` bytes WAV in `241.8ms`, auto-upgrades to `edge-tts`/`piper`); Phase E3 `duplex_voice.py` (PCM energy VAD + barge-in + Hinglish; `test_phase_e_voice.py`); STT needs Whisper/browser SpeechRecognition |

## I. Multi-Agent (5)
| # | Feature | Status | Proof / Gap |
|---|---|---|---|
| 57 | Orchestrator + workers (DAG + Blackboard + roles) | LOCAL_TEST_GREEN | Phase D `multi_agent.py` (SQLite `Blackboard` surviving `kill -9`, editable `agents/*.md` roles, per-role tool allow-lists, Reviewer gate, hidden `GoalBudget`) (`test_phase_d_multi_agent.py`) |
| 58 | Role crew | LOCAL_TEST_GREEN | `RoleCrew` specialist roles |
| 59 | Research swarm | LOCAL_TEST_GREEN | Parallel multi-angle research workers |
| 60 | Agent-to-agent (A2A) | LIVE_VERIFIED | `/.well-known/agent.json` + `/a2a` endpoint verified |
| 61 | Org view in Web UI | LOCAL_TEST_GREEN | Indented parent->child tree rendered in `webui/app.js` |

## J. Reliability & Safety (15)
| # | Feature | Status | Proof / Gap |
|---|---|---|---|
| 62 | One-command install / launcher + server runbook | LOCAL_TEST_GREEN | `./aro`, `install.sh`, non-root hardened `Dockerfile` + `docker-compose.yml`, `scripts/server_setup.sh`, `scripts/prove_all.sh`, `RUN_ON_SERVER.md` |
| 63 | Sandbox permission gates (`SAFE_READONLY_BINS`) | LOCAL_TEST_GREEN | Blocks/gates non-read-only shell commands |
| 64 | Audit log (redacted JSONL) | LOCAL_TEST_GREEN | `aro-events.jsonl` + SQLite `failure_log` |
| 65 | Backup / restore (SHA-256 manifest) | LIVE_VERIFIED | Real zip backup + corruption test + restore verified |
| 66 | No-abort Persistence Engine (`StrategyLedger`, L1–L6) | LOCAL_TEST_GREEN | `strategy.py` prevents duplicate failing approaches, classifies 10 error classes, escalates L1->L6, hard-stops captcha/auth, tracks zero-progress rounds, persists across `kill -9` (`test_phase1_persistence.py`) |
| 67 | Self-modify / Self-heal branch + eval gate + watchdog | LOCAL_TEST_GREEN | `SelfUpgrader` + Phase 5 `self_heal.py` (failure diagnosis, branch patch with unified diff for Web UI, eval gate + replay, selective `HealthWatchdog`, opt-in idle loop) (`test_phase5_self_heal.py`) |
| 68 | Owner approval before merge | LOCAL_TEST_GREEN | `require_owner_approval=True` holds branch |
| 69 | Secret redaction + Vault v2 (Fernet `InvalidToken` fix + key-material redaction + migrations) | LOCAL_TEST_GREEN | `vault.py` catches `cryptography.fernet.InvalidToken` -> `ValueError`, supports `ARO_VAULT_BACKEND=fernet|stdlib`, registers passphrase/master/enc/mac key material (raw/hex/base64/repr) into `SecretRedactor` (`test_security_3_holes.py`); `fernet` skipped without `cryptography` |
| 70 | Single-use delete approval | LOCAL_TEST_GREEN | `OneTimeApprovalStore` second consume returns `False` |
| 71 | Deliverable creation + preview link first | LOCAL_TEST_GREEN | Critic gate + live `/preview/<file>` HTTP 200 |
| 72 | Health monitor (RAM/Disk/CPU/log rotate) | LIVE_VERIFIED | Real `/proc/meminfo` & `shutil.disk_usage` + rotation verified |
| 73 | Auto-restart & crash resume + rate limiting | LOCAL_TEST_GREEN | `CoreClient` exponential backoff + checkpoint resume (`test_phases_1_to_5.py`) + `systemd/aro.service` + Gateway `/api/task` (20/min) & `/api/approval` (15/min) `429` rate limit (`test_gateway.mjs`) |
| 74 | Rate-limit silent backoff & rotation | LOCAL_TEST_GREEN | Hermes `retry_utils.py` + `KeyBudgetPool` |
| 75 | Skill security scanner (regex + AST) | LIVE_VERIFIED | Rejected 4 real upstream `curl | sh` skills + AST scan verified |
| 76 | Live head-to-head benchmark vs Hermes/OpenClaw/Agent Zero | PARTIAL_NEEDS_KEY_OR_BIN | `aro bench --offline` is **wiring regression (scripted router)** only (`NOT` model quality); `aro bench --live` (per-task failure causes) is the only quality metric, blocked on LLM API keys + Linux server runtime |
