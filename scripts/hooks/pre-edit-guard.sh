#!/usr/bin/env bash
set -euo pipefail

# Hook: PreToolUse (matcher: "Write|Edit")
# Enforces:
#   1. Secret scan on written content (all modes)
#   2. Split-mode root-stub / retired-knowledge isolation (all modes)
#   3. Cross-user log/notes isolation & MAINTAINERS.json trust-boundary guard (team mode)

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="${CLAUDE_PROJECT_DIR:-$(cd -- "$SCRIPT_DIR/../.." && pwd)}"
PATTERNS_FILE="$PROJECT_DIR/scripts/hooks/lib/secret-patterns.txt"
MAINTAINERS_FILE="$PROJECT_DIR/MAINTAINERS.json"

source "$PROJECT_DIR/scripts/hooks/lib/hook-utils.sh" 2>/dev/null || true
hook_resolve_log_repo "$PROJECT_DIR" 2>/dev/null || true
trap 'hook_fail_open "pre-edit-guard" "line $LINENO: $BASH_COMMAND"' ERR

INPUT="$(cat)"
if ! printf '%s' "$INPUT" | jq -e . >/dev/null 2>&1; then
  echo "pre-edit-guard: could not parse hook input as JSON — allowing" >&2
  exit 0
fi

HINT_SID="$(printf '%s' "$INPUT" | jq -r '.session_id // empty' 2>/dev/null || echo "")"
TOOL_INPUT="$(printf '%s' "$INPUT" | jq -c '.tool_input // .')"
FILE_PATH="$(printf '%s' "$TOOL_INPUT" | jq -r '.file_path // .path // empty' 2>/dev/null || echo "")"
CONTENT="$(printf '%s' "$TOOL_INPUT" | jq -r '.content // .new_string // empty' 2>/dev/null || echo "")"

[[ -z "$FILE_PATH" ]] && hook_silent

CONTEXT=""
add_context() {
  if [[ -n "$CONTEXT" ]]; then CONTEXT+=$'\n\n'; fi
  CONTEXT+="$1"
}

# --- 1. Secret scan on written content (all modes) ---
if [[ -n "$CONTENT" && -f "$PATTERNS_FILE" ]]; then
  while IFS=$'\t' read -r label regex _replacement; do
    [[ -z "$label" || -z "$regex" ]] && continue
    [[ "$label" == \#* ]] && continue
    if printf '%s' "$CONTENT" | grep -qE -- "$regex"; then
      hook_block "BLOCKED: Secret detected in file content (${label}). Target: ${FILE_PATH}. Never write secrets to tracked files."
    fi
  done < "$PATTERNS_FILE"
fi

# --- 2. Split-mode root stub isolation (all modes) ---
REL_PATH=""
IS_LOG_PATH=false
_LOG_DIR="${LOG_REPO_DIR:-$PROJECT_DIR}"
IN_ROOT_REPO=false

if [[ "$_LOG_DIR" != "$PROJECT_DIR" && "$FILE_PATH" == "$_LOG_DIR"/* ]]; then
  REL_PATH="${FILE_PATH#"$_LOG_DIR"/}"
elif [[ "$FILE_PATH" == "$PROJECT_DIR"/* ]]; then
  REL_PATH="${FILE_PATH#"$PROJECT_DIR"/}"
  IN_ROOT_REPO=true
fi

if [[ -n "$REL_PATH" ]]; then
  case "$REL_PATH" in
    logs/audit/*|logs/progress/*|notes/*)
      IS_LOG_PATH=true
      ;;
  esac
fi

if [[ "$IN_ROOT_REPO" == "true" && "$_LOG_DIR" != "$PROJECT_DIR" ]]; then
  case "$REL_PATH" in
    knowledge/*)
      hook_block "BLOCKED: root knowledge/ is retired in split mode. Use ${_LOG_DIR}/wiki/ instead."
      ;;
  esac
fi

if [[ "$IS_LOG_PATH" == "true" ]]; then
  if [[ "$_LOG_DIR" != "$PROJECT_DIR" && "$IN_ROOT_REPO" == "true" ]]; then
    hook_block "BLOCKED: ${REL_PATH} is a root-repo stub. Logs, notes, and handoffs live in the knowledge repo — write to ${_LOG_DIR}/${REL_PATH} instead."
  fi

  case "$REL_PATH" in
    logs/progress/INDEX.md|notes/handoffs/*|notes/INDEX.md)
      IS_LOG_PATH=false
      ;;
  esac
  [[ "$(basename "$REL_PATH")" == ".gitkeep" ]] && IS_LOG_PATH=false
fi

# --- Team-only checks: per-user isolation + MAINTAINERS.json trust boundary ---
COLLAB_MODE="$(hook_collab_mode "$PROJECT_DIR" 2>/dev/null || echo team)"
if [[ "$COLLAB_MODE" != "team" ]]; then
  [[ -n "$CONTEXT" ]] && hook_warn PreToolUse "$CONTEXT"
  hook_silent
fi

# --- 3. Cross-user log/notes isolation (team mode) ---
if [[ "$IS_LOG_PATH" == "true" ]]; then
  hook_load_identity "$HINT_SID"
  if [[ "$SESSION_USER" != "unknown" ]]; then
    TARGET_USER=""
    case "$REL_PATH" in
      logs/audit/*)    TARGET_USER="$(printf '%s' "$REL_PATH" | cut -d/ -f3)" ;;
      logs/progress/*) TARGET_USER="$(printf '%s' "$REL_PATH" | cut -d/ -f3)" ;;
      notes/*)         TARGET_USER="$(printf '%s' "$REL_PATH" | cut -d/ -f2)" ;;
    esac
    if [[ -n "$TARGET_USER" && "$TARGET_USER" != "$SESSION_USER" ]]; then
      hook_block "BLOCKED: Cross-user write denied. Path targets '${TARGET_USER}' but session belongs to '${SESSION_USER}' (${REL_PATH})."
    fi
  fi
fi

# --- 4. Trust-boundary & config protection (team mode) ---
if [[ ! -f "$MAINTAINERS_FILE" ]]; then
  [[ -n "$CONTEXT" ]] && hook_warn PreToolUse "$CONTEXT"
  hook_silent
fi

REL_ROOT="${FILE_PATH#"$PROJECT_DIR"/}"
GOVERNING_REPO=""
CORE_REL="$REL_ROOT"
case "$REL_ROOT" in
  repos/*/*)
    GOVERNING_REPO="${REL_ROOT#repos/}"
    GOVERNING_REPO="${GOVERNING_REPO%%/*}"
    CORE_REL="${REL_ROOT#repos/"${GOVERNING_REPO}"/}"
    ;;
esac

IS_CORE=false
case "$CORE_REL" in
  .claude/*|.github/*|AGENTS.md|CLAUDE.md|MAINTAINERS.json|scripts/*|docs/*|secrets/.secretpaths)
    IS_CORE=true
    ;;
esac

if [[ "$IS_CORE" == "true" ]]; then
  USER_EMAIL="$(git -C "$PROJECT_DIR" config user.email 2>/dev/null || echo "")"
  hook_load_identity "$HINT_SID"
  ACTOR="$SESSION_USER"
  if declare -F hook_canonical_user >/dev/null 2>&1; then
    _AC="$(hook_canonical_user "$ACTOR" 2>/dev/null || echo "")"
    [[ -n "$_AC" ]] && ACTOR="$_AC"
  fi

  IS_MAINTAINER="false"
  while IFS= read -r _m; do
    [[ -n "$_m" ]] || continue
    _owner=""
    if declare -F hook_identity_owner >/dev/null 2>&1; then
      _owner="$(hook_identity_owner "$_m" 2>/dev/null || echo "")"
    fi
    if [[ -n "$_owner" ]]; then
      if [[ "${ACTOR,,}" == "${_owner,,}" && "$ACTOR" != "unknown" ]]; then
        IS_MAINTAINER="true"; break
      fi
    else
      if [[ -n "$USER_EMAIL" && "${USER_EMAIL,,}" == "${_m,,}" ]]; then
        IS_MAINTAINER="true"; break
      fi
    fi
  done < <(jq -r --arg repo "$GOVERNING_REPO" '
    ((.global_maintainers // [])
     + (if $repo == "" then [] else (.repo_maintainers[$repo] // []) end))
    | unique | .[]' "$MAINTAINERS_FILE" 2>/dev/null || true)

  if [[ "$IS_MAINTAINER" == "true" ]]; then
    [[ -n "$CONTEXT" ]] && hook_warn PreToolUse "$CONTEXT"
    hook_silent
  fi

  IS_HARD_BLOCK=false
  case "$CORE_REL" in
    AGENTS.md|CLAUDE.md|MAINTAINERS.json|.claude/*|.github/*|scripts/hooks/*|scripts/githooks/*|scripts/validate/*|secrets/.secretpaths)
      IS_HARD_BLOCK=true
      ;;
  esac

  MAINTAINER_LIST="$(jq -r --arg repo "$GOVERNING_REPO" '
    ((.global_maintainers // [])
     + (if $repo == "" then [] else (.repo_maintainers[$repo] // []) end))
    | unique | join(", ")' "$MAINTAINERS_FILE" 2>/dev/null || echo "")"
  [[ -n "$MAINTAINER_LIST" ]] || MAINTAINER_LIST="unknown"

  _WHOSE="the project"
  [[ -n "$GOVERNING_REPO" ]] && _WHOSE="child repo '${GOVERNING_REPO}'"

  if [[ "$IS_HARD_BLOCK" == "true" ]]; then
    hook_block "BLOCKED: ${REL_ROOT} is a protected governance file of ${_WHOSE}, maintained by ${MAINTAINER_LIST}. Submit changes via PR."
  fi

  add_context "WARNING: You are editing a core file of ${_WHOSE}, maintained by ${MAINTAINER_LIST}."
fi

[[ -n "$CONTEXT" ]] && hook_warn PreToolUse "$CONTEXT"
hook_silent
