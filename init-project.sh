#!/usr/bin/env bash
set -euo pipefail

# Root-Archetype Project Initializer
# Usage: ./init-project.sh <project-name> [options]
#
# Default: in-place init (CWD is the cloned archetype, transforms in place)
# Copy:    --copy-to <path>  scaffolds into a target directory

_CRSAFE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
while [[ "$_CRSAFE" != "/" && ! -f "$_CRSAFE/scripts/lib/cr-safe-jq.sh" ]]; do
  _CRSAFE="$(dirname "$_CRSAFE")"
done
[[ -f "$_CRSAFE/scripts/lib/cr-safe-jq.sh" ]] && source "$_CRSAFE/scripts/lib/cr-safe-jq.sh"

usage() {
  cat <<'USAGE'
Usage: init-project.sh <project-name> [options]

Options:
  --team                   Multi-collaborator setup: MAINTAINERS.json, identities.json, per-user isolation (default)
  --solo                   Lean solo / multi-session setup (omits MAINTAINERS.json and identities.json)
  --mode <team|solo>       Explicit collaboration mode (if omitted interactively, prompts [Y/n])
  --copy-to <path>         Scaffold into target directory (default: in-place)
  --guided                 Drop .needs-init marker for interactive post-init wizard
  --repos <list>           Comma-separated child repos (name:path pairs)
  --description <text>     Short project description
  --knowledge-repo <path>  Custom knowledge repo path (default: repos/<name>-knowledge)
  --intake-mode <full|quick> Research-intake default mode (default: full 4-stage pipeline)
  --intake-waves <0..4>    Max Stage-2 deep-dive waves (default: 2, accept-all-recommended)
  --force                  Allow in-place init with uncommitted changes

Examples:
  git clone <archetype-url> my-project && cd my-project
  ./init-project.sh my-project
  ./init-project.sh my-project --team --repos "api:/path/to/api,web:/path/to/web"
  ./init-project.sh my-project --solo --copy-to /path/to/target
USAGE
  exit 1
}

[[ $# -lt 1 ]] && usage

PROJECT_NAME="$1"; shift
COPY_TO="" REPOS="" GUIDED=false DESCRIPTION="" FORCE=false LOG_REPO_OVERRIDE="" COLLAB_MODE="" INTAKE_MODE="" INTAKE_WAVES=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --solo) COLLAB_MODE="solo"; shift ;;
    --team) COLLAB_MODE="team"; shift ;;
    --mode) COLLAB_MODE="${2:-}"; shift 2 ;;
    --copy-to) COPY_TO="${2:-}"; shift 2 ;;
    --guided) GUIDED=true; shift ;;
    --repos) REPOS="${2:-}"; shift 2 ;;
    --description) DESCRIPTION="${2:-}"; shift 2 ;;
    --knowledge-repo|--log-repo) LOG_REPO_OVERRIDE="${2:-}"; shift 2 ;;
    --intake-mode) INTAKE_MODE="${2:-}"; shift 2 ;;
    --intake-waves) INTAKE_WAVES="${2:-}"; shift 2 ;;
    --engine)
      echo "NOTE: --engine is deprecated; AGENTS.md + CLAUDE.md symlink supports all harnesses simultaneously." >&2
      shift 2
      ;;
    --force) FORCE=true; shift ;;
    -h|--help) usage ;;
    *) echo "Unknown option: $1" >&2; usage ;;
  esac
done

# Interactive prompt when collaboration mode wasn't passed explicitly (defaults to team)
if [[ -z "$COLLAB_MODE" ]]; then
  if [[ -t 0 ]]; then
    read -r -p "Will multiple collaborators share this repo? [Y/n] (Y = team scoping & MAINTAINERS.json [default]; n = lean solo setup): " _reply || _reply=""
    case "${_reply,,}" in
      n|no) COLLAB_MODE="solo" ;;
      *)    COLLAB_MODE="team" ;;
    esac
  else
    COLLAB_MODE="team"
  fi
fi

case "$COLLAB_MODE" in
  solo|team) ;;
  *) echo "ERROR: Invalid mode '${COLLAB_MODE}'. Expected: solo or team" >&2; exit 1 ;;
esac

ARCHETYPE_DIR="$(cd "$(dirname "$0")" && pwd)"

# --- Auto-detect maintainer identity ---
GH_USER=""; MAINTAINER_EMAIL=""
if command -v gh >/dev/null 2>&1 && gh auth status >/dev/null 2>&1; then
  GH_USER="$(gh api user --jq '.login' 2>/dev/null || true)"
  MAINTAINER_EMAIL="$(gh api user --jq '.email // empty' 2>/dev/null || true)"
fi
[[ -z "$MAINTAINER_EMAIL" ]] && MAINTAINER_EMAIL="$(git config user.email 2>/dev/null || true)"
[[ -z "$MAINTAINER_EMAIL" ]] && { echo "ERROR: Cannot detect email. Set git config user.email" >&2; exit 1; }

CODEOWNER="${MAINTAINER_EMAIL}"
[[ -n "$GH_USER" ]] && CODEOWNER="@${GH_USER}"

ARCHETYPE_VERSION="$(cd "$ARCHETYPE_DIR" && git rev-parse HEAD 2>/dev/null || echo unknown)"

# --- Populate target project directory ---
if [[ -z "$COPY_TO" ]]; then
  [[ -d "${ARCHETYPE_DIR}/agents/shared" && -d "${ARCHETYPE_DIR}/scripts/hooks" ]] || \
    { echo "ERROR: CWD does not look like a root-archetype clone." >&2; exit 1; }
  if [[ "$FORCE" != true && -d "${ARCHETYPE_DIR}/.git" ]]; then
    [[ -z "$(git -C "$ARCHETYPE_DIR" diff --name-only HEAD 2>/dev/null)" ]] || \
      { echo "ERROR: Uncommitted changes. Commit/stash first, or pass --force." >&2; exit 1; }
  fi
  PROJECT_ROOT="$ARCHETYPE_DIR"
  rm -rf "${PROJECT_ROOT}/.git"
  git init "$PROJECT_ROOT" >/dev/null
  git -C "$PROJECT_ROOT" checkout -b main 2>/dev/null || true
  rm -f notes/handoffs/INDEX.md .promoted-sources 2>/dev/null || true
  find logs/progress -mindepth 2 -name '*.md' -delete 2>/dev/null || true
  find logs/audit -mindepth 2 -type f -delete 2>/dev/null || true
  find notes -mindepth 2 -path '*/handoffs/*' -name '*.md' -delete 2>/dev/null || true
else
  PROJECT_ROOT="$COPY_TO"
  mkdir -p "$PROJECT_ROOT"
  if [[ ! -d "${PROJECT_ROOT}/.git" ]]; then
    git init "$PROJECT_ROOT" >/dev/null
    git -C "$PROJECT_ROOT" checkout -b main 2>/dev/null || true
  fi
  # Preserve symlinks (CLAUDE.md -> AGENTS.md) with cp -P
  (cd "$ARCHETYPE_DIR" && git ls-files -z 2>/dev/null || find . -maxdepth 6 \( -type f -o -type l \) -not -path './.git/*' -print0) | \
    grep -zvE '^(logs/progress/.+\.md|logs/audit/.+|notes/.+/handoffs/|notes/handoffs/INDEX\.md|\.promoted-sources)$' | \
    (cd "$ARCHETYPE_DIR" && xargs -0 -I{} bash -c '
      src="{}"
      [[ -f "$src" || -L "$src" ]] || exit 0
      dst="'"$PROJECT_ROOT"'/$src"
      mkdir -p "$(dirname "$dst")"
      cp -P "$src" "$dst"
    ')
fi

echo "=== Root-Archetype Project Initializer ==="
echo "Project: ${PROJECT_NAME} | Mode: ${COLLAB_MODE} ($([[ -z "$COPY_TO" ]] && echo in-place || echo copy))"
echo "User:    ${MAINTAINER_EMAIL}${GH_USER:+ (${GH_USER})}"

cd "$PROJECT_ROOT"
PROJECT_ROOT="$(pwd -P)"

# Ensure executable bits on all scripts
find scripts -type f \( -name '*.sh' -o -name '*.py' -o -path 'scripts/githooks/*' \) -exec chmod +x {} + 2>/dev/null || true
# Ensure CLAUDE.md remains a symlink to AGENTS.md
ln -sf AGENTS.md CLAUDE.md

# --- Template substitution ---
substitute() {
  local f="$1"
  [[ -f "$f" && ! -L "$f" ]] || return 0
  sed -i \
    -e "s|{{PROJECT_NAME}}|${PROJECT_NAME}|g" \
    -e "s|{{PROJECT_ROOT}}|${PROJECT_ROOT}|g" \
    -e "s|{{MAINTAINER_EMAIL}}|${MAINTAINER_EMAIL}|g" \
    -e "s|{{CODEOWNER}}|${CODEOWNER}|g" \
    -e "s|{{DESCRIPTION}}|${DESCRIPTION}|g" "$f"
}
for f in AGENTS.md README.md MAINTAINERS.json .github/CODEOWNERS .devcontainer/devcontainer.json; do
  substitute "$f"
done

# --- Solo vs. Team configuration ---
if [[ "$COLLAB_MODE" == "solo" ]]; then
  rm -f MAINTAINERS.json
  if [[ -f .github/CODEOWNERS ]]; then
    sed -i '/\/MAINTAINERS\.json/d' .github/CODEOWNERS
  fi
fi

# --- Ensure directory skeletons ---
mkdir -p logs notes local repos secrets tmp 2>/dev/null || true
touch local/.gitkeep repos/.gitkeep secrets/.gitkeep tmp/.gitkeep 2>/dev/null || true

# --- Create knowledge repo ---
LOG_REPO_PATH="${LOG_REPO_OVERRIDE:-${PROJECT_ROOT}/repos/${PROJECT_NAME}-knowledge}"
LOG_REPO_NAME="$(basename "$LOG_REPO_PATH")"
echo ""
echo "Creating knowledge repo: ${LOG_REPO_NAME}"
echo "  Path: ${LOG_REPO_PATH}"

export ARCHETYPE_LOG_REPO="$LOG_REPO_PATH"
INIT_LOG_ARGS=()
[[ "$COLLAB_MODE" == "team" ]] && INIT_LOG_ARGS+=(--team)
[[ -n "$GH_USER" ]] && command -v gh >/dev/null 2>&1 && INIT_LOG_ARGS+=(--github)

bash scripts/utils/init-log-repo.sh "$LOG_REPO_PATH" "$PROJECT_NAME" "${INIT_LOG_ARGS[@]}" || {
  echo "WARNING: Knowledge repo creation failed at ${LOG_REPO_PATH}" >&2
}

# Register knowledge repo as a child repo (--no-scaffold since it has its own AGENTS.md)
if [[ -d "$LOG_REPO_PATH" ]]; then
  # Apply optional research-intake CLI overrides to seeded intake-config.json
  INTAKE_CFG="$LOG_REPO_PATH/wiki/research/intake-config.json"
  if [[ -f "$INTAKE_CFG" && ( -n "$INTAKE_MODE" || -n "$INTAKE_WAVES" ) ]]; then
    if [[ -n "$INTAKE_MODE" && "$INTAKE_MODE" != "full" && "$INTAKE_MODE" != "quick" ]]; then
      echo "ERROR: Invalid --intake-mode '${INTAKE_MODE}'. Expected: full or quick" >&2; exit 1
    fi
    if [[ -n "$INTAKE_WAVES" && ! "$INTAKE_WAVES" =~ ^[0-4]$ ]]; then
      echo "ERROR: Invalid --intake-waves '${INTAKE_WAVES}'. Expected integer 0..4" >&2; exit 1
    fi
    jq --arg m "$INTAKE_MODE" --arg w "$INTAKE_WAVES" \
      '(if $m != "" then .mode = $m else . end) | (if $w != "" then .stage2.max_waves = ($w | tonumber) else . end)' \
      "$INTAKE_CFG" > "${INTAKE_CFG}.tmp" && mv "${INTAKE_CFG}.tmp" "$INTAKE_CFG"
  fi

  bash scripts/repos/register-repo.sh "$LOG_REPO_NAME" "$LOG_REPO_PATH" \
    --purpose "Progress logs, handoffs, research notes, compiled wiki" \
    --no-scaffold >/dev/null 2>&1 || true

  if [[ -n "$(git -C "$LOG_REPO_PATH" status --porcelain 2>/dev/null)" ]]; then
    git -C "$LOG_REPO_PATH" add -A >/dev/null 2>&1 || true
    git -C "$LOG_REPO_PATH" commit -q -m "init: register ${LOG_REPO_NAME}" >/dev/null 2>&1 || true
  fi
fi

if ! grep -qF "repos/${LOG_REPO_NAME}/" .gitignore 2>/dev/null; then
  {
    echo ""
    echo "# Knowledge repo (nested git repo — tracked separately)"
    echo "repos/${LOG_REPO_NAME}/"
  } >> .gitignore
fi

cat > logs/README.md << 'STUBEOF'
# Logs

Progress logs and audit records live in the **knowledge repo** (`repos/<log_repo_name>/logs/`).
This directory exists in the root repo as a stub only.
STUBEOF

cat > notes/README.md << 'STUBEOF'
# Notes

Per-user notes, handoffs, plans, and facts live in the **knowledge repo** (`repos/<log_repo_name>/notes/`).
This directory exists in the root repo as a stub only.
STUBEOF

# --- Register child repos passed via --repos ---
if [[ -n "$REPOS" ]]; then
  IFS=',' read -ra REPO_PAIRS <<< "$REPOS"
  for pair in "${REPO_PAIRS[@]}"; do
    IFS=':' read -r rname rpath <<< "$pair"
    rname="$(printf '%s' "$rname" | xargs)"
    rpath="$(printf '%s' "$rpath" | xargs)"
    [[ -n "$rname" && -n "$rpath" ]] || continue
    bash scripts/repos/register-repo.sh "$rname" "$rpath" >/dev/null 2>&1 || true
  done
fi
sed -i '/{{REPO_MAP_ROWS}}/d' AGENTS.md 2>/dev/null || true

# --- Write archetype manifest ---
jq -n \
  --arg mode "$COLLAB_MODE" \
  --arg origin "$ARCHETYPE_DIR" \
  --arg version "$ARCHETYPE_VERSION" \
  --arg init_date "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
  --arg log_repo "$LOG_REPO_NAME" \
  --arg project "$PROJECT_NAME" \
  --arg root "$PROJECT_ROOT" \
  --arg email "$MAINTAINER_EMAIL" \
  --arg gh "$GH_USER" \
  --arg desc "$DESCRIPTION" \
  '{
    collaboration_mode: $mode,
    archetype_origin: $origin,
    archetype_version: $version,
    init_date: $init_date,
    log_repo_name: $log_repo,
    template_values: {
      PROJECT_NAME: $project,
      PROJECT_ROOT: $root,
      MAINTAINER_EMAIL: $email,
      GH_USER: $gh,
      description: $desc
    }
  }' > .archetype-manifest.json

# --- Guided mode marker ---
if [[ "$GUIDED" == true ]]; then
  if [[ "$COLLAB_MODE" == "team" ]]; then
    STEPS_JSON='["description","repos","team","secrets","taxonomy","hooks","finalize"]'
  else
    STEPS_JSON='["description","repos","secrets","taxonomy","hooks","finalize"]'
  fi
  jq -n \
    --arg project "$PROJECT_NAME" \
    --arg created "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
    --arg mode "$COLLAB_MODE" \
    --argjson steps "$STEPS_JSON" \
    '{project_name:$project, created:$created, collaboration_mode:$mode, init_mode:"guided", steps_remaining:$steps}' \
    > .needs-init
  echo ""
  echo "Guided mode: .needs-init created. Start an agent session and run the init-wizard skill."
fi

# --- Generate concrete README (non-guided mode) ---
if [[ "$GUIDED" != true && -x scripts/utils/generate-readme.sh ]]; then
  bash scripts/utils/generate-readme.sh --project-dir "$PROJECT_ROOT" >/dev/null 2>&1 || true
fi

# --- Install engine-agnostic git pre-commit hook ---
git -C "$PROJECT_ROOT" config core.hooksPath scripts/githooks 2>/dev/null || true

# --- Initial commit in root repo (before optional GitHub repo creation) ---
if ! git -C "$PROJECT_ROOT" rev-parse --verify HEAD >/dev/null 2>&1; then
  git -C "$PROJECT_ROOT" add -A >/dev/null 2>&1 || true
  git -C "$PROJECT_ROOT" commit -q -m "init: scaffold ${PROJECT_NAME} (${COLLAB_MODE} mode)" >/dev/null 2>&1 || true
fi

# --- Optional GitHub repo creation (now that an initial commit exists) ---
if [[ -n "$GH_USER" ]] && command -v gh >/dev/null 2>&1; then
  echo "Creating GitHub repo: ${GH_USER}/${PROJECT_NAME}..."
  gh repo create "${PROJECT_NAME}" --private --source=. --push 2>/dev/null \
    && echo "Origin set to: https://github.com/${GH_USER}/${PROJECT_NAME}" \
    || echo "NOTE: Could not create GitHub repo. Set origin manually."
else
  echo "NOTE: gh CLI not authenticated. Set origin manually: git remote add origin <url>"
fi

# --- Post-init validation ---
echo ""
WARN=0
for check in agents/shared:d .claude/skills:d scripts/hooks:d AGENTS.md:f CLAUDE.md:e .claude/settings.json:f .github/CODEOWNERS:f; do
  path="${check%%:*}"; kind="${check##*:}"
  case "$kind" in
    d) [[ -d "$path" ]] || { echo "  WARN: Missing directory $path"; WARN=1; } ;;
    f) [[ -f "$path" ]] || { echo "  WARN: Missing file $path"; WARN=1; } ;;
    e) [[ -e "$path" ]] || { echo "  WARN: Missing $path"; WARN=1; } ;;
  esac
done

if [[ "$COLLAB_MODE" == "team" && ! -f MAINTAINERS.json ]]; then
  echo "  WARN: Missing MAINTAINERS.json in team mode"; WARN=1
fi

if [[ ! -d "$LOG_REPO_PATH/.git" ]]; then
  echo "  WARN: Knowledge repo not found at ${LOG_REPO_PATH}"; WARN=1
else
  LOG_MISSING=""
  for _needed in AGENTS.md CLAUDE.md README.md wiki/schema.md wiki/research/intake-config.json scripts/knowledge.py scripts/build-indexes.sh; do
    [[ -e "$LOG_REPO_PATH/$_needed" ]] || LOG_MISSING+=" $_needed"
  done
  if [[ "$COLLAB_MODE" == "team" && ! -f "$LOG_REPO_PATH/identities.json" ]]; then
    LOG_MISSING+=" identities.json"
  fi
  for _needed_dir in logs/progress notes wiki; do
    [[ -d "$LOG_REPO_PATH/$_needed_dir" ]] || LOG_MISSING+=" $_needed_dir/"
  done
  if ! git -C "$LOG_REPO_PATH" rev-parse HEAD >/dev/null 2>&1; then
    LOG_MISSING+=" (no initial commit)"
  fi
  if [[ -z "$LOG_MISSING" ]]; then
    echo "  Knowledge repo: OK (repos/${LOG_REPO_NAME}/)"
  else
    echo "  WARN: Knowledge repo incomplete —${LOG_MISSING}"; WARN=1
  fi
fi

[[ $WARN -eq 0 ]] && echo "Validation passed." || echo "Validation completed with warnings."
echo ""
echo "=== Initialized: ${PROJECT_NAME} (mode: ${COLLAB_MODE}) ==="
echo "  Root repo:      ${PROJECT_ROOT}"
echo "  Knowledge repo: ${LOG_REPO_PATH}"
