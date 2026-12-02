#!/usr/bin/env bash
set -euo pipefail

# Hook: check_secrets_read.sh
# Trigger: PreToolUse -> Read|Glob|Grep|Bash
# Purpose: Block read access to protected secret paths declared in secrets/.secretpaths

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="${CLAUDE_PROJECT_DIR:-$(cd -- "$SCRIPT_DIR/../.." && pwd)}"

HOOK_LIB="${PROJECT_DIR}/scripts/hooks/lib/hook-utils.sh"
if [[ -f "$HOOK_LIB" ]]; then
  source "$HOOK_LIB"
else
  hook_fail_open() { echo "check_secrets_read: fail-open ($*)" >&2; exit 0; }
  hook_block() { printf '%s\n' "$1" >&2; exit 2; }
  hook_silent() { exit 0; }
fi

CONFIG_FILE="${PROJECT_DIR}/secrets/.secretpaths"
if [[ ! -f "$CONFIG_FILE" ]]; then
  hook_fail_open "check_secrets_read" "No secrets/.secretpaths config found"
fi

# Parse patterns from config (skip comments and blank lines)
PATTERNS=()
while IFS= read -r line; do
  line="${line%%#*}"
  line="${line#"${line%%[![:space:]]*}"}"
  line="${line%"${line##*[![:space:]]}"}"
  [[ -z "$line" ]] && continue
  line="${line/#\~/$HOME}"
  PATTERNS+=("$line")
done < "$CONFIG_FILE"

[[ ${#PATTERNS[@]} -eq 0 ]] && hook_silent

HOOK_INPUT="$(cat)"
if ! printf '%s' "$HOOK_INPUT" | jq -e . >/dev/null 2>&1; then
  hook_fail_open "check_secrets_read" "could not parse hook input as JSON"
fi

TOOL_NAME="$(printf '%s' "$HOOK_INPUT" | jq -r '.tool_name // empty' 2>/dev/null || echo "")"
[[ -z "$TOOL_NAME" ]] && TOOL_NAME="${CLAUDE_TOOL_NAME:-}"
TOOL_INPUT="$(printf '%s' "$HOOK_INPUT" | jq -c '.tool_input // .' 2>/dev/null || echo '{}')"
[[ -z "$TOOL_INPUT" || "$TOOL_INPUT" == "null" ]] && TOOL_INPUT='{}'

# Tracked metadata files inside secrets/ are never secret values themselves.
is_exempt_secret_config() {
  local p="$1"
  local norm
  norm="$(realpath -m "$p" 2>/dev/null || echo "$p")"
  local sec_dir
  sec_dir="$(realpath -m "${PROJECT_DIR}/secrets" 2>/dev/null || echo "${PROJECT_DIR}/secrets")"
  [[ "$norm" == "${sec_dir}/.secretpaths" || "$norm" == "${sec_dir}/.gitkeep" ]]
}

# Returns 0 if path matches any protected pattern
path_matches_secret() {
  local check_path="$1"

  if [[ "$check_path" != /* ]]; then
    check_path="${PROJECT_DIR}/${check_path}"
  fi
  check_path="$(realpath -m "$check_path" 2>/dev/null || echo "$check_path")"

  if is_exempt_secret_config "$check_path"; then
    return 1
  fi

  local pattern abs_pattern pattern_dir clean_path base inner
  for pattern in "${PATTERNS[@]}"; do
    abs_pattern="$pattern"
    if [[ "$abs_pattern" != /* ]]; then
      abs_pattern="${PROJECT_DIR}/${abs_pattern}"
    fi

    # shellcheck disable=SC2254
    case "$check_path" in
      $abs_pattern) return 0 ;;
    esac

    # Directory prefix check: "secrets" is parent of "secrets/*"
    pattern_dir="$(dirname "$abs_pattern")"
    clean_path="${check_path%/}"
    if [[ "$pattern" == */\* && "$clean_path" == "$pattern_dir" ]]; then
      return 0
    fi

    # Extension / basename patterns (*.pem, *.key, .env*)
    if [[ "$pattern" != */* ]]; then
      base="$(basename "$check_path")"
      # shellcheck disable=SC2254
      case "$base" in
        $pattern) return 0 ;;
      esac
    fi

    # Substring patterns (*id_rsa*, *id_ed25519*)
    if [[ "$pattern" == \** && "$pattern" == *\* ]]; then
      inner="${pattern#\*}"
      inner="${inner%\*}"
      if [[ -n "$inner" && "$check_path" == *"$inner"* ]]; then
        return 0
      fi
    fi
  done

  return 1
}

glob_matches_secret() {
  local glob_pattern="$1"
  local pattern abs_pattern secret_dir check_glob
  for pattern in "${PATTERNS[@]}"; do
    [[ "$pattern" != */* ]] && continue
    abs_pattern="$pattern"
    [[ "$abs_pattern" != /* ]] && abs_pattern="${PROJECT_DIR}/${abs_pattern}"
    secret_dir="$(realpath -m "$(dirname "$abs_pattern")" 2>/dev/null || dirname "$abs_pattern")"
    check_glob="$glob_pattern"
    [[ "$check_glob" != /* ]] && check_glob="${PROJECT_DIR}/${check_glob}"
    check_glob="$(realpath -m "$(dirname "$check_glob")" 2>/dev/null || dirname "$check_glob")"
    if [[ "$check_glob" == "$secret_dir" || "$check_glob" == "$secret_dir"/* ]]; then
      return 0
    fi
  done
  return 1
}

block_secret_access() {
  local path="$1"
  hook_block "BLOCKED: Read access to protected path: ${path}. Secrets are not accessible to AI agents. See secrets/.secretpaths."
}

case "$TOOL_NAME" in
  Read)
    FILE_PATH="$(printf '%s' "$TOOL_INPUT" | jq -r '.file_path // .path // empty' 2>/dev/null || echo "")"
    if [[ -n "$FILE_PATH" ]] && path_matches_secret "$FILE_PATH"; then
      block_secret_access "$FILE_PATH"
    fi
    ;;

  Glob)
    GLOB_PATTERN="$(printf '%s' "$TOOL_INPUT" | jq -r '.pattern // empty' 2>/dev/null || echo "")"
    GLOB_PATH="$(printf '%s' "$TOOL_INPUT" | jq -r '.path // empty' 2>/dev/null || echo "")"
    if [[ -n "$GLOB_PATH" ]] && path_matches_secret "$GLOB_PATH"; then
      block_secret_access "$GLOB_PATH"
    fi
    if [[ -n "$GLOB_PATTERN" ]] && glob_matches_secret "$GLOB_PATTERN"; then
      block_secret_access "$GLOB_PATTERN"
    fi
    ;;

  Grep)
    GREP_PATH="$(printf '%s' "$TOOL_INPUT" | jq -r '.path // empty' 2>/dev/null || echo "")"
    if [[ -n "$GREP_PATH" ]] && path_matches_secret "$GREP_PATH"; then
      block_secret_access "$GREP_PATH"
    fi
    ;;

  Bash)
    COMMAND="$(printf '%s' "$TOOL_INPUT" | jq -r '.command // empty' 2>/dev/null || echo "")"
    [[ -z "$COMMAND" ]] && hook_silent

    # Fast pre-filter: only scan patterns if the command invokes a file-read/copy/upload tool
    READ_CMDS='cat|head|tail|less|more|sed|awk|grep|rg|bat|strings|xxd|od|hexdump|cp|scp|rsync|mv|source|curl|python3?'
    if ! printf '%s' "$COMMAND" | grep -qE "(^|[;&|( ]|&&|\|\|)(${READ_CMDS})([ 	]|$)"; then
      hook_silent
    fi

    for pattern in "${PATTERNS[@]}"; do
      abs_pattern="$pattern"
      [[ "$abs_pattern" != /* ]] && abs_pattern="${PROJECT_DIR}/${abs_pattern}"

      if [[ "$pattern" == \** ]]; then
        inner="${pattern#\*}"
        inner="${inner%\*}"
        [[ -z "$inner" ]] && continue
        if printf '%s' "$COMMAND" | grep -qF -- "$inner"; then
          block_secret_access "$pattern (in bash command)"
        fi
        continue
      fi

      literal_part="${abs_pattern%%\**}"
      rel_pattern="${pattern%%\**}"
      [[ -z "$literal_part" && -z "$rel_pattern" ]] && continue

      # Allow commands referencing only tracked secrets/.secretpaths
      if [[ "$rel_pattern" == "secrets/" ]]; then
        stripped_cmd="${COMMAND//secrets\/.secretpaths/}"
        stripped_cmd="${stripped_cmd//secrets\/.gitkeep/}"
      else
        stripped_cmd="$COMMAND"
      fi

      for search_str in "$literal_part" "$rel_pattern"; do
        [[ -z "$search_str" ]] && continue
        if printf '%s' "$stripped_cmd" | grep -qF -- "$search_str"; then
          block_secret_access "$pattern (in bash command)"
        fi
      done
    done
    ;;
esac

hook_silent
