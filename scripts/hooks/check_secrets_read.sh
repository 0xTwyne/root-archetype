#!/usr/bin/env bash
set -euo pipefail

# Hook: check_secrets_read.sh
# Trigger: PreToolUse -> Read|Glob|Grep|Bash
# Purpose: Block read access to protected secret paths declared in secrets/.secretpaths
#          while exempting tracked config (secrets/.secretpaths, secrets/.gitkeep)
#          and safe env templates (*.env.example, *.env.template).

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

# Safe template filenames never hold real secrets (exempt across Read/Glob/Grep/Bash).
is_safe_template_basename() {
  case "$1" in
    *.env.example|*.env.template|*.env.*.example|*.env.*.template|.env.example|.env.template|.env.*.example|.env.*.template) return 0 ;;
  esac
  return 1
}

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
  if is_safe_template_basename "$(basename "$check_path")"; then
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
  if is_safe_template_basename "$(basename "$glob_pattern")"; then
    return 1
  fi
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

# Check whether a *.key / *.pem token in a Bash command is an inline search pattern
# (e.g. `grep event.key src/app.ts`) rather than a file target.
bash_ext_token_is_file_target() {
  local cmd="$1" ext="$2"
  local tok clean idx=0 saw_search_cmd=0 search_pat_seen=0
  local -a words=()
  read -ra words <<< "$cmd"
  for tok in "${words[@]}"; do
    clean="${tok#[\"\'\(]}"
    clean="${clean%[\"\'\)\;\&\|]}"
    [[ -z "$clean" ]] && continue
    case "$clean" in
      ';'|'&&'|'||'|'|')
        saw_search_cmd=0; search_pat_seen=0; continue ;;
      grep|egrep|fgrep|rg|sed|awk)
        saw_search_cmd=1; search_pat_seen=0; continue ;;
      cat|head|tail|less|more|bat|strings|xxd|od|hexdump|cp|scp|rsync|mv|source|'.'|curl|python|python3)
        saw_search_cmd=0; search_pat_seen=0; continue ;;
    esac
    if [[ "$saw_search_cmd" -eq 1 && "$clean" == -* ]]; then
      continue
    fi
    if [[ "$clean" == *"$ext" ]]; then
      # Explicit path (contains / or ~) or existing file on disk is always a secret target
      if [[ "$clean" == */* || "$clean" == \~* || -e "$clean" || -e "${PROJECT_DIR}/${clean}" ]]; then
        return 0
      fi
      # Bare identifier (e.g. event.key) as the first search pattern to grep/rg/sed/awk
      # when followed by another token is code text, not a key file
      if [[ "$saw_search_cmd" -eq 1 && "$search_pat_seen" -eq 0 && "$clean" =~ ^[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z]+$ && $((idx + 1)) -lt ${#words[@]} ]]; then
        search_pat_seen=1
        idx=$((idx + 1))
        continue
      fi
      return 0
    fi
    if [[ "$saw_search_cmd" -eq 1 && "$search_pat_seen" -eq 0 ]]; then
      search_pat_seen=1
    fi
    idx=$((idx + 1))
  done
  return 1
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
    READ_CMDS='cat|head|tail|less|more|sed|awk|grep|egrep|fgrep|rg|bat|strings|xxd|od|hexdump|cp|scp|rsync|mv|source|curl|python3?'
    if ! printf '%s' "$COMMAND" | grep -qE "(^|[;&|( ]|&&|\|\|)(${READ_CMDS})([ 	]|$)"; then
      hook_silent
    fi

    # Strip exempt filenames (tracked secret config + safe env templates) before scanning
    CLEAN_CMD="$(printf '%s' "$COMMAND" | sed -E \
      -e 's#([^[:space:];&|'\''"]*/)?\.env(\.[^[:space:];&|'\''"]*)?\.(example|template)([[:space:];&|'\''"]|$)#\4#g' \
      -e 's#([^[:space:];&|'\''"]*/)?secrets/\.secretpaths([[:space:];&|'\''"]|$)#\2#g' \
      -e 's#([^[:space:];&|'\''"]*/)?secrets/\.gitkeep([[:space:];&|'\''"]|$)#\2#g')"

    for pattern in "${PATTERNS[@]}"; do
      abs_pattern="$pattern"
      [[ "$abs_pattern" != /* ]] && abs_pattern="${PROJECT_DIR}/${abs_pattern}"

      if [[ "$pattern" == \** ]]; then
        inner="${pattern#\*}"
        inner="${inner%\*}"
        [[ -z "$inner" ]] && continue
        # Extension patterns (*.key, *.pem): avoid false positives on code like `grep event.key src/app.ts`
        if [[ "$pattern" == \*.* && "$pattern" != *\*.*\* && ( "$inner" == ".key" || "$inner" == ".pem" ) ]]; then
          if printf '%s' "$CLEAN_CMD" | grep -qF -- "$inner" && bash_ext_token_is_file_target "$CLEAN_CMD" "$inner"; then
            block_secret_access "$pattern (in bash command)"
          fi
          continue
        fi
        if printf '%s' "$CLEAN_CMD" | grep -qF -- "$inner"; then
          block_secret_access "$pattern (in bash command)"
        fi
        continue
      fi

      literal_part="${abs_pattern%%\**}"
      rel_pattern="${pattern%%\**}"
      [[ -z "$literal_part" && -z "$rel_pattern" ]] && continue

      for search_str in "$literal_part" "$rel_pattern"; do
        [[ -z "$search_str" ]] && continue
        if printf '%s' "$CLEAN_CMD" | grep -qF -- "$search_str"; then
          block_secret_access "$pattern (in bash command)"
        fi
      done
    done
    ;;
esac

hook_silent
