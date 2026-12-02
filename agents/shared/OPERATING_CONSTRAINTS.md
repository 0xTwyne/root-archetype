# Operating Constraints

Shared constraints for all agent sessions in this workspace.

## Filesystem and Storage

- Write all project artifacts inside the project root or explicitly approved paths.
- Never write to system directories or sibling directories outside the root clone.
- **`tmp/`** — shared throwaway scratch (experiment output, intermediate data, scratch clones at `tmp/<repo>-<purpose>/`). Tracked directory, gitignored contents.
- **`local/`** — personal material that should persist across sessions (gitignored).
- Enforced for `Write`/`Edit` by `scripts/hooks/check_filesystem_path.sh` and for `git clone`/`git worktree add` by `scripts/hooks/check_clone_destination.sh`. Script `--output` paths in `Bash` remain the agent's responsibility.

## Git and Multi-Session Hygiene

- Multiple sessions or harnesses may share one working tree.
- Commit explicit paths with `bash scripts/utils/commit-paths.sh -m "<msg>" -- <files>` rather than `git add -A`.
- Do not run destructive git commands (`git reset --hard`, `git clean -f`, `git push --force`, `git stash` in shared repos). Guarded by `scripts/hooks/check_destructive_git.sh`.

## Credentials

Full policy: `docs/guides/secrets-policy.md`. Hard rules:

- Never read, echo, quote, log, or summarize a credential value — even one the operator just pasted. Acknowledge without the value and advise rotation.
- Never read a secret in one process and `export` it into a shell, child process, or subagent. Wrap the consuming command with the keystore instead.
- Never store Tier-1 credentials in plaintext (`.env`, `secrets/`, shell profiles).
- Record every new Tier-1/2 credential or temporary grant in `docs/rotation-register.json` in the same change. Grants must have an expiry.
- When `validate_rotation_register.py` fails, rotate or revoke — never move a date without rotating.

## Test Safety

- Never run tests with unbounded parallelism (`pytest -n auto` / `--numprocesses=auto`).
- Default worker cap: `16` (override with `TEST_MAX_WORKERS`).
- Enforced by `scripts/hooks/check_test_safety.sh`.

## Retry Policy

- Maximum 3 retries for a failing command.
- After 3 failures, stop and perform root-cause analysis before trying again.

## Dangerous Operations

Require explicit operator confirmation + rollback plan before executing:
- Recursive deletes in data or persistent storage directories
- System-level privileged changes
- Force-pushes or history rewrites on shared branches
