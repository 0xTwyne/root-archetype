#!/usr/bin/env bash
set -euo pipefail

# Rebuild all generated indexes in this knowledge repository:
#   logs/progress/INDEX.md, notes/INDEX.md, notes/handoffs/INDEX.md,
#   wiki/INDEX.md, and wiki/STALENESS.md.

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
KNOWLEDGE_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd)"

if [[ ! -d "$KNOWLEDGE_ROOT/.git" ]]; then
  echo "build-indexes: knowledge repo has no .git, skipping" >&2
  exit 0
fi

python3 "$SCRIPT_DIR/knowledge.py" --knowledge-dir "$KNOWLEDGE_ROOT" index
