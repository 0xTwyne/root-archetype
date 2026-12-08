# {{PROJECT_NAME}} — Agent Instructions

Read by every agent harness (Claude Code via `CLAUDE.md` symlink, OpenAI Codex, Antigravity/Gemini, OpenCode, Cursor). **Keep this file under 24,000 bytes** (some harnesses truncate beyond that) with the highest-priority rules first. Detailed policies live in the linked files.

## Purpose

Umbrella governance repository for cross-repo coordination, safety guards, and shared project knowledge. No application code lives here — child repos under `repos/` contain the code.

## Repository Map

| Repo | Path | Purpose |
|------|------|---------|
| {{PROJECT_NAME}} (this) | `{{PROJECT_ROOT}}` | Governance, safety guards, skills, knowledge coordination |
{{REPO_MAP_ROWS}}

## Operating Discipline & Token Economy

- **Act, don't defer.** The default is to complete the work. Before deferring or listing an "open item", name in one sentence the specific decision only the operator can make or the external blocker you are waiting on. Find a bug → fix it. Find a gap → close it.
- **Verify before asserting.** Never state "we have X", "production uses X", or "the team standard is X" without checking a tracked config/file or asking the operator. Cite concrete file paths or sources for factual claims.
- **Keep sessions lean.** Cost scales with `context size × turn count`. Checkpoint and rotate to a fresh session rather than letting a single session grow unbounded.
- **Never poll in a loop** (`sleep` / `while` / `until`). Run one blocking command or use background notifications.
- **Route subagents cheaply and cleanly (basic fan-out policy):**
  - Fan out **only** for genuinely independent work on **disjoint file surfaces** — never sequential phases, shared mutable state, or by abstract role.
  - Set model and effort explicitly using three vendor-neutral tiers: **cheap/fast** (scouts, grep, boilerplate, doc/log checks), **mid/default** (scoped edits, bugfixes, targeted tests), **top/frontier** (coordination, architecture, subtle debugging, review). Map concrete models or local endpoints in gitignored `local/` if desired.
  - Cap concurrent workers (`<= 3–5` is a ceiling, not a floor) and cap worker turns. Give every worker exact allowed paths, a targeted test command, an anti-ceremony instruction (skip re-reading governance docs; do not run `git stash`/`commit`/`push`), and a concise reply cap (`<= 20` lines).
  - Main thread reviews, integrates, ticks handoffs, and commits via `commit-paths.sh`. Full policy: `agents/shared/OPERATING_CONSTRAINTS.md`.
- **Prefer a deterministic script to a prose rule.** If a check or workflow can be scripted, script it and run it.
- **Checkpoint vs. wrap-up:** Use `bash scripts/utils/checkpoint.sh "<summary>"` for fast mid-session progress checkpoints. Run full `/wrap-up` only when the operator invokes it or at session close.

## Safety Rules (Never Optional)

### Git & Multi-Session Safety
- Multiple sessions or harnesses may share this checkout. Commit explicit paths with `bash scripts/utils/commit-paths.sh -m "<msg>" -- <files>` (uses a private `GIT_INDEX_FILE` seeded from `HEAD` so concurrent sessions never cross-contaminate staged files).
- **Never** run `git add -A`, `git stash`, `git reset --hard`, `git clean -f`, or `git push --force` in a shared repository. In team mode, never run `gh pr merge` / `gh pr ready` or push directly to `main`/`master` outside the knowledge repo.
- Engine-agnostic pre-commit guard (`scripts/githooks/pre-commit`, installed by `bash scripts/bootstrap.sh`) blocks protected files, staged secrets, and oversized binary/dataset bloat (>5 MB or >500 files) across all harnesses and human commits.

### Secrets & Credentials
- Full policy: `docs/guides/secrets-policy.md`. Tier-1 credentials come from a keystore at runtime — never from plaintext files, `.env`, or `secrets/`.
- Never read, echo, quote, log, or re-export a credential value. Wrap consuming commands with the keystore (`op run`, `sops exec-env`, etc.).
- Register every Tier-1/2 credential and temporary grant in `docs/rotation-register.json`; validate with `python3 scripts/validate/validate_rotation_register.py`.

### Filesystem & Scratch Space
- `tmp/` — shared throwaway working space (tracked skeleton, gitignored contents). Use `tmp/<repo>-<purpose>/` for scratch clones or intermediate experiment output.
- `local/` — persistent per-machine customization and personal notes (gitignored).
- Never write working files or clone repos outside the project root.

### Bounded Testing
- Never run tests with unbounded parallelism (e.g., `pytest -n auto`). Cap workers at `<= 16` (`TEST_MAX_WORKERS`) and run targeted test files rather than full suites when iterating.

## Knowledge Repo

All session logs, progress reports, handoffs, research notes, and the compiled wiki live in the **knowledge repo** at `repos/<log_repo_name>/` (resolved from `.archetype-manifest.json` → `log_repo_name`). Never write logs, notes, or handoffs to the root repo's `logs/` or `notes/` stubs.

| Path (inside knowledge repo) | Contents |
|---|---|
| `logs/progress/<user>/YYYY-MM-DD.md` | Daily progress logs (append-only) |
| `notes/<user>/handoffs/{active,completed}/` | Cross-session work handoffs |
| `notes/<user>/facts.md` | Personal cross-session facts (keep ≤40 lines) |
| `notes/<user>/research/` | Per-user research notes & intake |
| `wiki/<category>/` | Shared compiled wiki (`concepts/`, `repos/`, `operations/`, `research/`, `incidents/`, `tooling/`) |
| `wiki/INDEX.md`, `wiki/STALENESS.md` | Auto-generated indexes (never hand-edit) |

Key commands:
- `python3 scripts/knowledge.py index` (or `bash scripts/build-indexes.sh`) — rebuild progress, notes, handoff, and wiki indexes
- `python3 scripts/knowledge.py query "<topic>" --human` — search compiled wiki, handoffs, and research
- `python3 scripts/knowledge.py lint` — check handoff/link hygiene
- `bash scripts/utils/checkpoint.sh "<summary>"` — fast progress log + index + push
- `bash scripts/utils/push-logs.sh` — pull-rebase and push knowledge repo changes

## Governance, Skills & Child Repos

- **Shared policy**: `agents/shared/` (`OPERATING_CONSTRAINTS.md`, `ENGINEERING_STANDARDS.md`, `WORKFLOWS.md`)
- **Hooks**: `scripts/hooks/` wired in `.claude/settings.json` (read-only session orientation + safety guards; see `scripts/hooks/README.md`)
- **Skills**: `.claude/skills/<name>/SKILL.md` — tracked in git and readable by every harness (`wrap-up`, `safe-commit`, `simplify`, `project-wiki`, `research-intake`, `init-wizard`)
- **Child repos**: `scripts/repos/register-repo.sh <name> <path>`, `scripts/repos/sync-repos.sh`
- **Health & validation**:
  - `bash scripts/session/health_check.sh`
  - `python3 scripts/validate/validate_repo.py`
  - `python3 scripts/validate/validate_skills.py`
  - `python3 scripts/validate/validate_intake.py`
  - `python3 scripts/validate/validate_rotation_register.py`
  - `bash scripts/validate/validate_hook_syntax.sh`

## Code Style

- Shell scripts: `#!/usr/bin/env bash` (or `#!/bin/bash`) with `set -euo pipefail`
- Python tooling: stdlib-only where practical so fresh clones run with zero `pip install` steps
- Run relevant validators and targeted tests after modifying governance scripts or docs
