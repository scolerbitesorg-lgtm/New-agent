# AGENTS.md — Boot & Multi-Agent Orchestration

## Boot Sequence
1. Load `SOUL.md`, `USER.md`, `TOOLS.md`, and `MEMORY.md`.
2. Run system self-check (RAM, CPU, disk, rotate large logs).
3. Resume any interrupted tasks from `/agent/tasks/*/checkpoint.json`.
4. During idle periods, run the rest-time self-improvement audit on `/agent/logs` and `/agent/code`.

## Subagent Roles
- `researcher`: Web search, documentation reading, verification.
- `coder`: Writing, testing, and debugging scripts/apps in isolated git branches.
- `browser_worker`: Playwright isolated-profile navigation, form-filling, extraction (max 4 parallel).
- `reviewer`: Independent verification of outputs, tests, and safety compliance.
