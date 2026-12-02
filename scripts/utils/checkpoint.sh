#!/usr/bin/env bash
set -euo pipefail

# Fast deterministic mid-session checkpoint (replaces heavy /wrap-up mid-session).
# Appends a timestamped entry to <knowledge-repo>/logs/progress/<user>/YYYY-MM-DD.md,
# rebuilds indexes, and pushes the knowledge repo via push-logs.sh.
#
# Usage:
#   bash scripts/utils/checkpoint.sh "<summary of completed work>"

[[ $# -ge 1 && -n "${1:-}" ]] || {
  echo "Usage: $0 \"<summary of completed work>\"" >&2
  exit 2
}
SUMMARY="$1"

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd -- "$SCRIPT_DIR/../.." && pwd)"

PROJECT_DIR="$ROOT_DIR"
source "$ROOT_DIR/scripts/hooks/lib/hook-utils.sh"
hook_resolve_log_repo "$ROOT_DIR" || {
  echo "checkpoint: ERROR — knowledge repo missing at ${LOG_REPO_MISSING:-unknown}. Run: bash scripts/bootstrap.sh" >&2
  exit 1
}
hook_load_identity

TODAY="$(date -u +%Y-%m-%d)"
NOW_UTC="$(date -u +%H:%M)"
PROGRESS_DIR="${LOG_REPO_DIR}/logs/progress/${SESSION_USER}"
PROGRESS_FILE="${PROGRESS_DIR}/${TODAY}.md"
mkdir -p "$PROGRESS_DIR"

if [[ ! -f "$PROGRESS_FILE" ]]; then
  {
    echo "# Progress: ${TODAY}"
    echo ""
  } > "$PROGRESS_FILE"
fi

{
  echo "## Checkpoint: ${NOW_UTC} UTC"
  echo ""
  echo "- ${SUMMARY}"
  echo ""
} >> "$PROGRESS_FILE"

echo "checkpoint: appended to ${PROGRESS_FILE}"

# Push (rebuilds indexes, commits, pull-rebases if remote exists, and pushes)
bash "$ROOT_DIR/scripts/utils/push-logs.sh"
