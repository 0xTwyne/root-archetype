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

# --- Research-intake defaults, config overrides & validator checks ---
ICFG="$KNOW/wiki/research/intake-config.json"
IVAL="scripts/validate/validate_intake.py"
[[ -f "$ICFG" ]] && ok "spawned knowledge repo ships wiki/research/intake-config.json" \
  || bad "missing wiki/research/intake-config.json"
jq -e '.mode=="full" and .stage2.selection_policy=="accept-all-recommended" and .stage2.max_waves==2 and .stage2.require_raw_anchors==true and .stage2.second_reader_audit==true' "$ICFG" >/dev/null 2>&1 \
  && ok "intake-config.json defaults: full mode, accept-all-recommended, max_waves=2" \
  || bad "intake-config.json unexpected defaults" "$(cat "$ICFG" 2>/dev/null || true)"

IFX="$SANDBOX/ifx"; mkdir -p "$IFX"
python3 - "$IFX" "$ICFG" "$KNOW/wiki/taxonomy.yaml" <<'PY'
import copy, hashlib, json, sys
from pathlib import Path
d = Path(sys.argv[1])
cfg = json.loads(Path(sys.argv[2]).read_text())

# Bad config (max_waves=9)
bad_cfg = copy.deepcopy(cfg); bad_cfg["stage2"]["max_waves"] = 9
(d / "bad_cfg.json").write_text(json.dumps(bad_cfg))

# Valid & invalid intake_index.yaml
(d / "good_idx.yaml").write_text(
    'entries:\n'
    '  - id: intake-0001\n'
    '    title: "Fast Cache Paper"\n'
    '    source: "https://example.org/fast-cache"\n'
    '    date: "2026-12-08"\n'
    '    categories: [architecture, research]\n'
    '    discovered_via: user\n'
    '    veracity: dive-verified\n'
    '    status: spike-planned\n'
    '    disposition: filed\n'
)
(d / "bad_cat.yaml").write_text(
    'entries:\n'
    '  - id: intake-0001\n'
    '    title: "Bad Cat"\n'
    '    source: "https://example.org/bad-cat"\n'
    '    categories: [nonexistent-cat]\n'
)
(d / "dup_id.yaml").write_text(
    'entries:\n'
    '  - id: intake-0001\n'
    '    title: "One"\n'
    '    source: "https://example.org/one"\n'
    '    categories: [research]\n'
    '  - id: intake-0001\n'
    '    title: "Two"\n'
    '    source: "https://example.org/two"\n'
    '    categories: [research]\n'
)

# Raw text + valid & hallucinated anchors
raw_txt = "Section 4.2: Method X reduces p95 latency by 22% on benchmark Y.\n"
raw_f = d / "raw_0001.txt"
raw_f.write_text(raw_txt)
raw_sha = hashlib.sha256(raw_f.read_bytes()).hexdigest()
(d / "good_anchors.json").write_text(json.dumps({
    "schema_version": 1, "run_slug": "test",
    "anchors": [{"entry_id": "intake-0001", "claim": "22% p95 reduction", "verdict": "CONFIRMED",
                 "raw_file": str(raw_f), "raw_sha256": raw_sha, "quote": "reduces p95 latency by 22%"}]
}))
(d / "bad_anchors.json").write_text(json.dumps({
    "schema_version": 1, "run_slug": "test",
    "anchors": [{"entry_id": "intake-0001", "claim": "99% reduction", "verdict": "CONFIRMED",
                 "raw_file": str(raw_f), "raw_sha256": raw_sha, "quote": "hallucinated quote 99%"}]
}))

# Stage-3 plan + valid & mismatched Stage-4 session
plan_md = (
    "# Stage 3 Plan\n\n## Stage-3 filing payload\n```json\n"
    + json.dumps({
        "format_version": 1, "run_slug": "test",
        "proposed_tasks": [{"id": "T-1", "target_handoff": "notes/a/h.md",
                            "task_text": "- [ ] **T-1** spike", "done_when": "receipt filed"}],
        "entry_updates": [{"id": "intake-0001", "status": "spike-planned", "disposition": "filed"}],
    })
    + "\n```\n"
)
plan_f = d / "stage3-plan.md"
plan_f.write_text(plan_md)
plan_sha = hashlib.sha256(plan_f.read_bytes()).hexdigest()
(d / "good_sess.json").write_text(json.dumps({"stage": "stage4-complete", "stage4": {"plan_sha256": plan_sha}}))
(d / "bad_sess.json").write_text(json.dumps({"stage": "stage4-complete", "stage4": {"plan_sha256": "0" * 64}}))
PY

python3 "$IVAL" --config "$ICFG" --index "$IFX/good_idx.yaml" --taxonomy "$KNOW/wiki/taxonomy.yaml" \
  --check-anchors "$IFX/good_anchors.json" --plan-file "$IFX/stage3-plan.md" --session-file "$IFX/good_sess.json" >/dev/null 2>&1 \
  && ok "validate_intake.py accepts valid config/index/anchors/plan/session" \
  || bad "validate_intake.py rejected valid intake fixtures"
for badcase in \
  "--config $IFX/bad_cfg.json --index $IFX/good_idx.yaml --taxonomy $KNOW/wiki/taxonomy.yaml" \
  "--config $ICFG --index $IFX/bad_cat.yaml --taxonomy $KNOW/wiki/taxonomy.yaml" \
  "--config $ICFG --index $IFX/dup_id.yaml --taxonomy $KNOW/wiki/taxonomy.yaml" \
  "--check-anchors $IFX/bad_anchors.json" \
  "--plan-file $IFX/stage3-plan.md --session-file $IFX/bad_sess.json"; do
  # shellcheck disable=SC2086
  python3 "$IVAL" $badcase >/dev/null 2>&1
  [[ $? -eq 1 ]] && ok "validate_intake.py rejects invalid fixture ($(echo "$badcase" | awk '{print $2}' | xargs basename))" \
    || bad "validate_intake.py did not reject: $badcase"
done

# --- Hardened research-intake: shipped surface, new defaults, v2 plans, leakage ---
[[ -f "$KNOW/wiki/research/intake_index.yaml" ]] \
  && ok "spawned knowledge repo ships wiki/research/intake_index.yaml" \
  || bad "missing wiki/research/intake_index.yaml"
for f in stack_capabilities.yaml cross-reference-map.md; do
  [[ -f "$KNOW/wiki/research/$f" ]] \
    && ok "spawned knowledge repo ships wiki/research/$f" \
    || bad "missing wiki/research/$f"
done
jq -e '.stage1.external_content_quarantine==true and .stage2.pdf_custody=="unanchored" and .stage2.second_reader_gate=="zero-not-entailed" and .stage3.filing_format_version==2' "$ICFG" >/dev/null 2>&1 \
  && ok "intake-config.json carries hardened defaults (quarantine, pdf_custody, second_reader_gate, filing v2)" \
  || bad "intake-config.json missing hardened additive defaults"

RISK=".claude/skills/research-intake"
missing=""
for f in SKILL.md agents/openai.yaml \
  references/config-reference.md references/failure-modes.md references/fetch-and-provenance.md \
  references/intake-schema.md references/rubrics-and-templates.md references/session-and-filing.md \
  references/stage2-worker-contract.md references/stage3-action-distillation.md references/policy.json \
  scripts/validate_intake.py scripts/audit_stage2_quality.py scripts/run_sc76_audit.py \
  scripts/fetch_sources.py scripts/dive_preflight.py scripts/run_stage2_worker.sh \
  scripts/intake_dive_digests.py scripts/resolve_intake_id.py scripts/at_risk_list.py; do
  [[ -f "$RISK/$f" ]] || missing="$missing $f"
done
ls "$RISK"/scripts/_intake/*.py >/dev/null 2>&1 || missing="$missing scripts/_intake/*.py"
[[ -z "$missing" ]] \
  && ok "spawned project ships the self-contained research-intake skill tree" \
  || bad "research-intake skill tree incomplete in spawned project" "missing:$missing"

# Quarantine=false and boolean schema_version must be rejected
python3 - "$IFX" "$ICFG" <<'PY'
import copy, json, sys
from pathlib import Path
d = Path(sys.argv[1]); cfg = json.loads(Path(sys.argv[2]).read_text())
q = copy.deepcopy(cfg); q["stage1"]["external_content_quarantine"] = False
(d / "bad_quarantine.json").write_text(json.dumps(q))
s = copy.deepcopy(cfg); s["schema_version"] = True
(d / "bad_schema_bool.json").write_text(json.dumps(s))
PY
for c in bad_quarantine bad_schema_bool; do
  python3 -B "$IVAL" --config "$IFX/$c.json" >/dev/null 2>&1
  [[ $? -eq 1 ]] && ok "validate_intake.py rejects $c" || bad "validate_intake.py did not reject $c"
done

# Valid and invalid format_version: 2 Stage-3 plans
python3 - "$IFX" <<'PY'
import json, sys
from pathlib import Path
d = Path(sys.argv[1])
steer = {"seq": 1, "stage": 1, "ts": "2026-01-31T10:14:00Z", "verbatim": "keep this decline-only",
         "disposition": "context-only", "plan_ref": None, "reason": "operator context, nothing to file"}
act = {"ledger_id": "RI-1", "source": "https://example.org/fast-cache", "action": "Reproduce the cache claim"}
term = "decline: no consumer exists in this project"
def plan(f):
    return ("# Stage 3 Plan\n\n## Complete recommendation mapping\n\n"
            "| Ledger row | Source or review | Retained recommendation | Terminal plan mapping |\n|---|---|---|---|\n"
            f"| RI-1 | {act['source']} | {act['action']} | {term} |\n\n"
            "## Stage-3 filing payload\n```json\n" + json.dumps(f, indent=1) + "\n```\n")
good = {"format_version": 2, "entry_updates": [], "opportunity_reviews": {},
  "opportunity_scan": [{"scan_id": "SCAN-1", "source_ref": "sec 4.2", "implementation_ref": "none",
     "mechanism": "cache", "consumer": "none", "application": "n/a", "disposition": "declined",
     "ledger_ids": ["RI-1"], "basis": "no consumer"}],
  "actionable_additions": [], "steering_reconciliation": [steer],
  "outcome_reviews": {"RI-1": {"required_outcome": "none required", "review_status": "closed-with-basis",
     "review_basis": "no consumer in this project", "task_refs": []}},
  "proposed_tasks": []}
(d / "v2-sess.json").write_text(json.dumps({"stage": "stage3", "steering_ledger": [steer], "actionable_ledger": [act]}))
(d / "v2-plan.md").write_text(plan(good))
(d / "v2-bad-steer.md").write_text(plan(dict(good, steering_reconciliation=[])))
extra = json.loads(json.dumps(good)); extra["outcome_reviews"]["RI-EXTRA"] = extra["outcome_reviews"]["RI-1"]
(d / "v2-bad-outcome.md").write_text(plan(extra))
PY
python3 -B "$IVAL" --plan-file "$IFX/v2-plan.md" --session-file "$IFX/v2-sess.json" >/dev/null 2>&1 \
  && ok "validate_intake.py accepts valid format_version 2 plan + session" \
  || bad "validate_intake.py rejected valid v2 plan"
for p in v2-bad-steer v2-bad-outcome; do
  python3 -B "$IVAL" --plan-file "$IFX/$p.md" --session-file "$IFX/v2-sess.json" >/dev/null 2>&1
  [[ $? -eq 1 ]] && ok "validate_intake.py rejects invalid v2 plan ($p)" || bad "validate_intake.py did not reject $p"
done

# Project-agnosticism: no archetype-author environment leaks into shipped intake surface
leak_pat='EPYC|MI210|gfx90a|raid0|vidya|pestopoppa|COLAB'
leaks="$(grep -rIniE "$leak_pat" "$RISK" "$KNOW/wiki/research" --exclude-dir=__pycache__ 2>/dev/null | head -5)"
tleaks="$(grep -rIniE "$leak_pat" "$ARCHETYPE_DIR/templates/log-repo/wiki/research" "$ARCHETYPE_DIR/.claude/skills/research-intake" --exclude-dir=__pycache__ 2>/dev/null | head -5)"
[[ -z "$leaks$tleaks" ]] \
  && ok "research-intake skill and wiki/research templates are project-agnostic (no leakage strings)" \
  || bad "environment-specific strings leaked into research-intake surface" "$leaks$tleaks"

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

# Generated intake digest must be discoverable by index/query/sources
DIG="$KNOW/wiki/research/deep-dives/intake-digests"
cp "$IFX/good_idx.yaml" "$IFX/digest_idx.yaml"
if python3 -B -S "$RISK/scripts/intake_dive_digests.py" --index "$IFX/digest_idx.yaml" --root "$IFX" --out "$DIG" >/dev/null 2>&1 \
   && ls "$DIG"/*.md >/dev/null 2>&1; then
  ok "intake_dive_digests.py emits a wiki digest"
  python3 scripts/knowledge.py index >/dev/null 2>&1 && grep -rq "intake-digests" "$KNOW/wiki/INDEX.md" \
    && ok "knowledge.py index discovers the intake digest" || bad "knowledge.py index missed the intake digest"
  python3 scripts/knowledge.py query "Fast Cache Paper" --human 2>/dev/null | grep -qi "digest\|Fast Cache" \
    && ok "knowledge.py query finds the intake digest" || bad "knowledge.py query missed the intake digest"
  python3 scripts/knowledge.py sources --full 2>/dev/null | jq -e '[.sources[]|select(.type=="research-digest")]|length>=1' >/dev/null 2>&1 \
    && ok "knowledge.py sources lists the intake digest" || bad "knowledge.py sources missed the intake digest"
else
  bad "intake_dive_digests.py failed to emit a digest"
fi
rm -rf "$DIG"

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

if shape soloproj --solo --intake-mode quick --intake-waves 1; then
  ok "spawn --solo --intake-mode quick --intake-waves 1 exits 0"
  [[ ! -f "$SANDBOX/soloproj/MAINTAINERS.json" ]] && ok "--solo omits MAINTAINERS.json" || bad "--solo kept MAINTAINERS.json"
  [[ ! -f "$SANDBOX/soloproj/repos/soloproj-knowledge/identities.json" ]] && ok "--solo omits identities.json" || bad "--solo kept identities.json"
  [[ "$(jq -r '.collaboration_mode' "$SANDBOX/soloproj/.archetype-manifest.json")" == "solo" ]] \
    && ok "--solo sets collaboration_mode=solo" || bad "--solo manifest mode wrong"
  jq -e '.mode=="quick" and .stage2.max_waves==1' "$SANDBOX/soloproj/repos/soloproj-knowledge/wiki/research/intake-config.json" >/dev/null 2>&1 \
    && ok "--intake-mode quick --intake-waves 1 overrides intake-config.json" \
    || bad "--intake-mode/--intake-waves override failed"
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
