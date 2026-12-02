#!/usr/bin/env bash
set -euo pipefail

# Commit logs/notes/wiki changes, sync with origin/main (auto-resolving generated
# index & mode-only conflicts), push to the knowledge repo's main branch, and
# rebuild generated indexes AFTER landing on main.
#
# Resilient multi-collaborator design:
#   - Kernel flock (keyed by git common dir) with safe fallback if flock absent
#   - Safe stale .git/index.lock recovery (>120s & no live holder, PermissionError-safe)
#   - Sets core.fileMode false to prevent cross-OS mode-only merge conflicts
#   - Always retries pushing when origin/main..HEAD > 0 (never strands commits)
#   - Rebuilds INDEX.md AFTER landing on origin/main (prevents generated-index conflicts)
#   - Never falls back to root when a knowledge repo is declared in .archetype-manifest.json
#
# Usage: push-logs.sh [--no-index]

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(git -C "$SCRIPT_DIR" rev-parse --show-toplevel 2>/dev/null || (cd -- "$SCRIPT_DIR/../.." && pwd))"

NO_INDEX=0
if [[ "${1:-}" == "--no-index" ]]; then
  NO_INDEX=1
fi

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

check_no_stale_git_op() {
  local dir="$1" gd
  gd="$(git -C "$dir" rev-parse --git-dir 2>/dev/null || echo "")"
  [[ -n "$gd" ]] || return 0
  [[ "$gd" == /* ]] || gd="$dir/$gd"
  if [[ -f "$gd/MERGE_HEAD" ]]; then
    fail "unfinished merge in $dir (resolve or run 'git -C \"$dir\" merge --abort')"
  fi
  if [[ -d "$gd/rebase-merge" || -d "$gd/rebase-apply" ]]; then
    fail "unfinished rebase in $dir (resolve or run 'git -C \"$dir\" rebase --abort')"
  fi
  if [[ -f "$gd/CHERRY_PICK_HEAD" ]]; then
    fail "unfinished cherry-pick in $dir (resolve or run 'git -C \"$dir\" cherry-pick --abort')"
  fi
}

reclaim_stale_index_lock() {
  local dir="$1" idx_lock
  idx_lock="$(git -C "$dir" rev-parse --git-path index.lock 2>/dev/null || echo "")"
  [[ -n "$idx_lock" ]] || return 0
  [[ "$idx_lock" == /* ]] || idx_lock="$dir/$idx_lock"
  [[ -e "$idx_lock" ]] || return 0

  if command -v python3 >/dev/null 2>&1; then
    if python3 - "$idx_lock" <<'PY'
import os, stat, sys, time

path = os.path.abspath(sys.argv[1])
before = os.lstat(path)
if not stat.S_ISREG(before.st_mode) or time.time() - before.st_mtime < 120:
    sys.exit(1)
if os.path.isdir("/proc"):
    my_uid = os.getuid()
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        proc = f"/proc/{pid}"
        try:
            if os.stat(proc).st_uid != my_uid:
                continue
            for fd in os.listdir(f"{proc}/fd"):
                try:
                    if os.readlink(f"{proc}/fd/{fd}") == path:
                        sys.exit(1)
                except (FileNotFoundError, PermissionError, OSError):
                    pass
        except (FileNotFoundError, PermissionError, OSError):
            pass
after = os.lstat(path)
if (before.st_dev, before.st_ino, before.st_mtime_ns) != (
    after.st_dev, after.st_ino, after.st_mtime_ns
):
    sys.exit(1)
os.unlink(path)
PY
    then
      echo "push-logs: removed stale Git index.lock (>120s, unused)" >&2
    else
      fail "Git index.lock is new or held by another process ($idx_lock)"
    fi
  fi
}

acquire_lock() {
  local target_dir="$1"
  local common_dir lock_file
  common_dir="$(git -C "$target_dir" rev-parse --path-format=absolute --git-common-dir 2>/dev/null || echo "$target_dir")"
  lock_file="${TMPDIR:-/tmp}/archetype-push-logs-$(printf '%s' "$common_dir" | cksum | cut -d' ' -f1).flock"

  if command -v flock >/dev/null 2>&1; then
    exec 9>"$lock_file"
    if ! flock -w 10 9; then
      echo "push-logs: another push holds the lock ($lock_file), skipping" >&2
      exit 0
    fi
  else
    # Portable fallback (e.g. macOS without flock): 60s TTL lock file
    if [[ -f "$lock_file" ]]; then
      local age=$(( $(date +%s) - $(stat -c %Y "$lock_file" 2>/dev/null || stat -f %m "$lock_file" 2>/dev/null || echo 0) ))
      if [[ $age -lt 60 ]]; then
        echo "push-logs: locked (age=${age}s), skipping" >&2
        exit 0
      fi
    fi
    echo $$ > "$lock_file"
    trap 'rm -f "$lock_file"' EXIT
  fi
}

sync_and_push_current() {
  local i
  for i in 1 2; do
    if ! GIT_TERMINAL_PROMPT=0 git fetch origin main >/dev/null 2>&1; then
      echo "push-logs: fetch failed (attempt $i)" >&2
      [[ $i -lt 2 ]] && sleep 1
      continue
    fi

    if git show-ref --verify --quiet refs/remotes/origin/main \
       && ! git merge-base --is-ancestor origin/main HEAD 2>/dev/null; then
      if ! git merge --no-edit origin/main >/dev/null 2>&1; then
        local path resolved=1
        local -a conflicts=()
        mapfile -d '' conflicts < <(git diff --name-only --diff-filter=U -z)
        [[ ${#conflicts[@]} -gt 0 ]] || resolved=0

        for path in "${conflicts[@]}"; do
          [[ "$resolved" -eq 1 ]] || break
          case "$path" in
            logs/progress/INDEX.md|notes/INDEX.md|notes/handoffs/INDEX.md|wiki/INDEX.md|wiki/STALENESS.md)
              git checkout --theirs -- "$path" >/dev/null 2>&1 || resolved=0
              INDEX_DIRTY=1
              ;;
            *)
              local ours theirs
              ours="$(git rev-parse -q --verify ":2:$path" 2>/dev/null || true)"
              theirs="$(git rev-parse -q --verify ":3:$path" 2>/dev/null || true)"
              if [[ -n "$ours" && "$ours" == "$theirs" ]]; then
                git checkout --ours -- "$path" >/dev/null 2>&1 || resolved=0
              else
                resolved=0
              fi
              ;;
          esac
          [[ "$resolved" -eq 1 ]] && { git add -- "$path" >/dev/null 2>&1 || resolved=0; }
        done

        if [[ "$resolved" -eq 1 ]] && git commit --no-edit >/dev/null 2>&1; then
          :
        else
          git merge --abort >/dev/null 2>&1 || true
          echo "push-logs: merge conflict with origin/main; local commits preserved" >&2
          return 1
        fi
      fi
    fi

    if GIT_TERMINAL_PROMPT=0 git push origin HEAD:main >/dev/null 2>&1; then
      return 0
    fi
    echo "push-logs: push failed (attempt $i)" >&2
    [[ $i -lt 2 ]] && sleep 1
  done
  return 1
}

if [[ -f "$ROOT_DIR/scripts/hooks/lib/hook-utils.sh" ]]; then
  PROJECT_DIR="$ROOT_DIR"
  source "$ROOT_DIR/scripts/hooks/lib/hook-utils.sh" 2>/dev/null || true
  hook_resolve_log_repo "$ROOT_DIR" 2>/dev/null || true
fi

if [[ -n "${LOG_REPO_MISSING:-}" ]]; then
  fail "knowledge repo not found at $LOG_REPO_MISSING — nothing pushed. Run: bash scripts/bootstrap.sh"
fi

if [[ -n "${LOG_REPO_DIR:-}" && "$LOG_REPO_DIR" != "$ROOT_DIR" && -d "$LOG_REPO_DIR/.git" ]]; then
  check_git_repo "$LOG_REPO_DIR" "knowledge repo"
  acquire_lock "$LOG_REPO_DIR"
  reclaim_stale_index_lock "$LOG_REPO_DIR"
  check_no_stale_git_op "$LOG_REPO_DIR"

  cd "$LOG_REPO_DIR"
  git config core.fileMode false 2>/dev/null || true

  # 1. Stage and commit data changes BEFORE rebuilding indexes (prevents index merge conflicts)
  git add logs/ notes/ wiki/ || fail "git add failed in $LOG_REPO_DIR"

  INDEX_DIRTY=0
  if git diff --cached --name-only | grep -Eq '^(logs/progress/|notes/|wiki/)'; then
    INDEX_DIRTY=1
  fi

  DID_COMMIT=0
  if ! git diff --cached --quiet 2>/dev/null; then
    git commit -q -m "knowledge: update $(date -u +%Y-%m-%dT%H:%MZ)" \
      || fail "git commit failed in $LOG_REPO_DIR (check git identity)"
    DID_COMMIT=1
  fi

  HAS_REMOTE=0
  if git remote get-url origin >/dev/null 2>&1; then
    HAS_REMOTE=1
  fi

  # 2. Push whenever new commits exist OR HEAD is ahead of origin/main (retries stranded commits)
  if [[ "$HAS_REMOTE" -eq 1 ]]; then
    AHEAD="$(git rev-list --count origin/main..HEAD 2>/dev/null || echo 1)"
    if [[ "$DID_COMMIT" -eq 1 || "$AHEAD" -gt 0 ]]; then
      sync_and_push_current || fail "push to knowledge repo failed — changes are committed locally but NOT pushed"
    fi
  fi

  # 3. Rebuild indexes AFTER landing cleanly on origin/main (when data changed or index conflicted)
  if [[ "$NO_INDEX" -eq 0 && ( "$INDEX_DIRTY" -eq 1 || "$DID_COMMIT" -eq 1 ) ]]; then
    if [[ -f "$ROOT_DIR/scripts/knowledge.py" ]]; then
      python3 "$ROOT_DIR/scripts/knowledge.py" --knowledge-dir "$LOG_REPO_DIR" index >/dev/null 2>&1 || true
    elif [[ -f "$LOG_REPO_DIR/scripts/knowledge.py" ]]; then
      python3 "$LOG_REPO_DIR/scripts/knowledge.py" --knowledge-dir "$LOG_REPO_DIR" index >/dev/null 2>&1 || true
    fi
    git add logs/ notes/ wiki/ >/dev/null 2>&1 || true
    if ! git diff --cached --quiet 2>/dev/null; then
      git commit -q -m "knowledge: rebuild indexes" >/dev/null 2>&1 || true
      if [[ "$HAS_REMOTE" -eq 1 ]]; then
        sync_and_push_current || echo "push-logs: index push deferred (data changes already pushed)" >&2
      fi
    fi
  fi

  if [[ "$HAS_REMOTE" -eq 1 ]]; then
    if [[ "$DID_COMMIT" -eq 1 || "${AHEAD:-0}" -gt 0 ]]; then
      echo "push-logs: pushed to knowledge repo"
    else
      echo "push-logs: nothing to push"
    fi
  elif [[ "$DID_COMMIT" -eq 1 ]]; then
    echo "push-logs: committed locally in knowledge repo (no origin remote configured)"
  else
    echo "push-logs: nothing to push"
  fi
  exit 0
fi

# Template/single-repo mode (no separate knowledge repo configured)
echo "push-logs: no separate knowledge repo configured (template mode) — nothing to push"
exit 0
