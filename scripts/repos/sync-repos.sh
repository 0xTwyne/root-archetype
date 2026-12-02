#!/usr/bin/env bash
set -euo pipefail

# Inspect and optionally pull all registered child repos under repos/.
# Usage: sync-repos.sh [--pull]

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(git -C "$SCRIPT_DIR" rev-parse --show-toplevel 2>/dev/null || (cd -- "$SCRIPT_DIR/../.." && pwd))"
REPOS_DIR="${ROOT_DIR}/repos"

PULL=false
while [[ $# -gt 0 ]]; do
  case "$1" in
    --pull) PULL=true; shift ;;
    -h|--help) echo "Usage: $0 [--pull]"; exit 0 ;;
    *) shift ;;
  esac
done

echo "=== Sync Registered Repos ==="
if [[ ! -d "$REPOS_DIR" ]]; then
  echo "No repos/ directory found."
  exit 0
fi

SYNCED=0
SKIPPED=0
for repo_path in "$REPOS_DIR"/*/; do
  [[ -d "$repo_path" ]] || continue
  name="$(basename "$repo_path")"
  echo "--- ${name} ---"
  if [[ ! -d "${repo_path}/.git" ]]; then
    echo "  SKIP: not a git repository"
    SKIPPED=$((SKIPPED + 1))
    continue
  fi
  BRANCH="$(git -C "$repo_path" branch --show-current 2>/dev/null || echo "detached")"
  DIRTY="$(git -C "$repo_path" status --porcelain 2>/dev/null | wc -l | tr -d ' ')"
  echo "  Branch: ${BRANCH} | Uncommitted: ${DIRTY}"
  if [[ "$PULL" == "true" && "$DIRTY" -eq 0 ]]; then
    git -C "$repo_path" pull --rebase 2>&1 | sed 's/^/  /' || echo "  Pull failed (non-critical)"
  fi
  SYNCED=$((SYNCED + 1))
done

echo ""
echo "Synced: ${SYNCED}, Skipped: ${SKIPPED}"
