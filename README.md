# ARO — Autonomous Resilient Operator

**ARO** is an MIT-licensed autonomous AI agent that reuses ideas and MIT code from **Hermes Agent**, **OpenClaw**, and **Agent Zero** (per-file provenance in `PROVENANCE.md`):

- **OpenClaw Hybrid Gateway (`gateway/`)**: Node.js/TypeScript HTTP + WebSocket daemon, Markdown-as-config (`SOUL.md`, `AGENTS.md`, `USER.md`, `TOOLS.md`, `MEMORY.md`), Telegram Bot/Notifier with screenshot & inline approval buttons, Heartbeat & Cron scheduler.
- **Hermes Core Powers (`core/`)**: SQLite FTS5 + Markdown persistent memory, automated `SKILL.md` creation with Tirith security scanner, 3-line post-task lessons, ShareGPT trajectory logging, and crash-safe supervision.
- **Agent Zero Execution (`core/` + `webui/`)**: OS-as-a-tool (`shell`, `code_run`, `file_*`, `git_ops`), isolated Playwright + Chromium pool (max 4 parallel profiles + queue), hierarchical subagents, MCP stdio tool bridge, and live Web UI (chat stream, terminal, browser view, model router, vault, cron).
- **Multi-Model Router**: Automatic routing, key race, & rate-limit failover across **21 provider entries / 137 model entries** in `core/aro_core/provider_catalog.py` (plus custom OpenAI-compatible endpoints & local Ollama). Provider entries are catalog data; only providers with a configured key are usable on a given host.
- **Visible task budget**: 120s for simple lanes, 300s for general lanes (`ARO_TASK_BUDGET_SIMPLE` / `ARO_TASK_BUDGET_GENERAL`), shown to the owner in `/api/status -> budgets` and stated in the agent's system prompt. There is no hidden cap, and the agent is told to say plainly when the budget runs out.
- **Rest-Time Self-Improvement**: Audits `/agent/logs` during idle periods, tests improvements in a git branch sandbox in `/agent/code`, merges only when tests pass, and supports 1-command rollback.

## Quick Start

```bash
cp .env.example .env
# ARO_GATEWAY_TOKEN is required — the gateway refuses to start without it:
#   echo "ARO_GATEWAY_TOKEN=$(openssl rand -hex 24)" >> .env
# Add at least one free API key (GEMINI_API_KEY, GROQ_API_KEY, NVIDIA_API_KEY, or OPENROUTER_API_KEY)

./aro doctor
./aro start        # Web UI + Gateway on http://127.0.0.1:18789
./aro chat         # Interactive terminal mode
./aro run "goal"   # Single autonomous task
./aro test         # Run Python + Node tests + wiring regression (scripted router — NOT model quality)
./aro bench --live # Real model quality benchmark (requires LLM key in .env)
```

## Workspace Layout (`ARO_HOME`)
Defaults to `/agent` when writable (Linux server / Docker), or `~/.aro` on Termux/non-root:
- `skills/` — Portable `SKILL.md` recipes
- `memory/` — `SOUL.md`, `AGENTS.md`, `USER.md`, `TOOLS.md`, `MEMORY.md`, `upgrades.md`, `aro.db`
- `tasks/` — Checkpoints and ShareGPT trajectories
- `vault/` — Encrypted secret store (`secrets.enc.json`)
- `logs/` — Rotating JSONL event logs
- `code/` — Git-tracked self-improvement sandbox
- `profiles/` — Isolated Playwright browser profiles
- `artifacts/` — Browser screenshots and generated files
