# MAX — Master Prompt Changelog

## v1.0
- Initial versioned master prompt created (`max/prompts/MAX_MASTER_PROMPT.md`).
- Loaded dynamically at runtime (never hardcoded inside Python or TypeScript source).
- Enforces Rule 5 hard boundaries (no self-model training, no touching Fo/Wajo workflows) and Rule 10 owner approval gates for risky actions and risky prompt edits.
