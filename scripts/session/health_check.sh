#!/usr/bin/env bash
set -euo pipefail

# System health check — pre-session diagnostics.
# Returns 0 if all critical checks pass, 1 if any fail.

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(git -C "$SCRIPT_DIR" rev-parse --show-toplevel 2>/dev/null || (cd -- "$SCRIPT_DIR/../.." && pwd))"

PASS=0
WARN=0
FAIL=0

check_pass() { echo "  PASS: $1"; PASS=$((PASS + 1)); }
check_warn() { echo "  WARN: $1"; WARN=$((WARN + 1)); }
check_fail() { echo "  FAIL: $1"; FAIL=$((FAIL + 1)); }

echo "=== Health Check: $(basename "$REPO_ROOT") ==="

# --- Git repository ---
if git -C "$REPO_ROOT" rev-parse --git-dir >/dev/null 2>&1; then
  check_pass "Git repository valid"
else
  check_fail "Not a git repository"
fi

# --- Required directories & files ---
for dir in agents/shared scripts/hooks scripts/validate .claude/skills; do
  if [[ -d "${REPO_ROOT}/${dir}" ]]; then
    check_pass "Directory exists: ${dir}"
  else
    check_fail "Missing directory: ${dir}"
  fi
done

if [[ -f "${REPO_ROOT}/AGENTS.md" ]]; then
  AGENTS_BYTES="$(wc -c < "${REPO_ROOT}/AGENTS.md" | tr -d ' ')"
  if [[ "$AGENTS_BYTES" -le 24000 ]]; then
    check_pass "AGENTS.md (${AGENTS_BYTES} bytes <= 24000)"
  else
    check_fail "AGENTS.md exceeds 24000-byte cross-harness limit (${AGENTS_BYTES} bytes)"
  fi
else
  check_fail "Missing AGENTS.md"
fi

if [[ -e "${REPO_ROOT}/CLAUDE.md" ]]; then
  check_pass "CLAUDE.md present"
else
  check_fail "Missing CLAUDE.md (symlink to AGENTS.md)"
fi

# --- Knowledge repo ---
if [[ -f "${REPO_ROOT}/scripts/hooks/lib/hook-utils.sh" ]]; then
  PROJECT_DIR="$REPO_ROOT"
  source "${REPO_ROOT}/scripts/hooks/lib/hook-utils.sh" 2>/dev/null || true
  hook_resolve_log_repo "$REPO_ROOT" 2>/dev/null || true
fi

if [[ -n "${LOG_REPO_MISSING:-}" ]]; then
  check_fail "Knowledge repo declared but missing at ${LOG_REPO_MISSING} (run bash scripts/bootstrap.sh)"
elif [[ -n "${LOG_REPO_DIR:-}" && "$LOG_REPO_DIR" != "$REPO_ROOT" ]]; then
  if [[ -d "$LOG_REPO_DIR/.git" ]]; then
    check_pass "Knowledge repo reachable: $(basename "$LOG_REPO_DIR")"
    for dir in logs notes wiki; do
      if [[ -d "$LOG_REPO_DIR/$dir" ]]; then
        check_pass "Knowledge repo directory: ${dir}"
      else
        check_warn "Knowledge repo missing: ${dir}"
      fi
    done
  else
    check_fail "Knowledge repo is not a git repo: $LOG_REPO_DIR"
  fi
else
  check_warn "No separate knowledge repo configured (template/single-repo mode)"
fi

# --- Hooks & git pre-commit ---
SETTINGS="${REPO_ROOT}/.claude/settings.json"
if [[ -f "$SETTINGS" ]]; then
  HOOK_COUNT="$(jq '[.hooks[] | .[].hooks | length] | add // 0' "$SETTINGS" 2>/dev/null || echo 0)"
  if [[ "$HOOK_COUNT" -gt 0 ]]; then
    check_pass "Claude hooks configured (${HOOK_COUNT} hooks)"
  else
    check_warn "No hooks configured in .claude/settings.json"
  fi
else
  check_fail "Missing .claude/settings.json"
fi

HOOKS_PATH="$(git -C "$REPO_ROOT" config --get core.hooksPath 2>/dev/null || echo "")"
if [[ "$HOOKS_PATH" == "scripts/githooks" ]]; then
  check_pass "Git pre-commit hook installed (core.hooksPath=scripts/githooks)"
else
  check_warn "Git pre-commit hook not installed — run: bash scripts/bootstrap.sh"
fi

# --- Repo validator ---
if [[ -f "${REPO_ROOT}/scripts/validate/validate_repo.py" ]]; then
  if python3 "${REPO_ROOT}/scripts/validate/validate_repo.py" >/dev/null 2>&1; then
    check_pass "validate_repo.py passed"
  else
    check_fail "validate_repo.py failed (run python3 scripts/validate/validate_repo.py)"
  fi
fi

# --- Disk space ---
AVAIL_GB="$(df -BG "${REPO_ROOT}" 2>/dev/null | tail -1 | awk '{print $4}' | tr -d 'G' || echo 0)"
if [[ "$AVAIL_GB" =~ ^[0-9]+$ && "$AVAIL_GB" -gt 5 ]]; then
  check_pass "Disk space: ${AVAIL_GB}GB available"
else
  check_warn "Low disk space: ${AVAIL_GB}GB available"
fi

# --- GitHub CLI version (warn on retired GraphQL versions < 2.55) ---
if command -v gh >/dev/null 2>&1; then
  GH_VER="$(gh --version 2>/dev/null | head -1 | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -1 || true)"
  if [[ -n "$GH_VER" ]]; then
    GH_MAJ="${GH_VER%%.*}"; GH_REST="${GH_VER#*.}"; GH_MIN="${GH_REST%%.*}"
    if [[ "$GH_MAJ" -lt 2 || ( "$GH_MAJ" -eq 2 && "$GH_MIN" -lt 55 ) ]]; then
      check_warn "gh ${GH_VER} is older than 2.55 ('gh pr edit' may fail on retired GraphQL fields)"
    else
      check_pass "gh ${GH_VER}"
    fi
  fi
fi

echo ""
echo "Results: ${PASS} pass, ${WARN} warn, ${FAIL} fail"
[[ $FAIL -eq 0 ]]
