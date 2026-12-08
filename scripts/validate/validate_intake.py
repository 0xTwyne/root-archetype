#!/usr/bin/env python3
"""Stdlib-only validator for root-archetype research-intake config, index, anchors, and Stage 3/4 plans.

Works identically on:
  - A freshly spawned project (validates repos/<log_repo>/wiki/research/{intake-config.json,intake_index.yaml})
  - The root-archetype repo itself (validates templates/log-repo/wiki/research/ when no spawned knowledge repo exists)

Modes:
  python3 scripts/validate/validate_intake.py
      Validate intake-config.json and all intake_index.yaml files against wiki/taxonomy.yaml.
  python3 scripts/validate/validate_intake.py --check-anchors <anchors.json>
      Verify every claimed anchor quote exists verbatim in its stored raw text file with matching SHA-256.
  python3 scripts/validate/validate_intake.py --plan-file <stage3-plan.md> [--session-file <.research-session.json>]
      Validate Stage-3 filing payload JSON and (with --session-file) Stage-4 completion & plan SHA-256 parity.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent.parent

VALID_MODES = {"full", "quick"}
VALID_SELECTION_POLICIES = {"accept-all-recommended", "top-k", "operator-select"}
VALID_INDEX_SCOPES = {"wiki", "user"}
VALID_DISCOVERED_VIA = {"user", "expansion", "dive-expansion", ""}
VALID_VERACITY = {"stage1-unverified", "dive-verified", "dive-overturned", "quick", ""}
VALID_STATUS = {"reference", "spike-planned", "monitor", "adopted", "rejected", ""}
VALID_DISPOSITION = {"pending", "filed", "monitor", "declined", "knowledge-only", "reference", ""}
VALID_ANCHOR_VERDICTS = {"CONFIRMED", "PARTIAL", "OVERTURNED", "NOT-FOUND-IN-SOURCE"}


def _resolve_knowledge_dir(root: Path) -> Path | None:
    manifest = root / ".archetype-manifest.json"
    if manifest.is_file():
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
            log_repo = data.get("log_repo_name", "")
            if log_repo:
                cand = root / "repos" / log_repo
                if cand.is_dir():
                    return cand
        except (ValueError, OSError):
            pass
    tmpl = root / "templates" / "log-repo"
    if tmpl.is_dir():
        return tmpl
    return None


def _parse_yaml_val(v: str) -> Any:
    v = v.strip()
    if v.startswith("[") and v.endswith("]"):
        inner = v[1:-1].strip()
        if not inner:
            return []
        return [x.strip().strip('"').strip("'") for x in inner.split(",") if x.strip()]
    low = v.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    return v.strip('"').strip("'")


def _parse_flat_yaml_list(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    entries: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if re.match(r"^entries:\s*(\[\s*\])?\s*$", raw):
            continue
        m_item = re.match(r"^\s*-\s+([A-Za-z0-9_-]+):\s*(.*)$", raw)
        if m_item:
            if cur is not None:
                entries.append(cur)
            cur = {m_item.group(1): _parse_yaml_val(m_item.group(2))}
            continue
        if cur is not None:
            m_kv = re.match(r"^\s+([A-Za-z0-9_-]+):\s*(.*)$", raw)
            if m_kv:
                cur[m_kv.group(1)] = _parse_yaml_val(m_kv.group(2))
    if cur is not None:
        entries.append(cur)
    return entries


def _load_taxonomy_categories(taxonomy_path: Path) -> set[str]:
    if not taxonomy_path.is_file():
        return set()
    cats: set[str] = set()
    in_categories = False
    for raw in taxonomy_path.read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if re.match(r"^categories:\s*$", stripped):
            in_categories = True
            continue
        if not raw.startswith((" ", "\t")) and ":" in stripped:
            in_categories = False
            continue
        if in_categories:
            m = re.match(r"^\s*-\s*name:\s*(.+)$", raw)
            if m:
                cats.add(m.group(1).strip().strip('"').strip("'"))
    return cats


def _norm_url(url: str) -> str:
    u = url.strip().lower().rstrip("/")
    u = re.sub(r"^https?://", "", u)
    return u


def validate_config(config_path: Path) -> list[str]:
    errors: list[str] = []
    if not config_path.is_file():
        return [f"Missing intake config: {config_path}"]
    try:
        cfg = json.loads(config_path.read_text(encoding="utf-8"))
    except ValueError as exc:
        return [f"{config_path}: invalid JSON ({exc})"]
    if not isinstance(cfg, dict):
        return [f"{config_path}: root must be a JSON object"]

    if cfg.get("schema_version") != 1:
        errors.append(f"{config_path}: schema_version must be 1 (got {cfg.get('schema_version')!r})")

    mode = cfg.get("mode")
    if mode not in VALID_MODES:
        errors.append(f"{config_path}: mode must be one of {sorted(VALID_MODES)} (got {mode!r})")

    s1 = cfg.get("stage1", {})
    if not isinstance(s1, dict):
        errors.append(f"{config_path}: stage1 must be an object")
    else:
        max_exp = s1.get("max_expansion_candidates", 8)
        if not isinstance(max_exp, int) or isinstance(max_exp, bool) or not (0 <= max_exp <= 50):
            errors.append(f"{config_path}: stage1.max_expansion_candidates must be int 0..50")

    s2 = cfg.get("stage2", {})
    if not isinstance(s2, dict):
        errors.append(f"{config_path}: stage2 must be an object")
    else:
        sel = s2.get("selection_policy")
        if sel not in VALID_SELECTION_POLICIES:
            errors.append(
                f"{config_path}: stage2.selection_policy must be one of {sorted(VALID_SELECTION_POLICIES)} (got {sel!r})"
            )
        mw = s2.get("max_waves")
        if not isinstance(mw, int) or isinstance(mw, bool) or not (0 <= mw <= 4):
            errors.append(f"{config_path}: stage2.max_waves must be int 0..4 (got {mw!r})")
        tk = s2.get("top_k", 5)
        if not isinstance(tk, int) or isinstance(tk, bool) or not (1 <= tk <= 30):
            errors.append(f"{config_path}: stage2.top_k must be int 1..30 (got {tk!r})")
        ms = s2.get("max_surfaced_per_wave", 6)
        if not isinstance(ms, int) or isinstance(ms, bool) or not (0 <= ms <= 25):
            errors.append(f"{config_path}: stage2.max_surfaced_per_wave must be int 0..25 (got {ms!r})")
        fq = s2.get("framing_questions", [])
        if not isinstance(fq, list) or not all(isinstance(q, str) and q.strip() for q in fq):
            errors.append(f"{config_path}: stage2.framing_questions must be a list of non-empty strings")

    idx_cfg = cfg.get("index", {})
    if not isinstance(idx_cfg, dict):
        errors.append(f"{config_path}: index must be an object")
    else:
        scope = idx_cfg.get("index_scope")
        if scope not in VALID_INDEX_SCOPES:
            errors.append(
                f"{config_path}: index.index_scope must be one of {sorted(VALID_INDEX_SCOPES)} (got {scope!r})"
            )

    return errors


def validate_index_files(index_paths: list[Path], valid_categories: set[str]) -> tuple[list[str], int]:
    errors: list[str] = []
    seen_ids: dict[str, Path] = {}
    seen_urls: dict[str, Path] = {}
    total = 0

    for idx_path in index_paths:
        if not idx_path.is_file():
            continue
        entries = _parse_flat_yaml_list(idx_path)
        for i, entry in enumerate(entries, 1):
            total += 1
            eid = str(entry.get("id", "")).strip()
            title = str(entry.get("title", "")).strip()
            src = str(entry.get("source", "")).strip()
            label = eid or f"entry#{i}"

            if not title:
                errors.append(f"{idx_path} [{label}]: missing required 'title'")
            if not src:
                errors.append(f"{idx_path} [{label}]: missing required 'source'")

            if eid:
                if eid in seen_ids:
                    errors.append(f"{idx_path} [{eid}]: duplicate id (already in {seen_ids[eid]})")
                seen_ids[eid] = idx_path

            if src:
                nu = _norm_url(src)
                if nu in seen_urls:
                    errors.append(f"{idx_path} [{label}]: duplicate source URL '{src}' (already in {seen_urls[nu]})")
                seen_urls[nu] = idx_path

            cats = entry.get("categories", [])
            if isinstance(cats, str):
                cats = [cats] if cats else []
            if valid_categories and isinstance(cats, list):
                for c in cats:
                    if c not in valid_categories:
                        errors.append(
                            f"{idx_path} [{label}]: unknown category '{c}' (allowed: {sorted(valid_categories)})"
                        )

            for field, allowed in (
                ("discovered_via", VALID_DISCOVERED_VIA),
                ("veracity", VALID_VERACITY),
                ("status", VALID_STATUS),
                ("disposition", VALID_DISPOSITION),
            ):
                val = str(entry.get(field, "")).strip()
                if val not in allowed:
                    errors.append(f"{idx_path} [{label}]: invalid {field}='{val}'")

    return errors, total


def validate_anchors(anchors_path: Path, base_dir: Path) -> tuple[list[str], int]:
    errors: list[str] = []
    if not anchors_path.is_file():
        return [f"Anchors file not found: {anchors_path}"], 0
    try:
        data = json.loads(anchors_path.read_text(encoding="utf-8"))
    except ValueError as exc:
        return [f"{anchors_path}: invalid JSON ({exc})"], 0

    anchors = data.get("anchors") if isinstance(data, dict) else None
    if not isinstance(anchors, list):
        return [f"{anchors_path}: expected object with 'anchors' list"], 0

    cache_text: dict[Path, str] = {}
    cache_sha: dict[Path, str] = {}

    for i, item in enumerate(anchors, 1):
        if not isinstance(item, dict):
            errors.append(f"{anchors_path} [#{i}]: anchor must be an object")
            continue
        eid = str(item.get("entry_id", f"#{i}"))
        verdict = str(item.get("verdict", "")).strip()
        if verdict not in VALID_ANCHOR_VERDICTS:
            errors.append(f"{anchors_path} [{eid}]: invalid verdict '{verdict}'")
            continue

        raw_rel = str(item.get("raw_file", "")).strip()
        if not raw_rel:
            errors.append(f"{anchors_path} [{eid}]: missing raw_file")
            continue
        raw_path = Path(raw_rel)
        if not raw_path.is_absolute():
            raw_path = (base_dir / raw_path).resolve()
        if not raw_path.is_file():
            errors.append(f"{anchors_path} [{eid}]: raw_file not found: {raw_rel}")
            continue

        if raw_path not in cache_text:
            raw_bytes = raw_path.read_bytes()
            cache_sha[raw_path] = hashlib.sha256(raw_bytes).hexdigest()
            cache_text[raw_path] = raw_bytes.decode("utf-8", errors="replace")

        expected_sha = str(item.get("raw_sha256", "")).strip().lower()
        if expected_sha and expected_sha != cache_sha[raw_path]:
            errors.append(
                f"{anchors_path} [{eid}]: raw_sha256 mismatch (got {expected_sha[:12]}, actual {cache_sha[raw_path][:12]})"
            )

        quote = str(item.get("quote", ""))
        if verdict != "NOT-FOUND-IN-SOURCE":
            if not quote.strip():
                errors.append(f"{anchors_path} [{eid}]: verdict {verdict} requires a non-empty verbatim quote")
            elif quote not in cache_text[raw_path]:
                errors.append(f"{anchors_path} [{eid}]: quote not found verbatim in {raw_rel}")

    return errors, len(anchors)


def validate_plan_and_session(plan_path: Path, session_path: Path | None) -> list[str]:
    errors: list[str] = []
    if not plan_path.is_file():
        return [f"Plan file not found: {plan_path}"]
    plan_bytes = plan_path.read_bytes()
    plan_sha = hashlib.sha256(plan_bytes).hexdigest()
    plan_txt = plan_bytes.decode("utf-8", errors="replace")

    m = re.search(r"## Stage-3 filing payload\s*```json\s*(.*?)\s*```", plan_txt, flags=re.S)
    if not m:
        return [f"{plan_path}: missing '## Stage-3 filing payload' fenced JSON block"]
    try:
        payload = json.loads(m.group(1))
    except ValueError as exc:
        return [f"{plan_path}: invalid filing payload JSON ({exc})"]

    for req_key in ("format_version", "proposed_tasks", "entry_updates"):
        if req_key not in payload:
            errors.append(f"{plan_path}: filing payload missing required key '{req_key}'")

    if isinstance(payload.get("proposed_tasks"), list):
        for i, task in enumerate(payload["proposed_tasks"], 1):
            if not isinstance(task, dict):
                errors.append(f"{plan_path}: proposed_tasks[{i}] must be an object")
                continue
            for k in ("id", "target_handoff", "task_text", "done_when"):
                if not str(task.get(k, "")).strip():
                    errors.append(f"{plan_path}: proposed_tasks[{i}] missing '{k}'")

    if session_path is not None:
        if not session_path.is_file():
            errors.append(f"Session file not found: {session_path}")
        else:
            try:
                sess = json.loads(session_path.read_text(encoding="utf-8"))
            except ValueError as exc:
                errors.append(f"{session_path}: invalid JSON ({exc})")
                return errors
            if sess.get("stage") != "stage4-complete":
                errors.append(f"{session_path}: expected stage='stage4-complete' (got {sess.get('stage')!r})")
            sess_sha = (
                sess.get("stage4", {}).get("plan_sha256")
                or sess.get("stage3_filing", {}).get("plan_sha256")
                or ""
            )
            if sess_sha != plan_sha:
                errors.append(
                    f"{session_path}: plan_sha256 mismatch (session={sess_sha[:12]}, plan={plan_sha[:12]})"
                )

    return errors


def main() -> int:
    ap = argparse.ArgumentParser(description="Validate research-intake config, index, anchors, and Stage 3/4 plans.")
    ap.add_argument("--config", type=Path, default=None, help="Explicit intake-config.json path")
    ap.add_argument("--index", type=Path, action="append", default=None, help="Explicit intake_index.yaml path(s)")
    ap.add_argument("--taxonomy", type=Path, default=None, help="Explicit taxonomy.yaml path")
    ap.add_argument("--check-anchors", type=Path, default=None, help="Verify verbatim raw anchors manifest JSON")
    ap.add_argument("--plan-file", type=Path, default=None, help="Validate Stage-3 plan markdown file")
    ap.add_argument("--session-file", type=Path, default=None, help="Validate Stage-4 session JSON against --plan-file")
    args = ap.parse_args()

    errors: list[str] = []
    know_dir = _resolve_knowledge_dir(REPO_ROOT)

    # Check 1: Config + Index validation (unless strictly running standalone anchor/plan check with explicit paths)
    run_default_checks = not (args.check_anchors or args.plan_file) or bool(args.config or args.index)
    entry_count = 0
    if run_default_checks:
        cfg_path = args.config or (know_dir / "wiki" / "research" / "intake-config.json" if know_dir else None)
        tax_path = args.taxonomy or (know_dir / "wiki" / "taxonomy.yaml" if know_dir else None)
        if cfg_path is not None:
            # On the archetype repo itself, repos/<log_repo> may predate intake-config.json; fall back to template
            if not cfg_path.is_file() and args.config is None:
                tmpl_cfg = REPO_ROOT / "templates" / "log-repo" / "wiki" / "research" / "intake-config.json"
                if tmpl_cfg.is_file():
                    cfg_path = tmpl_cfg
            errors.extend(validate_config(cfg_path))
        valid_cats = _load_taxonomy_categories(tax_path) if tax_path else set()

        if args.index:
            idx_paths = list(args.index)
        elif know_dir:
            idx_paths = [know_dir / "wiki" / "research" / "intake_index.yaml"]
            notes_dir = know_dir / "notes"
            if notes_dir.is_dir():
                idx_paths.extend(sorted(notes_dir.glob("*/research/intake_index.yaml")))
        else:
            idx_paths = []
        idx_errs, entry_count = validate_index_files(idx_paths, valid_cats)
        errors.extend(idx_errs)

    anchor_count = 0
    if args.check_anchors:
        a_errs, anchor_count = validate_anchors(args.check_anchors, REPO_ROOT)
        errors.extend(a_errs)

    if args.plan_file:
        errors.extend(validate_plan_and_session(args.plan_file, args.session_file))

    if errors:
        print("Intake validation FAILED:")
        for e in errors:
            print(f"  - {e}")
        return 1

    parts = []
    if run_default_checks:
        parts.append(f"{entry_count} index entry(ies)")
    if args.check_anchors:
        parts.append(f"{anchor_count} anchor(s) verified")
    if args.plan_file:
        parts.append("Stage-3/4 plan OK")
    print("OK: Research intake validated (" + ", ".join(parts) + ")")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
