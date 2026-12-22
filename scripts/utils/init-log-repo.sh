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
copy_required "$TEMPLATE_DIR/wiki/research/intake-config.json"   "$LOG_REPO_PATH/wiki/research/intake-config.json"  || COPY_FAILED=1
copy_required "$TEMPLATE_DIR/wiki/research/stack_capabilities.yaml" "$LOG_REPO_PATH/wiki/research/stack_capabilities.yaml" || COPY_FAILED=1
copy_required "$TEMPLATE_DIR/wiki/research/cross-reference-map.md"  "$LOG_REPO_PATH/wiki/research/cross-reference-map.md"  || COPY_FAILED=1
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

# Lightweight pre-commit guard for the knowledge repo (blocks oversized media/
# dataset blobs and staged secrets even when committing directly in the repo).
mkdir -p "$LOG_REPO_PATH/.githooks"
cat > "$LOG_REPO_PATH/.githooks/pre-commit" << 'KHOOKEOF'
#!/usr/bin/env bash
set -euo pipefail

if [[ "${ARCHETYPE_SKIP_GUARDS:-0}" == "1" ]]; then
  exit 0
fi

MAX_BLOB_BYTES="${PRECOMMIT_MAX_BLOB_BYTES:-5242880}"
MAX_STAGED_FILES="${PRECOMMIT_MAX_STAGED_FILES:-500}"

mapfile -d '' STAGED_ARR < <(git diff --cached --name-only --diff-filter=ACMR -z)
(( ${#STAGED_ARR[@]} == 0 )) && exit 0

if (( ${#STAGED_ARR[@]} > MAX_STAGED_FILES )); then
  echo "knowledge pre-commit: BLOCKED — ${#STAGED_ARR[@]} staged files exceeds cap (${MAX_STAGED_FILES})." >&2
  exit 1
fi

declare -A BLOB_FOR_PATH=()
declare -A SIZE_FOR_BLOB=()
SHAS=()
while IFS= read -r -d '' entry; do
  meta="${entry%%$'\t'*}"
  file="${entry#*$'\t'}"
  rest="${meta#* }"
  blob_sha="${rest%% *}"
  if [[ -n "$blob_sha" ]]; then
    BLOB_FOR_PATH["$file"]="$blob_sha"
    SHAS+=("$blob_sha")
  fi
done < <(git ls-files --stage -z -- "${STAGED_ARR[@]}")

if (( ${#SHAS[@]} > 0 )); then
  while read -r blob_sha size; do
    [[ -n "$blob_sha" && -n "$size" ]] || continue
    SIZE_FOR_BLOB["$blob_sha"]="$size"
  done < <(printf '%s\n' "${SHAS[@]}" | git cat-file --batch-check='%(objectname) %(objectsize)' 2>/dev/null)
fi

BLOAT=0
for f in "${STAGED_ARR[@]}"; do
  sha="${BLOB_FOR_PATH[$f]:-}"
  size="${SIZE_FOR_BLOB[$sha]:-0}"
  if (( size > MAX_BLOB_BYTES )); then
    echo "knowledge pre-commit: BLOCKED — '$f' is $((size / 1024)) KB (exceeds $((MAX_BLOB_BYTES / 1024)) KB cap)." >&2
    BLOAT=1
    continue
  fi
  low="${f,,}"
  case "$low" in
    *.mov|*.mp4|*.avi|*.mkv|*.zip|*.tar.gz|*.tgz|*.7z|*.parquet|*.sqlite|*.sqlite3|*.db|*.gguf|*.safetensors)
      echo "knowledge pre-commit: BLOCKED — '$f' matches binary/media denylist. Keep large media/data outside git." >&2
      BLOAT=1
      ;;
  esac
done
if [[ "$BLOAT" -eq 1 ]]; then
  echo "knowledge pre-commit: unstage large/binary files or override with ARCHETYPE_SKIP_GUARDS=1." >&2
  exit 1
fi

# Secret scan via parent root scanner if nested under repos/<knowledge>/
ROOT_SCANNER="$(cd -- "$(git rev-parse --show-toplevel)/../.." 2>/dev/null && pwd)/scripts/utils/scan-staged-secrets.sh"
if [[ -f "$ROOT_SCANNER" ]]; then
  if ! bash "$ROOT_SCANNER"; then
    echo "knowledge pre-commit: staged-diff secret scan failed — commit refused." >&2
    exit 1
  fi
fi

exit 0
KHOOKEOF
chmod +x "$LOG_REPO_PATH/.githooks/pre-commit"
git -C "$LOG_REPO_PATH" config core.hooksPath .githooks 2>/dev/null || true
git -C "$LOG_REPO_PATH" config core.fileMode false 2>/dev/null || true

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
