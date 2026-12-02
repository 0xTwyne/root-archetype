#!/usr/bin/env bash
set -euo pipefail

# Hook: check_test_safety.sh
# Trigger: PreToolUse -> Bash
# Purpose: Prevent unbounded pytest parallelism (-n auto or > TEST_MAX_WORKERS).

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="${CLAUDE_PROJECT_DIR:-$(cd -- "$SCRIPT_DIR/../.." && pwd)}"
source "$PROJECT_DIR/scripts/hooks/lib/hook-utils.sh" 2>/dev/null || true

MAX_WORKERS="${TEST_MAX_WORKERS:-16}"

INPUT="$(cat)"
if ! printf '%s' "$INPUT" | jq -e . >/dev/null 2>&1; then
  echo "check_test_safety: could not parse hook input as JSON — allowing" >&2
  exit 0
fi

COMMAND="$(printf '%s' "$INPUT" | jq -r '.tool_input.command // .command // empty' 2>/dev/null || echo "")"
[[ -z "$COMMAND" ]] && exit 0
[[ "$COMMAND" == *"pytest"* ]] || exit 0

# Catch -n auto, -nauto, --numprocesses auto, --numprocesses=auto
if printf '%s' "$COMMAND" | grep -qE 'pytest.*((-n[[:space:]]*|--numprocesses(=|[[:space:]]+))auto)\b'; then
  hook_block "BLOCKED: 'pytest -n auto' spawns unbounded workers. Use 'pytest -n ${MAX_WORKERS}' or fewer."
fi

# Catch -n N, -nN, --numprocesses N, --numprocesses=N where N > MAX_WORKERS
if [[ "$COMMAND" =~ pytest.*(-n[[:space:]]*|--numprocesses(=|[[:space:]]+))([0-9]+) ]]; then
  N="${BASH_REMATCH[3]}"
  if [[ -n "$N" && "$N" -gt "$MAX_WORKERS" ]]; then
    hook_block "BLOCKED: 'pytest -n ${N}' exceeds max workers (${MAX_WORKERS}). Use ${MAX_WORKERS} or fewer."
  fi
fi

exit 0
