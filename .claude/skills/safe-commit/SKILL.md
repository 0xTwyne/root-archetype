---
name: safe-commit
description: Commit explicit file paths with staged-diff secret scanning, branch awareness, and private-index isolation. Use when user says "safe commit", "safe-commit", or "commit with checks". Do NOT use for pushing knowledge-repo logs (use push-logs.sh or checkpoint.sh).
---

# Safe Commit

Create clean, secret-scanned commits that are safe even when multiple sessions share one working tree.

## Workflow

1. **Inspect exact changed files** (`git status --short`, `git diff --stat`) and confirm the target branch (`bash .claude/skills/safe-commit/scripts/check-branch.sh`).
2. **Commit explicit paths via private index** (never `git add -A` in shared checkouts):
   ```bash
   bash scripts/utils/commit-paths.sh -m "<concise message>" -- <file1> <file2>
   ```
   When `core.hooksPath` is configured (`scripts/githooks`, installed by `bash scripts/bootstrap.sh`), `git commit` automatically runs:
   - Protected-path checks against `secrets/.secretpaths`
   - Added-line secret scanning via `scripts/utils/scan-staged-secrets.sh`
3. **If `core.hooksPath` is not installed**, run the scanner manually before committing:
   ```bash
   bash scripts/utils/scan-staged-secrets.sh
   ```
4. If either check flags a secret or protected path, stop immediately, unstage the offending file, and report the pattern name without printing the secret value.

## Gotchas

- Never print, echo, or quote a detected credential value in error summaries.
- `scripts/utils/scan-staged-secrets.sh` scans **added lines only** (`+`), so commits that *remove* an accidentally committed token are permitted.
- `scripts/utils/commit-paths.sh` refuses directories and globs so unrelated changes from concurrent sessions are never swept into your commit.
- `check-branch.sh` warns (not blocks) on `main`/`master`; ask the operator before committing directly to a protected branch.
