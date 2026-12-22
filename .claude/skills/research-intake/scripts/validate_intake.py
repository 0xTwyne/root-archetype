#!/usr/bin/env python3
"""Portable research-intake config, index, anchor and filing validator."""
from __future__ import annotations

import argparse
import copy
import hashlib
import os
import re
import sys
from pathlib import Path
from _intake import formats, canonical
from _intake.plans import validate_plan_payload, session_cleanup_eligible, verify_session_bindings

REPO_ROOT = Path(__file__).resolve().parents[4]
VALID_MODES = {"full", "quick"}
VALID_SELECTION_POLICIES = {"accept-all-recommended", "top-k", "operator-select"}
VALID_INDEX_SCOPES = {"wiki", "user"}
VALID_DISCOVERED_VIA = {"user", "seed", "input", "expansion", "dive-expansion", "search", "stage2b", ""}
VALID_VERACITY = {"stage1-unverified", "dive-verified", "dive-overturned", "quick", ""}
VALID_STATUS = {"reference", "spike-planned", "monitor", "adopted", "rejected", ""}
VALID_DISPOSITION = {"pending", "filed", "monitor", "declined", "knowledge-only", "knowledge_only", "reference", "awaiting-dive", "awaiting_dive", "integrated", ""}


def _nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def _resolve_knowledge_dir(root: Path) -> Path | None:
    override = os.environ.get("ARCHETYPE_LOG_REPO")
    if override:
        path = Path(override)
        candidates = [path] if path.is_absolute() else [root / "repos" / path, root / path]
        for candidate in candidates:
            if candidate.is_dir():
                return candidate.resolve()
        raise ValueError("ARCHETYPE_LOG_REPO does not identify a directory")
    manifest = root / ".archetype-manifest.json"
    if manifest.is_file():
        data = formats.load_json_strict(manifest)
        if not isinstance(data, dict):
            raise ValueError("manifest must be an object")
        name = data.get("log_repo_name")
        if _nonempty(name):
            candidate = (root / "repos" / name).resolve()
            if not candidate.is_relative_to(root.resolve()):
                raise ValueError("manifest knowledge path escapes project root")
            if candidate.is_dir():
                return candidate
    template = root / "templates/log-repo"
    return template if template.is_dir() else None


def _parse_flat_yaml_list(path: Path) -> list[dict]:
    return formats.load_index_entries(path)[0]


def _load_taxonomy_categories(path: Path) -> set[str]:
    return formats.load_taxonomy_categories(path)


def _norm_url(url: str) -> str:
    return canonical.normalize_url(url)


def validate_config(config_path: Path | dict) -> list[str]:
    try:
        cfg = config_path if isinstance(config_path, dict) else formats.load_json_strict(config_path)
    except (OSError, ValueError) as exc:
        return [f"invalid intake config: {exc}"]
    if not isinstance(cfg, dict):
        return ["config root must be an object"]
    errors = []
    if type(cfg.get("schema_version")) is not int or cfg.get("schema_version") != 1:
        errors.append("schema_version must be integer 1")
    if not isinstance(cfg.get("mode"), str) or cfg["mode"] not in VALID_MODES:
        errors.append("mode must be full or quick")
    specs = {
        "stage1": {
            "auto_literature_expansion": bool, "max_expansion_candidates": (0, 50),
            "max_expansion_depth": (0, 10), "contradiction_queries_per_claim": (0, 25),
            "run_contradiction_pass": bool, "external_content_quarantine": bool,
            "invalid_decline_reasons": list,
        },
        "stage2": {
            "selection_policy": VALID_SELECTION_POLICIES, "top_k": (1, 30),
            "max_waves": (0, 4), "auto_expand_surfaced_sources": bool,
            "max_surfaced_per_wave": (0, 25), "require_raw_anchors": bool,
            "second_reader_audit": bool, "framing_questions": list,
            "surfaced_overflow": {"typed-skip-with-waiver", "error", "stop"},
            "second_reader_gate": {"zero-not-entailed"},
            "pdf_custody": {"unanchored", "retained", "required"},
            "read_chunk_chars": (1000, 1000000), "max_full_sources_per_worker": (1, 16),
            "max_light_reencounters_per_worker": (0, 50),
            "depth_worker_min_tier": {"cheap", "fast", "mid", "default", "top", "frontier"},
            "depth_worker_min_effort": {"low", "medium", "high", "xhigh", "max", "ultra"},
            "require_repo_head_pin": bool, "anchor_enforced_from": "date",
            "require_quality_receipt": bool, "require_stage2_quality": bool,
            "require_sc76": bool, "require_sc76_audit": bool,
            "quality_policy": str, "policy_file": str,
        },
        "stage3": {
            "require_operator_approval": bool, "require_codebase_grounding": bool,
            "require_stop_rules": bool, "include_explicit_declines": bool,
            "filing_format_version": {1, 2}, "require_min_rigor_controls": bool,
            "target_packets_min": (0, 50), "target_packets_max": (0, 50),
        },
        "stage4": {
            "auto_create_handoffs": bool, "handoff_target": str,
            "write_wiki_digest": bool, "rebuild_indexes_on_close": bool,
            "commit_session_copy": bool,
        },
        "index": {
            "id_prefix": str, "index_scope": VALID_INDEX_SCOPES,
            "session_state_file": str, "session_stale_days": (1, 3650),
        },
        "project_context": {
            "primary_targets": list, "deployment_targets": list, "baseline_docs": list,
            "exclusion_rules": list, "capabilities_file": str, "cross_reference_map": str,
        },
    }
    unknown = set(cfg) - {"schema_version", "mode", *specs}
    if unknown:
        errors.append(f"unknown config keys: {sorted(unknown)}")
    for section, fields in specs.items():
        values = cfg.get(section, {})
        if not isinstance(values, dict):
            errors.append(f"{section} must be an object")
            continue
        if set(values) - set(fields):
            errors.append(f"unknown {section} keys: {sorted(set(values) - set(fields))}")
        for key, value in values.items():
            kind = fields.get(key)
            if kind is None:
                continue
            label = f"{section}.{key}"
            if kind is bool:
                valid = type(value) is bool
            elif kind is str:
                valid = _nonempty(value)
            elif kind is list:
                valid = isinstance(value, list) and all(_nonempty(v) for v in value)
            elif kind == "date":
                valid = value == "" or canonical.is_valid_iso_date(value)
            elif isinstance(kind, tuple):
                valid = type(value) is int and kind[0] <= value <= kind[1]
            else:
                valid = type(value) in (str, int) and value in kind
            if not valid:
                errors.append(f"{label}: invalid type or value {value!r}")
    s1, s2, idx = (cfg.get(k) for k in ("stage1", "stage2", "index"))
    if not isinstance(s1, dict) or s1.get("external_content_quarantine") is not True:
        errors.append("stage1.external_content_quarantine must be true")
    if isinstance(s2, dict):
        if not isinstance(s2.get("selection_policy"), str) or s2["selection_policy"] not in VALID_SELECTION_POLICIES:
            errors.append("stage2.selection_policy is required and must be valid")
        if type(s2.get("max_waves")) is not int or not 0 <= s2["max_waves"] <= 4:
            errors.append("stage2.max_waves must be integer 0..4")
    if isinstance(idx, dict):
        if not isinstance(idx.get("index_scope"), str) or idx["index_scope"] not in VALID_INDEX_SCOPES:
            errors.append("index.index_scope must be wiki or user")
        if "id_prefix" in idx and (not isinstance(idx["id_prefix"], str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", idx["id_prefix"])):
            errors.append("index.id_prefix must be an identifier prefix")
        if idx.get("session_state_file") in (".", ".."):
            errors.append("index.session_state_file must name a file")
        for key in ("id_prefix", "session_state_file"):
            if key in idx and (_nonempty(idx[key]) and ("/" in idx[key] or "\\" in idx[key]) or not _nonempty(idx[key])):
                errors.append(f"index.{key} must be a nonempty filename component")
    s3 = cfg.get("stage3", {})
    if isinstance(s3, dict) and type(s3.get("target_packets_min", 0)) is int and type(s3.get("target_packets_max", 50)) is int:
        if s3.get("target_packets_min", 0) > s3.get("target_packets_max", 50):
            errors.append("stage3.target_packets_min exceeds target_packets_max")
    return errors


def validate_index(entries: list[dict], valid_categories: set[str], *, strict_evidence: bool = False,
                   schema_version: int = 1, ledger: object = None, **_compat) -> list[str]:
    if not isinstance(entries, list):
        return ["index entries must be a list"]
    if ledger is not None:
        from _intake.digests import merge_ledger
        try:
            entries = merge_ledger(entries, ledger)
        except (ValueError, TypeError) as exc:
            return [f"dive ledger: {exc}"]
    errors, ids, locators = [], set(), {}
    enum_fields = {
        "discovered_via": VALID_DISCOVERED_VIA, "veracity": VALID_VERACITY,
        "verification": VALID_VERACITY, "status": VALID_STATUS,
        "disposition": VALID_DISPOSITION, "integration_disposition": VALID_DISPOSITION,
        "source_type": {"paper", "blog", "repo"}, "novelty": {"high", "medium", "low", "duplicate"},
        "relevance": {"high", "medium", "low", "none"},
        "verdict": {"new_opportunity", "already_integrated", "worth_investigating", "not_applicable", "superseded", "adopt_patterns", "adopt_component"},
    }
    for i, entry in enumerate(entries):
        if not isinstance(entry, dict):
            errors.append(f"entry {i}: must be an object")
            continue
        eid = entry.get("id")
        label = eid if _nonempty(eid) else f"entry#{i + 1}"
        def fail(message):
            errors.append(f"[{label}]: {message}")
        if "id" in entry and not _nonempty(eid):
            fail("id must be nonempty text")
        if _nonempty(eid):
            if eid in ids:
                fail("duplicate id")
            ids.add(eid)
        if not _nonempty(entry.get("title")):
            fail("missing required title")
        if not any(_nonempty(entry.get(k)) for k in ("source", "url", "arxiv_id", "locator_note")):
            fail("source/url, arxiv_id or locator_note is required for locatability")
        locator_keys = set()
        for field in ("source", "url", "arxiv_id", "locator_note"):
            value = entry.get(field)
            if value is not None and not isinstance(value, str):
                fail(f"{field} must be text or null")
        arxiv = entry.get("arxiv_id")
        identity = canonical.canonical_arxiv_id(arxiv) if _nonempty(arxiv) else None
        if _nonempty(arxiv) and not identity:
            fail("invalid arxiv_id")
        if identity:
            locator_keys.add(("arxiv", identity[0] if isinstance(identity, tuple) else identity))
        for field in ("source", "url"):
            url = entry.get(field)
            if not _nonempty(url):
                continue
            parsed = canonical.parse_arxiv_url(url)
            if parsed:
                if not identity:
                    fail("arXiv URL requires nonempty arxiv_id (anti-laundering)")
                elif parsed[0] != identity[0]:
                    fail("arxiv_id disagrees with arXiv URL")
                locator_keys.add(("arxiv", parsed[0]))
            else:
                locator_keys.add(("url", canonical.normalize_url(url)))
        for key in locator_keys:
            locators.setdefault(key, []).append(entry)
        cats = entry.get("categories", [])
        if isinstance(cats, str):
            cats = [cats] if cats else []
        if not isinstance(cats, list) or not all(_nonempty(c) for c in cats):
            fail("categories must contain nonempty strings")
        elif valid_categories:
            for category in cats:
                if category not in valid_categories:
                    fail(f"unknown category {category!r}")
        for field, allowed in enum_fields.items():
            if field in entry and (not isinstance(entry[field], str) or entry[field] not in allowed):
                fail(f"invalid {field}: {entry[field]!r}")
        for field in ("date", "ingested_date"):
            if field in entry and not canonical.is_valid_iso_date(entry[field]):
                fail(f"{field} must be a quoted valid ISO calendar date YYYY-MM-DD")
        if "credibility" in entry and (type(entry["credibility"]) is not int or not 0 <= entry["credibility"] <= 6):
            fail("credibility must be non-bool integer 0..6")
        new_schema = schema_version >= 2 or any(k in entry for k in ("url", "ingested_date", "verification", "integration_disposition", "source_type"))
        disposition = entry.get("integration_disposition", entry.get("disposition"))
        if disposition and (strict_evidence or new_schema):
            evidence = entry.get("disposition_evidence")
            if not isinstance(evidence, list) or not evidence or not all(_nonempty(v) for v in evidence):
                fail("disposition requires nonempty disposition_evidence string list")
        if disposition in ("awaiting-dive", "awaiting_dive") and entry.get("verification", entry.get("veracity")) != "stage1-unverified":
            fail("awaiting-dive requires stage1-unverified")
        state = entry.get("verification", entry.get("veracity"))
        if state in ("dive-verified", "dive-overturned") and (ledger is not None or "dive_ledger" in entry or "claim_anchors" in entry):
            if entry.get("read_depth") not in ("FULL", "PARTIAL"):
                fail("dive entry requires read_depth FULL or PARTIAL")
            anchors = entry.get("claim_anchors")
            if not isinstance(anchors, list) or not anchors:
                fail("dive entry requires nonempty claim_anchors")
            else:
                for anchor in anchors:
                    mark = anchor.get("anchor_mark") if isinstance(anchor, dict) else None
                    if not isinstance(mark, dict) or mark.get("found") is not True:
                        fail("dive anchor requires passing anchor_mark")
        for field in ("handoffs_created", "handoffs_updated", "contradicting_evidence"):
            if field in entry and (not isinstance(entry[field], list) or not all(_nonempty(v) for v in entry[field])):
                fail(f"{field} must contain nonempty strings")
    for key, owners in locators.items():
        if len(owners) > 1 and not all(_nonempty(e.get("shared_locator_rationale")) for e in owners):
            errors.append(f"duplicate source locator {key[1]!r}; each shared record requires shared_locator_rationale")
    from _intake.ids import build_maps
    try:
        build_maps([e for e in entries if isinstance(e, dict) and _nonempty(e.get("id"))])
    except ValueError as exc:
        errors.append(f"identity map: {exc}")
    return errors


def validate_index_files(index_paths: list[Path], valid_categories: set[str], *, strict_evidence=False, ledger=None) -> tuple[list[str], int]:
    errors, entries = [], []
    for path in index_paths:
        try:
            loaded, metadata = formats.load_index_entries(path)
            version = metadata.get("schema_version") or 1
            if metadata.get("format") == "flat_yaml":
                for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                    match = re.match(r"^\s*(?:-\s+)?(?:date|ingested_date):\s*(.*)", line)
                    if match and not match[1].startswith(("'", '"')):
                        errors.append(f"{path}:{number}: date must be quoted")
            for position, quoted in metadata.get("raw_date_quoted", {}).items():
                if not quoted:
                    errors.append(f"{path} [entry#{position + 1}]: date must be quoted")
            errors.extend(f"{path}: {e}" for e in validate_index(loaded, valid_categories,
                          strict_evidence=strict_evidence or metadata.get("schema_version") is not None or type(version) is int and version >= 2, ledger=ledger))
            entries.extend(loaded)
        except (OSError, ValueError) as exc:
            errors.append(f"{path}: {exc}")
    # Recheck shared locators and IDs across separate user/wiki indexes.
    if len(index_paths) > 1:
        errors.extend(validate_index(entries, valid_categories, strict_evidence=strict_evidence, ledger=ledger))
    return errors, len(entries)


def validate_anchors(path: Path, base_dir: Path) -> tuple[list[str], int]:
    from _intake.anchors import validate_legacy_anchors_manifest
    return validate_legacy_anchors_manifest(path, base_dir)


def validate_plan_and_session(plan_path: Path, session_path: Path | None, entries=None,
                              categories=None, root=None, config=None) -> list[str]:
    try:
        session = formats.load_json_strict(session_path) if session_path else {"stage": "stage3"}
    except (OSError, ValueError) as exc:
        return [f"session unreadable: {exc}"]
    return validate_plan_payload(session, plan_path, entries or [], categories or set(), root or REPO_ROOT, config=config)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("config", "taxonomy", "plan-file", "session-file", "root", "knowledge-dir", "ledger", "raw-root", "quality-report", "sc76-summary", "context"):
        parser.add_argument("--" + flag, type=Path)
    parser.add_argument("--index", action="append", type=Path)
    parser.add_argument("--anchors", "--anchors-file", dest="anchors", type=Path)
    parser.add_argument("--check-anchors", nargs="?", const=True, type=Path,
                        help="reverify index anchors, or legacy manifest when a path is supplied")
    parser.add_argument("--write-marks", action="store_true")
    parser.add_argument("--strict-evidence", action="store_true")
    parser.add_argument("--check-lane-citations", "--check-lane-anchors", action="store_true")
    args = parser.parse_args(argv)
    errors, entries, paths, categories, config = [], [], [], set(), None
    try:
        context = formats.load_structured_file(args.context) if args.context else {}
        if not isinstance(context, dict):
            raise ValueError("context must be an object")
        root = (args.root or Path(context.get("project_root", REPO_ROOT))).resolve()
        know = args.knowledge_dir or (Path(context["knowledge_root"]) if context.get("knowledge_root") else _resolve_knowledge_dir(root))
        manifest_path = args.anchors or (args.check_anchors if isinstance(args.check_anchors, Path) else None)
        standalone = bool(manifest_path or args.plan_file or args.quality_report or args.sc76_summary)
        default_checks = not standalone or bool(args.config or args.index or args.taxonomy)
        if args.session_file and not (args.plan_file or args.quality_report or args.sc76_summary):
            errors.append("--session-file requires --plan-file")
        if args.write_marks and args.check_anchors is not True:
            errors.append("--write-marks requires --check-anchors without a manifest path")
        if default_checks:
            cfg = args.config or (know / "wiki/research/intake-config.json" if know else None)
            if cfg and not cfg.is_file() and not args.config:
                cfg = root / "templates/log-repo/wiki/research/intake-config.json"
            if cfg:
                errors.extend(validate_config(cfg))
                if cfg.is_file():
                    config = formats.load_json_strict(cfg)
            elif not args.index:
                errors.append("no knowledge directory/config found; supply --knowledge-dir or --config")
            tax = args.taxonomy or (know / "wiki/taxonomy.yaml" if know else None)
            if tax:
                categories = formats.load_taxonomy_categories(tax)
            paths = args.index or ([know / "wiki/research/intake_index.yaml"] if know else [])
            if not args.index and know:
                paths += sorted((know / "notes").glob("*/research/intake_index.yaml"))
            ledger = formats.load_structured_file(args.ledger) if args.ledger else None
            errs, _ = validate_index_files(paths, categories, strict_evidence=args.strict_evidence, ledger=ledger)
            errors.extend(errs)
            for path in paths:
                if path.is_file():
                    entries.extend(formats.load_index_entries(path)[0])
        if args.ledger and entries:
            from _intake.digests import merge_ledger
            entries = merge_ledger(entries, formats.load_structured_file(args.ledger))
        if manifest_path:
            errs, _ = validate_anchors(manifest_path, root)
            errors.extend(errs)
        if args.check_anchors is True:
            from _intake import anchors
            findings, errs = anchors.check_anchors(entries, root=args.raw_root)
            errors.extend(errs)
            errors.extend(f"anchor verification: {f.get('verdict')}: {f.get('detail')}"
                          for f in findings if f.get("verdict") != "verified")
            if args.write_marks:
                errors = [e for e in errors if not e.endswith(": dive anchor requires passing anchor_mark")]
                if not errors:
                    for path in ([args.ledger] if args.ledger else paths):
                        anchors.write_anchor_marks(path, findings)
            else:
                errors.extend(anchors.check_anchor_marks(entries, findings))
        if args.check_lane_citations:
            from _intake.anchors import verify_lane_citations
            findings = verify_lane_citations(str(entries), root)
            errors.extend(f"lane citation: {f['detail']}" for f in findings if f.get("verdict") != "ok")
        if args.plan_file:
            errors.extend(validate_plan_and_session(args.plan_file, args.session_file, entries, categories, root, config))
        if args.quality_report or args.sc76_summary:
            session = formats.load_json_strict(args.session_file) if args.session_file else {}
            session = copy.deepcopy(session)
            for path, key, digest_key in ((args.quality_report, "stage2_quality_report", "stage2_quality_sha256"),
                                         (args.sc76_summary, "sc76_audit_summary", "sc76_audit_sha256")):
                if path:
                    session[key] = str(path.resolve())
                    if digest_key not in session:
                        session[digest_key] = hashlib.sha256(path.read_bytes()).hexdigest()
            errors.extend(verify_session_bindings(session, root, config=config))
    except (OSError, ValueError, TypeError, KeyError) as exc:
        errors.append(f"unsupported or unreadable input: {exc}")
    if errors:
        print("Intake validation FAILED:")
        for error in errors:
            print(f"  - {error}")
        return 1
    print(f"OK: Research intake validated ({len(entries)} index entry(ies))")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
