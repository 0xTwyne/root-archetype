# Security Guide

Out-of-the-box safety measures inherited by every project spawned from `root-archetype`. The threat model is an AI agent (Claude Code, Codex, Antigravity, etc.) running with broad shell access on a developer workstation — the goal is to keep accidental and adversarial misbehavior visible, bounded, and reversible across every harness.

## Defense Layers

| Layer | Mechanism | Scope |
|---|---|---|
| **Read-side secret guard** | `scripts/hooks/check_secrets_read.sh` blocks `Read`/`Glob`/`Grep`/`Bash` access to `secrets/.secretpaths` | Claude Code |
| **Write-side filesystem boundary** | `scripts/hooks/check_filesystem_path.sh` blocks `Write`/`Edit` outside project root (CWD-independent, `..`-normalized) | Claude Code |
| **Pre-edit secret & trust-boundary guard** | `scripts/hooks/pre-edit-guard.sh` scans written content for credential patterns, blocks root stub writes in split mode, and enforces `MAINTAINERS.json` + per-user isolation in team mode | Claude Code |
| **Destructive git guard** | `scripts/hooks/check_destructive_git.sh` blocks `git reset --hard`, `git clean -f`, unleased `git push --force`, `git checkout -- .` | Claude Code |
| **Clone/worktree containment** | `scripts/hooks/check_clone_destination.sh` blocks `git clone` / `git worktree add` outside project root | Claude Code |
| **Bounded test execution** | `scripts/hooks/check_test_safety.sh` blocks `pytest -n auto` and caps workers (`TEST_MAX_WORKERS`, default 16) | Claude Code |
| **Engine-agnostic git `pre-commit`** | `scripts/githooks/pre-commit` blocks protected paths and scans staged added diff lines (`scripts/utils/scan-staged-secrets.sh`) | All harnesses & humans |
| **Server-side CI backstop** | `.github/workflows/protected-paths.yml` fails pushes/PRs adding protected paths | Forge / CI |
| **Trust-boundary code ownership** | `.github/CODEOWNERS` + branch protection ("Require review from Code Owners") gates edits to `AGENTS.md`, `CLAUDE.md`, `.claude/`, `scripts/hooks/`, `scripts/githooks/`, `scripts/validate/`, `.github/`, and `secrets/.secretpaths` | Forge / CI |
| **Keystore policy & rotation clock** | `docs/guides/secrets-policy.md`, `scripts/utils/check_secret_refs.sh`, `docs/rotation-register.json`, `scripts/validate/validate_rotation_register.py` | All harnesses & CI |
| **Multi-session commit isolation** | `scripts/utils/commit-paths.sh` stages exact files via a private `GIT_INDEX_FILE` seeded from `HEAD` | All harnesses & humans |

## Why `.github/CODEOWNERS` + Branch Protection (Not a Hash Lockfile)

Client-side hash lockfiles over hook directories add recurring merge conflicts across PRs without stopping any actor who can edit both the hook and the lockfile in the same commit. Server-side **`.github/CODEOWNERS` + branch protection** enforces maintainer review on the forge itself, generalizes across `.claude/settings.json`, `AGENTS.md`, `scripts/githooks/`, and CI workflows, and requires zero lockfile regeneration.

## Operating Notes

- **Install git hooks on every clone:** `bash scripts/bootstrap.sh` sets `git config core.hooksPath scripts/githooks`. Emergency visible bypass: `ARCHETYPE_SKIP_GUARDS=1 git commit ...`.
- **Read-only session start:** `session-start.sh` inspects state without switching git branches or mutating shared repo files, so concurrent sessions do not collide. Run `bash scripts/hooks/session-start.sh --argv` to inspect resolved paths with zero side effects.
- **No per-tool-call audit logs in git:** Agent harnesses retain full local transcripts; committing per-tool JSONL to git causes unbounded repository bloat. Use `scripts/utils/agent_log.sh` for coarse task/session records in the knowledge repo when needed.
- **Out of scope (layer externally):** Kernel/OS sandboxing (containers, firejail, bubblewrap, landlock) and choice of keystore vendor (see `docs/guides/secrets-policy.md` and `docs/guides/secrets-backend-integration.md`).
