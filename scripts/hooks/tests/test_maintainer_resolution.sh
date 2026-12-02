#!/usr/bin/env bash
# test_maintainer_resolution.sh — verify pre-edit-guard.sh maintainer & solo/team behavior.
set -uo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/../../.." && pwd)"
SB="$(mktemp -d)"
trap 'rm -rf "$SB"' EXIT

command -v jq >/dev/null 2>&1 || { echo "SKIP test_maintainer_resolution.sh (no jq)"; exit 0; }

mkdir -p "$SB/repos/kb" "$SB/repos/child" "$SB/.github" "$SB/secrets"
cp -r "$REPO_ROOT/scripts" "$SB/scripts"

cat > "$SB/.archetype-manifest.json" <<'JSON'
{"collaboration_mode": "team", "log_repo_name": "kb", "template_values": {"PROJECT_NAME": "idsandbox"}}
JSON

cat > "$SB/MAINTAINERS.json" <<'JSON'
{
  "project": "idsandbox",
  "global_maintainers": ["ada@example.com", "unclaimed@example.com"],
  "repo_maintainers": {"child": ["grace@example.com"]}
}
JSON

git -C "$SB/repos/kb" init -q 2>/dev/null
cat > "$SB/repos/kb/identities.json" <<'JSON'
{"users": [
  {"canonical": "ada",   "aliases": ["AdaLovelace", "ada@example.com", "12345+ada@users.noreply.github.com"]},
  {"canonical": "grace", "aliases": ["GraceHopper", "grace@example.com"]}
]}
JSON

PASS=0; FAIL=0
run() { # run <label> <session_user> <git_email> <path> <expect>
  local label="$1" suser="$2" email="$3" path="$4" expect="$5" rc got err
  err="$(ARCHETYPE_SESSION_USER="$suser" \
    GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=user.email GIT_CONFIG_VALUE_0="$email" \
    CLAUDE_PROJECT_DIR="$SB" \
    bash "$SB/scripts/hooks/pre-edit-guard.sh" \
    <<< "$(jq -cn --arg p "$path" '{tool_input:{file_path:$p,content:"x"}}')" 2>&1 >/dev/null)"
  rc=$?
  got="allow"; [[ $rc -eq 2 ]] && got="block"
  if [[ "$got" == "$expect" ]]; then
    if [[ "$expect" == "block" && -z "$err" ]]; then
      FAIL=$((FAIL+1)); printf '  FAIL %s (blocked with empty stderr!)\n' "$label"
    else
      PASS=$((PASS+1)); printf '  ok   %s\n' "$label"
    fi
  else
    FAIL=$((FAIL+1)); printf '  FAIL %s (got %s rc=%s, want %s)\n' "$label" "$got" "$rc" "$expect"
  fi
}

H="$SB/scripts/hooks/x.sh"
C="$SB/repos/child/CLAUDE.md"

echo "-- a maintainer is the person, not the e-mail --"
run "maintainer on listed address"               ada    ada@example.com                    "$H" allow
run "maintainer on unlisted registered alias"    ada    12345+ada@users.noreply.github.com "$H" allow

echo "-- inherited address grants nothing --"
run "other person, inherited maintainer address" grace  ada@example.com                    "$H" block
run "unregistered person, claimed address"       newbie ada@example.com                    "$H" block

echo "-- expanded trust boundary (AGENTS.md, MAINTAINERS.json, githooks, CODEOWNERS) --"
run "stranger blocked from AGENTS.md"            newbie nobody@example.com "$SB/AGENTS.md"                   block
run "stranger blocked from MAINTAINERS.json"     newbie nobody@example.com "$SB/MAINTAINERS.json"            block
run "stranger blocked from githooks/pre-commit"  newbie nobody@example.com "$SB/scripts/githooks/pre-commit" block
run "stranger blocked from .github/CODEOWNERS"   newbie nobody@example.com "$SB/.github/CODEOWNERS"          block
run "stranger blocked from secrets/.secretpaths" newbie nobody@example.com "$SB/secrets/.secretpaths"        block
run "maintainer allowed on MAINTAINERS.json"     ada    ada@example.com    "$SB/MAINTAINERS.json"            allow

echo "-- repo_maintainers is scoped to its repo --"
run "child maintainer on child repo"             grace  grace@example.com "$C" allow
run "child maintainer on root hooks"             grace  grace@example.com "$H" block
run "global maintainer on child repo"            ada    ada@example.com   "$C" allow
run "stranger on child repo"                     newbie newbie@example.com "$C" block

echo "-- day one, before anyone registers --"
run "unclaimed maintainer address works"         newbie unclaimed@example.com "$H" allow
run "stranger blocked"                           newbie nobody@example.com    "$H" block
run "empty git user.email blocked"               newbie ""                    "$H" block

echo "-- unrelated paths untouched --"
run "ordinary source file"                       newbie nobody@example.com "$SB/repos/child/src.py" allow
run "root README"                                newbie nobody@example.com "$SB/README.md"          allow

echo "-- solo mode skips maintainer lockouts --"
cat > "$SB/.archetype-manifest.json" <<'JSON'
{"collaboration_mode": "solo", "log_repo_name": "kb", "template_values": {"PROJECT_NAME": "idsandbox"}}
JSON
run "solo user allowed on AGENTS.md"             newbie nobody@example.com "$SB/AGENTS.md" allow
run "solo user allowed on scripts/hooks/x.sh"    newbie nobody@example.com "$H"            allow

echo ""
echo "=== $PASS passed, $FAIL failed"
[[ $FAIL -eq 0 ]]
