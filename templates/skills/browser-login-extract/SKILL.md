---
name: browser-login-extract
description: Isolated browser profile login and structured data extraction with screenshot proof
tags: browser, playwright, login, scrape
---

1. Fetch credentials from `vault_get` (never hardcode or print them).
2. Open target site using `browser_open` with a dedicated `profile` name per account.
3. Fill form inputs via `browser_type` and submit; verify login state with `browser_screenshot` and `browser_extract`.
4. If selector fails: wait/reload -> alternate CSS/text selector -> coordinate click from screenshot.
5. Close or reuse the isolated profile cleanly; never share profiles across unrelated accounts.
