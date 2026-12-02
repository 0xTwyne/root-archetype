#!/usr/bin/env bash
# Shared hook utility library — sourced by hooks for consistent behavior.
# Usage: source "$(dirname "${BASH_SOURCE[0]}")/hook-utils.sh"

# --- Fail-open exit ---
# Emits a diagnostic on stderr and exits 0 (non-blocking) on unexpected error.
hook_fail_open() {
  local hook_name="${1:-unknown-hook}"
  local reason="${2:-unexpected error}"
  echo "${hook_name}: fail-open (${reason})" >&2
  exit 0
}

# --- Hard block ---
# Claude Code PreToolUse exit-2 contract: write the human-readable reason to
# stderr and exit 2 so the harness surfaces the exact reason to the agent.
hook_block() {
  local message="${1:?hook_block requires a message}"
  printf '%s\n' "$message" >&2
  exit 2
}

# --- Context-injection envelope (no exit) ---
# Both Claude Code and Codex silently ignore bare top-level {"additionalContext": ...}.
# Context reaches the agent ONLY via:
#   {"hookSpecificOutput":{"hookEventName":"<Event>","additionalContext":"..."}}
# For Stop/SubagentStop (or when event is omitted), emit {"systemMessage": ...}.
hook_emit_context() {
  local event="${1:-}"
  local context="${2:-}"
  if [[ -z "$context" ]]; then
    context="$event"
    event=""
  fi
  [[ -n "$context" ]] || return 0
  case "$event" in
    PreToolUse|PostToolUse|UserPromptSubmit|SessionStart|SubagentStart)
      jq -cn --arg ev "$event" --arg ctx "$context" \
        '{"hookSpecificOutput":{"hookEventName":$ev,"additionalContext":$ctx}}'
      ;;
    *)
      jq -cn --arg msg "$context" '{"systemMessage":$msg}'
      ;;
  esac
}

# --- Non-blocking warning ---
# Usage: hook_warn <HookEventName> <context>
# Emits the proper harness context envelope on stdout and exits 0.
hook_warn() {
  hook_emit_context "$@"
  exit 0
}

# --- Silent exit ---
hook_silent() {
  exit 0
}

# --- Resolve collaboration mode (solo | team) ---
# Reads .collaboration_mode from .archetype-manifest.json.
# Fallback when manifest has no key: "team" if MAINTAINERS.json exists, else "solo".
hook_collab_mode() {
  local project_dir="${1:-${PROJECT_DIR:-${CLAUDE_PROJECT_DIR:-$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../../.." && pwd)}}}"
  local manifest="$project_dir/.archetype-manifest.json"
  local mode=""
  if [[ -f "$manifest" ]] && command -v jq >/dev/null 2>&1; then
    mode="$(jq -r '.collaboration_mode // empty' "$manifest" 2>/dev/null || echo "")"
  fi
  if [[ "$mode" == "solo" || "$mode" == "team" ]]; then
    echo "$mode"
    return 0
  fi
  if [[ -f "$project_dir/MAINTAINERS.json" ]]; then
    echo "team"
  else
    echo "solo"
  fi
}

# --- Load session identity (multi-session safe) ---
# Sets SESSION_USER and SESSION_ID without requiring a shared mutable repo file.
# Optional arg $1: session_id from hook stdin JSON (used to read per-session cache).
hook_load_identity() {
  local hint_sid="${1:-${SESSION_ID:-}}"
  local project_dir="${PROJECT_DIR:-${CLAUDE_PROJECT_DIR:-$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../../.." && pwd)}}"
  local cache_file=""

  SESSION_USER=""
  SESSION_ID="$hint_sid"

  # 1. Explicit env override (used by tests and isolated automation)
  if [[ -n "${ARCHETYPE_SESSION_USER:-}" ]]; then
    SESSION_USER="$ARCHETYPE_SESSION_USER"
  fi

  # 2. Per-session cache in /tmp (written by session-start.sh, keyed by session_id)
  if [[ -z "$SESSION_USER" && -n "$hint_sid" && "$hint_sid" != "unknown" ]]; then
    cache_file="/tmp/archetype-session-${hint_sid}.json"
    if [[ -f "$cache_file" ]] && command -v jq >/dev/null 2>&1; then
      SESSION_USER="$(jq -r '.user // empty' "$cache_file" 2>/dev/null || echo "")"
    fi
  fi

  # 3. Legacy .session-identity file (if present on disk, e.g. manual/tests)
  if [[ -z "$SESSION_USER" && -f "$project_dir/.session-identity" ]] && command -v jq >/dev/null 2>&1; then
    SESSION_USER="$(jq -r '.user // empty' "$project_dir/.session-identity" 2>/dev/null || echo "")"
    if [[ -z "$SESSION_ID" || "$SESSION_ID" == "unknown" ]]; then
      SESSION_ID="$(jq -r '.session_id // empty' "$project_dir/.session-identity" 2>/dev/null || echo "")"
    fi
  fi

  # 4. Fast local git config / $USER fallback (never blocks on network)
  if [[ -z "$SESSION_USER" ]]; then
    SESSION_USER="$(git -C "$project_dir" config user.name 2>/dev/null || echo "${USER:-}")"
    SESSION_USER="$(printf '%s' "$SESSION_USER" | tr -cd 'a-zA-Z0-9_-')"
  fi

  if [[ -n "$SESSION_USER" ]] && declare -F hook_canonical_user >/dev/null 2>&1; then
    local _canon
    _canon="$(hook_canonical_user "$SESSION_USER" 2>/dev/null || echo "")"
    [[ -n "$_canon" ]] && SESSION_USER="$_canon"
  fi

  SESSION_USER="${SESSION_USER:-unknown}"
  SESSION_ID="${SESSION_ID:-unknown}"
}

# --- Source helper libraries ---
_HOOK_LIB_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

# CR-safe jq for every hook that sources this file.
if [[ -f "$_HOOK_LIB_DIR/../../lib/cr-safe-jq.sh" ]]; then
  source "$_HOOK_LIB_DIR/../../lib/cr-safe-jq.sh"
fi
if [[ -f "$_HOOK_LIB_DIR/log-repo.sh" ]]; then
  source "$_HOOK_LIB_DIR/log-repo.sh"
fi
# identity.sh depends on hook_resolve_log_repo, so it must come after log-repo.sh
if [[ -f "$_HOOK_LIB_DIR/identity.sh" ]]; then
  source "$_HOOK_LIB_DIR/identity.sh"
fi
