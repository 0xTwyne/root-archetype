#!/usr/bin/env bash
set -euo pipefail

# Hook: check_destructive_git.sh
# Trigger: PreToolUse -> Bash
# Purpose:
#   1. All modes: block high-blast-radius destructive git commands in shared repos
#      (reset --hard, clean -f, unleased push --force, checkout -- . / restore .).
#   2. Team mode: block agent self-merges (gh pr merge / gh pr ready / gh api .../merge)
#      and direct pushes to main/master (exempting the knowledge repo, which is
#      direct-to-main by design).

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="${CLAUDE_PROJECT_DIR:-$(cd -- "$SCRIPT_DIR/../.." && pwd)}"
source "$PROJECT_DIR/scripts/hooks/lib/hook-utils.sh" 2>/dev/null || true

INPUT="$(cat)"
if ! printf '%s' "$INPUT" | jq -e . >/dev/null 2>&1; then
  echo "check_destructive_git: could not parse hook input as JSON — allowing" >&2
  exit 0
fi

COMMAND="$(printf '%s' "$INPUT" | jq -r '.tool_input.command // .command // empty' 2>/dev/null || echo "")"
HOOK_CWD="$(printf '%s' "$INPUT" | jq -r '.cwd // .tool_input.cwd // empty' 2>/dev/null || echo "")"
[[ -z "$COMMAND" ]] && exit 0

# Fast pre-filter: skip commands that do not mention git or gh
if [[ "$COMMAND" != *"git"* && "$COMMAND" != *"gh "* && "$COMMAND" != *"gh	"* ]]; then
  exit 0
fi

# --- 1. Universal destructive git guards (solo & team) ---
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

# --- 2. Team-mode PR review & protected-main guards ---
COLLAB_MODE="$(hook_collab_mode "$PROJECT_DIR" 2>/dev/null || echo team)"
if [[ "$COLLAB_MODE" != "team" ]]; then
  exit 0
fi

if printf '%s' "$COMMAND" | grep -qE '(^|[^A-Za-z0-9_-])gh[[:space:]]+pr[[:space:]]+(merge|ready)([^A-Za-z0-9_-]|$)'; then
  hook_block "BLOCKED: In team mode, agents do not merge or mark PRs ready ('gh pr merge'/'gh pr ready'). Open the PR and let a maintainer merge it."
fi

if printf '%s' "$COMMAND" | grep -qE '(^|[^A-Za-z0-9_-])gh[[:space:]]+api[[:space:]].*/pulls/[0-9]+/merge([^A-Za-z0-9_/-]|$)'; then
  hook_block "BLOCKED: In team mode, agents do not merge PRs via 'gh api .../pulls/N/merge'. Let a maintainer merge it."
fi

# Direct push to main/master is blocked in team mode, EXCEPT for the knowledge repo
# (which is direct-to-main by design for progress logs, notes, and wiki).
touches_knowledge_repo() {
  hook_resolve_log_repo "$PROJECT_DIR" 2>/dev/null || true
  local kdir="${LOG_REPO_DIR:-}"
  local kname="${LOG_REPO_NAME:-}"
  if [[ -z "$kname" && -n "$kdir" && "$kdir" != "$PROJECT_DIR" ]]; then
    kname="$(basename "$kdir")"
  fi
  if [[ -z "$kname" && -f "$PROJECT_DIR/.archetype-manifest.json" ]]; then
    kname="$(jq -r '.log_repo_name // empty' "$PROJECT_DIR/.archetype-manifest.json" 2>/dev/null || echo "")"
  fi
  if [[ -n "$kname" && "$COMMAND" == *"$kname"* ]]; then
    return 0
  fi
  if [[ -n "$kdir" && "$kdir" != "$PROJECT_DIR" ]]; then
    if [[ "$COMMAND" == *"$kdir"* ]]; then
      return 0
    fi
    if [[ -n "$HOOK_CWD" ]]; then
      local cwd_r kdir_r
      cwd_r="$(realpath -m "$HOOK_CWD" 2>/dev/null || echo "$HOOK_CWD")"
      kdir_r="$(realpath -m "$kdir" 2>/dev/null || echo "$kdir")"
      [[ "$cwd_r" == "$kdir_r" || "$cwd_r" == "$kdir_r"/* ]] && return 0
    fi
  fi
  case "$COMMAND" in
    *scripts/utils/push-logs.sh*|*scripts/utils/checkpoint.sh*) return 0 ;;
  esac
  return 1
}

if printf '%s' "$COMMAND" | grep -qE '(^|[^A-Za-z0-9_-])git([[:space:]]+-C[[:space:]]+[^[:space:]]+)*[[:space:]]+push[[:space:]][^;&|]*([[:space:]]|:)(refs/heads/)?(main|master)([[:space:]]|$|;|&|\|)'; then
  if ! touches_knowledge_repo; then
    hook_block "BLOCKED: In team mode, agents do not push directly to main/master. Push a feature branch and open a PR (the knowledge repo is exempt)."
  fi
fi

exit 0
