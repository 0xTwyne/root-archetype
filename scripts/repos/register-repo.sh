#!/usr/bin/env bash
set -euo pipefail

# Register a child repo with the root governance repo.
# Usage: register-repo.sh <name> <path> [--purpose "description"] [--no-scaffold] [--maintainer <email>]...

_CRSAFE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
while [[ "$_CRSAFE" != "/" && ! -f "$_CRSAFE/scripts/lib/cr-safe-jq.sh" ]]; do
  _CRSAFE="$(dirname "$_CRSAFE")"
done
[[ -f "$_CRSAFE/scripts/lib/cr-safe-jq.sh" ]] && source "$_CRSAFE/scripts/lib/cr-safe-jq.sh"

usage() {
  cat <<'USAGE' >&2
Usage: register-repo.sh <name> <path> [options]

Options:
  --purpose <text>        Short description of the repo's role
  --no-scaffold           Do not seed AGENTS.md / CLAUDE.md pointer into the child repo
  --maintainer <email>    Team mode: record a maintainer in MAINTAINERS.json (repeatable)
USAGE
  exit 1
}

[[ $# -lt 2 ]] && usage

REPO_NAME="$1"
REPO_PATH="$2"
shift 2

PURPOSE=""
NO_SCAFFOLD=false
DECLARED_MAINTAINERS=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --purpose) PURPOSE="${2:-}"; shift 2 ;;
    --no-scaffold) NO_SCAFFOLD=true; shift ;;
    --maintainer) DECLARED_MAINTAINERS+=("${2:-}"); shift 2 ;;
    -h|--help) usage ;;
    *) echo "Unknown option: $1" >&2; usage ;;
  esac
done

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(git -C "$SCRIPT_DIR" rev-parse --show-toplevel 2>/dev/null || (cd -- "$SCRIPT_DIR/../.." && pwd))"
REPOS_DIR="${ROOT_DIR}/repos"

if [[ -f "${ROOT_DIR}/scripts/utils/agent_log.sh" ]]; then
  source "${ROOT_DIR}/scripts/utils/agent_log.sh"
  agent_task_start "Register repo: ${REPO_NAME}" "Path: ${REPO_PATH}"
fi

echo "=== Registering repo: ${REPO_NAME} ==="

if [[ ! -d "$REPO_PATH" ]]; then
  echo "WARNING: Path ${REPO_PATH} does not exist yet. Registering anyway."
fi

# --- Register under repos/ ---
mkdir -p "$REPOS_DIR"
REPO_ABS="$(cd "$REPO_PATH" 2>/dev/null && pwd -P || echo "$REPO_PATH")"
REPOS_ABS="$(cd "$REPOS_DIR" 2>/dev/null && pwd -P)"

if [[ "$REPO_ABS" == "$REPOS_ABS"/* ]]; then
  echo "Registered: repos/${REPO_NAME} (physical directory)"
else
  if [[ -L "${REPOS_DIR}/${REPO_NAME}" ]]; then
    rm "${REPOS_DIR}/${REPO_NAME}"
  fi
  ln -s "$REPO_PATH" "${REPOS_DIR}/${REPO_NAME}"
  echo "Linked: repos/${REPO_NAME} -> ${REPO_PATH}"
fi

# --- Update AGENTS.md Repository Map reliably (works with or without {{REPO_MAP_ROWS}}) ---
AGENTS_MD="${ROOT_DIR}/AGENTS.md"
if [[ -f "$AGENTS_MD" ]]; then
  python3 - "$AGENTS_MD" "$REPO_NAME" "$REPO_PATH" "${PURPOSE:-(configure purpose)}" <<'PY'
import sys
from pathlib import Path

path = Path(sys.argv[1])
name, rpath, purpose = sys.argv[2], sys.argv[3], sys.argv[4]
row = f"| {name} | `{rpath}` | {purpose} |"
lines = path.read_text(encoding="utf-8").splitlines()

if any(ln.startswith(f"| {name} |") for ln in lines):
    sys.exit(0)

out = []
inserted = False
for i, ln in enumerate(lines):
    if ln.strip() == "{{REPO_MAP_ROWS}}":
        out.append(row)
        out.append(ln)
        inserted = True
        continue
    out.append(ln)
    if not inserted and ln.startswith("|") and "| Path |" in ln:
        # Insert after the table separator and existing rows
        pass

if not inserted:
    out = []
    in_map = False
    table_seen = False
    for ln in lines:
        if ln.strip() == "## Repository Map":
            in_map = True
            out.append(ln)
            continue
        if in_map:
            if ln.startswith("|"):
                table_seen = True
                out.append(ln)
                continue
            if table_seen and not inserted:
                out.append(row)
                inserted = True
                in_map = False
        out.append(ln)
    if table_seen and not inserted:
        out.append(row)
        inserted = True

if inserted:
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
PY
fi

# --- Seed session-tooling pointer into child repo when it has no AGENTS.md/CLAUDE.md ---
PURPOSE_TEXT="${PURPOSE:-Configure the purpose of this repo.}"
if [[ -d "$REPO_PATH" && ! -f "${REPO_PATH}/AGENTS.md" && ! -f "${REPO_PATH}/CLAUDE.md" ]]; then
  {
    echo "# ${REPO_NAME}"
    echo ""
    if [[ "$NO_SCAFFOLD" != true ]]; then
      echo "## Purpose"
      echo ""
      echo "${PURPOSE_TEXT}"
      echo ""
    fi
    echo "## Session Tooling Lives in the Governance Root"
    echo ""
    echo "Skills and runtime hooks live in the parent governance root (\`.claude/skills/\`, \`.claude/settings.json\`)."
    echo "**Start agent sessions from the governance root and \`cd\` here** so \`CLAUDE_PROJECT_DIR\`, skills, and safety hooks stay active."
    echo ""
    echo "If you launched a session directly inside this repo, run \`/wrap-up\` or \`bash scripts/utils/checkpoint.sh\` from the governance root when finished."
  } > "${REPO_PATH}/AGENTS.md"
  ln -sf AGENTS.md "${REPO_PATH}/CLAUDE.md"
  echo "Seeded: ${REPO_PATH}/AGENTS.md (+ CLAUDE.md symlink)"
fi

# --- Team mode: record repo maintainers if MAINTAINERS.json exists ---
MAINT_FILE="${ROOT_DIR}/MAINTAINERS.json"
if command -v jq >/dev/null 2>&1 && [[ -f "$MAINT_FILE" ]]; then
  MAINT_SOURCE=""
  EMAILS_JSON=""
  if (( ${#DECLARED_MAINTAINERS[@]} > 0 )); then
    EMAILS_JSON="$(printf '%s\n' "${DECLARED_MAINTAINERS[@]}" | jq -R . | jq -sc 'unique')"
    MAINT_SOURCE="declared"
  else
    DETECT_SCRIPT="${ROOT_DIR}/scripts/utils/detect-maintainers.sh"
    if [[ -f "$DETECT_SCRIPT" && -d "$REPO_PATH" ]]; then
      DETECTED="$(bash "$DETECT_SCRIPT" "$REPO_NAME" "$REPO_PATH" 2>/dev/null || echo "")"
      if [[ -n "$DETECTED" && "$DETECTED" != "{}" ]]; then
        EMAILS_JSON="$(printf '%s' "$DETECTED" | jq -c '[.maintainers[].email] | unique')"
        MAINT_SOURCE="auto-detected"
      fi
    fi
  fi

  if [[ -n "$EMAILS_JSON" && "$EMAILS_JSON" != "[]" ]]; then
    if jq --arg repo "$REPO_NAME" --argjson emails "$EMAILS_JSON" \
      '.repo_maintainers = ((.repo_maintainers // {}) | .[$repo] = $emails)' \
      "$MAINT_FILE" > "${MAINT_FILE}.tmp" 2>/dev/null; then
      mv "${MAINT_FILE}.tmp" "$MAINT_FILE"
      echo "Maintainers for ${REPO_NAME} (${MAINT_SOURCE}): $(printf '%s' "$EMAILS_JSON" | jq -r 'join(", ")')"
    else
      rm -f "${MAINT_FILE}.tmp"
      echo "WARNING: could not update MAINTAINERS.json" >&2
    fi
  fi
fi

# --- Record in repos/repos.json ---
REPOS_MANIFEST="${REPOS_DIR}/repos.json"
if command -v jq >/dev/null 2>&1; then
  CLONE_URL=""
  if [[ -d "${REPO_PATH}/.git" ]]; then
    CLONE_URL="$(git -C "$REPO_PATH" remote get-url origin 2>/dev/null || echo "")"
  fi
  [[ -f "$REPOS_MANIFEST" ]] || echo '{"repos": []}' > "$REPOS_MANIFEST"
  if [[ -z "$PURPOSE" ]]; then
    PURPOSE="$(jq -r --arg name "$REPO_NAME" \
      '(.repos[]? | select(.name == $name) | .purpose) // ""' \
      "$REPOS_MANIFEST" 2>/dev/null || echo "")"
  fi
  if jq --arg name "$REPO_NAME" \
        --arg url "$CLONE_URL" \
        --arg purpose "$PURPOSE" \
        '.repos = ((.repos // []) | map(select(.name != $name)) + [{name: $name, clone_url: $url, purpose: $purpose}] | sort_by(.name))' \
        "$REPOS_MANIFEST" > "${REPOS_MANIFEST}.tmp" 2>/dev/null; then
    mv "${REPOS_MANIFEST}.tmp" "$REPOS_MANIFEST"
    echo "Recorded in repos/repos.json"
  else
    rm -f "${REPOS_MANIFEST}.tmp"
    echo "WARNING: could not update repos/repos.json" >&2
  fi
fi

echo "Repo '${REPO_NAME}' registered."
if declare -F agent_task_end >/dev/null 2>&1; then
  agent_task_end "Register repo: ${REPO_NAME}" "success"
fi
