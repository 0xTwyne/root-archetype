#!/usr/bin/env bash
# End-to-end spawn integrity test.
#
# Verifies that root-archetype creates a working, verified project across
# default (team), --solo, --repos, --guided, and in-place modes, and that
# every advertised guard and knowledge tool actually works in the spawned repo.
#
# Usage:  bash scripts/validate/test_spawn.sh [--keep]

set -uo pipefail

ARCHETYPE_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
KEEP=0
[[ "${1:-}" == "--keep" ]] && KEEP=1

PASS=0; FAIL=0
ok()  { PASS=$((PASS + 1)); printf '  ok   %s\n' "$1"; }
bad() { FAIL=$((FAIL + 1)); printf '  FAIL %s\n         %s\n' "$1" "${2:-}"; }

SANDBOX="$(mktemp -d)"
cleanup() { [[ $KEEP -eq 1 ]] || rm -rf "$SANDBOX"; }
trap cleanup EXIT

mkdir -p "$SANDBOX/no-gh"
PROJ="spawntest"
DEST="$SANDBOX/$PROJ"

echo "=== spawn integrity test (default: team)"
echo "  archetype: $ARCHETYPE_DIR"
echo "  sandbox:   $SANDBOX"
echo ""

SPAWN_LOG="$SANDBOX/spawn.log"
( cd "$ARCHETYPE_DIR" && GH_CONFIG_DIR="$SANDBOX/no-gh" \
  timeout 180 bash init-project.sh "$PROJ" --copy-to "$DEST" \
    --description "spawn integrity test" </dev/null ) >"$SPAWN_LOG" 2>&1
rc=$?
if [[ $rc -eq 0 ]]; then ok "init-project.sh (default team) exits 0"
else bad "init-project.sh (default team) exits 0" "exit=$rc; see $SPAWN_LOG"; exit 1; fi

if grep -q "gh repo create\|Creating GitHub repo" "$SPAWN_LOG"; then
  bad "no GitHub repo created" "init tried to call gh repo create"
else ok "no GitHub repo created"; fi

cd "$DEST" || exit 1
KNOW="repos/${PROJ}-knowledge"

# --- Structure & multi-harness contract ---
[[ -f AGENTS.md ]] && ok "AGENTS.md present" || bad "AGENTS.md present" "missing"
[[ -L CLAUDE.md && "$(readlink CLAUDE.md)" == "AGENTS.md" ]] \
  && ok "CLAUDE.md is a symlink to AGENTS.md" || bad "CLAUDE.md symlink" "not pointing to AGENTS.md"
[[ ! -f AGENT.md && ! -f CODEX.md ]] && ok "legacy AGENT.md/CODEX.md absent" || bad "legacy engine docs present"
[[ -f MAINTAINERS.json ]] && ok "default team mode ships MAINTAINERS.json" || bad "default team mode missing MAINTAINERS.json"
[[ -f "$KNOW/identities.json" ]] && ok "default team mode ships identities.json" || bad "default team mode missing identities.json"
[[ -f .github/CODEOWNERS ]] && ok ".github/CODEOWNERS present" || bad ".github/CODEOWNERS missing"
[[ -d "$KNOW/.git" ]] && ok "knowledge repo initialized at $KNOW" || bad "knowledge repo missing"
[[ "$(jq -r '.collaboration_mode' .archetype-manifest.json)" == "team" ]] \
  && ok "manifest collaboration_mode = team (default)" || bad "manifest collaboration_mode"
[[ "$(jq -r '.log_repo_name' .archetype-manifest.json)" == "${PROJ}-knowledge" ]] \
  && ok "manifest log_repo_name = ${PROJ}-knowledge" || bad "manifest log_repo_name"
[[ ! -d knowledge ]] && ok "no root knowledge/ directory" || bad "root knowledge/ exists"

# Initial commit exists in root repo
git rev-parse --verify HEAD >/dev/null 2>&1 \
  && ok "root repo has initial commit" || bad "root repo missing initial commit"

# Knowledge repo .gitignore preserves .last_compile and logs/.current_session
if grep -q '^\.last_compile$' "$KNOW/.gitignore" && grep -q '^logs/\.current_session$' "$KNOW/.gitignore"; then
  ok "knowledge repo .gitignore preserves .last_compile & logs/.current_session"
else
  bad "knowledge repo .gitignore missing runtime ignores" "$(cat "$KNOW/.gitignore")"
fi

# --- Audit routing ---
root_entries=0
[[ -f logs/agent_audit.log ]] && root_entries="$(wc -l < logs/agent_audit.log | tr -d ' ')"
[[ "$root_entries" -eq 0 ]] && ok "no audit entries in root repo" || bad "audit entries leaked to root ($root_entries)"
know_entries=0
[[ -f "$KNOW/logs/agent_audit.log" ]] && know_entries="$(wc -l < "$KNOW/logs/agent_audit.log" | tr -d ' ')"
[[ "$know_entries" -gt 0 ]] && ok "audit entries land in knowledge repo ($know_entries)" || bad "no audit entries in knowledge repo"

# --- Health check & validators MUST pass on day one ---
if bash scripts/session/health_check.sh >/dev/null 2>&1; then
  ok "health_check.sh exits 0 on fresh spawned project"
else
  bad "health_check.sh failed on fresh spawned project" "$(bash scripts/session/health_check.sh 2>&1 | tail -5)"
fi

for v in scripts/validate/validate_*.sh; do
  [[ -f "$v" ]] || continue
  if bash "$v" >/dev/null 2>&1; then ok "$(basename "$v")"
  else bad "$(basename "$v")" "failed in spawned project"; fi
done
for v in scripts/validate/validate_*.py; do
  [[ -f "$v" ]] || continue
  if python3 "$v" >/dev/null 2>&1; then ok "$(basename "$v")"
  else bad "$(basename "$v")" "failed in spawned project"; fi
done

# Every shipped hook is wired and passes tests
WIRED="$(grep -o 'hooks/[a-z_-]*\.sh' .claude/settings.json | sed 's|hooks/||' | sort -u)"
SHIPPED="$(ls scripts/hooks/*.sh | xargs -n1 basename | sort)"
if [[ "$WIRED" == "$SHIPPED" ]]; then
  ok "all $(printf '%s\n' "$SHIPPED" | wc -l | tr -d ' ') shipped hooks wired cleanly"
else
  bad "hook wiring mismatch" "wired=$(echo $WIRED) shipped=$(echo $SHIPPED)"
fi

for t in scripts/hooks/tests/*.sh; do
  [[ -f "$t" ]] || continue
  if bash "$t" >/dev/null 2>&1; then ok "$(basename "$t")"
  else bad "$(basename "$t")" "hook test failed in spawned project"; fi
done

# --- Live security & pre-commit checks inside spawned project ---
SYN_TOK="ghp_$(printf 'b%.0s' {1..36})"
printf 'SECRET=%s\n' "$SYN_TOK" > "$DEST/leaked.env.txt"
git add "$DEST/leaked.env.txt"
if bash scripts/githooks/pre-commit >/dev/null 2>&1; then
  bad "spawned pre-commit blocks staged secret" "exited 0 on synthetic GitHub PAT!"
else
  ok "spawned pre-commit blocks staged secret"
fi
git reset -q HEAD -- leaked.env.txt && rm -f leaked.env.txt

# Rotation register & secret ref checks
RREG=docs/rotation-register.json
RVAL=scripts/validate/validate_rotation_register.py
jq -e '(.credentials|length)==0 and (.temporary_grants|length)==0' "$RREG" >/dev/null 2>&1 \
  && ok "rotation register shipped empty" || bad "rotation register not empty"
SFX="$SANDBOX/sfx"; mkdir -p "$SFX"
python3 - "$SFX" "$RREG" <<'PY'
import copy, json, sys
d, base = sys.argv[1], json.load(open(sys.argv[2]))
cred = {"id": "DEPLOY_TOKEN", "tier": 1, "owner": "ci", "store": "op://v/DEPLOY_TOKEN/credential",
        "consumers": ["ci"], "copies": [], "rotation_days": 90, "last_rotated": "2026-09-01",
        "procedure": "docs/x.md"}
for name, creds in [("clean", [cred]), ("overdue", [dict(cred, last_rotated="2026-06-01")]),
                    ("value", [dict(cred, consumers=["ghp_" + "a" * 36])])]:
    r = copy.deepcopy(base); r["credentials"] = creds
    json.dump(r, open(f"{d}/{name}.json", "w"))
PY
python3 "$RVAL" --register "$SFX/clean.json" --today 2026-10-15 >/dev/null 2>&1 \
  && ok "rotation validator accepts valid entry" || bad "rotation validator rejected valid entry"
for c in overdue value; do
  python3 "$RVAL" --register "$SFX/$c.json" --today 2026-10-15 >/dev/null 2>&1
  [[ $? -eq 1 ]] && ok "rotation validator rejects: $c" || bad "rotation validator did not reject: $c"
done

# --- Knowledge CLI + checkpoint + analyzer ---
if bash scripts/build-indexes.sh >/dev/null 2>&1; then ok "build-indexes.sh on empty project"
else bad "build-indexes.sh on empty project"; fi

if bash scripts/utils/checkpoint.sh "Initial verification checkpoint" >/dev/null 2>&1; then
  ok "checkpoint.sh runs cleanly"
else
  bad "checkpoint.sh failed"
fi

analyze_out="$(bash scripts/utils/agent_log_analyze.sh --summary 2>&1 || true)"
if grep -q "Entries:" <<<"$analyze_out"; then
  ok "agent_log_analyze.sh finds knowledge repo audit log"
else
  bad "agent_log_analyze.sh failed to locate audit log" "$analyze_out"
fi

# Seed a compiled wiki article + handoffs for alice & bob and test index/query/lint/sources
TODAY="$(date -u +%Y-%m-%d)"
for U in alice bob; do
  mkdir -p "$KNOW/logs/progress/$U" "$KNOW/notes/$U/handoffs/active" "$KNOW/notes/$U/handoffs/completed"
  printf '# Progress: %s\n\n## Wrap-up: 09:00 UTC\n\n- %s completed task\n' "$TODAY" "$U" \
    > "$KNOW/logs/progress/$U/${TODAY}.md"
  printf '# Handoff: %s pipeline\n\n**Status**: active\n**Created**: %s\n' "$U" "$TODAY" \
    > "$KNOW/notes/$U/handoffs/active/2026-01-15_pipeline.md"
done
printf -- '---\ntitle: Cache Architecture\ncategory: concept\nscope: [%s]\ntags: [cache, architecture]\nsources:\n  - scripts/build-indexes.sh\ncreated: 2026-01-15\nupdated: 2026-01-15\nconfidence: verified\n---\n\n# Cache Architecture\n\n## Key Facts\n\n- Uses deterministic key hashing.\n' \
  "${PROJ}-knowledge" > "$KNOW/wiki/concepts/cache-architecture.md"

bash scripts/build-indexes.sh >/dev/null 2>&1 && ok "build-indexes.sh with multi-user content" || bad "build-indexes.sh failed"
grep -q alice "$KNOW/logs/progress/INDEX.md" && grep -q bob "$KNOW/logs/progress/INDEX.md" \
  && ok "progress index lists both users" || bad "progress index missing users"
grep -q "cache-architecture.md" "$KNOW/wiki/INDEX.md" \
  && ok "wiki index includes compiled article" || bad "wiki index missing article"
grep -q alice "$KNOW/notes/handoffs/INDEX.md" && grep -q bob "$KNOW/notes/handoffs/INDEX.md" \
  && ok "handoff index lists both users" || bad "handoff index missing users"

# query MUST search compiled wiki articles!
if python3 scripts/knowledge.py query "deterministic hashing" --human | grep -q "Cache Architecture"; then
  ok "knowledge.py query finds compiled wiki article"
else
  bad "knowledge.py query missed compiled wiki article"
fi

if python3 scripts/knowledge.py lint >/dev/null 2>&1; then
  ok "knowledge.py lint passes on clean handoffs"
else
  bad "knowledge.py lint failed on clean handoffs"
fi

if python3 scripts/knowledge.py sources --full | jq -e '.total_new >= 4' >/dev/null 2>&1; then
  ok "knowledge.py sources lists progress & handoff streams"
else
  bad "knowledge.py sources failed"
fi

bash scripts/utils/push-logs.sh >/dev/null 2>&1 || true
[[ -z "$(git -C "$KNOW" status --porcelain)" ]] \
  && ok "push-logs.sh leaves knowledge repo clean" || bad "knowledge repo left dirty"

# Knowledge repo ships its own bloat/secret pre-commit hook
[[ -x "$KNOW/.githooks/pre-commit" ]] \
  && ok "spawned knowledge repo ships .githooks/pre-commit" \
  || bad "spawned knowledge repo missing .githooks/pre-commit"
(
  cd "$KNOW"
  echo "fake media" > notes/alice/clip.mov
  git add notes/alice/clip.mov
  bash .githooks/pre-commit >/dev/null 2>&1
)
if [[ $? -ne 0 ]]; then
  ok "knowledge repo pre-commit blocks .mov binary bloat"
else
  bad "knowledge repo pre-commit allowed .mov binary bloat"
fi
rm -f "$KNOW/notes/alice/clip.mov"
git -C "$KNOW" reset -q HEAD -- notes/alice/clip.mov 2>/dev/null || true

# --- Other spawn shapes: --solo, --guided, --repos, in-place ---
echo ""
echo "  -- other spawn shapes --"
shape() {
  local name="$1"; shift
  ( cd "$ARCHETYPE_DIR" && GH_CONFIG_DIR="$SANDBOX/no-gh" \
    timeout 180 bash init-project.sh "$name" --copy-to "$SANDBOX/$name" "$@" </dev/null ) >"$SANDBOX/$name.log" 2>&1
}

if shape soloproj --solo; then
  ok "spawn --solo exits 0"
  [[ ! -f "$SANDBOX/soloproj/MAINTAINERS.json" ]] && ok "--solo omits MAINTAINERS.json" || bad "--solo kept MAINTAINERS.json"
  [[ ! -f "$SANDBOX/soloproj/repos/soloproj-knowledge/identities.json" ]] && ok "--solo omits identities.json" || bad "--solo kept identities.json"
  [[ "$(jq -r '.collaboration_mode' "$SANDBOX/soloproj/.archetype-manifest.json")" == "solo" ]] \
    && ok "--solo sets collaboration_mode=solo" || bad "--solo manifest mode wrong"
  ( cd "$SANDBOX/soloproj" && bash scripts/session/health_check.sh >/dev/null 2>&1 ) \
    && ok "--solo passes health_check.sh" || bad "--solo failed health_check.sh"
else
  bad "spawn --solo exits 0" "see $SANDBOX/soloproj.log"
fi

if shape guidedproj --guided; then
  ok "spawn --guided exits 0"
  [[ -f "$SANDBOX/guidedproj/.needs-init" ]] && ok "--guided creates .needs-init" || bad "--guided missing .needs-init"
else
  bad "spawn --guided exits 0"
fi

CHILD="$SANDBOX/childlib"
mkdir -p "$CHILD"
( cd "$CHILD" && git init -q . && git commit -q --allow-empty -m init ) >/dev/null 2>&1
if shape reposproj --repos "childlib:$CHILD"; then
  ok "spawn --repos exits 0"
  [[ -d "$SANDBOX/reposproj/repos/childlib" ]] && ok "--repos links childlib" || bad "--repos missing childlib"
  grep -q "childlib" "$SANDBOX/reposproj/AGENTS.md" && ok "--repos adds childlib to AGENTS.md Repository Map" || bad "childlib missing from AGENTS.md"
  grep -q "Governance Root" "$SANDBOX/reposproj/repos/childlib/AGENTS.md" && ok "--repos seeds child AGENTS.md pointer" || bad "child AGENTS.md pointer missing"
  [[ -L "$SANDBOX/reposproj/repos/childlib/CLAUDE.md" ]] && ok "--repos seeds child CLAUDE.md symlink" || bad "child CLAUDE.md symlink missing"
else
  bad "spawn --repos exits 0"
fi

# Register a second child repo POST-init and confirm AGENTS.md map updates!
CHILD2="$SANDBOX/childlib2"
mkdir -p "$CHILD2"
( cd "$CHILD2" && git init -q . && git commit -q --allow-empty -m init ) >/dev/null 2>&1
( cd "$SANDBOX/reposproj" && bash scripts/repos/register-repo.sh childlib2 "$CHILD2" --purpose "second lib" >/dev/null 2>&1 )
grep -q "| childlib2 |" "$SANDBOX/reposproj/AGENTS.md" \
  && ok "post-init register-repo.sh updates AGENTS.md Repository Map" \
  || bad "post-init register-repo.sh failed to update AGENTS.md"

# In-place spawn (defaults to team)
INPLACE="$SANDBOX/inplace"
mkdir -p "$INPLACE"
tar -C "$ARCHETYPE_DIR" --exclude=.git -cf - . 2>/dev/null | tar -C "$INPLACE" -xf - 2>/dev/null
( cd "$INPLACE" && git init -q . && git add -A && git commit -q -m base ) >/dev/null 2>&1
if ( cd "$INPLACE" && GH_CONFIG_DIR="$SANDBOX/no-gh" timeout 180 bash init-project.sh inplaceproj </dev/null ) >"$SANDBOX/inplace.log" 2>&1; then
  ok "in-place spawn exits 0"
  [[ -d "$INPLACE/repos/inplaceproj-knowledge/.git" ]] && ok "in-place spawn creates knowledge repo" || bad "in-place missing knowledge repo"
  [[ "$(jq -r '.collaboration_mode' "$INPLACE/.archetype-manifest.json")" == "team" ]] \
    && ok "in-place defaults to team mode" || bad "in-place mode wrong"
  ( cd "$INPLACE" && bash scripts/session/health_check.sh >/dev/null 2>&1 ) && ok "in-place passes health_check.sh" || bad "in-place failed health_check.sh"
else
  bad "in-place spawn exits 0" "see $SANDBOX/inplace.log"
fi

echo ""
echo "=== $PASS passed, $FAIL failed"
[[ $KEEP -eq 1 ]] && echo "    sandbox kept at $SANDBOX"
[[ $FAIL -eq 0 ]]
