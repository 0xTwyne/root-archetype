#!/usr/bin/env bash
set -euo pipefail

# Bootstrap a fresh clone of a governance root into a working state:
#   1. Clone registered child repos (including the knowledge repo) from repos/repos.json
#   2. Install engine-agnostic git pre-commit hook (core.hooksPath -> scripts/githooks)
#   3. Verify core governance files and clones
#
# Safe to re-run. `.claude/`, `AGENTS.md`, and `CLAUDE.md` are tracked in git —
# nothing is generated.
#
# Usage:
#   bash scripts/bootstrap.sh [--skip-clone]

_CRSAFE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
while [[ "$_CRSAFE" != "/" && ! -f "$_CRSAFE/scripts/lib/cr-safe-jq.sh" ]]; do
  _CRSAFE="$(dirname "$_CRSAFE")"
done
[[ -f "$_CRSAFE/scripts/lib/cr-safe-jq.sh" ]] && source "$_CRSAFE/scripts/lib/cr-safe-jq.sh"

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

MANIFEST="$ROOT_DIR/.archetype-manifest.json"
REPOS_MANIFEST="$ROOT_DIR/repos/repos.json"

manifest_value() {
  local jq_path="$1" fallback="$2" value=""
  if [[ -f "$MANIFEST" ]] && command -v jq >/dev/null 2>&1; then
    value="$(jq -r "$jq_path // empty" "$MANIFEST" 2>/dev/null || echo "")"
  fi
  echo "${value:-$fallback}"
}

SKIP_CLONE=false
while [[ $# -gt 0 ]]; do
  case "$1" in
    --skip-clone) SKIP_CLONE=true; shift ;;
    --engine) shift 2 ;; # deprecated no-op for back-compat
    -h|--help) echo "Usage: $0 [--skip-clone]"; exit 0 ;;
    *) echo "Unknown option: $1" >&2; exit 1 ;;
  esac
done

WARNINGS=()
WARN_COUNT=0
warn() { WARNINGS+=("$1"); WARN_COUNT=$((WARN_COUNT + 1)); }

echo "=== $(basename "$ROOT_DIR") bootstrap ==="
echo "Root: $ROOT_DIR"
echo "Mode: $(manifest_value '.collaboration_mode' 'team')"
echo ""

# --- 1. Clone child repos ---
echo "--- 1/3 Child repos ---"
if [[ "$SKIP_CLONE" == "true" ]]; then
  echo "  Skipped (--skip-clone)."
elif [[ ! -f "$REPOS_MANIFEST" ]]; then
  echo "  No repos/repos.json — nothing to clone."
elif ! command -v jq >/dev/null 2>&1; then
  echo "  jq not installed — cannot read repos/repos.json."
  warn "Install jq, then re-run to clone repos in repos/repos.json"
else
  REPO_LINES=()
  while IFS= read -r line; do
    [[ -n "$line" ]] && REPO_LINES+=("$line")
  done < <(jq -r '.repos[]? | select(.clone_url != null and .clone_url != "") | "\(.name)\t\(.clone_url)"' "$REPOS_MANIFEST" 2>/dev/null || true)

  if [[ ${#REPO_LINES[@]} -eq 0 ]]; then
    echo "  No cloneable repos listed in repos/repos.json."
  else
    if command -v gh >/dev/null 2>&1 && ! gh auth status >/dev/null 2>&1; then
      warn "gh is installed but not authenticated — run 'gh auth login' before cloning private repos"
    fi
    mkdir -p "$ROOT_DIR/repos"
    for line in "${REPO_LINES[@]}"; do
      name="${line%%$'\t'*}"
      url="${line#*$'\t'}"
      dest="$ROOT_DIR/repos/$name"
      if [[ -d "$dest/.git" ]]; then
        echo "  $name: already cloned"
        continue
      fi
      if [[ -d "$dest" && -n "$(ls -A "$dest" 2>/dev/null)" ]]; then
        echo "  $name: directory exists but is not a git repo — leaving alone"
        warn "repos/$name exists but is not a git clone; resolve manually"
        continue
      fi
      echo "  $name: cloning..."
      clone_err=""
      if [[ "$url" == *github.com* ]] && command -v gh >/dev/null 2>&1; then
        clone_err="$(GIT_TERMINAL_PROMPT=0 gh repo clone "$url" "$dest" -- --quiet 2>&1)" || clone_err="${clone_err:-clone failed}"
      else
        clone_err="$(GIT_TERMINAL_PROMPT=0 git clone --quiet "$url" "$dest" 2>&1)" || clone_err="${clone_err:-clone failed}"
      fi
      if [[ -d "$dest/.git" ]]; then
        echo "  $name: ok"
      else
        echo "  $name: CLONE FAILED"
        [[ -n "$clone_err" ]] && printf '%s\n' "$clone_err" | sed 's/^/    /'
        warn "Could not clone $name from $url"
      fi
    done
  fi
fi
echo ""

# --- 2. Engine-agnostic git hooks ---
echo "--- 2/3 Git hooks ---"
if [[ -d "$ROOT_DIR/scripts/githooks" ]]; then
  if git -C "$ROOT_DIR" config core.hooksPath scripts/githooks; then
    chmod +x "$ROOT_DIR/scripts/githooks/"* 2>/dev/null || true
    echo "  core.hooksPath -> scripts/githooks"
  else
    warn "could not set core.hooksPath"
  fi
fi
_BOOT_LOG_REPO="$(manifest_value '.log_repo_name' '')"
if [[ -n "$_BOOT_LOG_REPO" && -d "$ROOT_DIR/repos/$_BOOT_LOG_REPO/.githooks" ]]; then
  git -C "$ROOT_DIR/repos/$_BOOT_LOG_REPO" config core.hooksPath .githooks 2>/dev/null || true
  git -C "$ROOT_DIR/repos/$_BOOT_LOG_REPO" config core.fileMode false 2>/dev/null || true
  chmod +x "$ROOT_DIR/repos/$_BOOT_LOG_REPO/.githooks/"* 2>/dev/null || true
  echo "  knowledge core.hooksPath -> .githooks"
fi
echo ""

# --- 3. Verify ---
echo "--- 3/3 Verification ---"
check_path() {
  local label="$1" path="$2"
  if [[ -e "$ROOT_DIR/$path" ]]; then
    echo "  ok    $label"
  else
    echo "  MISS  $label ($path)"
    warn "Missing: $path"
  fi
}

check_path "agent instructions" "AGENTS.md"
check_path "Claude symlink"     "CLAUDE.md"
check_path "hook settings"      ".claude/settings.json"
check_path "skills directory"   ".claude/skills"

if [[ -f "$REPOS_MANIFEST" ]] && command -v jq >/dev/null 2>&1; then
  while IFS= read -r _name; do
    [[ -n "$_name" ]] || continue
    if [[ -d "$ROOT_DIR/repos/$_name/.git" ]]; then
      echo "  ok    child repo repos/$_name"
    else
      echo "  MISS  child repo repos/$_name is not cloned"
      warn "repos/$_name is not cloned — re-run without --skip-clone"
    fi
  done < <(jq -r '.repos[]? | select(.clone_url != null and .clone_url != "") | .name' "$REPOS_MANIFEST" 2>/dev/null || true)
fi

LOG_REPO_NAME="$(manifest_value '.log_repo_name' '')"
if [[ -n "$LOG_REPO_NAME" ]]; then
  if [[ -d "$ROOT_DIR/repos/$LOG_REPO_NAME/.git" ]]; then
    echo "  ok    knowledge repo repos/$LOG_REPO_NAME"
  else
    echo "  MISS  knowledge repo repos/$LOG_REPO_NAME"
    warn "Knowledge repo repos/$LOG_REPO_NAME is missing."
  fi
fi

echo ""
if [[ "$WARN_COUNT" -gt 0 ]]; then
  echo "=== Bootstrap finished with $WARN_COUNT warning(s) ==="
  for w in "${WARNINGS[@]}"; do echo "  - $w"; done
  exit 1
fi

echo "=== Bootstrap complete ==="
echo "Read AGENTS.md or run: bash scripts/session/health_check.sh"
