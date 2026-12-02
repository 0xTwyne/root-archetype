# Hooks

All runtime hooks live in `scripts/hooks/` and are wired in `.claude/settings.json`. Only load-bearing safety guards and one read-only session orientation hook ship by default — zero `PostToolUse`, `UserPromptSubmit`, `SubagentStart`, or `SessionEnd` auto-commit hooks.

## Wired Hooks (`.claude/settings.json`)

| Hook | Event | Matcher | Purpose |
|---|---|---|---|
| `session-start.sh` | `SessionStart` | — | Read-only orientation: stale-clone & missing-repo warnings, capped `facts.md` (≤40 lines), guided-init check. Never switches git branches. |
| `check_secrets_read.sh` | `PreToolUse` | `Read\|Glob\|Grep\|Bash` | Blocks reads of protected paths in `secrets/.secretpaths` (exempting tracked config, `*.env.example`/`.template`, and inline code identifiers like `grep event.key`) |
| `check_filesystem_path.sh` | `PreToolUse` | `Write\|Edit` | Blocks writes outside the project root (CWD-independent, `..`-normalized) |
| `pre-edit-guard.sh` | `PreToolUse` | `Write\|Edit` | Scans written content for secrets; blocks root `logs/`/`notes/`/`knowledge/` stubs in split mode; enforces `MAINTAINERS.json` & cross-user isolation in team mode |
| `check_destructive_git.sh` | `PreToolUse` | `Bash` | Blocks `git reset --hard`, `git clean -f`, unleased `git push --force`, `git checkout -- .`; in team mode also blocks `gh pr merge`/`ready` and direct `git push` to `main`/`master` (exempting knowledge repo) |
| `check_test_safety.sh` | `PreToolUse` | `Bash` | Blocks `pytest -n auto` and caps workers (`TEST_MAX_WORKERS`, default 16) |
| `check_clone_destination.sh` | `PreToolUse` | `Bash` | Blocks `git clone` / `git worktree add` landing outside the project |

## Shared Libraries (`scripts/hooks/lib/`)

- `hook-utils.sh` — `hook_block` (writes reason to stderr, exits `2`), `hook_emit_context` / `hook_warn <Event>` (`hookSpecificOutput` envelope — bare top-level `additionalContext` is dropped by harnesses), `hook_silent`, `hook_fail_open`, `hook_collab_mode`, `hook_load_identity`
- `log-repo.sh` — knowledge repo resolution (`hook_resolve_log_repo`, `hook_is_split_mode`, `hook_ensure_log_dirs`)
- `identity.sh` — team-mode alias canonicalization (`hook_canonical_user`, `hook_identity_owner`, `hook_identity_warning`)
- `path-forms.sh` — cross-platform path normalization (`lexical_normalize`, `path_is_within`, `collect_forms`)
- `secret-patterns.txt` — shared POSIX ERE / Python regex patterns for secrets

## Contracts & Gotchas

- **Exit-2 contract:** A `PreToolUse` hook that blocks MUST write the reason to **stderr** and exit `2`. Writing to stdout on exit `2` leaves the caller with an empty error.
- **CWD independence:** Every hook command in `.claude/settings.json` uses `"${CLAUDE_PROJECT_DIR:-.}/scripts/hooks/..."`, and every hook derives `PROJECT_DIR` from `$CLAUDE_PROJECT_DIR` or `${BASH_SOURCE[0]}` — never from relative CWD checks.
- **Timeouts are in SECONDS** (not milliseconds). Blocking guards time out fail-open, so keep them generous (`15–30s`); `validate_repo.py` and `test_spawn.sh` reject values > `120`.
- **Dry-run inspection:** Run `bash scripts/hooks/session-start.sh --argv` (or `--argv json`) to inspect resolved paths with zero side effects.
- **Engine-agnostic backstops:** Claude Code hooks do not run under Codex, Antigravity, or plain `git`. Always run `bash scripts/bootstrap.sh` so `scripts/githooks/pre-commit` enforces protected paths and staged secret scanning across every git client.
