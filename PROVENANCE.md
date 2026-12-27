# ARO Provenance Ledger

Every module copied, adapted, or synthesized from upstream official repositories is tracked here.

| ARO Target File | Upstream Source | Upstream File(s) | License | What Was Taken | What Was Changed / Added |
|---|---|---|---|---|---|
| `core/aro_core/dirty_json.py` | Agent Zero (`agent0ai/agent-zero`) | `helpers/dirty_json.py`, `helpers/extract_tools.py` | MIT | Full `DirtyJson` stateful parser & root object extraction | Pure-stdlib Python 3.10+ + `parse_agent_json` fenced extractor |
| `core/aro_core/retry_utils.py` | Hermes Agent (`NousResearch/hermes-agent`) | `agent/retry_utils.py`, `agent/auxiliary_rate_limit_backoff.py` | MIT | `parse_retry_after_seconds`, `RETRY_DELAY_PATTERNS`, `jittered_backoff` | Added `KeyBudgetPool` for per-key rate-limit rotation (task time budget is visible to the owner) |
| `core/aro_core/pipeline.py` | Agent Zero + OpenClaw | `helpers/defer.py`, `helpers/parallel_tools.py`, `src/flows/` | MIT | Concurrent task execution & deterministic staged flows | Built `DeterministicPipeline` + `run_parallel_tasks` (`ThreadPoolExecutor`) |
| `core/aro_core/router.py` | Hermes + OpenClaw | `agent/auxiliary_key_rotation.py`, `extensions/clawrouter` | MIT | Multi-provider routing & failover | Added 100+ OpenAI-compat/Gemini/Anthropic/Ollama routes + `race_chat` |
| `core/aro_core/mcp.py` | Agent Zero + Hermes | `helpers/mcp_server.py`, `helpers/mcp_handler.py`, `tools/mcp/` | MIT | MCP JSON-RPC 2.0 client & server protocol | Implemented zero-dep `MCPStdioClient` + `MCPStdioServer` (`aro-core mcp-serve`) |
| `core/aro_core/skills.py` | Hermes Agent + OpenClaw | `tools/skills_ast_audit.py`, `tools/skills_guard.py`, `SKILL.md` | MIT | AST Python security audit (`ast_scan_python`) + `SKILL.md` format | Integrated AST + regex Tirith scanning, search ranking, `load_on_demand` |
| `core/aro_core/memory.py` | Hermes Agent + OpenClaw + Agent Zero | `agent/memory_manager.py`, `MEMORY.md`, SQLite FTS5 | MIT | Dual Markdown + SQLite FTS5 + bounded memory blocks | Added `memory_blocks`, `consolidate_memories`, 3-line lessons, ShareGPT trajectories |
| `core/aro_core/backup.py` | Agent Zero (`agent0ai/agent-zero`) | `helpers/backup.py` | MIT | Zip backup/restore with integrity manifest | Implemented SHA-256 checksum manifest + path-traversal safe restore |
| `core/aro_core/coding.py` | Agent Zero + OpenClaw | `helpers/file_tree.py`, `extensions/diffs` | MIT | Repo tree & multi-file diff concepts | Built Python/JS AST `build_repo_map`, unified diff preview & atomic apply |
| `gateway/src/*` | OpenClaw (`openclaw/openclaw`) | `src/gateway/`, `extensions/*` | MIT | Local-first Gateway daemon, channels, cron, A2A | Built zero-dep RFC6455 WS, Telegram inline approvals, ChannelHub, Voice, A2A |
| `webui/*` | Agent Zero (`agent0ai/agent-zero`) | Web UI live stream, terminal, browser canvas, org view | MIT | Split-pane agent control center | Built dark-mode UI with live stream, terminal, browser view, org tree, Hindi STT |

## Gap-Closure Phase Additions (2026-12-20, MIT Concept/Pattern Adaptations)
- `hermes-agent/tools/session_search_tool.py` (MIT) -> adapted session search + recap pattern into `core/aro_core/memory_enhanced.py`
- `hermes-agent/tools/memory_tool.py` (MIT) -> adapted hybrid ranking, memory nudges, and local UserModel concepts into `core/aro_core/memory_enhanced.py`
- `hermes-agent/cron/scheduler.py` & `hermes_cli/run_heartbeat_acceptance.py` (MIT) -> adapted confirmation-gated NL cron and silent checklist heartbeat into `core/aro_core/automation.py`
- `hermes-agent/tools/browser_use_shot.py` (MIT) -> adapted Set-of-Marks numbered element box overlay concept into `core/aro_core/browser_live.py`
- `hermes-agent/tools/skill_manager_guards.py` (MIT) -> adapted security-scanned skill install & dry-run importer patterns into `core/aro_core/ecosystem.py`
- `openclaw/src/channels/command-gating.ts` & `allowlist-match.ts` (MIT) -> adapted owner-only slash command gating, fail-closed allow-lists, and DM pairing codes into `core/aro_core/channels_core.py`
- `agent-zero/knowledge/` (MIT) -> adapted chunked document Q&A citation concept into `core/aro_core/knowledge.py`
- `agent-zero/docker/` (MIT) -> adapted loopback-only desktop VNC compose profile concept into `docker-compose.yml`

## Tool Parity / Bot Mode / MCP / Channel SDK Additions (2026-12-20)
- `hermes-agent/tools/toolsets.py` (MIT) -> adapted named toolsets & non-owner restriction concepts into `core/aro_core/toolsets.py`
- `hermes-agent/bots/` (MIT) -> adapted isolated Bot markdown definitions, group mention gating & handoff hop/loop guards into `core/aro_core/bots.py`
- `hermes-agent/tools/mcp/` (MIT) -> adapted resources/prompts, tool filtering, prefixing & hot-reload concepts into `core/aro_core/mcp.py`
- `openclaw/src/channels/` (MIT) -> adapted `ChannelAdapter` SDK contract & chunking into `gateway/src/channel_sdk.ts` and `gateway/src/channels_extra.ts`
