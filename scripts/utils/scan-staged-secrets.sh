#!/usr/bin/env bash
set -euo pipefail

# Scan staged git diff (added lines only) for credential patterns using the
# shared pattern file at scripts/hooks/lib/secret-patterns.txt.
#
# Exit 0 = clean, Exit 1 = secrets found or git/config error (fails closed).

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(env -u GIT_DIR -u GIT_WORK_TREE git -C "$SCRIPT_DIR" rev-parse --show-toplevel 2>/dev/null || (cd -- "$SCRIPT_DIR/../.." && pwd))"
PATTERNS_FILE="$REPO_ROOT/scripts/hooks/lib/secret-patterns.txt"

if [[ ! -f "$PATTERNS_FILE" ]]; then
  echo "scan-staged-secrets: ERROR — pattern file missing at $PATTERNS_FILE (failing closed)" >&2
  exit 1
fi

# Capture staged diff of added lines only (-U0 excludes unchanged context, so
# commits that REMOVE a leaked token are allowed).
if ! STAGED_DIFF="$(git diff --cached -U0 --no-color)"; then
  echo "scan-staged-secrets: ERROR — git diff --cached failed" >&2
  exit 1
fi

ADDED_LINES="$(printf '%s\n' "$STAGED_DIFF" | grep -E '^\+[^+]' || true)"
if [[ -z "$ADDED_LINES" ]]; then
  exit 0
fi

FOUND=0
while IFS=$'\t' read -r label regex _replacement; do
  [[ -z "$label" || "$label" == \#* || -z "$regex" ]] && continue
  if printf '%s\n' "$ADDED_LINES" | grep -qE -- "$regex"; then
    echo "SECRET DETECTED in staged changes: ${label}" >&2
    FOUND=1
  fi
done < "$PATTERNS_FILE"

if [[ "$FOUND" -eq 1 ]]; then
  echo "FAIL: Remove credentials from staged changes before committing (never print values)." >&2
  exit 1
fi

exit 0
