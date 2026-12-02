#!/usr/bin/env bash
set -euo pipefail

# Hook: check_filesystem_path.sh
# Trigger: PreToolUse -> Write|Edit
# Purpose: Block writes outside the project root and approved scratch directories.
# CWD-independent: derives PROJECT_DIR from CLAUDE_PROJECT_DIR or script location,
# and normalizes `..` lexically via scripts/hooks/lib/path-forms.sh.

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="${CLAUDE_PROJECT_DIR:-$(cd -- "$SCRIPT_DIR/../.." && pwd)}"

source "$PROJECT_DIR/scripts/hooks/lib/hook-utils.sh" 2>/dev/null || true
# shellcheck source=scripts/hooks/lib/path-forms.sh
source "$SCRIPT_DIR/lib/path-forms.sh"

# Extra project-specific allowed roots beyond PROJECT_DIR (add if needed)
ALLOWED_PATHS=()

# Always allow harness config and per-session scratchpads (Linux, macOS, Windows/MSYS)
ALWAYS_ALLOWED=(
  "*/.claude/*"
  "/tmp/claude-*/*"
  "${TMPDIR:-/nonexistent}/*"
  "/tmp/claude/*"
  "*/AppData/Local/Temp/claude/*"
)

INPUT="$(cat)"
if ! printf '%s' "$INPUT" | jq -e . >/dev/null 2>&1; then
  echo "check_filesystem_path: could not parse hook input as JSON — allowing" >&2
  exit 0
fi

FILE_PATH="$(printf '%s' "$INPUT" | jq -r '.tool_input.file_path // .tool_input.path // .file_path // .path // empty' 2>/dev/null | tr -d '\r' || echo "")"
[[ -z "$FILE_PATH" ]] && exit 0

# Resolve relative paths against PROJECT_DIR and collapse . / .. lexically
if [[ "$FILE_PATH" == /* || "$FILE_PATH" =~ ^[A-Za-z]:[/\\] || "$FILE_PATH" == \\* ]]; then
  NORMALIZED="$(lexical_normalize "$FILE_PATH")"
else
  NORMALIZED="$(lexical_normalize "${PROJECT_DIR}/${FILE_PATH}")"
fi

# Check always-allowed patterns
collect_forms "$NORMALIZED"
FILE_FORMS=("${_FORMS[@]}")
_BSLASH='\'
_FSLASH='/'
for pattern in "${ALWAYS_ALLOWED[@]}"; do
  pattern="${pattern//"$_BSLASH"/"$_FSLASH"}"
  for form in "${FILE_FORMS[@]}"; do
    # shellcheck disable=SC2254
    if [[ "$form" == $pattern ]]; then
      exit 0
    fi
  done
done

# The project directory itself is always an allowed write target
ALLOWED_PATHS+=("$PROJECT_DIR")
for allowed in "${ALLOWED_PATHS[@]}"; do
  if path_is_within "$NORMALIZED" "$allowed"; then
    exit 0
  fi
done

echo "BLOCKED: Write to ${FILE_PATH} (resolves to ${NORMALIZED}) is outside allowed paths." >&2
echo "Allowed: ${ALLOWED_PATHS[*]}" >&2
exit 2
