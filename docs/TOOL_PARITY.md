# ARO Tool Parity Matrix (vs Hermes Agent, OpenClaw, Agent Zero — all MIT)

**Total real ARO tools in `TOOL_DESCRIPTIONS`:** `73` (before Phase A) → **`92`** (after Phase A2, zero rename padding).
Every tool belongs to one of 14 named toolsets (`core`, `files`, `shell`, `web`, `browser`, `vision`, `media`, `memory`, `automation`, `messaging`, `coding`, `mcp`, `admin`, `bots`) defined in `core/aro_core/toolsets.py`.

## Upstream Tool Mapping

| Upstream Source | Upstream Tool | ARO Equivalent | Status | Notes / File Reference |
|---|---|---|---|---|
| Hermes (`tools/web_tools.py`) | `web_search` | `web_search` | exists | `core/aro_core/search_hub.py` -> `tools.py` |
| Hermes (`tools/web_tools.py`) | `web_extract` | `web_fetch` + `web_extract_batch` | exists (new batch) | `tools_extra.py` SSRF-checked batch (max 5), untrusted wrapped |
| Hermes (`tools/terminal_tool.py`) | `terminal` | `shell` | exists | `shell=False` argv + read-only path jail |
| Hermes (`tools/process_manage_tool.py`) | `process_manage` | `process_start`, `process_poll`, `process_kill`, `process_list` | added (Phase A2) | `tools_extra.py` capped (`4`), scrubbed env, cwd jail |
| Hermes (`tools/code_execution_tool.py`) | `execute_code` | `code_run`, `script_run` | exists | `script_run` runs in isolated subprocess JSON-RPC |
| Hermes (`tools/file_tools_paths.py`) | `read_file` / `write_file` / `patch` / `search_files` | `file_read`, `file_write`, `file_edit`, `file_list`, `multi_edit_preview`, `multi_edit_apply` | exists | workspace-jailed |
| Hermes (`tools/vision_tools.py`) + A0 (`tools/vision_load.py`) | `vision_analyze`, `vision_load` | `vision_analyze` | added (Phase A2) | jailed path / public https URL; `PARTIAL_NEEDS_KEY_OR_BIN` without vision key |
| Hermes (`tools/image_generation_tool.py`) | `image_generate` | `image_generate` | added (Phase A2) | off by default (`ARO_IMAGE_GEN_ENABLED=1`) |
| Hermes (`tools/tts_tool.py`) | `text_to_speech` | `text_to_speech` | added (Phase A2) | local `espeak-ng` first (`hi` Hinglish) |
| OpenClaw (`extensions/deepgram`) | STT audio transcription | `transcribe_audio` | added (Phase A2) | local `whisper-cli`/`faster-whisper` first, clean skip |
| Hermes (`tools/clarify_tool.py`) | `clarify` | `ask_user` | added (Phase A2) | pauses task `needs_input` with checkpoint |
| Hermes (`tools/todo_tool.py`) | `todo_list` | `todo_manage` | added (Phase A2) | persisted in `tasks/todo.json` |
| Hermes (`tools/discord_tool.py`) / OpenClaw channels | outbound messaging | `send_message`, `notify_owner`, `email_action` | added (Phase A2) | allow-list fail-closed, rate cap, first-use approval per target |
| Hermes (`tools/browser_tool.py`, `browser_cdp_tool.py`) | `browser_exec`/`cdp`/`dialog` | `browser_open/click/type/scroll/extract/screenshot/dom_snapshot/open_tabs/close` + `browser_back/forward/press_key/console_logs/get_images/annotated_screenshot` | added (Phase A2) | 6 browser tools added; live Chromium pending server |
| Hermes (`tools/memory_tool.py`) | `memory` | `memory_search/save/block_set/block_get/consolidate`, `user_model_view/forget`, `memory_nudge_review` | exists | SQLite FTS5 + hybrid BM25 |
| Hermes (`tools/session_search_tool.py`) | `session_search` | `session_search` | exists | FTS5 + recap |
| Hermes (`tools/skills_tool.py`, `skill_manager_tool.py`) | `skills_list`/`skill_view`/`skill_manage` | `skill_search`, `skill_load`, `skill_save`, `vault_skill_search` | exists | AST + regex security scan |
| Hermes (`tools/delegate_task_tool.py`) + A0 (`call_subordinate.py`, `parallel.py`) | `delegate_task`, `call_subordinate`, `parallel` | `spawn_subagent`, `spawn_subagents_parallel` | exists | bounded depth, parallel threads |
| Hermes (`tools/cronjob_tools.py`) | `cronjob_manage` | `cron_create/list/pause/delete`, `heartbeat_status` | exists | EN/Hinglish NL cron with confirmation |
| Agent Zero (`tools/document_query.py`) | `document_query` | `doc_extract`, `kb_ingest`, `kb_query` | exists | cited untrusted chunks |
| OpenClaw (`extensions/clawrouter`) | multi-model consensus | `consensus_query` | added (Phase A2) | needs >=2 model keys for live run |
| Hermes (`tools/video_generation_tool.py`, `x_search`) | `video_generate`, `x_search` | — | not applicable | paid/xAI-only or heavy media out of scope |
| Hermes (`desktop_ui`, `setup_beat`, `kanban_*`) | GUI panes, onboarding beats, kanban | — | not applicable | desktop-app-specific; ARO uses Web UI + `GoalQueue` |
| Hermes (`computer_use_tool.py`) | `computer_use` | `desktop_status` | partial | Xvfb/noVNC compose profile; no local display on Termux |
| OpenClaw (`canvas`, `device-pair`, macOS/iOS/Android nodes) | nodes/camera/screen-record | — | not applicable | explicitly excluded ("DO NOT BUILD") |

## Summary Counts
- **Upstream tool families surveyed:** `25` (Hermes `39` `*_tool(s).py` files, Agent Zero `10` tools, OpenClaw extensions/channels)
- **ARO tools before Phase A:** `73`
- **New ARO tools added in Phase A2:** `19` (`vision_analyze`, `image_generate`, `text_to_speech`, `transcribe_audio`, `send_message`, `ask_user`, `todo_manage`, `process_start`, `process_poll`, `process_kill`, `process_list`, `browser_back`, `browser_forward`, `browser_press_key`, `browser_console_logs`, `browser_get_images`, `browser_annotated_screenshot`, `web_extract_batch`, `consensus_query`)
- **Total ARO tools after Phase A:** `92` (Phase C adds MCP resource/prompt tools if needed)
- **Toolsets enforced:** `14` (`admin` and `shell` strictly forbidden on non-owner channels)
- **Agent-loop tested:** verified via `tests/test_phase_a_tools_toolsets.py` + `tests/test_wired_entrypoints.py` + `tests/test_security_3_holes.py`
