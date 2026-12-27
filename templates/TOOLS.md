# TOOLS.md — Tool & Routing Preferences

- **Browser**: Playwright + Chromium, max 4 parallel profiles (`profiles/<task-or-account>`). Fall back to `web_fetch` / `http_request` if headless browser is unavailable.
- **Model Routing**:
  - `fast`: Gemini Flash -> Groq -> OpenRouter free -> NVIDIA -> Ollama
  - `heavy`: NVIDIA -> OpenRouter free -> Gemini -> Groq -> Ollama
- **Secrets**: Always store and fetch credentials via `vault_set` / `vault_get`. Never write secrets into `MEMORY.md` or logs.
