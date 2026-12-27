# ARO Gap Matrix — Final Honest Status

Status labels here are claimed by the build (original Termux host). On this host only
`python3 scripts/verify_audit.py` re-checks them; see `docs/AUDIT_STATUS.md` for the per-row
verdict, and treat anything not listed there as test-green as **unverified on this host**.

| Phase | Item | Status | ARO Implementation | MIT Source Reference |
|---|---|---|---|---|
| 1.1 | `session_search` with summarizer | `LOCAL_TEST_GREEN` | `core/aro_core/memory_enhanced.py` | `hermes-agent/tools/session_search_tool.py` |
| 1.2 | Semantic/hybrid memory (BM25 + optional fastembed/st + decay + consolidate) | `LOCAL_TEST_GREEN` | `core/aro_core/memory_enhanced.py` | `hermes-agent/tools/memory_tool.py` |
| 1.3 | AI-filtered memory loading (token budget, no secrets) | `LOCAL_TEST_GREEN` | `core/aro_core/memory_enhanced.py` | `hermes-agent/tools/memory_tool.py` |
| 1.4 | Memory nudges (1-3 reviewable entries) | `LOCAL_TEST_GREEN` | `core/aro_core/memory_enhanced.py` | `hermes-agent/tools/memory_tool.py` |
| 1.5 | Local editable User Model with forget | `LOCAL_TEST_GREEN` | `core/aro_core/memory_enhanced.py` | `hermes-agent/tools/memory_tool.py` |
| 1.6 | Isolated Projects (`aro project create\|use\|list`) | `LOCAL_TEST_GREEN` | `core/aro_core/projects.py`, `cli.py` | `agent-zero/helpers/` |
| 1.7 | Knowledge Base / RAG Q&A with chunk citations & injection guard | `LOCAL_TEST_GREEN` | `core/aro_core/knowledge.py` | `agent-zero/knowledge/` |
| 1.8 | Project context auto-load + pending-approval `behavior_adjustment` | `LOCAL_TEST_GREEN` | `core/aro_core/projects.py`, `tools.py`, `server.py`, `gateway/src/index.ts` | `agent-zero/agents/`, `agent-zero/prompts/` |
| 2.1 | Natural-language cron (EN/Hinglish + confirm + history) | `LOCAL_TEST_GREEN` | `core/aro_core/automation.py` | `hermes-agent/cron/scheduler.py` |
| 2.2 | Heartbeat (`HEARTBEAT.md`, default off, rate-capped) | `LOCAL_TEST_GREEN` | `core/aro_core/automation.py` | `hermes-agent/hermes_cli/run_heartbeat_acceptance.py` |
| 2.3 | Programmatic tool calling bridge (subprocess JSON-RPC, call-capped, approval-gated) | `LOCAL_TEST_GREEN` | `core/aro_core/automation.py` | `agent-zero/tools/` |
| 2.4 | Execution backends (`local`, `docker`, verified `known_hosts` `ssh`) | `LOCAL_TEST_GREEN` | `core/aro_core/tools.py`, `automation.py` | `hermes-agent/tools/` |
| 2.5 | Named Bots (`@mention`) + dispute re-run | `LOCAL_TEST_GREEN` | `core/aro_core/automation.py`, `multi_agent.py` | `hermes-agent/bots/`, `openclaw/src/agents/` |
| 3.1 | Unified cross-channel owner identity (non-owners isolated) | `LOCAL_TEST_GREEN` | `core/aro_core/channels_core.py` | `openclaw/src/channels/chat-meta.ts` |
| 3.2 | Owner-only slash commands | `LOCAL_TEST_GREEN` | `core/aro_core/channels_core.py` | `openclaw/src/channels/command-gating.ts` |
| 3.3 | Fail-closed allow-lists, webhook HMAC/Ed25519 auth, DM pairing, mention gating, rate limits | `LOCAL_TEST_GREEN` | `core/aro_core/channels_core.py`, `gateway/src/webhook_auth.ts` | `openclaw/src/channels/allowlist-match.ts` |
| 3.4 | Official Matrix (optional `matrix-nio`), Mattermost, WebChat | `PARTIAL_NEEDS_KEY_OR_BIN` | `channels_core.py` detector (no Signal/unofficial) | `openclaw/src/channels/` |
| 3.5 | Media guard (size/type) + optional STT/image-gen flags | `PARTIAL_NEEDS_KEY_OR_BIN` | `channels_core.py`, `duplex_voice.py` | `hermes-agent/tools/image_generation_tool.py` |
| 3.6 | Web UI panes (live view, takeover, timeline, models, channels, cron, vault) | `LOCAL_TEST_GREEN` | `webui/index.html`, `webui/app.js` | `agent-zero/webui/` |
| 4.1 | Set-of-Marks screenshot annotation (index -> box) | `PARTIAL_NEEDS_KEY_OR_BIN` | `core/aro_core/browser_live.py` (needs Chromium for live box shot) | `hermes-agent/tools/browser_use_shot.py` |
| 4.2 | Desktop compose profile (`--profile desktop`, loopback noVNC) | `PARTIAL_NEEDS_KEY_OR_BIN` | `docker-compose.yml` (needs Docker server) | `agent-zero/docker/` |
| 4.3 | Pluggable search (SearXNG -> DDG -> Brave/Tavily/Exa) | `LOCAL_TEST_GREEN` | `core/aro_core/search_hub.py` | `agent-zero/tools/` |
| 4.4 | Reader mode stripping boilerplate for RAG | `LOCAL_TEST_GREEN` | `core/aro_core/web_extract.py` | `hermes-agent/tools/browser_tool.py` |
| 5.1 | `aro skills install\|list` (scanner + plain perms + approval) | `LOCAL_TEST_GREEN` | `core/aro_core/ecosystem.py`, `cli.py` | `hermes-agent/tools/skill_manager_guards.py` |
| 5.2 | Skill self-improvement loop with `.bak` rollback | `LOCAL_TEST_GREEN` | `core/aro_core/plugins.py` | `hermes-agent/tools/skill_ledger.py` |
| 5.3 | `aro setup`, `aro update` (backup+rollback), `aro doctor --isolation` | `LOCAL_TEST_GREEN` | `core/aro_core/ecosystem.py`, `cli.py` | `hermes-agent/hermes_cli/`, `openclaw/src/cli/` |
| 5.4 | `aro import --from hermes\|openclaw\|agent-zero` (dry-run default) | `LOCAL_TEST_GREEN` | `core/aro_core/ecosystem.py`, `cli.py` | `hermes-agent/hermes_cli/` |
| 5.5 | `UsageTracker` (calls, tokens, 429s, key rotations) | `LOCAL_TEST_GREEN` | `core/aro_core/ecosystem.py` | `hermes-agent/hermes_logging.py` |
| A | Tool parity (+19 tools -> 92) & 14 named toolsets | `LOCAL_TEST_GREEN` | `core/aro_core/toolsets.py`, `tools_extra.py`, `docs/TOOL_PARITY.md` | `hermes-agent/tools/toolsets.py` |
| B | Bot Mode (`bots/<name>.md`, group routing, Blackboard handoffs) | `LOCAL_TEST_GREEN` | `core/aro_core/bots.py`, `server.py`, `docs/BOTS.md` | `hermes-agent/bots/` |
| C | MCP parity (hot reload, filtering, prefixing, resources/prompts, vault auth) | `LOCAL_TEST_GREEN` (OAuth `PARTIAL`) | `core/aro_core/mcp.py`, `cli.py` | `hermes-agent/tools/mcp/` |
| D | ChannelAdapter SDK + 8 official/open-protocol adapters | `PARTIAL_NEEDS_KEY_OR_BIN` | `gateway/src/channel_sdk.ts`, `channels_extra.ts`, `docs/CHANNELS.md` | `openclaw/src/channels/` |
