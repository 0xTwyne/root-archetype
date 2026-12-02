#!/usr/bin/env bash
set -euo pipefail

# Thin wrapper — rebuilds all indexes in the knowledge repo via scripts/knowledge.py.
# Usage: bash scripts/build-indexes.sh

_CRSAFE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
while [[ "$_CRSAFE" != "/" && ! -f "$_CRSAFE/scripts/lib/cr-safe-jq.sh" ]]; do
  _CRSAFE="$(dirname "$_CRSAFE")"
done
[[ -f "$_CRSAFE/scripts/lib/cr-safe-jq.sh" ]] && source "$_CRSAFE/scripts/lib/cr-safe-jq.sh"

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd -- "$SCRIPT_DIR/.." && pwd)"

if [[ ! -f "$PROJECT_DIR/.archetype-manifest.json" ]]; then
  echo "build-indexes: no .archetype-manifest.json at $PROJECT_DIR — cannot resolve knowledge repo" >&2
  exit 1
fi

LOG_REPO="$(jq -r '.log_repo_name // empty' "$PROJECT_DIR/.archetype-manifest.json" 2>/dev/null | tr -d '\r' || echo "")"
if [[ -z "$LOG_REPO" ]]; then
  echo "build-indexes: manifest has no log_repo_name — cannot resolve knowledge repo" >&2
  exit 1
fi

KNOWLEDGE_ROOT="$PROJECT_DIR/repos/$LOG_REPO"
if [[ ! -d "$KNOWLEDGE_ROOT/.git" ]]; then
  echo "build-indexes: $LOG_REPO repo not cloned, skipping" >&2
  exit 0
fi

python3 "$PROJECT_DIR/scripts/knowledge.py" --knowledge-dir "$KNOWLEDGE_ROOT" index
