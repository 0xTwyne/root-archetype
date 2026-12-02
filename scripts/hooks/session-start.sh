#!/usr/bin/env bash
set -euo pipefail

# Hook: SessionStart (read-only orientation, multi-session safe)
# - Resolves user identity (writes per-session /tmp cache, never mutates repo root)
# - NEVER switches git branches or pulls (safe for concurrent sessions)
# - Ensures per-user directories exist in the knowledge repo
# - Warns only on actionable issues (behind cached origin/main, missing child repos, .needs-init)
# - Injects personal facts.md capped at 40 lines to keep turn-1 context lean

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="${CLAUDE_PROJECT_DIR:-$(cd -- "$SCRIPT_DIR/../.." && pwd)}"
source "$PROJECT_DIR/scripts/hooks/lib/hook-utils.sh" 2>/dev/null || true

MAX_FACTS_LINES=40

_resolve_start_user() {
  local u=""
  if [[ -n "${ARCHETYPE_SESSION_USER:-}" ]]; then
    u="$ARCHETYPE_SESSION_USER"
  elif command -v gh >/dev/null 2>&1 && gh auth status >/dev/null 2>&1; then
    u="$(gh api user --jq '.login' 2>/dev/null || echo "")"
  fi
  [[ -z "$u" ]] && u="$(git -C "$PROJECT_DIR" config user.name 2>/dev/null || echo "")"
  [[ -z "$u" ]] && u="${USER:-unknown}"
  u="$(printf '%s' "$u" | tr -cd 'a-zA-Z0-9_-')"
  if [[ -n "$u" ]] && declare -F hook_canonical_user >/dev/null 2>&1; then
    local _canon
    _canon="$(hook_canonical_user "$u" 2>/dev/null || echo "")"
    [[ -n "$_canon" ]] && u="$_canon"
  fi
  echo "${u:-unknown}"
}

# --- Dry-run / argv mode (zero side effects) ---
if [[ "${1:-}" == "--argv" || "${1:-}" == "--dry-run" ]]; then
  hook_resolve_log_repo "$PROJECT_DIR" 2>/dev/null || true
  COLLAB_MODE="$(hook_collab_mode "$PROJECT_DIR" 2>/dev/null || echo solo)"
  USER_PLAN="$(_resolve_start_user)"
  if [[ "${2:-}" == "json" ]]; then
    jq -cn \
      --arg script "$SCRIPT_DIR/session-start.sh" \
      --arg project "$PROJECT_DIR" \
      --arg log_repo "${LOG_REPO_DIR:-$PROJECT_DIR}" \
      --arg mode "$COLLAB_MODE" \
      --arg user "$USER_PLAN" \
      '{script:$script, project:$project, log_repo:$log_repo, collaboration_mode:$mode, user_planned:$user, side_effects:["mkdir per-user log dirs in knowledge repo","write /tmp/archetype-session-<id>.json"]}'
  else
    echo "session-start.sh --argv (dry-run, no side effects)"
    echo "  script    : $SCRIPT_DIR/session-start.sh"
    echo "  project   : $PROJECT_DIR"
    echo "  log_repo  : ${LOG_REPO_DIR:-$PROJECT_DIR}"
    echo "  mode      : $COLLAB_MODE"
    echo "  user_plan : $USER_PLAN"
    echo "  side fx   : mkdir per-user dirs in knowledge repo; cache per-session identity in /tmp"
  fi
  exit 0
fi

hook_resolve_log_repo "$PROJECT_DIR" 2>/dev/null || true
COLLAB_MODE="$(hook_collab_mode "$PROJECT_DIR" 2>/dev/null || echo solo)"

INPUT=""
if [[ ! -t 0 ]]; then
  INPUT="$(cat)"
fi
SESSION_ID="$(printf '%s' "$INPUT" | jq -r '.session_id // empty' 2>/dev/null || echo "")"
[[ -z "$SESSION_ID" ]] && SESSION_ID="ses_$(date -u +%Y%m%d_%H%M%S)_$$"

SESSION_USER="$(_resolve_start_user)"
CURRENT_BRANCH="$(git -C "$PROJECT_DIR" symbolic-ref --short -q HEAD 2>/dev/null || echo "detached")"

# Cache per-session identity in /tmp (safe for concurrent sessions)
if command -v jq >/dev/null 2>&1; then
  jq -cn \
    --arg session_id "$SESSION_ID" \
    --arg user "$SESSION_USER" \
    --arg branch "$CURRENT_BRANCH" \
    --arg project "$PROJECT_DIR" \
    --arg log_repo "${LOG_REPO_DIR:-$PROJECT_DIR}" \
    '{session_id:$session_id, user:$user, branch:$branch, root_repo_path:$project, log_repo_path:$log_repo}' \
    > "/tmp/archetype-session-${SESSION_ID}.json" 2>/dev/null || true
fi

# Ensure per-user directories in knowledge repo (no-op if unresolved)
hook_ensure_log_dirs "$SESSION_USER" || true

CONTEXT="Session: ${SESSION_ID} | User: ${SESSION_USER} | Mode: ${COLLAB_MODE} | Branch: ${CURRENT_BRANCH}"

# --- Local behind-main check (offline-safe, zero network calls) ---
if git -C "$PROJECT_DIR" rev-parse --verify origin/main >/dev/null 2>&1; then
  BEHIND="$(git -C "$PROJECT_DIR" rev-list --count HEAD..origin/main 2>/dev/null || echo 0)"
  if [[ "$BEHIND" =~ ^[0-9]+$ && "$BEHIND" -gt 0 ]]; then
    AGENT_FILES="$(git -C "$PROJECT_DIR" diff --name-only HEAD...origin/main -- \
      .claude/ scripts/hooks/ AGENTS.md CLAUDE.md 2>/dev/null | head -5 || true)"
    CONTEXT+=$'\n'"WARNING: Local checkout is ${BEHIND} commit(s) behind cached origin/main."
    if [[ -n "$AGENT_FILES" ]]; then
      CONTEXT+=" Changed governance files: $(printf '%s' "$AGENT_FILES" | tr '\n' ' ')"
    fi
  fi
fi

# --- Missing child/knowledge repo detection ---
MISSING_REPOS=""
if [[ -f "$PROJECT_DIR/repos/repos.json" ]] && command -v jq >/dev/null 2>&1; then
  while IFS= read -r _repo_name; do
    [[ -n "$_repo_name" ]] || continue
    [[ -d "$PROJECT_DIR/repos/$_repo_name/.git" ]] || MISSING_REPOS+=" $_repo_name"
  done < <(jq -r '.repos[]? | select(.clone_url != null and .clone_url != "") | .name' \
    "$PROJECT_DIR/repos/repos.json" 2>/dev/null || true)
fi
if [[ -n "${LOG_REPO_MISSING:-}" ]]; then
  CONTEXT+=$'\n'"WARNING: Knowledge repo missing at ${LOG_REPO_MISSING}. Run: bash scripts/bootstrap.sh"
fi
if [[ -n "$MISSING_REPOS" ]]; then
  CONTEXT+=$'\n'"WARNING: Uncloned child repo(s):${MISSING_REPOS}. Run: bash scripts/bootstrap.sh"
fi

# --- Team-mode unregistered identity warning ---
if [[ "$COLLAB_MODE" == "team" ]] && declare -F hook_identity_warning >/dev/null 2>&1; then
  _IDW="$(hook_identity_warning "$SESSION_USER" 2>/dev/null || echo "")"
  [[ -n "$_IDW" ]] && CONTEXT+=$'\n'"${_IDW}"
fi

# --- Guided init marker ---
if [[ -f "$PROJECT_DIR/.needs-init" ]] && command -v jq >/dev/null 2>&1; then
  STEPS="$(jq -r '.steps_remaining | join(", ")' "$PROJECT_DIR/.needs-init" 2>/dev/null || echo "pending")"
  CONTEXT+=$'\n'"GUIDED INIT PENDING (${STEPS}): run the init-wizard skill to finish setup."
fi

# --- Inject personal facts cache (strictly capped at MAX_FACTS_LINES) ---
FACTS_FILE="${LOG_REPO_DIR:-$PROJECT_DIR}/notes/${SESSION_USER}/facts.md"
if [[ -f "$FACTS_FILE" && -s "$FACTS_FILE" ]]; then
  TOTAL_LINES="$(wc -l < "$FACTS_FILE" | tr -d ' ')"
  FACTS_BODY="$(head -n "$MAX_FACTS_LINES" "$FACTS_FILE")"
  CONTEXT+=$'\n\n'"FACTS (notes/${SESSION_USER}/facts.md, showing up to ${MAX_FACTS_LINES}/${TOTAL_LINES} lines):"$'\n'"${FACTS_BODY}"
  if [[ "$TOTAL_LINES" -gt "$MAX_FACTS_LINES" ]]; then
    CONTEXT+=$'\n'"(truncated — trim facts.md to <= ${MAX_FACTS_LINES} lines)"
  fi
fi

printf '%s\n' "$CONTEXT"
