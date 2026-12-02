#!/usr/bin/env bash
set -euo pipefail

# Commit explicit file paths using a private GIT_INDEX_FILE seeded from HEAD.
#
# Safe for concurrent sessions sharing one working tree: never touches the
# shared .git/index and refuses directories or empty path lists so unrelated
# edits from another session are never accidentally swept into a commit.
#
# Usage:
#   scripts/utils/commit-paths.sh [-C <repo>] -m "<message>" -- <file1> [file2 ...]

REPO_DIR="."
MSG=""
FILES=()

usage() {
  echo "Usage: $0 [-C <repo>] -m \"<message>\" -- <file1> [file2 ...]" >&2
  exit 2
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    -C) REPO_DIR="${2:-}"; shift 2 ;;
    -m) MSG="${2:-}"; shift 2 ;;
    --) shift; FILES=("$@"); break ;;
    -h|--help) usage ;;
    *) echo "commit-paths: unknown option '$1' (pass file paths after --)" >&2; usage ;;
  esac
done

[[ -n "$MSG" && ${#FILES[@]} -gt 0 ]] || usage

REPO_ROOT="$(git -C "$REPO_DIR" rev-parse --show-toplevel)"

# Refuse directories and wildcards so staging stays strictly explicit
for f in "${FILES[@]}"; do
  if [[ "$f" == "." || "$f" == ".." || "$f" == *"*"* ]]; then
    echo "commit-paths: ERROR — refusing broad path '$f'; list explicit files" >&2
    exit 2
  fi
  if [[ -d "$REPO_ROOT/$f" && ! -L "$REPO_ROOT/$f" ]]; then
    echo "commit-paths: ERROR — refusing directory '$f'; list explicit files" >&2
    exit 2
  fi
done

TMPIDX="$(mktemp)"
cleanup() { rm -f "$TMPIDX"; }
trap cleanup EXIT

# Seed private index from HEAD (or empty index on an unborn branch)
rm -f "$TMPIDX"
if git -C "$REPO_ROOT" rev-parse --verify HEAD >/dev/null 2>&1; then
  GIT_INDEX_FILE="$TMPIDX" git -C "$REPO_ROOT" read-tree HEAD
fi

# Stage only the explicit files (including deletions via -A on the pathspec)
GIT_INDEX_FILE="$TMPIDX" git -C "$REPO_ROOT" add -A -- "${FILES[@]}"

if GIT_INDEX_FILE="$TMPIDX" git -C "$REPO_ROOT" diff --cached --quiet; then
  echo "commit-paths: no changes in specified path(s) — nothing to commit" >&2
  exit 1
fi

GIT_INDEX_FILE="$TMPIDX" git -C "$REPO_ROOT" commit -m "$MSG"
