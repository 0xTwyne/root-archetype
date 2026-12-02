#!/usr/bin/env bash
set -euo pipefail

# Rebuild knowledge indexes, commit logs/notes/wiki changes, pull --rebase if a
# remote exists, and push to the knowledge repo's main branch.
#
# Safe to call mid-session and idempotent. Never falls back to root when a
# knowledge repo is declared in .archetype-manifest.json.

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(git -C "$SCRIPT_DIR" rev-parse --show-toplevel 2>/dev/null || (cd -- "$SCRIPT_DIR/../.." && pwd))"
LOCK_FILE="$ROOT_DIR/.push-logs.lock"

fail() {
  echo "push-logs: ERROR — $*" >&2
  exit 1
}

check_git_repo() {
  local dir="$1" label="$2" err=""
  if ! err="$(git -C "$dir" rev-parse --git-dir 2>&1 >/dev/null)"; then
    echo "push-logs: ERROR — cannot operate on $label ($dir)" >&2
    [[ -n "$err" ]] && printf '%s\n' "$err" | sed 's/^/  /' >&2
    exit 1
  fi
}

if [[ -f "$ROOT_DIR/scripts/hooks/lib/hook-utils.sh" ]]; then
  PROJECT_DIR="$ROOT_DIR"
  source "$ROOT_DIR/scripts/hooks/lib/hook-utils.sh" 2>/dev/null || true
  hook_resolve_log_repo "$ROOT_DIR" 2>/dev/null || true
fi

if [[ -n "${LOG_REPO_MISSING:-}" ]]; then
  fail "knowledge repo not found at $LOG_REPO_MISSING — nothing pushed. Run: bash scripts/bootstrap.sh"
fi

# Stale-safe lock (60s TTL)
if [[ -f "$LOCK_FILE" ]]; then
  LOCK_AGE=$(( $(date +%s) - $(stat -c %Y "$LOCK_FILE" 2>/dev/null || stat -f %m "$LOCK_FILE" 2>/dev/null || echo 0) ))
  if [[ $LOCK_AGE -lt 60 ]]; then
    echo "push-logs: locked (age=${LOCK_AGE}s), skipping"
    exit 0
  fi
fi
echo $$ > "$LOCK_FILE"
trap 'rm -f "$LOCK_FILE"' EXIT

if [[ -n "${LOG_REPO_DIR:-}" && "$LOG_REPO_DIR" != "$ROOT_DIR" && -d "$LOG_REPO_DIR/.git" ]]; then
  check_git_repo "$LOG_REPO_DIR" "knowledge repo"

  # Rebuild all indexes before staging
  if [[ -f "$ROOT_DIR/scripts/knowledge.py" ]]; then
    python3 "$ROOT_DIR/scripts/knowledge.py" --knowledge-dir "$LOG_REPO_DIR" index >/dev/null 2>&1 || true
  fi

  cd "$LOG_REPO_DIR"
  git add logs/ notes/ wiki/ || fail "git add failed in $LOG_REPO_DIR"

  STATUS="$(git status --porcelain -- logs/ notes/ wiki/)" \
    || fail "git status failed in $LOG_REPO_DIR"

  if [[ -n "$STATUS" ]]; then
    git commit -q -m "knowledge: update $(date -u +%Y-%m-%dT%H:%MZ)" \
      || fail "git commit failed in $LOG_REPO_DIR (check git identity)"
    if git remote get-url origin >/dev/null 2>&1; then
      GIT_TERMINAL_PROMPT=0 git pull --rebase --autostash origin main \
        || fail "pull --rebase failed on knowledge repo — resolve conflict and re-run push-logs.sh"
      GIT_TERMINAL_PROMPT=0 git push origin main \
        || fail "push to knowledge repo failed — changes are committed locally but NOT pushed"
      echo "push-logs: pushed to knowledge repo"
    else
      echo "push-logs: committed locally in knowledge repo (no origin remote configured)"
    fi
  else
    echo "push-logs: nothing to push"
  fi
  exit 0
fi

fail "no knowledge repo available at ${LOG_REPO_DIR:-unset}"
