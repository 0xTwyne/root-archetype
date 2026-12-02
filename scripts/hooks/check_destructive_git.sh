#!/usr/bin/env bash
set -euo pipefail

# Hook: check_destructive_git.sh
# Trigger: PreToolUse -> Bash
# Purpose: Block high-blast-radius destructive git commands in shared repositories.

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="${CLAUDE_PROJECT_DIR:-$(cd -- "$SCRIPT_DIR/../.." && pwd)}"
source "$PROJECT_DIR/scripts/hooks/lib/hook-utils.sh" 2>/dev/null || true

INPUT="$(cat)"
if ! printf '%s' "$INPUT" | jq -e . >/dev/null 2>&1; then
  echo "check_destructive_git: could not parse hook input as JSON — allowing" >&2
  exit 0
fi

COMMAND="$(printf '%s' "$INPUT" | jq -r '.tool_input.command // .command // empty' 2>/dev/null || echo "")"
[[ -z "$COMMAND" ]] && exit 0

# Fast pre-filter: skip commands that do not mention git
[[ "$COMMAND" == *"git"* ]] || exit 0

# Match destructive git invocations (handling optional `git -C <dir>` flags)
if printf '%s' "$COMMAND" | grep -qE '(^|[;&|( ]|&&|\|\|)git([[:space:]]+-C[[:space:]]+[^[:space:]]+)*[[:space:]]+reset[[:space:]]+.*--hard\b'; then
  hook_block "BLOCKED: 'git reset --hard' discards uncommitted work across the working tree. Inspect changes or revert specific files explicitly."
fi

if printf '%s' "$COMMAND" | grep -qE '(^|[;&|( ]|&&|\|\|)git([[:space:]]+-C[[:space:]]+[^[:space:]]+)*[[:space:]]+clean[[:space:]]+.*(-[a-zA-Z]*f|--force)'; then
  hook_block "BLOCKED: 'git clean -f' permanently deletes untracked files/worktrees. Remove specific paths explicitly if intended."
fi

if printf '%s' "$COMMAND" | grep -qE '(^|[;&|( ]|&&|\|\|)git([[:space:]]+-C[[:space:]]+[^[:space:]]+)*[[:space:]]+push([[:space:]]+[^;&|]*)?[[:space:]]+(-f|--force)([[:space:]]|$)'; then
  if ! printf '%s' "$COMMAND" | grep -qE -- '--force-with-lease'; then
    hook_block "BLOCKED: Unleased 'git push --force' can overwrite remote history. Use --force-with-lease on a personal branch or ask the operator."
  fi
fi

if printf '%s' "$COMMAND" | grep -qE '(^|[;&|( ]|&&|\|\|)git([[:space:]]+-C[[:space:]]+[^[:space:]]+)*[[:space:]]+(checkout[[:space:]]+--[[:space:]]+\.|restore[[:space:]]+\.)([[:space:]]|$|;|&|\|)'; then
  hook_block "BLOCKED: Wholesale working-tree discard ('git checkout -- .' / 'git restore .') can wipe peer session edits. Target explicit files."
fi

exit 0
