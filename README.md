# {{PROJECT_NAME}} — Root Governance Repository

A lean, project-agnostic archetype for creating governed multi-repo workspaces where AI agents (Claude Code, OpenAI Codex, Antigravity/Gemini, OpenCode, Cursor) share safety guards, skills, and a dedicated knowledge repository. No application code lives here — child repos under `repos/` hold the code.

## How It Works

1. **Clone this archetype** and run `./init-project.sh <project-name>` (interactive prompt asks **team vs. solo** mode — defaults to `team` — or pass `--team` / `--solo`)
2. **A knowledge repo is created automatically** at `repos/<name>-knowledge/` for progress logs, handoffs, research notes, and compiled wiki articles
3. **Register child repos** under `repos/` with `scripts/repos/register-repo.sh`
4. **Every harness reads one instruction file:** `AGENTS.md` (with `CLAUDE.md -> AGENTS.md` symlink), capped under 24 KB so no harness truncates it

## Prerequisites

- `bash`, `git`, `python3` (stdlib only — zero `pip install` required), `jq`
- Optional: [GitHub CLI](https://cli.github.com/) (`gh` ≥ 2.55) for creating remotes and querying PRs

## Quick Start

```bash
# In-place init (asks team vs. solo when run interactively; defaults to team)
git clone https://github.com/0xTwyne/root-archetype.git my-project && cd my-project
./init-project.sh my-project

# Explicit solo or team mode + child repos + guided wizard
./init-project.sh my-project --team --repos "api:/path/to/api,web:/path/to/web"
./init-project.sh my-project --solo --guided

# Copy mode (scaffold into a separate directory)
./init-project.sh my-project --copy-to /path/to/target

# Custom knowledge repo location (default: repos/<name>-knowledge)
./init-project.sh my-project --knowledge-repo /path/to/custom-knowledge

# Register more child repos later
scripts/repos/register-repo.sh my-lib /path/to/my-lib --purpose "shared library"
```

### Team vs. Solo Mode

| Mode | What You Get | Best For |
|---|---|---|
| **`--team`** *(default)* | Full safety guards, knowledge repo, wiki/handoff tooling, keystore policy, multi-session `commit-paths.sh`, **plus** `MAINTAINERS.json` trust-boundary enforcement (global + per-repo), `identities.json` alias canonicalization, and per-user log/note write isolation. | Multi-collaborator teams (or projects that may add collaborators) |
| **`--solo`** | Lean production setup: full safety guards, knowledge repo, wiki/handoff tooling, keystore policy, and `commit-paths.sh`, without `MAINTAINERS.json` lockouts or `identities.json` alias nagging. | Solo developer or single-owner multi-session workspaces |

Solo projects use the same `notes/<user>/` and `logs/progress/<user>/` layout in the knowledge repo, so upgrading to team mode later requires zero directory migration.

## Repository Structure

```text
├── AGENTS.md                 # Single multi-harness instructions (≤24 KB cap)
├── CLAUDE.md -> AGENTS.md    # Symlink for Claude Code auto-loading
├── MAINTAINERS.json          # Team mode only: global + per-repo maintainers
├── init-project.sh           # Scaffolds a new governed root (solo or team)
├── .claude/                  # Tracked in git: settings.json + 6 skills/
├── .github/
│   ├── CODEOWNERS            # Server-side review gate for hooks, validators, policy
│   └── workflows/            # CI: protected-paths backstop + spawn-integrity test
├── .devcontainer/            # Clean, project-agnostic dev container
├── agents/shared/            # Concise shared constraints, standards, workflows
├── docs/
│   ├── guides/               # Security & keystore-first secrets guides
│   └── rotation-register.json # Credential & temporary-grant inventory
├── scripts/
│   ├── bootstrap.sh          # One-shot clone setup (child repos + git hooks)
│   ├── build-indexes.sh      # Rebuilds all knowledge repo indexes
│   ├── knowledge.py          # Stdlib CLI: index, query, lint, sources
│   ├── githooks/pre-commit   # Engine-agnostic protected-path + secret-diff gate
│   ├── hooks/                # 7 lightweight Claude Code hooks + tests/
│   ├── repos/                # register-repo.sh, sync-repos.sh
│   ├── session/              # health_check.sh
│   ├── utils/                # commit-paths, checkpoint, push-logs, secret refs, logging
│   └── validate/             # validate_repo, validate_skills, validate_rotation_register, test_spawn
├── templates/                # Seed files for knowledge repos & handoffs
├── repos/<name>-knowledge/   # Dedicated knowledge repo (progress, handoffs, wiki, research)
├── secrets/                  # Protected path config (.secretpaths; contents gitignored)
├── local/                    # Machine-local customization (gitignored)
└── tmp/                      # Shared throwaway scratch (gitignored contents)
```

## Security & Safety Out of the Box

Full reference: [`docs/guides/security.md`](docs/guides/security.md) and [`docs/guides/secrets-policy.md`](docs/guides/secrets-policy.md).

### Runtime Hooks (`.claude/settings.json` — 7 hooks, zero hot-path bloat)

| Hook | Event | Purpose |
|---|---|---|
| `session-start.sh` | `SessionStart` | Read-only orientation: stale-clone & missing-repo warnings, capped `facts.md` (≤40 lines), guided-init check. Never switches git branches. |
| `check_secrets_read.sh` | `PreToolUse` (`Read\|Glob\|Grep\|Bash`) | Blocks agent reads of protected paths in `secrets/.secretpaths` (exempting safe `*.env.example`/`.template` files) |
| `check_filesystem_path.sh` | `PreToolUse` (`Write\|Edit`) | Blocks writes outside the project root (CWD-independent, `..`-normalized) |
| `pre-edit-guard.sh` | `PreToolUse` (`Write\|Edit`) | Scans written content for secrets; blocks root `logs/`/`notes/`/`knowledge/` writes in split mode; enforces `MAINTAINERS.json` & per-user isolation in team mode |
| `check_destructive_git.sh` | `PreToolUse` (`Bash`) | Blocks `git reset --hard`, `git clean -f`, unleased `git push --force`, `git checkout -- .`; in team mode also blocks `gh pr merge`/`ready` and direct push to `main`/`master` (outside knowledge repo) |
| `check_test_safety.sh` | `PreToolUse` (`Bash`) | Caps `pytest -n` parallelism (`TEST_MAX_WORKERS`, default 16) |
| `check_clone_destination.sh` | `PreToolUse` (`Bash`) | Blocks `git clone` / `git worktree add` landing outside the project |

### Engine-Agnostic Enforcement (Claude Code, Codex, Antigravity, Humans)

- **Git `pre-commit`** (`scripts/githooks/pre-commit`, installed by `scripts/bootstrap.sh`): blocks protected paths, scans staged added lines for credential patterns (`scripts/utils/scan-staged-secrets.sh`), and blocks oversized binary/dataset bloat (>5 MB blobs or >500 staged files). Spawned knowledge repos also get a lightweight bloat + secret `pre-commit` guard.
- **CI backstops**: `.github/workflows/protected-paths.yml` blocks protected files server-side; `.github/CODEOWNERS` + branch protection gates edits to hooks, validators, workflows, and `AGENTS.md`.
- **Keystore & rotation register**: `docs/guides/secrets-policy.md`, `scripts/utils/check_secret_refs.sh`, `docs/rotation-register.json`, and `scripts/validate/validate_rotation_register.py`.
- **Multi-session commit helper**: `scripts/utils/commit-paths.sh -m "<msg>" -- <files>` commits exact paths through a private `GIT_INDEX_FILE` so concurrent sessions never clobber each other's index.
- **Optional multi-tier clearance guide**: for organizations that need separate partner / internal / restricted knowledge repos, see [`docs/guides/multi-tier-knowledge.md`](docs/guides/multi-tier-knowledge.md) (opt-in; single knowledge repo remains the default).

## Knowledge Repo & Skills

Every initialized project gets `repos/<project>-knowledge/` — a separate git repo with no branch protection so progress logs, handoffs, research notes, and compiled wiki pages push cleanly without polluting root repo history:

```bash
python3 scripts/knowledge.py index                 # Rebuild progress, notes, handoff & wiki indexes
python3 scripts/knowledge.py query "<topic>" --human  # Search compiled wiki, handoffs & research
python3 scripts/knowledge.py lint                  # Check handoff status, orphans & broken links
bash scripts/utils/checkpoint.sh "<summary>"       # Fast mid-session progress log + index + push
bash scripts/utils/push-logs.sh                    # Pull-rebase and push knowledge repo
```

Tracked skills under `.claude/skills/<name>/SKILL.md` (usable by all engines):

| Skill | Purpose |
|---|---|
| `wrap-up` | Explicit end-of-session progress, handoff, index, and registered-repo survey |
| `safe-commit` | Secret-scanned, branch-aware explicit-path commits |
| `simplify` | Review recently changed code for clarity and unnecessary complexity |
| `project-wiki` | Query, lint, compile, create, and refresh compiled wiki articles |
| `research-intake` | Ingest high-signal external sources tied to concrete project questions |
| `init-wizard` | Interactive post-init walkthrough (triggered by `--guided` / `.needs-init`) |

## Validation

```bash
bash scripts/session/health_check.sh
python3 scripts/validate/validate_repo.py
python3 scripts/validate/validate_skills.py
python3 scripts/validate/validate_rotation_register.py
bash scripts/validate/validate_hook_syntax.sh
bash scripts/validate/test_spawn.sh
```

## License

MIT
