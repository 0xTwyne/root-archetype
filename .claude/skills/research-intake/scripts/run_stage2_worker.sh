#!/usr/bin/env bash
# Provider-agnostic Stage-2/2b depth-worker launcher (policy stage2-quality/v1).
#
#   run_stage2_worker.sh --provider claude|codex|custom --worker ID --tier mid|top --model MODEL \
#       --effort medium|high --brief FILE --run-dir DIR [--cores MASK] [--timeout SEC] [--python BIN] \
#       [--max-turns N] [--provider-cmd TEMPLATE] [--policy FILE] [--prior-index FILE] [--workdir DIR] \
#       [--task-kind KIND] [--permission-mode MODE] [--verify-anchors] [--verify-capabilities] \
#       [--repo-root NAME=PATH]...
#
# Flow: coordinator dispatch receipt (written BEFORE launch) -> audit_stage2_quality.py --prelaunch ->
# supervised provider run (bounded wall time, own process group, real exit code) -> post-dispatch receipt
# (resolved metadata, output + log hashes) -> audit_stage2_quality.py --worker.
#
# --provider-cmd TEMPLATE (required for --provider custom) is split shell-style; placeholders {model}
# {effort} {max_turns} {worker} {brief} {run_dir} are substituted and the brief is also sent on stdin.
# A custom provider may print `resolved_model: X` / `resolved_effort: Y` lines (or one JSON object with
# those keys) so the receipt can record what actually ran.
#
# Exit: 0 pass | 1 quality or policy failure | 2 input/config error | 3 worker execution failure.
# There is no --force / --ignore-quality bypass. Needs only bash and python3 (no virtualenv, no packages);
# nice/taskset are used when present and the CPU set defaults to the cores available to this process.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
AUDIT="$SCRIPT_DIR/audit_stage2_quality.py"
PY="${STAGE2_PYTHON:-python3}"
PROVIDER="" WORKER="" TIER="" MODEL="" EFFORT="" BRIEF="" RUN_DIR="" CORES="" TIMEOUT=3600 MAX_TURNS=70
PROVIDER_CMD="" POLICY="" PRIOR_INDEX="" WORKDIR="$(pwd)" TASK_KIND="technical" PERMISSION_MODE="bypassPermissions"
VERIFY_ANCHORS=0 VERIFY_CAPS=0
REPO_ROOTS=()

die() { printf 'ERROR: %s\n' "$1" >&2; exit "${2:-2}"; }
need() { [[ $# -ge 2 && -n "${2:-}" ]] || die "$1 needs a value"; }

while (( $# )); do
  case "$1" in
    --provider) need "$@"; PROVIDER="$2"; shift 2 ;;
    --worker) need "$@"; WORKER="$2"; shift 2 ;;
    --tier) need "$@"; TIER="$2"; shift 2 ;;
    --model) need "$@"; MODEL="$2"; shift 2 ;;
    --effort) need "$@"; EFFORT="$2"; shift 2 ;;
    --brief) need "$@"; BRIEF="$2"; shift 2 ;;
    --run-dir) need "$@"; RUN_DIR="$2"; shift 2 ;;
    --cores) need "$@"; CORES="$2"; shift 2 ;;
    --timeout) need "$@"; TIMEOUT="$2"; shift 2 ;;
    --python) need "$@"; PY="$2"; shift 2 ;;
    --max-turns) need "$@"; MAX_TURNS="$2"; shift 2 ;;
    --provider-cmd) need "$@"; PROVIDER_CMD="$2"; shift 2 ;;
    --policy) need "$@"; POLICY="$2"; shift 2 ;;
    --prior-index) need "$@"; PRIOR_INDEX="$2"; shift 2 ;;
    --workdir) need "$@"; WORKDIR="$2"; shift 2 ;;
    --task-kind) need "$@"; TASK_KIND="$2"; shift 2 ;;
    --permission-mode) need "$@"; PERMISSION_MODE="$2"; shift 2 ;;
    --repo-root) need "$@"; REPO_ROOTS+=("$2"); shift 2 ;;
    --verify-anchors) VERIFY_ANCHORS=1; shift ;;
    --verify-capabilities) VERIFY_CAPS=1; shift ;;
    -h|--help) sed -n '2,22p' "${BASH_SOURCE[0]}"; exit 0 ;;
    *) die "unknown argument: $1" ;;
  esac
done

[[ "$PROVIDER" == claude || "$PROVIDER" == codex || "$PROVIDER" == custom ]] || die "--provider must be claude|codex|custom"
[[ "$TIER" == mid || "$TIER" == top ]] || die "--tier must be mid|top"
for v in WORKER MODEL EFFORT BRIEF RUN_DIR; do [[ -n "${!v}" ]] || die "--$(tr 'A-Z_' 'a-z-' <<<"$v") is required"; done
[[ "$WORKER" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ ]] || die "bad --worker id"
[[ "$EFFORT" =~ ^[a-z]+$ ]] || die "bad --effort"
[[ "$MAX_TURNS" =~ ^[0-9]+$ ]] || die "--max-turns must be an integer"
[[ "$TIMEOUT" =~ ^[0-9]+$ ]] || die "--timeout must be an integer number of seconds"
[[ "$PROVIDER" != custom || -n "$PROVIDER_CMD" ]] || die "--provider custom needs --provider-cmd"
command -v "$PY" >/dev/null 2>&1 || die "python interpreter not found: $PY"
[[ -f "$BRIEF" ]] || die "brief not found: $BRIEF"
[[ -f "$RUN_DIR/manifest.json" ]] || die "missing $RUN_DIR/manifest.json"
[[ -f "$AUDIT" ]] || die "missing $AUDIT"
[[ -z "$POLICY" || -f "$POLICY" ]] || die "policy not found: $POLICY"

# Portable CPU affinity: default to the cores this process may actually use; pin only when taskset exists.
if [[ -z "$CORES" ]]; then
  CORES="$("$PY" -c 'import os
try:
    cpus = sorted(os.sched_getaffinity(0))
except AttributeError:
    cpus = []
runs, start, prev = [], None, None
for c in cpus:
    if start is None:
        start = prev = c
    elif c == prev + 1:
        prev = c
    else:
        runs.append((start, prev)); start = prev = c
if start is not None:
    runs.append((start, prev))
print(",".join(str(a) if a == b else f"{a}-{b}" for a, b in runs))' 2>/dev/null || true)"
fi
PIN=()
command -v nice >/dev/null 2>&1 && PIN+=(nice -n 19)
if [[ -n "$CORES" ]] && command -v taskset >/dev/null 2>&1; then PIN+=(taskset -c "$CORES"); fi

mkdir -p "$RUN_DIR/receipts" "$RUN_DIR/stage2" "$RUN_DIR/logs"
ATTEMPT_ID="${WORKER}-$(date -u +%Y%m%dT%H%M%SZ)-$$"
DISPATCH="$RUN_DIR/receipts/${WORKER}_dispatch.json"

export S2_PROVIDER="$PROVIDER" S2_WORKER="$WORKER" S2_TIER="$TIER" S2_MODEL="$MODEL" S2_EFFORT="$EFFORT" \
  S2_BRIEF="$BRIEF" S2_RUN_DIR="$RUN_DIR" S2_CORES="$CORES" S2_TIMEOUT="$TIMEOUT" S2_MAX_TURNS="$MAX_TURNS" \
  S2_PROVIDER_CMD="$PROVIDER_CMD" S2_WORKDIR="$WORKDIR" S2_TASK_KIND="$TASK_KIND" S2_ATTEMPT="$ATTEMPT_ID" \
  S2_PERMISSION_MODE="$PERMISSION_MODE" S2_PYTHON="$PY"

# Embedded helper: receipts and the supervised run share one argv builder (stdlib only).
HELPER="$(cat <<'PYHELPER'
import datetime, hashlib, json, os, re, shlex, shutil, signal, subprocess, sys

E = os.environ
RUN_DIR, WORKER, ATTEMPT = E["S2_RUN_DIR"], E["S2_WORKER"], E["S2_ATTEMPT"]
DISPATCH = os.path.join(RUN_DIR, "receipts", WORKER + "_dispatch.json")
LOG = os.path.join(RUN_DIR, "logs", "s2_%s_%s.log" % (WORKER, ATTEMPT))
OUT_JSON = os.path.join(RUN_DIR, "stage2", WORKER + ".json")
OUT_MD = os.path.join(RUN_DIR, "stage2", WORKER + ".md")


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")


def sha_file(path):
    if not os.path.isfile(path):
        return None
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def write_json(path, obj):
    tmp = path + ".%d.tmp" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, indent=2, sort_keys=True)
        fh.write("\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def fail(msg, code=2):
    sys.stderr.write("ERROR: %s\n" % msg)
    sys.exit(code)


def build_argv():
    provider, model, effort, turns = E["S2_PROVIDER"], E["S2_MODEL"], E["S2_EFFORT"], E["S2_MAX_TURNS"]
    template = E.get("S2_PROVIDER_CMD", "")
    if template:
        subs = {"{model}": model, "{effort}": effort, "{max_turns}": turns, "{worker}": WORKER,
                "{brief}": E["S2_BRIEF"], "{run_dir}": RUN_DIR}
        argv = []
        for part in shlex.split(template):
            for key, val in subs.items():
                part = part.replace(key, val)
            argv.append(part)
        if not argv:
            fail("--provider-cmd is empty")
        return argv
    if provider == "claude":
        return ["claude", "-p", "--model", model, "--effort", effort, "--max-turns", turns,
                "--no-session-persistence", "--permission-mode", E["S2_PERMISSION_MODE"],
                "--setting-sources", "user", "--output-format", "json"]
    if provider == "codex":
        return ["codex", "exec", "--ephemeral", "-C", E["S2_WORKDIR"], "-c", 'model="%s"' % model,
                "-c", 'model_reasoning_effort="%s"' % effort, "-"]
    fail("--provider custom needs --provider-cmd")


def pin_prefix():
    prefix = []
    if shutil.which("nice"):
        prefix += ["nice", "-n", "19"]
    if E.get("S2_CORES") and shutil.which("taskset"):
        prefix += ["taskset", "-c", E["S2_CORES"]]
    return prefix


def cmd_pre():
    try:
        with open(os.path.join(RUN_DIR, "manifest.json"), encoding="utf-8") as fh:
            man = json.load(fh)
    except (OSError, ValueError) as exc:
        fail("manifest unreadable: %s" % exc)
    entries = man.get("entries") if isinstance(man, dict) else man
    if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
        fail("manifest must be a list or {entries: [...]} of objects")
    assigned = [str(e.get("id")) for e in entries if str(e.get("worker") or e.get("dive") or "") == WORKER]
    if not assigned:
        fail("manifest has no entries assigned to worker %r" % WORKER)
    write_json(DISPATCH, {
        "schema_version": 1, "policy_version": "stage2-quality/v1", "worker_id": WORKER, "attempt_id": ATTEMPT,
        "provider": E["S2_PROVIDER"], "requested_tier": E["S2_TIER"], "requested_model": E["S2_MODEL"],
        "requested_effort": E["S2_EFFORT"], "max_turns": int(E["S2_MAX_TURNS"]), "task_kind": E["S2_TASK_KIND"],
        "cores": E.get("S2_CORES", ""), "timeout_seconds": int(E["S2_TIMEOUT"]), "brief_path": E["S2_BRIEF"],
        "brief_sha256": sha_file(E["S2_BRIEF"]), "assigned_ids": assigned,
        "argv": build_argv(), "stdin": "brief", "log_path": LOG, "python": E["S2_PYTHON"],
        "started_at": now()})


def archive_previous():
    """Move a previous attempt's outputs and read receipts aside so this attempt must produce its own."""
    moved = []
    for src in (OUT_JSON, OUT_MD, os.path.join(RUN_DIR, "receipts", "reads_%s.jsonl" % WORKER)):
        if os.path.exists(src):
            dest_dir = os.path.join(os.path.dirname(src), "attempts", ATTEMPT + "-prev")
            os.makedirs(dest_dir, exist_ok=True)
            shutil.move(src, os.path.join(dest_dir, os.path.basename(src)))
            moved.append(src)
    return moved


def cmd_run():
    argv = pin_prefix() + build_argv()
    timeout = int(E["S2_TIMEOUT"])
    archive_previous()
    state = {"signalled": False}
    with open(E["S2_BRIEF"], "rb") as fin, open(LOG, "wb") as fout:
        try:
            proc = subprocess.Popen(argv, stdin=fin, stdout=fout, stderr=subprocess.STDOUT,
                                    cwd=E.get("S2_WORKDIR") or None, start_new_session=True)
        except OSError as exc:
            fout.write(("provider could not start: %s\n" % exc).encode())
            sys.exit(127)

        def forward(signum, _frame):
            state["signalled"] = True
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass

        signal.signal(signal.SIGTERM, forward)
        signal.signal(signal.SIGINT, forward)
        try:
            rc = proc.wait(timeout=timeout or None)
        except subprocess.TimeoutExpired:
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(proc.pid, sig)
                except (ProcessLookupError, PermissionError):
                    break
                try:
                    proc.wait(timeout=10)
                    break
                except subprocess.TimeoutExpired:
                    continue
            proc.wait()
            fout.write(("\nSTAGE2-TIMEOUT after %ds\n" % timeout).encode())
            sys.exit(124)
    sys.exit(rc if rc >= 0 else 128 - rc)


def resolved_from_log(text, requested):
    model = effort = ""
    source = ""
    last = text.strip().splitlines()[-1] if text.strip() else ""
    try:
        obj = json.loads(last)
    except ValueError:
        obj = None
    stop = ""
    if isinstance(obj, dict):
        if obj.get("type") == "result":
            usage = obj.get("modelUsage") or {}
            names = sorted(usage) if isinstance(usage, dict) else []
            pick = [n for n in names if requested.lower() in n.lower()]
            if not pick and names:
                pick = sorted(names, key=lambda n: -float((usage[n] or {}).get("costUSD") or 0))[:1]
            model = pick[0] if pick else ""
            if obj.get("subtype") == "error_max_turns":
                stop = "max_turns"
            elif obj.get("is_error"):
                stop = "error"
        model = model or str(obj.get("resolved_model") or "")
        effort = str(obj.get("resolved_effort") or "")
    for key, pattern in (("model", r"^(?:resolved[_ ]model|model):\s*(\S+)"),
                         ("effort", r"^(?:resolved[_ ]effort|reasoning effort):\s*(\S+)")):
        m = re.search(pattern, text, re.M | re.I)
        if m and key == "model" and not model:
            model = m.group(1)
        if m and key == "effort" and not effort:
            effort = m.group(1)
    if model and not effort and E["S2_PROVIDER"] == "claude":
        effort, source = E["S2_EFFORT"], "argv"  # enforced by the CLI flag; the provider echoes the model only
    return model, effort, source or ("provider" if effort else ""), stop


def cmd_post(rc):
    with open(DISPATCH, encoding="utf-8") as fh:
        rec = json.load(fh)
    text = ""
    if os.path.exists(LOG):
        with open(LOG, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    model, effort, source, stop = resolved_from_log(text, E["S2_MODEL"])
    tail = "\n".join(text.splitlines()[-40:])
    if rc == 124:
        stop = "timeout"
    elif rc != 0 and re.search(r"Reached max turns|error_max_turns", tail, re.I):
        stop = "max_turns"
    elif rc != 0 and re.search(r"budget (?:exhausted|exceeded)|usage limit|rate limit", tail, re.I):
        stop = "budget_exhausted"
    elif rc != 0:
        stop = "error"
    elif not stop:
        stop = "completed"
    rec.update(exit_code=rc, stop_reason=stop, resolved_model=model, resolved_effort=effort,
               resolved_effort_source=source, output_json_sha256=sha_file(OUT_JSON),
               output_md_sha256=sha_file(OUT_MD), log_sha256=sha_file(LOG), finished_at=now())
    write_json(DISPATCH, rec)


if __name__ == "__main__":
    action = sys.argv[1] if len(sys.argv) > 1 else ""
    if action == "pre":
        cmd_pre()
    elif action == "run":
        cmd_run()
    elif action == "post":
        cmd_post(int(sys.argv[2]))
    else:
        fail("unknown helper action %r" % action)
PYHELPER
)"
helper() { "$PY" -B -c "$HELPER" "$@"; }

POLICY_ARGS=()
[[ -z "$POLICY" ]] || POLICY_ARGS+=(--policy "$POLICY")
AUDIT_ARGS=()
[[ -z "$PRIOR_INDEX" ]] || AUDIT_ARGS+=(--prior-index "$PRIOR_INDEX")
(( VERIFY_ANCHORS )) && AUDIT_ARGS+=(--verify-anchors)
(( VERIFY_CAPS )) && AUDIT_ARGS+=(--verify-capabilities)
for r in ${REPO_ROOTS[@]+"${REPO_ROOTS[@]}"}; do AUDIT_ARGS+=(--repo-root "$r"); done

# 1. Coordinator-owned dispatch receipt BEFORE launch (the worker never writes or edits it).
helper pre || die "could not write the dispatch receipt" 2

# 2. Pre-launch gate: refuse a disallowed tier/effort/batch/assignment before any model runs.
pre_rc=0
"${PIN[@]+"${PIN[@]}"}" "$PY" -B "$AUDIT" --prelaunch --run-dir "$RUN_DIR" --worker "$WORKER" \
  ${POLICY_ARGS[@]+"${POLICY_ARGS[@]}"} || pre_rc=$?
if (( pre_rc != 0 )); then
  printf 'PRELAUNCH-REJECTED %s rc=%s\n' "$WORKER" "$pre_rc" >&2
  exit "$pre_rc"
fi

# 3. Supervised provider run; the real exit code is captured, never masked.
rc=0
"$PY" -B -c "$HELPER" run &
RUN_PID=$!
trap 'kill -TERM "$RUN_PID" 2>/dev/null || true' INT TERM
while :; do
  if wait "$RUN_PID"; then rc=0; else rc=$?; fi
  kill -0 "$RUN_PID" 2>/dev/null || break
done
trap - INT TERM
printf 'DONE %s rc=%s\n' "$WORKER" "$rc"

# 4. Post-dispatch receipt (still coordinator-written): resolved metadata and output/log hashes.
helper post "$rc" || die "could not write the post-dispatch receipt" 2

if (( rc != 0 )); then
  printf 'WORKER-FAILED %s rc=%s (exit 3)\n' "$WORKER" "$rc" >&2
  exit 3
fi

# 5. Per-worker quality gate; propagate its exact exit code.
audit_rc=0
"${PIN[@]+"${PIN[@]}"}" "$PY" -B "$AUDIT" --worker "$WORKER" --run-dir "$RUN_DIR" \
  ${POLICY_ARGS[@]+"${POLICY_ARGS[@]}"} ${AUDIT_ARGS[@]+"${AUDIT_ARGS[@]}"} || audit_rc=$?
printf 'AUDIT %s rc=%s\n' "$WORKER" "$audit_rc"
exit "$audit_rc"
