#!/usr/bin/env bash
# test_safety_guards.sh — regression tests for core runtime hooks, pre-commit,
# commit-paths, knowledge.py, and push-logs.sh.
set -uo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/../../.." && pwd)"
SB="$(mktemp -d)"
trap 'rm -rf "$SB"' EXIT

pass=0; fail=0
ok()  { pass=$((pass + 1)); printf '  ok   %s\n' "$1"; }
bad() { fail=$((fail + 1)); printf '  FAIL %s\n       %s\n' "$1" "${2:-}"; }

# --- 1. check_secrets_read.sh (Glob bug + Read/Bash + template/code exemptions) ---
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

out="$(printf '%s' '{"tool_name":"Read","tool_input":{"file_path":".env.staging.template"}}' \
  | CLAUDE_PROJECT_DIR="$REPO_ROOT" bash "$REPO_ROOT/scripts/hooks/check_secrets_read.sh" 2>&1)"
rc=$?
[[ $rc -eq 0 ]] && ok "Read .env.staging.template allowed (safe template exempt)" \
  || bad "Read .env.staging.template blocked (rc=$rc)" "$out"

out="$(printf '%s' '{"tool_name":"Bash","tool_input":{"command":"cat .env.staging.template"}}' \
  | CLAUDE_PROJECT_DIR="$REPO_ROOT" bash "$REPO_ROOT/scripts/hooks/check_secrets_read.sh" 2>&1)"
rc=$?
[[ $rc -eq 0 ]] && ok "Bash cat .env.staging.template allowed" \
  || bad "Bash cat .env.staging.template blocked (rc=$rc)" "$out"

out="$(printf '%s' '{"tool_name":"Bash","tool_input":{"command":"grep event.key src/app.ts"}}' \
  | CLAUDE_PROJECT_DIR="$REPO_ROOT" bash "$REPO_ROOT/scripts/hooks/check_secrets_read.sh" 2>&1)"
rc=$?
[[ $rc -eq 0 ]] && ok "Bash grep event.key src/app.ts allowed (code identifier, not key file)" \
  || bad "Bash grep event.key src/app.ts blocked (rc=$rc)" "$out"

for bad_bash in "cat secrets/api.env" "cat .env" "cat prod.key" "grep secret prod.key"; do
  out="$(jq -cn --arg c "$bad_bash" '{tool_name:"Bash",tool_input:{command:$c}}' \
    | CLAUDE_PROJECT_DIR="$REPO_ROOT" bash "$REPO_ROOT/scripts/hooks/check_secrets_read.sh" 2>&1)"
  rc=$?
  [[ $rc -eq 2 ]] && ok "Bash '$bad_bash' blocked (exit 2)" \
    || bad "Bash '$bad_bash' want exit 2 (got rc=$rc)" "$out"
done

# --- 2. hook_warn() envelope contract (hookSpecificOutput, never bare additionalContext) ---
echo "=== 2. hook_warn envelope contract ==="
out="$(bash -c 'source "$1/scripts/hooks/lib/hook-utils.sh"; hook_warn PreToolUse "heads up"' _ "$REPO_ROOT")"
if jq -e '.hookSpecificOutput.hookEventName == "PreToolUse" and .hookSpecificOutput.additionalContext == "heads up"' <<<"$out" >/dev/null 2>&1; then
  ok "hook_warn PreToolUse emits hookSpecificOutput envelope"
else
  bad "hook_warn PreToolUse envelope malformed" "$out"
fi
out="$(bash -c 'source "$1/scripts/hooks/lib/hook-utils.sh"; hook_warn Stop "bye"' _ "$REPO_ROOT")"
if jq -e '.systemMessage == "bye"' <<<"$out" >/dev/null 2>&1; then
  ok "hook_warn Stop emits systemMessage envelope"
else
  bad "hook_warn Stop envelope malformed" "$out"
fi

# --- 3. check_filesystem_path.sh (CWD-independent + lexical .. normalization) ---
echo "=== 3. check_filesystem_path.sh ==="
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

# --- 4. check_destructive_git.sh (universal + team-mode PR/main guards) ---
echo "=== 4. check_destructive_git.sh ==="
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

# Team mode PR merge & direct push to main guards (with knowledge repo exemption)
TEAM_SB="$SB/team_git"
mkdir -p "$TEAM_SB/scripts/hooks/lib" "$TEAM_SB/repos/demo-knowledge/.git"
cp -r "$REPO_ROOT/scripts/hooks/lib/." "$TEAM_SB/scripts/hooks/lib/"
cp "$REPO_ROOT/scripts/hooks/check_destructive_git.sh" "$TEAM_SB/scripts/hooks/"
printf '{"collaboration_mode":"team","log_repo_name":"demo-knowledge"}\n' > "$TEAM_SB/.archetype-manifest.json"

for cmd in "gh pr merge 12" "gh pr ready 12" "gh api repos/o/r/pulls/12/merge" "git push origin main"; do
  out="$(jq -cn --arg c "$cmd" '{tool_input:{command:$c}}' \
    | CLAUDE_PROJECT_DIR="$TEAM_SB" bash "$TEAM_SB/scripts/hooks/check_destructive_git.sh" 2>&1)"
  rc=$?
  [[ $rc -eq 2 ]] && ok "[team] blocks: $cmd" || bad "[team] allowed: $cmd (rc=$rc)"
done

for cmd in "git -C repos/demo-knowledge push origin main" "bash scripts/utils/push-logs.sh"; do
  jq -cn --arg c "$cmd" '{tool_input:{command:$c}}' \
    | CLAUDE_PROJECT_DIR="$TEAM_SB" bash "$TEAM_SB/scripts/hooks/check_destructive_git.sh" >/dev/null 2>&1
  rc=$?
  [[ $rc -eq 0 ]] && ok "[team] exempts knowledge push: $cmd" || bad "[team] blocked knowledge push: $cmd (rc=$rc)"
done

# Solo mode allows direct push to main & gh pr merge
printf '{"collaboration_mode":"solo","log_repo_name":"demo-knowledge"}\n' > "$TEAM_SB/.archetype-manifest.json"
for cmd in "gh pr merge 12" "git push origin main"; do
  jq -cn --arg c "$cmd" '{tool_input:{command:$c}}' \
    | CLAUDE_PROJECT_DIR="$TEAM_SB" bash "$TEAM_SB/scripts/hooks/check_destructive_git.sh" >/dev/null 2>&1
  rc=$?
  [[ $rc -eq 0 ]] && ok "[solo] allows: $cmd" || bad "[solo] wrongly blocked: $cmd (rc=$rc)"
done

# --- 5. check_test_safety.sh ---
echo "=== 5. check_test_safety.sh ==="
for cmd in "pytest -n auto" "pytest -nauto" "pytest --numprocesses=auto" "pytest -n 32"; do
  out="$(jq -cn --arg c "$cmd" '{tool_input:{command:$c}}' \
    | CLAUDE_PROJECT_DIR="$REPO_ROOT" bash "$REPO_ROOT/scripts/hooks/check_test_safety.sh" 2>&1)"
  rc=$?
  [[ $rc -eq 2 && -n "$out" ]] && ok "blocks: $cmd" || bad "allowed unsafe pytest: $cmd (rc=$rc)"
done
jq -cn '{tool_input:{command:"pytest -n 4 tests/test_a.py"}}' \
  | CLAUDE_PROJECT_DIR="$REPO_ROOT" bash "$REPO_ROOT/scripts/hooks/check_test_safety.sh" >/dev/null 2>&1
[[ $? -eq 0 ]] && ok "allows: pytest -n 4" || bad "blocked safe pytest -n 4"

# --- 6. scripts/githooks/pre-commit + scripts/utils/commit-paths.sh ---
echo "=== 6. pre-commit (secrets + templates + bloat) & commit-paths.sh ==="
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
  echo "API_KEY=op://vault/item/field" > .env.staging.template
  git add a.txt b.txt .env.staging.template secrets/.secretpaths
  git commit -q -m "base"
) && ok "pre-commit allows secrets/.secretpaths & .env.staging.template" \
  || bad "pre-commit wrongly blocked secrets/.secretpaths or .env.staging.template"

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

# Binary bloat denylist check
(
  cd "$GITSB"
  echo "fake video" > demo.mov
  git add demo.mov
  bash scripts/githooks/pre-commit >/dev/null 2>&1
)
[[ $? -ne 0 ]] && ok "pre-commit BLOCKS binary media file (.mov)" \
  || bad "pre-commit allowed .mov file!"
rm -f "$GITSB/demo.mov"
git -C "$GITSB" reset -q HEAD -- demo.mov 2>/dev/null || true

# Oversized blob check
(
  cd "$GITSB"
  dd if=/dev/zero of=big.txt bs=2048 count=1 2>/dev/null
  git add big.txt
  PRECOMMIT_MAX_BLOB_BYTES=1024 bash scripts/githooks/pre-commit >/dev/null 2>&1
)
[[ $? -ne 0 ]] && ok "pre-commit BLOCKS oversized blob (>cap)" \
  || bad "pre-commit allowed oversized blob!"
rm -f "$GITSB/big.txt"
git -C "$GITSB" reset -q HEAD -- big.txt 2>/dev/null || true

# Test commit-paths.sh isolates explicit files from unrelated staged/modified files
(
  cd "$GITSB"
  echo "modified-a" >> a.txt
  echo "unrelated-b" >> b.txt
  git add b.txt
  bash scripts/utils/commit-paths.sh -m "only a" -- a.txt >/dev/null 2>&1
  committed="$(git show --name-only --format= HEAD)"
  [[ "$committed" == "a.txt" ]]
) && ok "commit-paths.sh commits ONLY explicit file, ignoring shared index" \
  || bad "commit-paths.sh leaked unrelated staged file"

# --- 7. knowledge.py nested YYYY-MM user fix & shallow-clone guard ---
echo "=== 7. knowledge.py nested progress & shallow-clone guard ==="
KFULL="$SB/kfull"
mkdir -p "$KFULL/logs/progress/alice/2026-03" "$KFULL/notes/alice" "$KFULL/wiki/concepts"
printf '# Progress\n\n## Wrap-up: 10:00 UTC\n\n- done\n' > "$KFULL/logs/progress/alice/2026-03/2026-03-11.md"
printf '# Note A\n' > "$KFULL/notes/alice/note-a.md"
(
  cd "$KFULL"
  git init -q -b main .
  git config user.email test@example.com
  git config user.name Test
  git add -A && git commit -q -m "c1"
  echo "more" >> notes/alice/note-a.md
  git add -A && git commit -q -m "c2"
)
python3 "$REPO_ROOT/scripts/knowledge.py" --knowledge-dir "$KFULL" index >/dev/null 2>&1
if grep -q "across 1 users" "$KFULL/logs/progress/INDEX.md"; then
  ok "knowledge.py counts nested YYYY-MM/ progress under real user (1 user)"
else
  bad "knowledge.py miscounted nested YYYY-MM/ user" "$(cat "$KFULL/logs/progress/INDEX.md")"
fi
git -C "$KFULL" add -A && git -C "$KFULL" commit -q -m "c3"

KSHALLOW="$SB/kshallow"
git clone -q --depth 1 "file://$KFULL" "$KSHALLOW"
SHALLOW_BEFORE="$(sha256sum "$KSHALLOW/notes/INDEX.md" | awk '{print $1}')"
python3 "$REPO_ROOT/scripts/knowledge.py" --knowledge-dir "$KSHALLOW" index >/dev/null 2>&1
SHALLOW_AFTER="$(sha256sum "$KSHALLOW/notes/INDEX.md" | awk '{print $1}')"
[[ "$SHALLOW_BEFORE" == "$SHALLOW_AFTER" ]] \
  && ok "knowledge.py skips date rewrite in shallow clone" \
  || bad "knowledge.py mutated notes/INDEX.md in shallow clone"

# --- 8. push-logs.sh concurrent INDEX conflict auto-resolution & stale index.lock recovery ---
echo "=== 8. push-logs.sh concurrency & lock recovery ==="
BARE="$SB/kbare.git"
git init -q --bare -b main "$BARE"
ROOT_P="$SB/proot"
mkdir -p "$ROOT_P/scripts/utils" "$ROOT_P/scripts/hooks/lib" "$ROOT_P/repos"
cp "$REPO_ROOT/scripts/utils/push-logs.sh" "$ROOT_P/scripts/utils/"
cp "$REPO_ROOT/scripts/knowledge.py" "$ROOT_P/scripts/"
cp -r "$REPO_ROOT/scripts/hooks/lib/." "$ROOT_P/scripts/hooks/lib/"
printf '{"collaboration_mode":"team","log_repo_name":"kb"}\n' > "$ROOT_P/.archetype-manifest.json"
git -C "$ROOT_P" init -q -b main .
git clone -q "$BARE" "$ROOT_P/repos/kb"
(
  cd "$ROOT_P/repos/kb"
  git checkout -q -b main 2>/dev/null || true
  git config user.email test@example.com
  git config user.name Test
  mkdir -p logs/progress/alice notes/alice wiki
  printf '# Notes Index\n\nbase\n' > notes/INDEX.md
  printf '# Note 1\n' > notes/alice/n1.md
  git add -A && git commit -q -m "init" && git push -q -u origin main
)
# Peer clone advances notes/INDEX.md concurrently on remote
PEER="$SB/kpeer"
git clone -q "$BARE" "$PEER"
(
  cd "$PEER"
  git config user.email peer@example.com
  git config user.name Peer
  mkdir -p notes/bob
  printf '# Bob Note\n' > notes/bob/b1.md
  printf '# Notes Index\n\npeer-update\n' > notes/INDEX.md
  git add -A && git commit -q -m "peer" && git push -q origin main
)
# Local clone also modifies notes/INDEX.md & adds alice/n2.md + leaves an old stale index.lock
printf '# Notes Index\n\nlocal-stale\n' > "$ROOT_P/repos/kb/notes/INDEX.md"
printf '# Note 2\n' > "$ROOT_P/repos/kb/notes/alice/n2.md"
touch -d '3 minutes ago' "$ROOT_P/repos/kb/.git/index.lock"
if ( cd "$ROOT_P" && bash scripts/utils/push-logs.sh >/dev/null 2>&1 ); then
  [[ ! -e "$ROOT_P/repos/kb/.git/index.lock" ]] \
    && ok "push-logs.sh reclaimed stale >120s index.lock" \
    || bad "push-logs.sh left stale index.lock behind"
  git -C "$PEER" pull -q origin main
  [[ -f "$PEER/notes/alice/n2.md" && -f "$PEER/notes/bob/b1.md" ]] \
    && ok "push-logs.sh auto-resolved INDEX.md conflict and pushed cleanly" \
    || bad "push-logs.sh failed to land both peer and local notes"
else
  bad "push-logs.sh failed on concurrent INDEX.md conflict + stale index.lock"
fi

echo ""
printf 'passed %d, failed %d\n' "$pass" "$fail"
[[ "$fail" -eq 0 ]]
