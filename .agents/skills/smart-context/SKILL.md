---
name: smart-context
description: Enforces low-token code exploration using ast-grep, ripgrep, and targeted git diffs. Always use when exploring files, refactoring, or reviewing changes.
---

# Smart Context & Low-Token Rules

## 1. Code Exploration (AST & Search)
- Do NOT read entire files over 200 lines on first inspection.
- Use `ast-grep` (e.g., `sg -p 'def $FUNC($$$):' -l py`) or `rg --files-with-matches` to locate definitions first.
- Read only the specific line range needed.
- **Safety Fallback:** If a test fails twice on the same file, read the full file to ensure no context is missed.

## 2. Git & Diff Slicing
- For code reviews, commit messages, or checking recent changes, ALWAYS use `git diff --staged` or `git diff HEAD~1 --stat` instead of full `git log`.
- When changing a function signature, run `rg "<function_name>"` across the repo first to catch all callers.

## 3. Terminal Output Protection
- Prefer `rtk` prefix for supported commands (`rtk git status`, `rtk pytest`, `rtk cargo test`) when available.
