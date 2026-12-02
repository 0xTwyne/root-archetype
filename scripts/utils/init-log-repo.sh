#!/usr/bin/env bash
set -euo pipefail

# Create a knowledge repo for a root-archetype project.
# Called by init-project.sh or standalone.
#
# Usage: init-log-repo.sh <knowledge-repo-path> <project-name> [--team] [--github]

usage() {
  echo "Usage: $0 <knowledge-repo-path> <project-name> [--team] [--github]" >&2
  exit 1
}

[[ $# -lt 2 ]] && usage

LOG_REPO_PATH="$1"
PROJECT_NAME="$2"
shift 2

TEAM_MODE=false
CREATE_GITHUB=false
while [[ $# -gt 0 ]]; do
  case "$1" in
    --team) TEAM_MODE=true; shift ;;
    --github) CREATE_GITHUB=true; shift ;;
    *) echo "Unknown: $1" >&2; usage ;;
  esac
done

LOG_REPO_NAME="$(basename "$LOG_REPO_PATH")"
echo "=== Creating knowledge repo: ${LOG_REPO_NAME} ==="
echo "  Path: ${LOG_REPO_PATH}"

mkdir -p "$LOG_REPO_PATH"
if [[ ! -d "${LOG_REPO_PATH}/.git" ]]; then
  git init "$LOG_REPO_PATH" >/dev/null
  git -C "$LOG_REPO_PATH" checkout -b main 2>/dev/null || true
fi

mkdir -p \
  "$LOG_REPO_PATH/logs/progress" \
  "$LOG_REPO_PATH/notes/handoffs" \
  "$LOG_REPO_PATH/wiki/research/deep-dives" \
  "$LOG_REPO_PATH/scripts"

for _c in concepts repos operations research incidents tooling; do
  mkdir -p "$LOG_REPO_PATH/wiki/$_c"
  touch "$LOG_REPO_PATH/wiki/$_c/.gitkeep"
done

touch \
  "$LOG_REPO_PATH/logs/.gitkeep" \
  "$LOG_REPO_PATH/logs/progress/.gitkeep" \
  "$LOG_REPO_PATH/notes/.gitkeep" \
  "$LOG_REPO_PATH/notes/handoffs/.gitkeep" \
  "$LOG_REPO_PATH/wiki/.gitkeep" \
  "$LOG_REPO_PATH/wiki/research/deep-dives/.gitkeep"

ARCHETYPE_DIR="${ARCHETYPE_DIR:-$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)}"
TEMPLATE_DIR="$ARCHETYPE_DIR/templates/log-repo"

if [[ ! -d "$TEMPLATE_DIR" ]]; then
  echo "ERROR: template directory not found at $TEMPLATE_DIR" >&2
  exit 1
fi

copy_required() {
  local src="$1" dst="$2"
  [[ -f "$src" ]] || { echo "ERROR: required template missing: $src" >&2; return 1; }
  cp "$src" "$dst" || { echo "ERROR: could not copy $src -> $dst" >&2; return 1; }
}

COPY_FAILED=0
copy_required "$ARCHETYPE_DIR/scripts/knowledge.py"              "$LOG_REPO_PATH/scripts/knowledge.py"              || COPY_FAILED=1
copy_required "$TEMPLATE_DIR/scripts/build-indexes.sh"           "$LOG_REPO_PATH/scripts/build-indexes.sh"          || COPY_FAILED=1
copy_required "$TEMPLATE_DIR/wiki/schema.md"                     "$LOG_REPO_PATH/wiki/schema.md"                    || COPY_FAILED=1
copy_required "$TEMPLATE_DIR/wiki/README.md"                     "$LOG_REPO_PATH/wiki/README.md"                    || COPY_FAILED=1
copy_required "$TEMPLATE_DIR/wiki/taxonomy.yaml"                 "$LOG_REPO_PATH/wiki/taxonomy.yaml"                || COPY_FAILED=1
copy_required "$TEMPLATE_DIR/wiki/research/intake_index.yaml"    "$LOG_REPO_PATH/wiki/research/intake_index.yaml"   || COPY_FAILED=1
[[ "$COPY_FAILED" -eq 0 ]] || { echo "ERROR: knowledge repo incomplete — aborting." >&2; exit 1; }

chmod +x "$LOG_REPO_PATH/scripts/build-indexes.sh" "$LOG_REPO_PATH/scripts/knowledge.py"

# Seed AGENTS.md + CLAUDE.md symlink
if [[ -f "$TEMPLATE_DIR/AGENTS.md.tmpl" ]]; then
  sed -e "s|{{LOG_REPO_NAME}}|${LOG_REPO_NAME}|g" \
      -e "s|{{PROJECT_NAME}}|${PROJECT_NAME}|g" \
      "$TEMPLATE_DIR/AGENTS.md.tmpl" > "$LOG_REPO_PATH/AGENTS.md"
  ln -sf AGENTS.md "$LOG_REPO_PATH/CLAUDE.md"
else
  echo "ERROR: required template missing: $TEMPLATE_DIR/AGENTS.md.tmpl" >&2
  exit 1
fi

# Team mode: seed identities.json alias registry
if [[ "$TEAM_MODE" == "true" ]]; then
  if [[ -f "$TEMPLATE_DIR/identities.json.tmpl" ]]; then
    sed -e "s|{{LOG_REPO_NAME}}|${LOG_REPO_NAME}|g" \
        -e "s|{{PROJECT_NAME}}|${PROJECT_NAME}|g" \
        "$TEMPLATE_DIR/identities.json.tmpl" > "$LOG_REPO_PATH/identities.json"
  else
    echo "ERROR: required template missing: $TEMPLATE_DIR/identities.json.tmpl" >&2
    exit 1
  fi
fi

# Single consolidated .gitignore (never overwritten later)
cat > "$LOG_REPO_PATH/.gitignore" << 'GIEOF'
# OS
.DS_Store
Thumbs.db

# Python
__pycache__/
*.pyc

# Per-clone runtime state (never track)
.last_compile
logs/.current_session
.session-identity
.session-stats
GIEOF

# Write README
cat > "$LOG_REPO_PATH/README.md" << READMEEOF
# ${LOG_REPO_NAME}

Knowledge repository for the **${PROJECT_NAME}** governance workspace.

Stores daily progress logs, handoffs, research notes, and the shared compiled
wiki. Freely writable (no branch protections) so checkpoints and wrap-ups push
without PR friction.

## Structure

\`\`\`text
├── AGENTS.md                  # Rules for this repo (CLAUDE.md -> AGENTS.md)
├── logs/
│   ├── progress/<user>/       # Daily progress reports (YYYY-MM-DD.md)
│   ├── progress/INDEX.md      # Generated index
│   └── agent_audit.log        # Coarse task/session audit log (JSONL)
├── notes/
│   ├── <user>/
│   │   ├── handoffs/{active,completed}/
│   │   ├── plans/
│   │   ├── research/
│   │   └── facts.md           # Cross-session facts cache (<= 40 lines)
│   ├── handoffs/INDEX.md      # Generated aggregate handoff index
│   └── INDEX.md               # Generated notes index
└── wiki/                      # Shared compiled wiki
    ├── schema.md              # Frontmatter spec & tag vocabulary
    ├── taxonomy.yaml          # Topic taxonomy
    ├── INDEX.md               # Generated catalog + scope lookup
    ├── STALENESS.md           # Generated staleness report
    ├── concepts/
    ├── repos/
    ├── operations/
    ├── research/
    ├── incidents/
    └── tooling/
\`\`\`

## Usage

Rebuild indexes from the governance root or inside this repo:

\`\`\`bash
bash scripts/build-indexes.sh
\`\`\`
READMEEOF

# Build day-one empty indexes before initial commit
if ! ( cd "$LOG_REPO_PATH" && bash scripts/build-indexes.sh >/dev/null 2>&1 ); then
  echo "WARNING: build-indexes.sh failed on fresh knowledge repo" >&2
fi

cd "$LOG_REPO_PATH"
git add -A || echo "WARNING: git add failed in ${LOG_REPO_PATH}" >&2
if ! git commit -q -m "init: knowledge repo for ${PROJECT_NAME}"; then
  echo "WARNING: initial commit failed in ${LOG_REPO_PATH} (check git identity)" >&2
fi

if [[ "$CREATE_GITHUB" == true ]] && command -v gh >/dev/null 2>&1; then
  echo "  Creating GitHub repo: ${LOG_REPO_NAME}..."
  gh repo create "${LOG_REPO_NAME}" --private --source=. --push 2>/dev/null \
    && echo "  GitHub repo created: ${LOG_REPO_NAME}" \
    || echo "  NOTE: Could not create GitHub repo for knowledge repo."
fi

echo "Knowledge repo created: ${LOG_REPO_PATH}"
cd "$LOG_REPO_PATH" && pwd -P
