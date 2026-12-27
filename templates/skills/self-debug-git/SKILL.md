---
name: self-debug-git
description: Safe branch-test-merge-rollback workflow for code changes
tags: git, debug, test, self-improvement
---

1. Create a feature branch in `/agent/code` with `git_ops(action="branch", arg="fix-...")`.
2. Edit code and run automated tests via `shell` or `code_run`.
3. Only commit & merge if all tests pass; otherwise discard or rollback via `git_ops(action="rollback")`.
