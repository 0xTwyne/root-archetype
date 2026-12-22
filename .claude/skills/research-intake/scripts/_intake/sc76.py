"""Claim-grouped SC76 second-reader entailment audit (policy ``stage2-quality/v1``).

SC76 asks one bounded question per ``(entry, claim_index)``: do the recorded claim_anchors quotes entail this
key claim?  Verdicts: ``entailed`` | ``partial_ok`` | ``not_entailed``. It is a claim-to-quote entailment
filter only: not a replacement for reading full sources and not a substitute for the completeness checks in
``quality.py``. Pure Python 3.11+ standard library.

Grouping invariant: every quote of one (entry, claim_index) travels in ONE group and each group lands in
exactly one shard, so a reader never judges a claim from a partial set of sibling quotes.

Subcommands (``prepare``, ``merge`` and ``validate`` need no external provider; only ``execute`` does):
  prepare   build groups from stage2/*.json | JSON rows | dive-ledger.json | index+ids, clear stale shard,
            result and worker state, write prompt.txt, manifest_groups.json, shard_<i>.json and the
            grouped_input_sha256 binding
  execute   run each shard through a provider (claude | codex | custom command), then merge
  merge     merge result_<i>.json files against the prepared groups into summary.json
  validate  strictly validate a summary (and its binding to the prepared groups)

Exit: 0 all checks pass; 1 audit/execution/coverage failure; 2 malformed/missing input or zero groups.
There is deliberately no force / ignore bypass.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from _intake import canonical, formats

SCHEMA_VERSION = 1
POLICY_VERSION = "stage2-quality/v1"
GROUPED_BY = "claim"
VERDICTS = ("entailed", "partial_ok", "not_entailed")
SUMMARY_NAME = "summary.json"
HEX64 = re.compile(r"^[0-9a-f]{64}$")
DEFAULT_SHARDS = 4
DEFAULT_MAX_TURNS = 10
DEFAULT_TIMEOUT = 900

PROMPT = """You are the SC76 second reader for a research-intake Stage-2 audit.
For EACH item below decide whether its quotes (taken together) entail its claim:
- "entailed": the quotes directly state the claim, including every number and qualifier.
- "partial_ok": the quotes support the claim; only a harmless inferred label, unit, or rounding is
  not quoted verbatim, and nothing in the claim contradicts or goes beyond the quotes' facts.
- "not_entailed": a quote contradicts the claim, or the claim adds a number, scope, comparison,
  or causal statement the quotes do not support.
Judge only from the quotes; do not use outside knowledge. Judge every item exactly once.
Reply with ONLY a JSON array, one object per item, no prose and no code fence:
[{"entry": "<entry>", "claim_index": <int>, "verdict": "entailed|partial_ok|not_entailed", "reason": "<one sentence>"}]
"""


class InputError(ValueError):
    """Malformed or missing input; maps to exit 2."""


# ----------------------------------------------------------------------------- helpers

def _canon(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _is_int(value: Any) -> bool:
    return type(value) is int


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _load_json(path: Path) -> Any:
    try:
        return formats.load_json_strict(Path(path))
    except (formats.FormatError, OSError, ValueError, UnicodeError) as exc:
        raise InputError(f"{path}: {exc}") from exc


def _write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        formats.write_json_atomic(path, obj)
    except (formats.FormatError, OSError) as exc:
        raise InputError(f"cannot write {path}: {exc}") from exc


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _norm_quote(text: str) -> str:
    try:
        return str(canonical.normalized_quote(text))
    except Exception:  # noqa: BLE001 - fall back to whitespace folding
        return " ".join(text.split())


def _key(row: Any) -> tuple[str, int]:
    """(entry, claim_index) of a row; claim_index must be a non-negative integer (not bool, no sign)."""
    if not isinstance(row, dict):
        raise InputError(f"row is not an object: {row!r:.200}")
    ci = row.get("claim_index")
    if _is_int(ci):
        idx = ci
    elif isinstance(ci, str) and re.fullmatch(r"[0-9]+", ci.strip()):
        idx = int(ci.strip())
    else:
        raise InputError(f"claim_index must be a non-negative integer: {row!r:.200}")
    if idx < 0:
        raise InputError(f"claim_index must not be negative: {row!r:.200}")
    entry = row.get("entry")
    if not isinstance(entry, str) or not entry.strip():
        raise InputError(f"row without a string entry: {row!r:.200}")
    return entry, idx


# ----------------------------------------------------------------------------- grouping

def build_groups(rows: list[dict]) -> list[dict]:
    """Collapse quote rows into one group per (entry, claim_index); every sibling quote stays together.

    Conflicting claim text, a missing claim text, a group with no usable quote and negative or non-integer
    indices are input errors (nothing is silently dropped).
    """
    if not isinstance(rows, list):
        raise InputError("rows must be a list")
    groups: dict[tuple[str, int], dict] = {}
    for row in rows:
        k = _key(row)
        quotes = row.get("quotes")
        if quotes is None and row.get("quote") is not None:
            quotes = [row["quote"]]
        if not isinstance(quotes, list) or not all(isinstance(q, str) for q in quotes):
            raise InputError(f"{k}: quotes must be a list of strings")
        claim = row.get("claim")
        if claim is not None and not isinstance(claim, str):
            raise InputError(f"{k}: claim must be a string")
        claim = (claim or "").strip()
        g = groups.setdefault(k, {"entry": k[0], "claim_index": k[1], "claim": "", "quotes": [], "_seen": set()})
        if claim and g["claim"] and claim != g["claim"]:
            raise InputError(f"{k}: conflicting claim text across rows")
        g["claim"] = g["claim"] or claim
        for q in quotes:
            nq = _norm_quote(q)
            if nq and nq not in g["_seen"]:
                g["_seen"].add(nq)
                g["quotes"].append(q.strip())
    out = []
    for k in sorted(groups):
        g = groups[k]
        if not g["quotes"]:
            raise InputError(f"({k[0]}, {k[1]}): group has no usable quote")
        if not g["claim"]:
            raise InputError(f"({k[0]}, {k[1]}): claim text missing")
        out.append({"entry": g["entry"], "claim_index": g["claim_index"], "claim": g["claim"],
                    "quotes": sorted(g["quotes"], key=_norm_quote)})
    return out


def rows_from_entries(entries: list, uncovered: list[str] | None = None) -> list[dict]:
    """Quote rows from entries: anchors index key_claims; hash-only anchors carry no quote and are skipped."""
    rows: list[dict] = []
    for e in entries:
        if not isinstance(e, dict) or not isinstance(e.get("id"), str) or not e["id"]:
            raise InputError("entry rows need a string id")
        claims = e.get("key_claims") or []
        if not isinstance(claims, list):
            raise InputError(f"{e['id']}: key_claims must be a list")
        anchors = e.get("claim_anchors") or []
        if not isinstance(anchors, list):
            raise InputError(f"{e['id']}: claim_anchors must be a list")
        before = len(rows)
        for a in anchors:
            if not isinstance(a, dict):
                raise InputError(f"{e['id']}: claim_anchors rows must be objects")
            if not isinstance(a.get("quote"), str) or not a["quote"].strip():
                continue  # hash-only anchors carry no quote to judge
            row = {"entry": e["id"], "claim_index": a.get("claim_index"), "quotes": [a["quote"]]}
            _, ci = _key(row)
            if not 0 <= ci < len(claims):
                raise InputError(f"{e['id']}: claim_index {ci} outside key_claims")
            c = claims[ci]
            row["claim"] = (c.get("claim") or c.get("text") or "") if isinstance(c, dict) else c
            if not isinstance(row["claim"], str):
                raise InputError(f"{e['id']}: claim {ci} is not text")
            rows.append(row)
        if len(rows) == before and uncovered is not None:
            uncovered.append(e["id"])
    return rows


def rows_from_data(data: Any, uncovered: list[str] | None = None) -> list[dict]:
    """Accept quote rows ({entry, claim_index, ...}) and/or entries ({id, key_claims, claim_anchors})."""
    if isinstance(data, dict):
        for k in ("rows", "entries", "ledger", "dives"):
            if isinstance(data.get(k), list):
                data = data[k]
                break
        else:
            raise InputError("expected a list of rows/entries or an object with rows|entries|ledger|dives")
    if not isinstance(data, list):
        raise InputError("expected a JSON array of rows/entries")
    rows: list[dict] = []
    entries: list[dict] = []
    for item in data:
        if not isinstance(item, dict):
            raise InputError(f"row is not an object: {item!r:.200}")
        if "claim_index" in item and "entry" in item:
            rows.append(item)
        elif "id" in item:
            entries.append(item)
        else:
            raise InputError(f"row is neither a quote row nor an entry: {item!r:.200}")
    return rows + rows_from_entries(entries, uncovered)


def load_run_dir(run_dir: Path, uncovered: list[str] | None = None) -> list[dict]:
    files = sorted((Path(run_dir) / "stage2").glob("*.json"), key=lambda p: p.stem)
    if not files:
        ledger = Path(run_dir) / "dive-ledger.json"
        if ledger.is_file():
            return rows_from_data(_load_json(ledger), uncovered)
        raise InputError(f"no stage2/*.json (or dive-ledger.json) under {run_dir}")
    entries: list = []
    for f in files:
        data = _load_json(f)
        if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
            raise InputError(f"{f}: stage2 output must be {{entries: [...]}}")
        entries += data["entries"]
    return rows_from_entries(entries, uncovered)


def parse_ids(spec: str) -> list[str]:
    ids: list[str] = []
    for part in (p.strip() for p in str(spec).split(",")):
        if not part:
            continue
        if ".." in part:
            lo, hi = part.split("..", 1)
            m1, m2 = re.fullmatch(r"(.*?)([0-9]+)", lo), re.fullmatch(r"(.*?)([0-9]+)", hi)
            if not (m1 and m2) or (m2.group(1) and m2.group(1) != m1.group(1)) or int(m2.group(2)) < int(m1.group(2)):
                raise InputError(f"bad id range {part!r}")
            width = len(m1.group(2))
            ids += [f"{m1.group(1)}{n:0{width}d}" for n in range(int(m1.group(2)), int(m2.group(2)) + 1)]
        else:
            ids.append(part)
    if not ids:
        raise InputError("--ids is empty")
    return ids


def load_index(index: Path, ids: list[str], uncovered: list[str] | None = None) -> list[dict]:
    try:
        entries, _meta = formats.load_index_entries(Path(index))
    except (formats.FormatError, OSError, ValueError, UnicodeError) as exc:
        raise InputError(f"{index}: {exc}") from exc
    by_id = {str(r.get("id")): r for r in entries if isinstance(r, dict)}
    missing = [i for i in ids if i not in by_id]
    if missing:
        raise InputError(f"ids not in index: {missing[:10]}")
    return rows_from_entries([by_id[i] for i in ids], uncovered)


def grouped_input_sha256(groups: list[dict]) -> str:
    """Canonical digest of the grouped claims+quotes; every shard, result and summary binds to it."""
    return _sha(_canon(sorted(groups, key=lambda g: (g["entry"], g["claim_index"]))))


def shard_groups(groups: list[dict], shards: int) -> list[list[dict]]:
    if not _is_int(shards) or shards < 1:
        raise InputError("--shards must be a positive integer")
    k = min(shards, len(groups))
    out: list[list[dict]] = [[] for _ in range(k)]
    for i, g in enumerate(groups):
        out[i % k].append(g)
    owner: dict[tuple[str, int], int] = {}
    for si, sh in enumerate(out):
        for g in sh:
            key = (g["entry"], g["claim_index"])
            if key in owner:
                raise InputError(f"grouping invariant violated: {key} in shards {owner[key]} and {si}")
            owner[key] = si
    return out


_STALE = ("shard_*.json", "result_*.json", "prompt_*.txt", "reader_*.log", "workers.json", SUMMARY_NAME,
          "grouped_input.sha256")


def prepare(groups: list[dict], out_dir: Path, shards: int, *, uncovered: list[str] | None = None,
            source: dict | None = None) -> dict:
    """Write the prepared state; stale shards/results/workers/summary from earlier attempts are removed."""
    if not groups:
        raise InputError("zero claim groups")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    for pattern in _STALE:
        for stale in out_dir.glob(pattern):
            if stale.is_file():
                stale.unlink()
    parts = shard_groups(groups, shards)
    gsha, psha = grouped_input_sha256(groups), _sha(PROMPT)
    _write_text(out_dir / "prompt.txt", PROMPT)
    _write_text(out_dir / "grouped_input.sha256", gsha + "\n")
    manifest = {"schema_version": SCHEMA_VERSION, "policy_version": POLICY_VERSION, "grouped_by": GROUPED_BY,
                "grouped_input_sha256": gsha, "prompt_sha256": psha, "shards": len(parts), "total": len(groups),
                "uncovered_entries": sorted(set(uncovered or [])), "source": source or {}, "groups": groups}
    _write_json(out_dir / "manifest_groups.json", manifest)
    for i, sh in enumerate(parts):
        _write_json(out_dir / f"shard_{i}.json", {"schema_version": SCHEMA_VERSION, "shard": i,
                                                   "grouped_input_sha256": gsha, "prompt_sha256": psha, "groups": sh})
    return manifest


def load_prepared(out_dir: Path) -> tuple[dict, list[list[dict]]]:
    """Load manifest_groups.json and verify groups, digest and shard ownership are self-consistent."""
    out_dir = Path(out_dir)
    mp = out_dir / "manifest_groups.json"
    if not mp.is_file():
        raise InputError(f"no manifest_groups.json in {out_dir}; run prepare first")
    man = _load_json(mp)
    if isinstance(man, list):  # legacy: bare groups array
        man = {"schema_version": SCHEMA_VERSION, "groups": man}
    if not isinstance(man, dict) or not isinstance(man.get("groups"), list):
        raise InputError("manifest_groups.json must carry a groups array")
    groups = build_groups(man["groups"])
    if not groups:
        raise InputError("zero claim groups")
    gsha = grouped_input_sha256(groups)
    declared = man.get("grouped_input_sha256")
    if declared is not None and declared != gsha:
        raise InputError("manifest_groups.json grouped_input_sha256 does not match its groups")
    files = sorted(out_dir.glob("shard_*.json"), key=lambda p: int(re.sub(r"\D", "", p.stem) or 0))
    parts: list[list[dict]] = []
    for n, f in enumerate(files):
        if f.name != f"shard_{n}.json":
            raise InputError(f"shard files are not contiguous (found {f.name}, expected shard_{n}.json)")
        sd = _load_json(f)
        sg = sd.get("groups") if isinstance(sd, dict) else sd
        if isinstance(sd, dict) and sd.get("grouped_input_sha256") not in (None, gsha):
            raise InputError(f"{f.name} is bound to a different grouped input")
        parts.append(build_groups(sg if isinstance(sg, list) else []))
    if parts:
        flat = sorted((g["entry"], g["claim_index"]) for sh in parts for g in sh)
        if flat != sorted((g["entry"], g["claim_index"]) for g in groups) or len(flat) != len(set(flat)):
            raise InputError("shard files do not partition the prepared groups exactly once")
        if sorted(json.dumps(g, sort_keys=True) for sh in parts for g in sh) != sorted(
                json.dumps(g, sort_keys=True) for g in groups):
            raise InputError("shard contents differ from manifest_groups.json")
    return {**man, "groups": groups, "grouped_input_sha256": gsha, "prompt_sha256": man.get("prompt_sha256") or _sha(PROMPT)}, parts


# ----------------------------------------------------------------------------- execution

def extract_json_array(text: str) -> list | None:
    """Last JSON array of objects in the text (tolerates fences/preamble)."""
    dec = json.JSONDecoder()
    found = None
    for m in re.finditer(r"\[", text):
        try:
            val, _ = dec.raw_decode(text, m.start())
        except ValueError:
            continue
        if isinstance(val, list) and val and all(isinstance(v, dict) for v in val):
            found = val
    return found


def build_command(provider: str, provider_cmd: str | None, *, model: str, effort: str, max_turns: int,
                  shard: int, prompt_file: str) -> list[str]:
    """Provider argv. The prompt is always delivered on stdin (no argv size limit, no path delivery)."""
    subs = {"{model}": model, "{effort}": effort, "{max_turns}": str(max_turns), "{shard}": str(shard),
            "{prompt_file}": prompt_file}
    if provider_cmd:
        argv = shlex.split(provider_cmd)
        if not argv:
            raise InputError("--provider-cmd is empty")
        out = []
        for part in argv:
            for key, val in subs.items():
                part = part.replace(key, val)
            out.append(part)
        return out
    if provider == "claude":
        return ["claude", "-p", "--model", model, "--effort", effort, "--max-turns", str(max_turns),
                "--no-session-persistence"]
    if provider == "codex":
        return ["codex", "exec", "--ephemeral", "-c", f'model="{model}"', "-c", f'model_reasoning_effort="{effort}"', "-"]
    raise InputError("--provider custom needs --provider-cmd (placeholders: {model} {effort} {max_turns} "
                     "{shard} {prompt_file}; the prompt is also sent on stdin)")


def _pin_prefix(core: str | None) -> list[str]:
    prefix: list[str] = []
    if shutil.which("nice"):
        prefix += ["nice", "-n", "19"]
    if core and shutil.which("taskset"):
        prefix += ["taskset", "-c", core]
    return prefix


def _run_shard(i: int, cmd: list[str], prompt: str, log_path: Path, timeout: int, core: str | None,
               env: dict, result: dict) -> None:
    rec = {"shard": i, "core": core or "", "argv": cmd, "rc": None, "parsed": False, "timed_out": False,
           "started_at": _now(), "finished_at": "", "log": log_path.name, "log_sha256": ""}
    output = ""
    try:
        proc = subprocess.Popen(_pin_prefix(core) + cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, env=env, start_new_session=True)
        try:
            out, _ = proc.communicate(input=prompt.encode("utf-8"), timeout=timeout)
            rec["rc"] = proc.returncode
        except subprocess.TimeoutExpired:
            rec["timed_out"] = True
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                proc.kill()
            out, _ = proc.communicate()
            rec["rc"] = 124
        output = out.decode("utf-8", errors="replace") if out else ""
    except FileNotFoundError as exc:
        rec["rc"], output = 127, f"provider executable not found: {exc}\n"
    except OSError as exc:
        rec["rc"], output = 126, f"provider could not start: {exc}\n"
    log_path.write_text(output, encoding="utf-8")
    rec["log_sha256"] = hashlib.sha256(output.encode("utf-8")).hexdigest()
    rec["finished_at"] = _now()
    rec["_output"] = output
    result[i] = rec


def execute(out_dir: Path, *, provider: str = "claude", provider_cmd: str | None = None, model: str = "",
            effort: str = "", max_turns: int = DEFAULT_MAX_TURNS, cores: str | None = None,
            timeout: int = DEFAULT_TIMEOUT) -> dict:
    """Run every prepared shard through the provider, bind results to this attempt, write workers.json."""
    out_dir = Path(out_dir)
    man, parts = load_prepared(out_dir)
    if not parts:
        raise InputError("no shard files; run prepare first")
    if provider not in ("claude", "codex", "custom"):
        raise InputError("--provider must be claude, codex or custom")
    if not model.strip() or not effort.strip():
        raise InputError("--model and --effort are required for execute")
    for pattern in ("result_*.json", "workers.json", SUMMARY_NAME, "prompt_*.txt", "reader_*.log"):
        for stale in out_dir.glob(pattern):
            stale.unlink()
    attempt_id = f"sc76-{man['grouped_input_sha256'][:12]}-{int(time.time())}-{os.getpid()}"
    core_list = [c.strip() for c in (cores or "").split(",") if c.strip()]
    env = dict(os.environ)
    results: dict[int, dict] = {}
    threads = []
    for i, sh in enumerate(parts):
        prompt = f"{PROMPT}\nITEMS:\n{json.dumps(sh, ensure_ascii=False)}\n"
        pf = out_dir / f"prompt_{i}.txt"
        _write_text(pf, prompt)
        cmd = build_command(provider, provider_cmd, model=model, effort=effort, max_turns=max_turns, shard=i,
                            prompt_file=str(pf.resolve()))
        core = core_list[i % len(core_list)] if core_list else None
        t = threading.Thread(target=_run_shard, args=(i, cmd, prompt, out_dir / f"reader_{i}.log", timeout, core, env,
                                                      results), daemon=True)
        t.start()
        threads.append(t)
    for t in threads:
        t.join()
    workers = []
    for i in range(len(parts)):
        rec = results[i]
        arr = extract_json_array(rec.pop("_output"))
        if arr is not None:
            _write_json(out_dir / f"result_{i}.json", {
                "schema_version": SCHEMA_VERSION, "shard": i, "attempt_id": attempt_id,
                "grouped_input_sha256": man["grouped_input_sha256"], "prompt_sha256": man["prompt_sha256"],
                "results": arr})
        rec["parsed"] = arr is not None
        workers.append(rec)
    doc = {"schema_version": SCHEMA_VERSION, "attempt_id": attempt_id, "provider": provider, "model": model,
           "effort": effort, "grouped_input_sha256": man["grouped_input_sha256"],
           "prompt_sha256": man["prompt_sha256"], "workers": workers}
    _write_json(out_dir / "workers.json", doc)
    return doc


# ----------------------------------------------------------------------------- merge

def _shard_index(path: Path) -> int:
    m = re.fullmatch(r"result_(\d+)\.json", path.name)
    return int(m.group(1)) if m else -1


def merge(out_dir: Path, *, model: str = "", effort: str = "", provider: str = "") -> tuple[int, dict]:
    """Merge result files against the prepared groups; writes summary.json and returns (exit_code, summary)."""
    out_dir = Path(out_dir)
    man, parts = load_prepared(out_dir)
    expected = man["groups"]
    gsha = man["grouped_input_sha256"]
    want = {(g["entry"], g["claim_index"]): g for g in expected}
    owner = {(g["entry"], g["claim_index"]): i for i, sh in enumerate(parts) for g in sh}
    n_shards = len(parts) or None
    doc: dict | None = None
    wp = out_dir / "workers.json"
    if wp.is_file():
        doc = _load_json(wp)
        if not isinstance(doc, dict) or not isinstance(doc.get("workers"), list):
            raise InputError("workers.json must be {workers: [...]}")
    executed = doc is not None
    attempt = doc.get("attempt_id") if doc else None
    stale: list[str] = []
    seen: dict[tuple[str, int], dict] = {}
    dup: list[list] = []
    unexpected: list[list] = []
    invalid: list[dict] = []
    for f in sorted(out_dir.glob("result_*.json"), key=_shard_index):
        idx = _shard_index(f)
        rows = _load_json(f)
        env_ok = isinstance(rows, dict) and isinstance(rows.get("results"), list)
        if executed:
            if not env_ok or rows.get("attempt_id") != attempt or rows.get("grouped_input_sha256") != gsha \
                    or rows.get("shard") != idx:
                stale.append(f.name)
                continue
        if env_ok:
            if rows.get("grouped_input_sha256") not in (None, gsha):
                stale.append(f.name)
                continue
            rows = rows["results"]
        if n_shards is not None and not 0 <= idx < n_shards:
            stale.append(f.name)
            continue
        if not isinstance(rows, list):
            raise InputError(f"{f.name}: results must be a JSON array")
        for r in rows:
            k = _key(r)
            if k not in want or (owner and owner.get(k) != idx):
                unexpected.append(list(k))
                continue
            if k in seen:
                dup.append(list(k))
                continue
            verdict = r.get("verdict")
            if verdict not in VERDICTS:
                invalid.append({"entry": k[0], "claim_index": k[1], "verdict": verdict if isinstance(verdict, str) else None})
            seen[k] = {"entry": k[0], "claim_index": k[1], "verdict": verdict if isinstance(verdict, str) else None,
                       "reason": str(r.get("reason") or ""), "source": f.name}
    counts = {v: sum(1 for r in seen.values() if r["verdict"] == v) for v in VERDICTS}
    missing = [list(k) for k in want if k not in seen]
    results = sorted(seen.values(), key=lambda r: (r["entry"], r["claim_index"]))
    workers = list(doc["workers"]) if doc else []
    summary = {
        "schema_version": SCHEMA_VERSION, "policy_version": POLICY_VERSION, "grouped_by": GROUPED_BY,
        "provenance": "executed" if executed else "offline_review", "executed": executed,
        "attempt_id": attempt, "provider": (doc or {}).get("provider") or provider,
        "model": (doc or {}).get("model") or model, "effort": (doc or {}).get("effort") or effort,
        "shards": len(parts), "total": len(expected), "counts": counts,
        "missing_keys": missing, "duplicate_keys": dup, "unexpected_keys": unexpected,
        "invalid_verdicts": invalid, "stale_result_files": stale,
        "not_entailed_items": [r for r in results if r["verdict"] == "not_entailed"],
        "workers": workers, "grouped_input_sha256": gsha, "prompt_sha256": man["prompt_sha256"],
        "uncovered_entries": man.get("uncovered_entries", []), "results": results,
    }
    summary["exit_code"] = 0
    errs = validate_sc76_summary_obj(summary)
    if executed:
        errs += _executed_binding_errors(summary, doc, n_shards or 0)
    summary["validation_errors"] = errs
    if errs:
        summary["exit_code"] = 1
    _write_json(out_dir / SUMMARY_NAME, summary)
    return summary["exit_code"], summary


def _executed_binding_errors(summary: dict, doc: dict | None, n_shards: int) -> list[str]:
    errs: list[str] = []
    if doc is None:
        return errs
    if doc.get("grouped_input_sha256") != summary.get("grouped_input_sha256"):
        errs.append("workers.json is bound to a different grouped input")
    if len(doc.get("workers", [])) != n_shards:
        errs.append("workers.json does not cover every shard")
    if summary.get("stale_result_files"):
        errs.append(f"stale or unbound result files: {summary['stale_result_files']}")
    return errs


# ----------------------------------------------------------------------------- shared strict validators

def validate_sc76_summary_obj(summary: Any, *, expected_sha: str | None = None,
                              summary_bytes: bytes | None = None) -> list[str]:
    """Strict validation shared by merge, validate and session binding. Returns error strings (empty = valid)."""
    errs: list[str] = []
    if expected_sha is not None:
        if summary_bytes is None:
            errs.append("expected_sha given without the summary bytes to hash")
        elif hashlib.sha256(summary_bytes).hexdigest() != expected_sha:
            errs.append("summary SHA-256 does not match the exact bytes on disk")
    if not isinstance(summary, dict):
        return errs + ["summary is not an object"]
    if not _is_int(summary.get("schema_version")) or summary["schema_version"] != SCHEMA_VERSION:
        errs.append(f"schema_version must be integer {SCHEMA_VERSION}")
    if summary.get("grouped_by") != GROUPED_BY:
        errs.append(f"grouped_by must be {GROUPED_BY!r}")
    if not _is_int(summary.get("exit_code")) or summary["exit_code"] != 0:
        errs.append("exit_code must be 0")
    total = summary.get("total")
    if not _is_int(total) or total <= 0:
        errs.append("total must be a positive integer")
        total = None
    counts = summary.get("counts")
    if not isinstance(counts, dict) or set(counts) != set(VERDICTS) or not all(
            _is_int(v) and v >= 0 for v in counts.values()):
        errs.append("counts must carry exactly entailed/partial_ok/not_entailed as non-negative integers")
        counts = None
    elif total is not None and sum(counts.values()) != total:
        errs.append(f"sum(counts) {sum(counts.values())} != total {total}")
    if counts is not None and counts["not_entailed"] != 0:
        errs.append(f"counts.not_entailed is {counts['not_entailed']}; must be 0")
    for key in ("missing_keys", "duplicate_keys", "unexpected_keys", "invalid_verdicts", "not_entailed_items"):
        v = summary.get(key)
        if not isinstance(v, list):
            errs.append(f"{key} must be a list")
        elif v:
            errs.append(f"{key} is not empty ({len(v)})")
    if summary.get("stale_result_files"):
        errs.append("stale_result_files is not empty")
    if not (isinstance(summary.get("grouped_input_sha256"), str) and HEX64.match(summary["grouped_input_sha256"])):
        errs.append("grouped_input_sha256 must be 64 lowercase hex digits")
    results = summary.get("results")
    if not isinstance(results, list):
        errs.append("results must be a list")
    else:
        keys: set[tuple[str, int]] = set()
        tally = {v: 0 for v in VERDICTS}
        for r in results:
            if not isinstance(r, dict) or not isinstance(r.get("entry"), str) or not r["entry"] \
                    or not _is_int(r.get("claim_index")) or r["claim_index"] < 0:
                errs.append(f"result row has no valid (entry, claim_index): {r!r:.120}")
                continue
            if r.get("verdict") not in VERDICTS:
                errs.append(f"result {r['entry']}#{r['claim_index']} has an invalid verdict {r.get('verdict')!r}")
            else:
                tally[r["verdict"]] += 1
            k = (r["entry"], r["claim_index"])
            if k in keys:
                errs.append(f"duplicate result key {k}")
            keys.add(k)
        if total is not None and len(results) != total:
            errs.append(f"results length {len(results)} != total {total}")
        if counts is not None and tally != counts:
            errs.append("counts do not match the verdicts in results")
    executed = summary.get("executed")
    if not isinstance(executed, bool):
        errs.append("executed must be a boolean")
    workers = summary.get("workers")
    if not isinstance(workers, list):
        errs.append("workers must be a list")
        workers = []
    if executed is True:
        shards = summary.get("shards")
        if not _is_int(shards) or shards < 1:
            errs.append("shards must be a positive integer for an executed audit")
        elif sorted(w.get("shard") for w in workers if isinstance(w, dict)) != list(range(shards)):
            errs.append("workers must cover every shard exactly once")
        if not workers:
            errs.append("an executed audit needs worker records")
        if not (isinstance(summary.get("attempt_id"), str) and summary["attempt_id"]):
            errs.append("an executed audit needs an attempt_id")
        for w in workers:
            if not isinstance(w, dict) or not _is_int(w.get("rc")) or w["rc"] != 0 or w.get("parsed") is not True \
                    or w.get("timed_out") is True:
                errs.append(f"worker shard {w.get('shard') if isinstance(w, dict) else '?'} did not complete "
                            "(rc==0 and parsed==true required)")
    elif executed is False:
        if summary.get("provenance") != "offline_review":
            errs.append("a non-executed summary must declare provenance 'offline_review'")
        for w in workers:
            if isinstance(w, dict) and (not _is_int(w.get("rc")) or w["rc"] != 0 or w.get("parsed") is not True):
                errs.append("worker record present but not rc==0 and parsed==true")
    return errs


def _resolve(raw: Any, bases: list[Path]) -> Path | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    p = Path(raw)
    if p.is_absolute():
        return p
    for b in bases:
        if (b / p).exists():
            return b / p
    return p


def verify_sc76_session_binding(session: Any, *, base_dir: Path | str | None = None,
                                root: Path | str | None = None) -> list[str]:
    """Verify a session's second-reader binding. Returns error strings; never raises.

    Session keys: ``sc76_audit_summary`` (path) + ``sc76_audit_sha256`` (exact bytes) - the older names
    ``sc76_summary``/``sc76_summary_sha256`` are accepted - optional ``sc76_grouped_input_sha256``,
    ``sc76_required`` (missing binding is an error) and ``sc76_run_dir`` (recompute the grouped input from the
    run's stage2 outputs and compare).
    """
    try:
        return _verify_binding(session, base_dir if base_dir is not None else root)
    except Exception as exc:  # noqa: BLE001 - verifier contract: errors, not tracebacks
        return [f"sc76 binding verification failed: {type(exc).__name__}: {exc}"]


def _verify_binding(session: Any, base: Path | str | None) -> list[str]:
    if not isinstance(session, dict):
        return ["session must be an object"]
    raw = session.get("sc76_audit_summary", session.get("sc76_summary"))
    sha = session.get("sc76_audit_sha256", session.get("sc76_summary_sha256"))
    present = raw is not None or sha is not None
    if not present:
        return ["session requires an sc76 summary binding (sc76_audit_summary + sc76_audit_sha256)"] \
            if session.get("sc76_required") is True else []
    bases = [Path(base)] if base is not None else []
    bases.append(Path("."))
    if not isinstance(raw, str) or not raw.strip():
        return ["session sc76_audit_summary must be a non-empty path"]
    if not (isinstance(sha, str) and HEX64.match(sha)):
        return ["session sc76_audit_sha256 must be 64 lowercase hex digits (hash is mandatory with the path)"]
    path = _resolve(raw, bases)
    if path is None or not path.is_file():
        return [f"sc76 summary not found: {raw}"]
    data = path.read_bytes()
    try:
        summary = formats.load_json_strict(data.decode("utf-8"), is_path=False)
    except (formats.FormatError, UnicodeError, ValueError) as exc:
        return [f"sc76 summary unreadable: {exc}"]
    errs = validate_sc76_summary_obj(summary, expected_sha=sha, summary_bytes=data)
    if not isinstance(summary, dict):
        return errs
    bound = session.get("sc76_grouped_input_sha256")
    if bound is not None and bound != summary.get("grouped_input_sha256"):
        errs.append("summary grouped_input_sha256 differs from the session's sc76_grouped_input_sha256")
    sibling = path.parent / "manifest_groups.json"
    if sibling.is_file():
        try:
            man = formats.load_json_strict(sibling)
            groups = build_groups(man["groups"] if isinstance(man, dict) else man)
            if grouped_input_sha256(groups) != summary.get("grouped_input_sha256"):
                errs.append("summary is not bound to the prepared manifest_groups.json beside it")
        except (formats.FormatError, InputError, KeyError, TypeError, OSError, ValueError) as exc:
            errs.append(f"prepared manifest_groups.json unusable: {exc}")
    run_dir = _resolve(session.get("sc76_run_dir"), bases)
    if run_dir is not None:
        try:
            current = grouped_input_sha256(build_groups(load_run_dir(run_dir)))
            if current != summary.get("grouped_input_sha256"):
                errs.append("current claims/quotes in the run no longer match the audited grouped input")
        except (InputError, OSError, ValueError) as exc:
            errs.append(f"cannot recompute the current grouped input: {exc}")
    return errs


# ----------------------------------------------------------------------------- CLI

def _load_rows(args: argparse.Namespace, uncovered: list[str]) -> tuple[list[dict], dict]:
    given = [n for n, v in (("run-dir", args.run_dir), ("input", args.input), ("ledger", args.ledger),
                            ("index", args.index)) if v is not None]
    explicit = [n for n in given if n != "run-dir"]
    if len(explicit) > 1 or (args.index is not None) != (args.ids is not None):
        raise InputError("give one source: --run-dir | --input FILE | --ledger FILE | --index FILE --ids IDS")
    if args.input is not None:
        return rows_from_data(_load_json(args.input), uncovered), {"kind": "rows", "path": str(args.input)}
    if args.ledger is not None:
        return rows_from_data(_load_json(args.ledger), uncovered), {"kind": "ledger", "path": str(args.ledger)}
    if args.index is not None:
        return load_index(args.index, parse_ids(args.ids), uncovered), {"kind": "index", "path": str(args.index),
                                                                         "ids": args.ids}
    if args.run_dir is None:
        raise InputError("--run-dir (or another source) is required")
    return load_run_dir(args.run_dir, uncovered), {"kind": "run_dir", "path": str(args.run_dir)}


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p: argparse.ArgumentParser, *, sources: bool) -> None:
        p.add_argument("--run-dir", type=Path, help="intake run directory (stage2/*.json; default out dir run-dir/sc76)")
        p.add_argument("--out-dir", type=Path, help="SC76 working directory (default <run-dir>/sc76)")
        if sources:
            p.add_argument("--input", type=Path, help="JSON rows [{entry, claim_index, claim, quotes}]")
            p.add_argument("--ledger", type=Path, help="dive-ledger.json (rows or entries)")
            p.add_argument("--index", type=Path, help="intake index file (with --ids)")
            p.add_argument("--ids", help='ids, e.g. "a-0001..a-0009,a-0012"')
            p.add_argument("--shards", type=int, default=DEFAULT_SHARDS)
            p.add_argument("--strict-coverage", action="store_true",
                           help="fail when a selected entry has no quoted anchor (never silently dropped)")

    common(sub.add_parser("prepare", help="build groups and shards (no provider needed)"), sources=True)
    ex = sub.add_parser("execute", help="run shards through a provider, then merge")
    common(ex, sources=True)
    ex.add_argument("--provider", choices=["claude", "codex", "custom"], default="claude")
    ex.add_argument("--provider-cmd", help="command template (placeholders {model} {effort} {max_turns} {shard} "
                                           "{prompt_file}); prompt is sent on stdin")
    ex.add_argument("--model", required=True)
    ex.add_argument("--effort", required=True)
    ex.add_argument("--max-turns", type=int, default=DEFAULT_MAX_TURNS)
    ex.add_argument("--cores", help="comma list of cpu sets, one per shard round-robin (default: unpinned)")
    ex.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, help="per-shard wall seconds")
    mg = sub.add_parser("merge", help="merge result_<i>.json into summary.json (no provider needed)")
    common(mg, sources=False)
    mg.add_argument("--model", default="")
    mg.add_argument("--effort", default="")
    mg.add_argument("--provider", default="")
    va = sub.add_parser("validate", help="strictly validate a summary (no provider needed)")
    common(va, sources=False)
    va.add_argument("--summary", type=Path)
    va.add_argument("--expected-sha256")
    va.add_argument("--session", type=Path, help="session JSON carrying sc76_audit_summary/sc76_audit_sha256")
    va.add_argument("--base-dir", type=Path)
    return ap


def _out_dir(args: argparse.Namespace) -> Path:
    if args.out_dir is not None:
        return args.out_dir
    if args.run_dir is not None:
        return args.run_dir / "sc76"
    raise InputError("--out-dir or --run-dir is required")


def _do_prepare(args: argparse.Namespace) -> tuple[Path, dict, list[str]]:
    uncovered: list[str] = []
    rows, source = _load_rows(args, uncovered)
    groups = build_groups(rows)
    if not groups:
        raise InputError("zero claim groups")
    if uncovered and args.strict_coverage:
        raise InputError(f"entries without a quoted anchor: {sorted(set(uncovered))[:10]}")
    out_dir = _out_dir(args)
    prepare(groups, out_dir, args.shards, uncovered=uncovered, source=source)
    return out_dir, {"groups": len(groups)}, uncovered


def _summary_line(code: int, s: dict) -> str:
    return (f"SC76 exit={code} total={s['total']} counts={s['counts']} missing={len(s['missing_keys'])} "
            f"duplicates={len(s['duplicate_keys'])} executed={s['executed']}")


def _run(args: argparse.Namespace) -> int:
    if args.cmd == "prepare":
        out_dir, info, uncovered = _do_prepare(args)
        man = _load_json(out_dir / "manifest_groups.json")
        print(f"PREPARED groups={info['groups']} shards={man['shards']} out={out_dir} "
              f"grouped_input_sha256={man['grouped_input_sha256']}")
        if uncovered:
            print(f"WARNING: {len(set(uncovered))} entr(ies) have no quoted anchor and form no group: "
                  f"{sorted(set(uncovered))[:10]}", file=sys.stderr)
        return 0
    if args.cmd == "execute":
        if args.max_turns < 1 or args.timeout < 1:
            raise InputError("--max-turns and --timeout must be >= 1")
        has_source = any(v is not None for v in (args.input, args.ledger, args.index))
        if has_source or not (_out_dir(args) / "manifest_groups.json").is_file():
            _do_prepare(args)
        out_dir = _out_dir(args)
        execute(out_dir, provider=args.provider, provider_cmd=args.provider_cmd, model=args.model,
                effort=args.effort, max_turns=args.max_turns, cores=args.cores, timeout=args.timeout)
        code, s = merge(out_dir)
        print(_summary_line(code, s))
        for e in s.get("validation_errors", []):
            print(f"  - {e}", file=sys.stderr)
        return code
    if args.cmd == "merge":
        code, s = merge(_out_dir(args), model=args.model, effort=args.effort, provider=args.provider)
        print(_summary_line(code, s))
        for e in s.get("validation_errors", []):
            print(f"  - {e}", file=sys.stderr)
        return code
    # validate
    if args.session is not None:
        errs = verify_sc76_session_binding(_load_json(args.session), base_dir=args.base_dir)
    else:
        path = args.summary or (_out_dir(args) / SUMMARY_NAME)
        if not path.is_file():
            raise InputError(f"summary not found: {path}")
        data = path.read_bytes()
        try:
            summary = formats.load_json_strict(data.decode("utf-8"), is_path=False)
        except (formats.FormatError, UnicodeError) as exc:
            raise InputError(f"{path}: {exc}") from exc
        errs = validate_sc76_summary_obj(summary, expected_sha=args.expected_sha256, summary_bytes=data)
        man = path.parent / "manifest_groups.json"
        if isinstance(summary, dict) and man.is_file():
            try:
                prepared, _ = load_prepared(path.parent)
                if prepared["grouped_input_sha256"] != summary.get("grouped_input_sha256"):
                    errs.append("summary is not bound to the prepared manifest_groups.json beside it")
            except InputError as exc:
                errs.append(str(exc))
    print(json.dumps({"policy_version": POLICY_VERSION, "ok": not errs, "errors": errs}, indent=2))
    return 0 if not errs else 1


def main(argv: list[str] | None = None) -> int:
    ap = build_parser()
    try:
        args = ap.parse_args(argv)
    except SystemExit as exc:
        return 2 if exc.code else 0
    try:
        return _run(args)
    except InputError as exc:
        print(f"INPUT ERROR: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 - never surface a traceback at the CLI boundary
        print(f"INPUT ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
