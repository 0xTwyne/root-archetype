#!/usr/bin/env bash
# test_safety_guards.sh — regression tests for core runtime hooks, pre-commit, and commit-paths.
set -uo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/../../.." && pwd)"
SB="$(mktemp -d)"
trap 'rm -rf "$SB"' EXIT

pass=0; fail=0
ok()  { pass=$((pass + 1)); printf '  ok   %s\n' "$1"; }
bad() { fail=$((fail + 1)); printf '  FAIL %s\n       %s\n' "$1" "${2:-}"; }

# --- 1. check_secrets_read.sh (Glob bug regression + Read/Bash + .secretpaths exemption) ---
echo "=== 1. check_secrets_read.sh ==="
out="$(printf '%s' '{"tool_name":"Glob","tool_input":{"pattern":"*.md"}}' \
  | CLAUDE_PROJECT_DIR="$REPO_ROOT" bash "$REPO_ROOT/scripts/hooks/check_secrets_read.sh" 2>&1)"
rc=$?
[[ $rc -eq 0 ]] && ok "Glob *.md allowed cleanly (no local-outside-function crash)" \
  || bad "Glob *.md failed (rc=$rc)" "$out"

out="$(printf '%s' '{"tool_name":"Glob","tool_input":{"pattern":"secrets/*"}}' \
  | CLAUDE_PROJECT_DIR="$REPO_ROOT" bash "$REPO_ROOT/scripts/hooks/check_secrets_read.sh" 2>&1)"
rc=$?
[[ $rc -eq 2 && -n "$out" ]] && ok "Glob secrets/* blocked on stderr (exit 2)" \
  || bad "Glob secrets/* want exit 2 + stderr (got rc=$rc out=$out)"

out="$(printf '%s' '{"tool_name":"Read","tool_input":{"file_path":"secrets/prod.key"}}' \
  | CLAUDE_PROJECT_DIR="$REPO_ROOT" bash "$REPO_ROOT/scripts/hooks/check_secrets_read.sh" 2>&1)"
rc=$?
[[ $rc -eq 2 && -n "$out" ]] && ok "Read secrets/prod.key blocked on stderr (exit 2)" \
  || bad "Read secrets/prod.key want exit 2 (got rc=$rc)"

out="$(printf '%s' '{"tool_name":"Read","tool_input":{"file_path":"secrets/.secretpaths"}}' \
  | CLAUDE_PROJECT_DIR="$REPO_ROOT" bash "$REPO_ROOT/scripts/hooks/check_secrets_read.sh" 2>&1)"
rc=$?
[[ $rc -eq 0 ]] && ok "Read secrets/.secretpaths allowed (tracked config exempt)" \
  || bad "Read secrets/.secretpaths blocked (rc=$rc)" "$out"

out="$(printf '%s' '{"tool_name":"Bash","tool_input":{"command":"cat secrets/api.env"}}' \
  | CLAUDE_PROJECT_DIR="$REPO_ROOT" bash "$REPO_ROOT/scripts/hooks/check_secrets_read.sh" 2>&1)"
rc=$?
[[ $rc -eq 2 ]] && ok "Bash cat secrets/api.env blocked (exit 2)" \
  || bad "Bash cat secrets/api.env want exit 2 (got rc=$rc)"

# --- 2. check_filesystem_path.sh (CWD-independent + lexical .. normalization) ---
echo "=== 2. check_filesystem_path.sh ==="
mkdir -p "$SB/child_cwd"
out="$(cd "$SB/child_cwd" && printf '%s' '{"tool_input":{"file_path":"/tmp/outside-escape.txt"}}' \
  | CLAUDE_PROJECT_DIR="$REPO_ROOT" bash "$REPO_ROOT/scripts/hooks/check_filesystem_path.sh" 2>&1)"
rc=$?
[[ $rc -eq 2 && -n "$out" ]] && ok "outside write blocked even from foreign CWD" \
  || bad "outside write allowed from foreign CWD (rc=$rc)"

out="$(printf '{"tool_input":{"file_path":"%s/../escape.txt"}}' "$REPO_ROOT" \
  | CLAUDE_PROJECT_DIR="$REPO_ROOT" bash "$REPO_ROOT/scripts/hooks/check_filesystem_path.sh" 2>&1)"
rc=$?
[[ $rc -eq 2 ]] && ok ".. traversal outside project blocked" \
  || bad ".. traversal allowed (rc=$rc)"

out="$(printf '{"tool_input":{"file_path":"%s/tmp/ok.txt"}}' "$REPO_ROOT" \
  | CLAUDE_PROJECT_DIR="$REPO_ROOT" bash "$REPO_ROOT/scripts/hooks/check_filesystem_path.sh" 2>&1)"
rc=$?
[[ $rc -eq 0 ]] && ok "write inside project tmp/ allowed" \
  || bad "write inside project tmp/ blocked (rc=$rc)" "$out"

# --- 3. check_destructive_git.sh ---
echo "=== 3. check_destructive_git.sh ==="
for cmd in "git reset --hard HEAD~1" "git clean -fdx" "git push --force origin main" "git checkout -- ."; do
  out="$(jq -cn --arg c "$cmd" '{tool_input:{command:$c}}' \
    | CLAUDE_PROJECT_DIR="$REPO_ROOT" bash "$REPO_ROOT/scripts/hooks/check_destructive_git.sh" 2>&1)"
  rc=$?
  [[ $rc -eq 2 && -n "$out" ]] && ok "blocks: $cmd" || bad "allowed destructive cmd: $cmd (rc=$rc)"
done
for cmd in "git status" "git push --force-with-lease origin feat/x" "git checkout main"; do
  jq -cn --arg c "$cmd" '{tool_input:{command:$c}}' \
    | CLAUDE_PROJECT_DIR="$REPO_ROOT" bash "$REPO_ROOT/scripts/hooks/check_destructive_git.sh" >/dev/null 2>&1
  rc=$?
  [[ $rc -eq 0 ]] && ok "allows: $cmd" || bad "blocked safe cmd: $cmd (rc=$rc)"
done

# --- 4. check_test_safety.sh ---
echo "=== 4. check_test_safety.sh ==="
for cmd in "pytest -n auto" "pytest -nauto" "pytest --numprocesses=auto" "pytest -n 32"; do
  out="$(jq -cn --arg c "$cmd" '{tool_input:{command:$c}}' \
    | CLAUDE_PROJECT_DIR="$REPO_ROOT" bash "$REPO_ROOT/scripts/hooks/check_test_safety.sh" 2>&1)"
  rc=$?
  [[ $rc -eq 2 && -n "$out" ]] && ok "blocks: $cmd" || bad "allowed unsafe pytest: $cmd (rc=$rc)"
done
jq -cn '{tool_input:{command:"pytest -n 4 tests/test_a.py"}}' \
  | CLAUDE_PROJECT_DIR="$REPO_ROOT" bash "$REPO_ROOT/scripts/hooks/check_test_safety.sh" >/dev/null 2>&1
[[ $? -eq 0 ]] && ok "allows: pytest -n 4" || bad "blocked safe pytest -n 4"

# --- 5. scripts/githooks/pre-commit + scripts/utils/commit-paths.sh ---
echo "=== 5. pre-commit & commit-paths.sh ==="
GITSB="$SB/gitrepo"
mkdir -p "$GITSB/scripts/githooks" "$GITSB/scripts/utils" "$GITSB/scripts/hooks/lib" "$GITSB/secrets"
cp "$REPO_ROOT/scripts/githooks/pre-commit" "$GITSB/scripts/githooks/"
cp "$REPO_ROOT/scripts/utils/scan-staged-secrets.sh" "$GITSB/scripts/utils/"
cp "$REPO_ROOT/scripts/utils/commit-paths.sh" "$GITSB/scripts/utils/"
cp "$REPO_ROOT/scripts/hooks/lib/secret-patterns.txt" "$GITSB/scripts/hooks/lib/"
cp "$REPO_ROOT/secrets/.secretpaths" "$GITSB/secrets/"
(
  cd "$GITSB"
  git init -q .
  git config user.email test@example.com
  git config user.name Test
  git config core.hooksPath scripts/githooks
  echo "hello" > a.txt
  echo "other" > b.txt
  git add a.txt b.txt secrets/.secretpaths
  git commit -q -m "base"
) && ok "pre-commit allows updating secrets/.secretpaths" \
  || bad "pre-commit wrongly blocked secrets/.secretpaths"

# Synthetic token built at runtime (no literal credential in test source)
SYN_TOK="ghp_$(printf 'a%.0s' {1..36})"
(
  cd "$GITSB"
  printf 'TOKEN=%s\n' "$SYN_TOK" > leak.txt
  git add leak.txt
  bash scripts/githooks/pre-commit >/dev/null 2>&1
)
[[ $? -ne 0 ]] && ok "pre-commit BLOCKS staged secret token" \
  || bad "pre-commit allowed staged secret token!"
rm -f "$GITSB/leak.txt"
git -C "$GITSB" reset -q HEAD -- leak.txt 2>/dev/null || true

# Test commit-paths.sh isolates explicit files from unrelated staged/modified files
(
  cd "$GITSB"
  echo "modified-a" >> a.txt
  echo "unrelated-b" >> b.txt
  git add b.txt  # simulate another session having b.txt staged in shared index
  bash scripts/utils/commit-paths.sh -m "only a" -- a.txt >/dev/null 2>&1
  committed="$(git show --name-only --format= HEAD)"
  [[ "$committed" == "a.txt" ]]
) && ok "commit-paths.sh commits ONLY explicit file, ignoring shared index" \
  || bad "commit-paths.sh leaked unrelated staged file"

echo ""
printf 'passed %d, failed %d\n' "$pass" "$fail"
[[ "$fail" -eq 0 ]]
