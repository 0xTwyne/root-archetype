#!/usr/bin/env bash
# Regression matrix for split-mode log/note isolation and copy-mode exclusions.
set -uo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../../.." && pwd)"
pass=0
fail=0

ok()  { pass=$((pass + 1)); printf '  ok   %s\n' "$1"; }
bad() { fail=$((fail + 1)); printf '  FAIL %s\n       %s\n' "$1" "${2:-}"; }

new_split_sandbox() {
  local mode="${1:-team}"
  local d; d="$(mktemp -d)"
  mkdir -p "$d/scripts/hooks/lib" "$d/scripts/utils" "$d/scripts/lib" \
           "$d/repos/proj-knowledge/logs" "$d/logs"
  cp "$ROOT/scripts/hooks/pre-edit-guard.sh" "$d/scripts/hooks/"
  cp "$ROOT/scripts/hooks/lib/"*.sh          "$d/scripts/hooks/lib/" 2>/dev/null
  cp "$ROOT/scripts/hooks/lib/secret-patterns.txt" "$d/scripts/hooks/lib/"
  cp "$ROOT/scripts/utils/agent_log.sh"      "$d/scripts/utils/"
  cp "$ROOT/scripts/lib/"*.sh                "$d/scripts/lib/" 2>/dev/null
  jq -cn --arg m "$mode" '{collaboration_mode:$m, log_repo_name:"proj-knowledge"}' > "$d/.archetype-manifest.json"
  printf '%s\n' "$d"
}

edit_input() {
  jq -cn --arg f "$1" '{tool_name:"Write", tool_input:{file_path:$f, content:"x"}}'
}

echo "=== 1. agent_log.sh resolves the knowledge repo when LOG_REPO_DIR is unset ==="
D="$(new_split_sandbox team)"
( cd "$D" && git init -q . )
( cd "$D" && bash -c 'source scripts/utils/agent_log.sh; agent_observe "direct call"' )
in_log="$([[ -f "$D/repos/proj-knowledge/logs/agent_audit.log" ]] && echo 1 || echo 0)"
in_root="$([[ -f "$D/logs/agent_audit.log" ]] && echo 1 || echo 0)"
[[ "$in_log" == "1" && "$in_root" == "0" ]] && ok "direct invocation wrote to knowledge repo" \
  || bad "log repo x$in_log root x$in_root (want 1/0)"
rm -rf "$D"

echo "=== 2. guard BLOCKS root stub writes in split mode (both solo and team) ==="
for m in solo team; do
  D="$(new_split_sandbox "$m")"
  for p in "logs/progress/tester/x.md" "notes/tester/handoffs/active/x.md" \
           "notes/handoffs/INDEX.md" "logs/progress/INDEX.md" \
           "knowledge/taxonomy.yaml"; do
    edit_input "$D/$p" | ARCHETYPE_SESSION_USER=tester CLAUDE_PROJECT_DIR="$D" \
      bash "$D/scripts/hooks/pre-edit-guard.sh" >/dev/null 2>&1
    rc=$?
    [[ "$rc" == "2" ]] && ok "[$m] root $p blocked (exit 2)" \
      || bad "[$m] root $p NOT blocked (exit $rc)"
  done
  rm -rf "$D"
done

echo "=== 3. guard allows writes inside the knowledge repo (own user) ==="
D="$(new_split_sandbox team)"
for p in "logs/progress/tester/x.md" "notes/tester/handoffs/active/x.md" "notes/handoffs/INDEX.md"; do
  edit_input "$D/repos/proj-knowledge/$p" | ARCHETYPE_SESSION_USER=tester CLAUDE_PROJECT_DIR="$D" \
    bash "$D/scripts/hooks/pre-edit-guard.sh" >/dev/null 2>&1
  rc=$?
  [[ "$rc" == "0" ]] && ok "knowledge repo $p allowed" || bad "knowledge repo $p blocked (exit $rc)"
done

echo "=== 4. team mode blocks cross-user writes in knowledge repo ==="
edit_input "$D/repos/proj-knowledge/logs/progress/someone-else/x.md" \
  | ARCHETYPE_SESSION_USER=tester CLAUDE_PROJECT_DIR="$D" \
    bash "$D/scripts/hooks/pre-edit-guard.sh" >/dev/null 2>&1
rc=$?
[[ "$rc" == "2" ]] && ok "team cross-user write blocked" || bad "team cross-user write allowed (exit $rc)"
rm -rf "$D"

echo "=== 5. init copy-mode exclusion covers archetype-local runtime data ==="
REGEX="$(grep -o "grep -zvE '[^']*'" "$ROOT/init-project.sh" | sed "s/grep -zvE '//;s/'\$//")"
if [[ -z "$REGEX" ]]; then
  bad "could not extract exclusion regex from init-project.sh"
else
  for leak in ".promoted-sources" "notes/handoffs/INDEX.md" \
              "logs/progress/someone/2026-01-01.md" "logs/audit/someone/x.jsonl"; do
    if printf '%s' "$leak" | grep -qE "$REGEX"; then
      ok "excludes $leak"
    else
      bad "COPIES $leak into spawned projects"
    fi
  done
  for keep in "templates/log-repo/wiki/taxonomy.yaml" "scripts/hooks/check_secrets_read.sh" "AGENTS.md" "CLAUDE.md"; do
    if printf '%s' "$keep" | grep -qE "$REGEX"; then
      bad "wrongly excludes $keep"
    else
      ok "keeps $keep"
    fi
  done
fi

echo ""
printf 'passed %d, failed %d\n' "$pass" "$fail"
[[ "$fail" -eq 0 ]]
