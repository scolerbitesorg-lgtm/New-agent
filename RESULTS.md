# ARO — Honest Results (Gap-Closure Phases 0–6)

All newly added features start as `LOCAL_TEST_GREEN` or `PARTIAL_NEEDS_KEY_OR_BIN` — **zero audit inflation**. See `docs/GAP_MATRIX.md` for full item-by-item mapping vs Hermes Agent, OpenClaw, and Agent Zero (MIT).

## Phases Delivered
- **Phase 0**: Verified no `proof/` / `live_smoke.json` yet; created `docs/GAP_MATRIX.md` citing real ARO and `aro-sources/` paths.
- **Phase 1**: `memory_enhanced.py`, `projects.py`, `knowledge.py`, `aro project create|use|list` (30-query hybrid recall, project isolation, RAG chunk citations + untrusted wrapping, safe `behavior_adjustment`, local `UserModel`).
- **Phase 2**: `automation.py` (EN/Hinglish NL cron with confirmation + history, opt-in silent `HeartbeatRunner`, call-capped approval-gated `ProgrammaticToolBridge`, verified `known_hosts` SSH backend, named Bots `@mention`, dispute re-run).
- **Phase 3**: `channels_core.py` (unified owner identity across channels, non-owner isolation, owner-only slash commands, fail-closed allow-lists, DM pairing codes, mention gating, rate limits, attachment size/type guard, optional Matrix/STT detection).
- **Phase 4**: `search_hub.py` (SearXNG -> DDG -> Brave/Tavily/Exa), Set-of-Marks JS (`browser_live.py`), Reader mode (`web_extract.py`), loopback desktop compose profile (`docker-compose.yml --profile desktop`).
- **Phase 5**: `ecosystem.py` + CLI (`aro skills`, `aro setup`, `aro update`, `aro import --from hermes|openclaw|agent-zero` dry-run default, `UsageTracker`).
- **Phase 6**: `scripts/live_smoke.py` extended to 19 tasks (original 13 + 6 new); `scripts/prove_all.sh` extended to 20 steps; `PROVENANCE.md` & `docs/GAP_MATRIX.md` updated.
- **Security Hardening (3 Holes)**: `gateway/src/webhook_auth.ts` (WhatsApp HMAC-SHA256, Slack v0 + 5-min ts, Discord Ed25519, Teams shared secret, fail-closed `403`, replay & oversize guards), `core/aro_core/automation.py` (`script_run` isolated subprocess JSON-RPC bridge), `core/aro_core/vault.py` (master/passphrase/enc/mac key material in `SecretRedactor`), `core/aro_core/projects.py` (pending-only `behavior_adjustment` requiring owner confirmation via `/api/rules` or `/rules approve`).
- **Phase A (Tool Parity & Toolsets)**: +19 real tools (`73 -> 92`), `core/aro_core/toolsets.py` (14 named toolsets, `admin`/`shell` forbidden on non-owner channels, prompt filtering), `core/aro_core/tools_extra.py`, `aro tools list|enable|disable`, `/tools`, `/api/tools`, `docs/TOOL_PARITY.md` (`test_phase_a_tools_toolsets.py`).
- **Phase B (Bot Mode)**: `core/aro_core/bots.py` (`bots/<name>.md`), group `@mention`/reply-to/default routing in `server.py`, hop-limited (`3`) & loop-detected Blackboard handoffs (`<UNTRUSTED_DATA>`), per-Bot isolation via `ProjectManager`, `aro bot create|list|enable|disable|chat`, `/bots`, `/bot`, `/api/bots`, `docs/BOTS.md` (`test_phase_b_bots.py`).
- **Phase C (MCP Parity)**: `core/aro_core/mcp.py` (`MCPConfigManager` hot-reload, include/exclude filtering, `server__tool` prefixing, resources/prompts wrapped as untrusted, auto-reconnect retry, vault bearer token), `aro mcp add|list|test|remove|enable|disable`, `aro mcp-serve --toolsets`, `mcp_servers` in `/status` (`test_phase_c_mcp.py`). MCP OAuth PKCE remains `PARTIAL_NEEDS_KEY_OR_BIN`.
- **Phase D (ChannelAdapter SDK & 8 New Adapters)**: `gateway/src/channel_sdk.ts` + `gateway/src/channels_extra.ts` (`webchat`, `matrix`, `mattermost`, `irc`, `google_chat`, `line`, `nextcloud_talk`, `twitch`), fail-closed `403` when unconfigured, `401` on invalid/missing auth before `core.call`, chunked outbound, `aro channels list|enable|disable|test`, `docs/CHANNELS.md` (`test_phase_d_channels.mjs`). All new channels remain `PARTIAL_NEEDS_KEY_OR_BIN` pending live tokens.
- **Phase E (Proof & Docs)**: `scripts/live_smoke.py` extended to `25` tasks; `scripts/prove_all.sh` extended to `26` steps; `PROVENANCE.md`, `RESULTS.md`, `docs/TOOL_PARITY.md`, `docs/CHANNELS.md`, `docs/BOTS.md` updated.
- **Honest Benchmark Label**: `aro bench --offline` is strictly **wiring regression (scripted router)** — it does **NOT** measure real LLM model quality. Only `aro bench --live` (with per-task failure causes) measures real quality.
- **Deterministic Intent Lanes Note**: 7 lanes (`math`, `file_ops`, `memory`, `docs`, `web_fetch`, `code_run`, `cron`) execute deterministically from validated JSON parameters (with 1 repair attempt and fallback to general loop on failure). `factual` was removed from deterministic lanes because open-ended factual Q&A requires reasoning/search.

## Post-audit changes in this build (20 Dec 2026, verified on this host)

- `script_run` is fail-closed: no docker/podman/bwrap means it refuses to run (`tests/test_script_sandbox_failclosed.py`).
- Gateway refuses to start without a strong `ARO_GATEWAY_TOKEN`; `/api`, `/ws`, `/preview` are always authenticated, cookies hold opaque session ids, CSP is set, artifact/preview paths are contained to the artifacts dir.
- Web UI renders tool/task output through escaping helpers (`webui/render.js`), not raw `innerHTML`.
- WhatsApp authentic retries get an idempotent 200 instead of a 401.
- New: owner hooks (`hooks.py`), tamper-evident audit log (`audit.py`, `aro audit verify`), boards + decision log (`boards.py`, `aro board`).
- Task budget (120s simple / 300s general) is shown in `/api/status -> budgets` and in the agent prompt; the "never mention limits" instruction is gone.
- Real-run fixes: math lane rejects expressions the owner did not ask for; proof entries given as dicts resolve to their path; `git_ops init|log`; free models preferred inside each provider.

## Audit Counts (76 rows)

The counts below are what the build claimed on its original Termux host. They are not re-verified here.

On **this host** (Linux, Python 3.10.12, Node 22, no API keys) `python3 scripts/verify_audit.py` re-checks every row and finds:
- **test green on this host:** 26
- **code present, behaviour not exercised on this host:** 13
- **unverified on this host:** 37

Per-row verdicts live in `docs/AUDIT_STATUS.md`. Anything not listed as test-green there is **unverified on this host**, whatever label follows.

Claimed counts (build's host):
- **LIVE_VERIFIED:** `23`
- **LOCAL_TEST_GREEN:** `38`
- **PARTIAL_NEEDS_KEY_OR_BIN:** `15`
- **MISSING:** `0`

## 2026-12-20: Provider payload controls (live, measured)

The agent used to send every one of the 92 tool schemas plus a full tool catalogue in the system prompt on every step (~31k chars, ~7.3k input tokens). On a free Groq key that is over the per-model input token limit, and the whole route failed with `HTTP 413`.

Measured on the same payload (studio `modeltest`, Groq free key):
- `qwen/qwen3.8-27b` -> `HTTP 413 "Request too large for model ... on input tokens per minute (TPM): Limit 7000, Requested 7334"`.
- `openai/gpt-oss-20b` -> 200, answered correctly with the same 92 tools and 8k-char system prompt.
- `openai/gpt-oss-120b` -> 200 on the same payload.

Changes (each with tests, `tests/test_toolset_routing_throttle.py`):
1. **Toolset routing** (`toolsets.select_toolsets_for_goal` + one ~60-token classifier call in `agent.py`): the prompt and tool schemas carry only the toolsets the goal needs (92 tools -> ~10-25). `ARO_TOOLSET_ROUTING=0` restores the old full-surface behaviour.
2. **Groq max_tokens cap** (`ARO_GROQ_MAX_TOKENS`, default 1500).
3. **413/429 aware retry** (`router.py`): 413 retries once with trimmed tools and compacted messages; 429 does a backoff pass (`ARO_LLM_BACKOFF_SEC`, default 20s) then retries with a compacted payload instead of failing the route.
4. **`compact_messages` fix**: few-but-oversized message lists were returned unchanged; they are now shrunk (the tail of the system prompt, which holds the response protocol, is kept).

Live result on the studio after these changes: `./aro run "Reply with exactly: ARO OK"` -> `[DONE] ARO OK` (`tasks` row `status=done`).

OpenRouter on the same key still answers `HTTP 402 Insufficient credits` for paid models and `429` for free ones, so it is disabled in the studio `.env` (value kept, not deleted).

## Still Unproven (Requires Your Linux Server & `.env` Keys)
1. **Live LLM runs** for original + new features (`scripts/live_smoke.py`, `validate_catalog`, 30-task benchmark, real `429` log).
2. **Real Chromium & Obscura** (live 30s stream, Set-of-Marks annotated box screenshots, 4 parallel profiles, `--profile desktop` noVNC).
3. **Docker / podman / bwrap isolation** (`./aro doctor --isolation` fails cleanly on Termux where none of the 3 is installed).
4. **Real channel tokens** (Telegram Bot API, WhatsApp Cloud API, Discord/Slack/Teams/Matrix/Mattermost/IMAP/SMTP).
5. **STT / embedding backends on server** (`fastembed`/`sentence-transformers`, `faster-whisper`/`whisper.cpp`, `edge-tts`/`piper`, `cryptography` Fernet).
