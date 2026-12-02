---
name: wrap-up
description: End-of-session wrap-up — updates progress report, active handoffs, optional wiki notes, rebuilds indexes, surveys registered repos for unpushed work, and pushes the knowledge repo. Use when the user explicitly runs /wrap-up or asks to close out a session. Do NOT use for quick mid-session checkpoints (use scripts/utils/checkpoint.sh) or ordinary commits (use safe-commit).
---

# Session Wrap-Up

Close out completed session work cleanly and push updates to the knowledge repository.

## 1. Resolve User and Verify Knowledge Repo

Each Bash call runs in a fresh shell — derive `LOG_REPO` and `USER_NAME` in any block that uses them:

```bash
LOG_REPO="$(jq -r '.log_repo_name // empty' .archetype-manifest.json | tr -d '\r')"
git -C "repos/${LOG_REPO}" rev-parse --git-dir >/dev/null 2>&1 \
  || { echo "STOP: repos/${LOG_REPO} is not cloned. Run: bash scripts/bootstrap.sh"; exit 1; }
USER_NAME="$(gh api user --jq '.login' 2>/dev/null || git config user.name 2>/dev/null || echo "${USER:-unknown}")"
USER_NAME="$(printf '%s' "$USER_NAME" | tr -cd 'a-zA-Z0-9_-')"
echo "user=${USER_NAME} knowledge=repos/${LOG_REPO}"
```

If `repos/${LOG_REPO}` is missing, **stop and tell the user to run `bash scripts/bootstrap.sh`**. Never write logs or notes to the root repo's `logs/` or `notes/` stubs.

## 2. Progress Report

Append a concise `## Wrap-up: HH:MM UTC` section to `repos/$LOG_REPO/logs/progress/$USER_NAME/YYYY-MM-DD.md` covering:
- **Done:** concrete changes, commit SHAs, verified test counts
- **Decisions:** non-obvious choices made and rationale
- **Next:** concrete remaining items (only genuine next steps or named operator decisions)

## 3. Handoff Updates

- Check `repos/$LOG_REPO/notes/$USER_NAME/handoffs/active/` for handoffs advanced this session.
- Check off completed items and note concrete evidence/SHAs.
- Move fully completed handoffs to `repos/$LOG_REPO/notes/$USER_NAME/handoffs/completed/`.

## 4. Optional Wiki Update

Skip this step unless the session uncovered reusable architecture facts, operational gotchas, or incident root causes worth preserving:
- Check `repos/$LOG_REPO/wiki/INDEX.md`; update an existing article (bumping `updated:`) or create one following `repos/$LOG_REPO/wiki/schema.md` with real `sources:` paths.
- Do **not** spend wrap-up turns refreshing unrelated stale wiki articles (use `/project-wiki refresh` when explicitly scheduled).

## 5. Survey Registered Repos Only

Survey the governance root plus child repos registered in `repos/repos.json` (never crawl unrelated repos across a user's GitHub account):

```bash
LOG_REPO="$(jq -r '.log_repo_name // empty' .archetype-manifest.json | tr -d '\r')"
for repo in . repos/*/; do
  [[ -d "$repo/.git" ]] || continue
  name="$([ "$repo" = "." ] && echo "<root>" || basename "$repo")"
  [[ "$name" == "$LOG_REPO" ]] && continue
  dirty="$(git -C "$repo" status --porcelain 2>/dev/null | head -10)"
  ahead="$(git -C "$repo" log --oneline '@{u}..HEAD' 2>/dev/null | head -10 || true)"
  if [[ -n "$dirty" || -n "$ahead" ]]; then
    echo "=== ${name} ==="
    [[ -n "$dirty" ]] && echo "  uncommitted:" && printf '%s\n' "$dirty" | sed 's/^/    /'
    [[ -n "$ahead" ]] && echo "  unpushed:" && printf '%s\n' "$ahead" | sed 's/^/    /'
  fi
done
```

Report any genuine uncommitted or unpushed work and ask the operator before committing or pushing code repos.

## 6. Rebuild Indexes and Push Knowledge Repo

```bash
bash scripts/utils/push-logs.sh
```

`push-logs.sh` runs `python3 scripts/knowledge.py index` (updating progress, notes, handoff, and wiki indexes), commits `logs/ notes/ wiki/`, pull-rebases against `origin/main` when configured, and pushes.

## Gotchas

- Never use `git add -A` in the governance root or shared child repos — use `bash scripts/utils/commit-paths.sh -m "<msg>" -- <files>`.
- For quick mid-session checkpoints during long tasks, run `bash scripts/utils/checkpoint.sh "<summary>"` instead of a full `/wrap-up`.
- Strip `\r` after `jq` reads (`tr -d '\r'`) so Windows/MSYS environments do not corrupt directory paths.
