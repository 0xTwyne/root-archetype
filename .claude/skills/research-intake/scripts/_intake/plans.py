"""Read-only, versioned filing and session reconciliation gates."""
from __future__ import annotations

import copy
import hashlib
import json
import re
from pathlib import Path
from . import formats


def _extract_filing(text: str, *, required: bool = True) -> dict | None:
    sections = re.findall(r"(?ms)^## Stage-3 filing payload[ \t]*\r?\n(.*?)(?=^## |\Z)", text)
    if not sections and not required:
        return None
    if len(sections) != 1:
        raise ValueError("expected one 'Stage-3 filing payload' section")
    fence = re.fullmatch(r"\s*```json[ \t]*\r?\n(.*?)\r?\n```[ \t]*\s*", sections[0], re.S)
    if fence is None:
        raise ValueError("filing payload section must contain exactly one JSON fence")
    try:
        filing = formats.load_json_strict(fence.group(1), is_path=False)
    except formats.FormatError as exc:
        raise ValueError("filing JSON: " + str(exc).replace("duplicate mapping key", "duplicate JSON key")) from exc
    if not isinstance(filing, dict):
        raise ValueError("Stage-3 filing payload must be an object")
    if "plan_sha256" in filing:
        raise ValueError("preapproval fence cannot carry its own plan_sha256")
    return filing


def _validate_v1(session: dict, filing: dict, digest: str, entries: list[dict],
                 categories: set[str]) -> list[str]:
    errors = []
    for key in ("proposed_tasks", "entry_updates"):
        if not isinstance(filing.get(key), list):
            errors.append(f"v1 format {key} must be a list")
    seen = set()
    for task in filing.get("proposed_tasks", []) if isinstance(filing.get("proposed_tasks"), list) else []:
        if not isinstance(task, dict) or not all(_nonempty_text(task.get(k)) for k in
                ("id", "target_handoff", "task_text", "done_when")):
            errors.append("v1 format proposed task requires nonempty string id/target_handoff/task_text/done_when")
            continue
        key = (task["target_handoff"], task["id"])
        if key in seen:
            errors.append("v1 format duplicate proposed task")
        seen.add(key)
    by_id = {e.get("id"): copy.deepcopy(e) for e in entries if isinstance(e, dict)}
    seen_updates = set()
    for patch in filing.get("entry_updates", []) if isinstance(filing.get("entry_updates"), list) else []:
        if not isinstance(patch, dict) or not all(_nonempty_text(patch.get(k)) for k in ("id", "status", "disposition")):
            errors.append("v1 format entry update requires nonempty string id/status/disposition")
            continue
        if patch["id"] in seen_updates:
            errors.append("v1 format duplicate entry update")
        seen_updates.add(patch["id"])
        if entries and patch["id"] not in by_id:
            errors.append(f"v1 format unknown entry update ID {patch['id']}")
        if patch["id"] in by_id:
            by_id[patch["id"]].update(copy.deepcopy(patch))
    from validate_intake import VALID_STATUS, VALID_DISPOSITION
    for patch in filing.get("entry_updates", []) if isinstance(filing.get("entry_updates"), list) else []:
        if isinstance(patch, dict):
            for field, allowed in (("status", VALID_STATUS), ("disposition", VALID_DISPOSITION)):
                value = patch.get(field)
                if not isinstance(value, str) or value not in allowed:
                    errors.append(f"v1 format entry update has invalid {field}")
    if by_id:
        from validate_intake import validate_index
        errors.extend(validate_index(list(by_id.values()), categories))
    if session.get("stage") != "stage3" and session.get("stage") != 3:
        if session.get("stage") != "stage4-complete":
            errors.append("v1 format session expected stage='stage4-complete'")
        stage4 = session.get("stage4")
        if not isinstance(stage4, dict) or stage4.get("plan_sha256") != digest:
            errors.append("v1 format session stage4.plan_sha256 mismatch")
        persisted = session.get("stage3_filing")
        if isinstance(persisted, dict) and persisted.get("plan_sha256") != digest:
            errors.append("v1 format stage3_filing.plan_sha256 mismatch")
    return errors


def verify_session_bindings(session: dict, root: Path, *, config: dict | None = None) -> list[str]:
    """Replay declared receipts; require receipts for configured new full runs."""
    errors = []
    cfg = config or session.get("config") or {}
    stage2 = cfg.get("stage2", {}) if isinstance(cfg, dict) else {}
    if not isinstance(stage2, dict):
        return ["session: stage2 configuration must be an object"]
    new_full = isinstance(cfg, dict) and cfg.get("mode") == "full"
    report = session.get("stage2_quality_report")
    run_dir = session.get("stage2_run_dir")
    if not report and _nonempty_text(run_dir):
        report = str(Path(run_dir) / "quality-report.json")
    required_quality = new_full and any(stage2.get(k) is True for k in
                                      ("require_quality_receipt", "require_stage2_quality", "require_raw_anchors"))
    required_audit = new_full and any(stage2.get(k) is True for k in
                                    ("require_sc76", "require_sc76_audit", "second_reader_audit"))
    if report or "stage2_quality_sha256" in session or required_quality:
        if not _nonempty_text(report) or not _nonempty_text(session.get("stage2_quality_sha256")):
            errors.append("session: stage2 quality binding requires report and stage2_quality_sha256")
        else:
            path = Path(report)
            if not path.is_absolute():
                path = root / path
            try:
                from . import quality
                bound = copy.deepcopy(session)
                bound["stage2_quality_report"] = str(path)
                if new_full and stage2.get("require_raw_anchors") is True:
                    checks = bound.get("stage2_required_checks", [])
                    if not isinstance(checks, list) or not all(isinstance(item, str) for item in checks):
                        raise ValueError("stage2_required_checks must be a string list")
                    bound["stage2_required_checks"] = sorted(set(checks) | {"verify_anchors"})
                if run_dir and not Path(run_dir).is_absolute():
                    run_dir = root / run_dir
                errors.extend(quality.verify_quality_receipt(bound, run_dir=run_dir, repo_root=root))
            except (OSError, ValueError, TypeError, ImportError, AttributeError) as exc:
                errors.append(f"session: quality receipt invalid: {exc}")
    if required_audit and not session.get("sc76_audit_summary"):
        errors.append("session: configured full run requires sc76_audit_summary")
    if any(k in session for k in ("sc76_audit_summary", "sc76_audit_sha256")):
        try:
            from . import sc76
            errors.extend(sc76.verify_sc76_session_binding(copy.deepcopy(session), root=root))
        except (OSError, ValueError, TypeError, ImportError, AttributeError) as exc:
            errors.append(f"session: audit binding invalid: {exc}")
    return errors


def _nonempty_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _plan_cells(line: str) -> list[str]:
    line = line.strip()
    if not line.startswith("|") or not line.endswith("|"):
        raise ValueError("unsupported Markdown row: expected enclosing pipes")
    # A literal pipe inside a cell must be written escaped (`\|`); compare the unescaped text.
    return [cell.strip().replace("\\|", "|") for cell in re.split(r"(?<!\\)\|", line[1:-1])]


def _unique_json_object(pairs: list[tuple]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def _handoff_path(ref: object, root: Path) -> Path | None:
    if not _nonempty_text(ref):
        return None
    root = root.resolve()
    path = Path(ref)
    if path.suffix != ".md" or "#" in ref:
        return None
    if len(path.parts) == 1:
        directories = [root / "handoffs" / state for state in ("active", "completed")]
        for pattern in ("notes/*/handoffs/*", "repos/*/notes/*/handoffs/*"):
            directories.extend(p for p in root.glob(pattern) if p.name in {"active", "completed"})
        matches = list(dict.fromkeys((d / path).resolve() for d in directories if (d / path).is_file()))
        if len(matches) > 1:
            return None
        path = matches[0] if matches else root / "handoffs/active" / path
    elif not path.is_absolute():
        path = root / path
    path = path.resolve()
    return path if path.is_relative_to(root) else None


def intake_box_lint(path: Path, task_id: str) -> list[str]:
    """Check applied checkbox metadata without application-specific imports."""
    lines = path.read_text(encoding="utf-8").splitlines()
    matches = [i for i, line in enumerate(lines) if _checkbox_task_id(line) == task_id]
    if len(matches) != 1:
        return [f"{task_id}: expected exactly one applied checkbox"]
    start = matches[0]
    block = [lines[start]]
    for line in lines[start + 1:]:
        if _checkbox_task_id(line) or line.startswith("#"):
            break
        if line.strip() and not line.startswith((" ", "\t")):
            break
        block.append(line)
    text = "\n".join(block)
    fields = dict(re.findall(r"(?:·|^)[ \t]*(class|done when|gate|inputs|stop rule):[ \t]*([^·\n]*)", text, re.M))
    errors = []
    if not fields.get("class", "").strip():
        errors.append(f"{task_id}: intake box needs explicit class")
    if "NEEDS-OWNER" not in text and "--needs-owner" not in text:
        for field in ("done when", "gate"):
            if not fields.get(field, "").strip():
                errors.append(f"{task_id}: intake box needs {field}")
    inputs = fields.get("inputs", "").strip()
    if inputs and inputs.lower() != "none":
        for token in re.split(r",|;", inputs):
            token = token.strip().strip("`")
            if not token:
                continue
            candidates = [path.parent / token, Path(token)]
            candidates.extend(parent / token for parent in path.parents)
            if not any(candidate.exists() for candidate in candidates):
                errors.append(f"{task_id}: input path does not exist: {token}")
    return errors


def session_cleanup_eligible(session: object) -> bool:
    """Ingestion completion alone cannot discard steering/actionable state."""
    if not isinstance(session, dict):
        return False
    stage4 = session.get("stage4")
    return (
        isinstance(stage4, dict) and stage4.get("reconciled") is True
        and (session.get("stage") == "stage4-complete"
             or (session.get("stage") == 4 and stage4.get("status") == "complete"))
    )


_V2_FILING_FIELDS = {
    "format_version", "entry_updates", "opportunity_reviews", "actionable_additions",
    "steering_reconciliation", "opportunity_scan", "outcome_reviews", "proposed_tasks",
}
_TASK_ID_PATTERN = r"[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+(?:\.[A-Za-z0-9]+)*"
_CHECKBOX_TASK = re.compile(
    rf"^[ \t]*-[ \t]+\[[ xX]\][ \t]+(?:\*\*)?({_TASK_ID_PATTERN})"
    r"(?=[ \t]*(?:—|:|\*\*)|[ \t]+)"
)


def _checkbox_task_id(line: object) -> str | None:
    """Extract an ID from one actual checkbox line, not a prose/JSON mention."""
    if (not isinstance(line, str) or not line or "\n" in line or "\r" in line
            or len(line.splitlines()) != 1):
        return None
    match = _CHECKBOX_TASK.match(line)
    return match.group(1) if match else None


def _owner_checkboxes(text: str) -> dict[str, list[str]]:
    """Keep exact lines, excluding fenced examples, for owner-bound evidence."""
    tasks: dict[str, list[str]] = {}
    fence = None
    for line in text.splitlines():
        marker = re.match(r"^[ \t]*(`{3,}|~{3,})(.*)$", line)
        if fence is not None:
            if (marker and marker[1][0] == fence[0]
                    and len(marker[1]) >= len(fence) and not marker[2].strip()):
                fence = None
            continue
        if marker:
            fence = marker[1]
            continue
        task_id = _checkbox_task_id(line)
        if task_id is not None:
            tasks.setdefault(task_id, []).append(line)
    return tasks


def _v2_actionable_union(session: dict, filing: dict, preapproval: bool,
                         recommendations: dict[str, str], errors: list[str]) -> dict[str, dict]:
    """Stage 3 unions in memory; Stage 4 requires already reconciled additions."""
    ledger = session.get("actionable_ledger")
    additions = filing.get("actionable_additions")
    if not isinstance(ledger, list) or not isinstance(additions, list):
        raise ValueError("actionable_ledger and actionable_additions must be lists")
    retained = {}
    fields = {"ledger_id", "source", "action", "terminal_mapping"}
    for row in ledger:
        if not isinstance(row, dict) or not all(
                _nonempty_text(row.get(f)) for f in ("ledger_id", "source", "action")):
            raise ValueError("retained actionable row requires nonempty ledger_id/source/action")
        rid = row["ledger_id"]
        if rid in retained:
            errors.append(f"session: duplicate recommendation ID {rid}")
        retained[rid] = row
        if preapproval:
            if ("terminal_mapping" in row and row["terminal_mapping"] is not None
                    and not _nonempty_text(row["terminal_mapping"])):
                raise ValueError(f"{rid}: retained terminal_mapping must be text or null")
        elif (not _nonempty_text(row.get("terminal_mapping"))
              or row["terminal_mapping"] != recommendations.get(rid)):
            errors.append(f"{rid}: terminal_mapping must exactly match the approved table")
    union = dict(retained)
    seen_additions = set()
    for row in additions:
        if not isinstance(row, dict) or set(row) != fields or not all(
                _nonempty_text(row[f]) for f in fields):
            raise ValueError("actionable addition requires exactly nonempty ledger_id/source/action/terminal_mapping")
        rid = row["ledger_id"]
        if rid in seen_additions:
            errors.append(f"actionable_additions: duplicate recommendation ID {rid}")
        seen_additions.add(rid)
        if row["terminal_mapping"] != recommendations.get(rid):
            errors.append(f"{rid}: addition terminal_mapping must exactly match the plan table")
        if preapproval:
            if rid in retained:
                errors.append(f"{rid}: actionable addition shadows retained ledger ID")
            else:
                union[rid] = row
        elif retained.get(rid) != row:
            errors.append(f"{rid}: Stage-4 addition must already occur identically in reconciled actionable_ledger (including source/action)")
    if set(union) != set(recommendations):
        errors.append(f"recommendation coverage mismatch: missing={sorted(set(recommendations) - set(union))}, extra={sorted(set(union) - set(recommendations))}")
    return union


def _v2_steering_rows(rows: object, label: str, final: bool,
                      definitions: set[str], errors: list[str]) -> dict[int, dict]:
    if not isinstance(rows, list):
        raise ValueError(f"{label} must be a list")
    result = {}
    previous = 0
    fields = {"seq", "stage", "verbatim", "disposition", "plan_ref"}
    for row in rows:
        if not isinstance(row, dict) or not fields <= set(row):
            raise ValueError(f"{label} row requires seq/stage/verbatim/disposition/plan_ref")
        seq = row["seq"]
        if type(seq) is not int or seq <= 0:
            raise ValueError(f"{label}.seq must be a positive integer")
        if seq <= previous:
            errors.append(f"{label}: seq must be unique and increasing ({seq})")
        previous = seq
        if (type(row["stage"]) is not int or row["stage"] not in (1, 2, 3)
                or not _nonempty_text(row["verbatim"])):
            raise ValueError(f"{label}[{seq}] requires stage 1/2/3 and nonempty verbatim")
        if "ts" in row and not _nonempty_text(row["ts"]):
            raise ValueError(f"{label}[{seq}].ts must be nonempty text when present")
        disposition = row["disposition"]
        ref = row["plan_ref"]
        if not isinstance(disposition, str) or disposition not in {"planned", "context-only", "declined"}:
            raise ValueError(f"{label}[{seq}]: unsupported steering disposition")
        if ref is not None and not _nonempty_text(ref):
            raise ValueError(f"{label}[{seq}].plan_ref must be text or null")
        if "reason" in row and not isinstance(row["reason"], str):
            raise ValueError(f"{label}[{seq}].reason must be text")
        if final:
            if "reason" not in row:
                raise ValueError(f"{label}[{seq}] requires reason")
            if disposition == "planned":
                if ref not in definitions:
                    errors.append(f"{label}[{seq}]: planned steering requires a declared P/K/M reference")
            elif ref is not None or not _nonempty_text(row["reason"]):
                errors.append(f"{label}[{seq}]: {disposition} requires null plan_ref and a nonempty grounded reason")
        result[seq] = row
    return result


def _validate_v2_coverage(session: dict, filing: dict, recommendations: dict[str, str],
                          definitions: set[str], preapproval: bool, root: Path,
                          proposed_owners: set[Path],
                          recommendation_cells: dict[str, tuple[str, str]]) -> list[str]:
    """Check declarations and evidence presence, never operational equivalence.

    A source-first scan can expose an action absent from both inventories through
    its explicit ledger_ids. It does not establish corpus completeness. Acceptance,
    closure premises, owner suitability and truth remain independent main review.
    Inputs and checkpoint files are never changed.
    """
    errors: list[str] = []
    union = _v2_actionable_union(session, filing, preapproval, recommendations, errors)
    for rid, row in union.items():
        cells = recommendation_cells.get(rid)
        if cells is None:
            continue  # Coverage mismatch is already reported by the union check.
        source, action = cells
        # Preserve the source spelling; citation suffixes identify a record or
        # one claim, not a license to replace the retained source identity.
        source_refs = [row["source"]]
        if _nonempty_text(row.get("source_ref")):
            source_refs.append(row["source_ref"])
        source_matches = any(
            source == original or ("#" not in original and re.fullmatch(
                re.escape(original) + r"#(?:record|[0-9]{2})", source))
            for original in source_refs)
        if not source_matches:
            errors.append(f"{rid}: table Source or review must match the immutable ledger source/source_ref (optional #record/#NN suffix)")
        if action != row["action"]:
            errors.append(f"{rid}: table Retained recommendation must exactly match immutable ledger action")
    retained = _v2_steering_rows(
        session.get("steering_ledger"), "session.steering_ledger", False, definitions, errors)
    reconciled_rows = filing.get("steering_reconciliation")
    reconciled = _v2_steering_rows(
        reconciled_rows, "steering_reconciliation", True, definitions, errors)
    for seq, row in retained.items():
        final_row = reconciled.get(seq)
        immutable = ("seq", "stage", "verbatim") + (("ts",) if "ts" in row else ())
        if final_row is None or any(final_row.get(f) != row[f] for f in immutable):
            errors.append(f"steering_reconciliation[{seq}]: retained steering lost or reworded (including timestamp)")
    for seq in set(reconciled) - set(retained):
        if retained and seq <= max(retained):
            errors.append(f"steering_reconciliation[{seq}]: new seq collides with retained sequence range")
    if not preapproval and session["steering_ledger"] != reconciled_rows:
        errors.append("Stage-4 steering_ledger must exactly match full steering_reconciliation")

    scan = filing.get("opportunity_scan")
    if not isinstance(scan, list) or not scan:
        raise ValueError("opportunity_scan must be a nonempty list")
    scan_fields = {"scan_id", "source_ref", "implementation_ref", "mechanism", "consumer",
                   "application", "disposition", "ledger_ids", "basis"}
    scan_ids = set()
    covered = set()
    for row in scan:
        if not isinstance(row, dict) or set(row) != scan_fields:
            raise ValueError("opportunity_scan row requires exactly " + ", ".join(sorted(scan_fields)))
        if not all(_nonempty_text(row[f]) for f in scan_fields - {"ledger_ids", "basis"}):
            raise ValueError("opportunity_scan source/implementation/mechanism/consumer/application/disposition/scan_id must be nonempty text")
        scan_id = row["scan_id"]
        if scan_id in scan_ids:
            errors.append(f"opportunity_scan: duplicate scan_id {scan_id}")
        scan_ids.add(scan_id)
        disposition = row["disposition"]
        if disposition not in {"actionable", "covered", "context-only", "declined"}:
            raise ValueError(f"{scan_id}: unsupported opportunity_scan disposition")
        ids = row["ledger_ids"]
        if not isinstance(ids, list) or not all(map(_nonempty_text, ids)):
            raise ValueError(f"{scan_id}: ledger_ids must be a list of nonempty strings")
        if len(ids) != len(set(ids)):
            errors.append(f"{scan_id}: duplicate ledger_ids")
        if disposition == "actionable" and not ids:
            errors.append(f"{scan_id}: actionable scan requires nonempty ledger_ids")
        if not isinstance(row["basis"], str) or (disposition != "actionable" and not _nonempty_text(row["basis"])):
            raise ValueError(f"{scan_id}: non-actionable scan requires explicit basis (basis must be text)")
        missing = set(ids) - set(union)
        if missing:
            errors.append(f"{scan_id}: unresolved opportunity_scan ledger_ids {sorted(missing)}")
        covered.update(ids)
    if set(recommendations) - covered:
        errors.append(f"opportunity_scan missing recommendations: {sorted(set(recommendations) - covered)}")

    proposed_tasks = filing.get("proposed_tasks")
    if not isinstance(proposed_tasks, list):
        raise ValueError("proposed_tasks must be a list")
    owner_tasks: dict[Path, dict[str, list[str]]] = {}

    def current_tasks(owner: str) -> tuple[Path, dict[str, list[str]]]:
        path = _handoff_path(owner, root)
        if path is None or not (path.is_file() or (preapproval and path in proposed_owners)):
            raise ValueError(f"task owner {owner!r} does not resolve to an existing owner or packaged stub")
        if path not in owner_tasks:
            owner_tasks[path] = (_owner_checkboxes(path.read_text(encoding="utf-8"))
                                 if path.is_file() else {})
        return path, owner_tasks[path]

    packaged_tasks = {}
    proposed_keys = set()
    for task in proposed_tasks:
        if (not isinstance(task, dict) or not {"owner", "task_text"} <= set(task)
                or set(task) - {"owner", "task_text", "previous_task_text", "done_when", "gate", "class", "inputs", "stop_rule"}
                or not _nonempty_text(task["owner"])):
            raise ValueError("proposed task requires owner/task_text and permits optional previous_task_text")
        for field in ("done_when", "gate", "class", "stop_rule"):
            if field in task and not _nonempty_text(task[field]):
                raise ValueError(f"proposed task {field} must be nonempty text")
        if "inputs" in task and not (_nonempty_text(task["inputs"]) or
                isinstance(task["inputs"], list) and all(map(_nonempty_text, task["inputs"]))):
            raise ValueError("proposed task inputs must be text or a string list")
        task_id = _checkbox_task_id(task["task_text"])
        if task_id is None:
            raise ValueError("proposed task_text must be one paste-ready checkbox line with a task ID")
        has_previous = "previous_task_text" in task
        if has_previous and _checkbox_task_id(task["previous_task_text"]) != task_id:
            raise ValueError(f"{task_id}: previous_task_text must be an exact incumbent checkbox line with the same ID")
        path, existing = current_tasks(task["owner"])
        key = (path, task_id)
        if key in proposed_keys:
            errors.append(f"proposed_tasks: duplicate owner/task ID {task['owner']} / {task_id}")
        proposed_keys.add(key)
        packaged_tasks[key] = task["task_text"]
        if len(existing.get(task_id, [])) > 1:
            errors.append(f"{task_id}: current owner has ambiguous duplicate checkbox IDs")
        if preapproval:
            incumbent = existing.get(task_id, [])
            if has_previous and incumbent != [task["previous_task_text"]]:
                errors.append(f"{task_id}: previous_task_text must match the exact current owner checkbox")
            if incumbent and incumbent != [task["task_text"]] and not has_previous:
                errors.append(f"{task_id}: changing an existing checkbox requires exact previous_task_text; silent task ID collision")
        if not preapproval and existing.get(task_id) != [task["task_text"]]:
            errors.append(f"{task_id}: Stage-4 proposed task must match exact applied owner checkbox")
        elif not preapproval:
            errors.extend(intake_box_lint(path, task_id))

    outcomes = filing.get("outcome_reviews")
    if not isinstance(outcomes, dict):
        raise ValueError("outcome_reviews must be an object keyed by recommendation ID")
    if set(outcomes) != set(recommendations):
        errors.append(f"outcome review coverage mismatch: missing={sorted(set(recommendations) - set(outcomes))}, extra={sorted(set(outcomes) - set(recommendations))}")
    outcome_fields = {"required_outcome", "review_status", "review_basis", "task_refs"}
    ref_fields = {"owner", "task_id", "task_text", "acceptance"}
    referenced_keys = set()
    for rid, review in outcomes.items():
        if not isinstance(review, dict) or set(review) != outcome_fields or not all(
                _nonempty_text(review[f]) for f in outcome_fields - {"task_refs"}):
            raise ValueError(f"{rid}: outcome review requires required_outcome/review_status/review_basis/task_refs")
        status = review["review_status"]
        if status not in {"preserved", "closed-with-basis"}:
            errors.append(f"{rid}: unresolved or unsupported outcome review_status {status!r}")
        task_refs = review["task_refs"]
        if not isinstance(task_refs, list):
            raise ValueError(f"{rid}: outcome task_refs must be a list")
        terminal = recommendations.get(rid, "")
        packets = set(re.findall(r"\b[PKM]\d+\b", terminal))
        if any(p.startswith("P") for p in packets) and (status != "preserved" or not task_refs):
            errors.append(f"{rid}: immediate mapping requires preserved outcome and nonempty task_refs")
        if not any(p.startswith("P") for p in packets) and status != "closed-with-basis":
            errors.append(f"{rid}: closure/decline requires closed-with-basis outcome review")
        if not packets and task_refs:
            errors.append(f"{rid}: explicit decline must not carry task_refs")
        if status == "preserved" and not task_refs:
            errors.append(f"{rid}: preserved outcome requires nonempty task_refs")
        ref_keys = set()
        ids = set()
        for ref in task_refs:
            if not isinstance(ref, dict) or set(ref) != ref_fields or not all(
                    _nonempty_text(ref[f]) for f in ref_fields):
                raise ValueError(f"{rid}: task_ref requires exactly nonempty owner/task_id/task_text/acceptance")
            task_id = _checkbox_task_id(ref["task_text"])
            if task_id != ref["task_id"]:
                errors.append(f"{rid}: task_id must match ID extracted from exact checkbox task_text")
            package = next((task for task in proposed_tasks if isinstance(task, dict)
                            and _handoff_path(task.get("owner"), root) == _handoff_path(ref["owner"], root)
                            and _checkbox_task_id(task.get("task_text")) == ref["task_id"]), None)
            if package and "done_when" in package and ref["acceptance"] != package["done_when"]:
                errors.append(f"{rid}: task_ref acceptance must match proposed done_when")
            path, existing = current_tasks(ref["owner"])
            key = (path, ref["task_id"])
            if key in ref_keys:
                errors.append(f"{rid}: duplicate task_ref owner/task ID")
            ref_keys.add(key)
            referenced_keys.add(key)
            ids.add(ref["task_id"])
            in_owner = existing.get(ref["task_id"]) == [ref["task_text"]]
            in_package = packaged_tasks.get(key) == ref["task_text"]
            # A proposed edit supersedes the current line only for this owner.
            proposed_key = (path, ref["task_id"])
            matches = (in_package if preapproval and proposed_key in proposed_keys else in_owner)
            if not matches:
                errors.append(f"{rid}: task_ref {ref['owner']} / {ref['task_id']} does not match exact owner checkbox or Stage-3 proposed_tasks package")
        terminal_ids = set(re.findall(
            rf"(?<![A-Za-z0-9-]){_TASK_ID_PATTERN}(?![A-Za-z0-9-])", terminal))
        if terminal_ids - ids:
            errors.append(f"{rid}: terminal task references missing owner-bound task_refs {sorted(terminal_ids - ids)}")
    for path, task_id in sorted(proposed_keys - referenced_keys):
        errors.append(f"proposed_tasks: {path.relative_to(root)} / {task_id} has no outcome_review.task_ref mapping")
    return errors


def validate_plan_payload(session: dict, plan_path: Path, entries: list[dict],
                          categories: set[str], root: Path, *, config: dict | None = None) -> list[str]:
    """Validate filing and applied evidence without mutating inputs or files."""
    errors = []
    try:
        root = Path(root).resolve()
        plan_bytes = Path(plan_path).read_bytes()
        text = plan_bytes.decode("utf-8")
        digest = hashlib.sha256(plan_bytes).hexdigest()
        if not isinstance(session, dict):
            raise ValueError("session must be an object")
        fence_filing = _extract_filing(text) if "stage3_filing" not in session else None
        persisted = session.get("stage3_filing")
        version_hint = persisted.get("format_version") if isinstance(persisted, dict) else (
            fence_filing.get("format_version") if isinstance(fence_filing, dict) else None)
        if version_hint == 1 and type(version_hint) is int:
            return (_validate_v1(session, persisted if isinstance(persisted, dict) else fence_filing,
                                 digest, entries, categories)
                    + verify_session_bindings(session, root))
        preapproval = "stage3_filing" not in session
        if preapproval:
            if session.get("stage") not in (3, "stage3"):
                raise ValueError("Stage 4 requires persisted session.stage3_filing")
            filing = fence_filing
            if not isinstance(filing, dict):
                raise ValueError("Stage-3 filing payload must be an object")
        else:
            filing = session["stage3_filing"]
            if not isinstance(filing, dict):
                raise ValueError("session.stage3_filing must be an object")
            if filing.get("plan_sha256") != digest:
                errors.append("stage3_filing.plan_sha256 does not match exact plan bytes")

        if preapproval and "plan_sha256" in filing:
            raise ValueError("preapproval fence cannot carry plan_sha256")
        version = filing.get("format_version")
        if "format_version" not in filing:
            raise ValueError("filing payload requires format_version")
        if "format_version" in filing and (type(version) is not int or version not in (1, 2)):
            raise ValueError("format_version must be integer 1 or 2; unsupported explicit version")
        stage = session.get("stage")
        stage3 = stage in (3, "stage3")
        stage4 = stage in (4, "stage4", "stage4-in-progress", "stage4-complete")
        if not (stage3 or stage4):
            raise ValueError("session stage must identify Stage 3 or Stage 4")
        state4 = session.get("stage4")
        if stage4 and isinstance(state4, dict) and "plan_sha256" in state4 and state4["plan_sha256"] != digest:
            errors.append("stage4.plan_sha256 does not match exact plan bytes")
        if version == 1 and (preapproval or not stage4):
            raise ValueError("format_version: 1 is supported only for persisted Stage-4 payloads")
        v2 = version == 2
        if (preapproval or stage3) and not v2:
            raise ValueError("new Stage-3 filing fence requires format_version: 2")
        if v2:
            allowed = _V2_FILING_FIELDS | {"proposed_stubs"}
            if not preapproval:
                allowed.add("plan_sha256")
            if not _V2_FILING_FIELDS <= set(filing) or set(filing) - allowed:
                raise ValueError("v2 filing requires " + ", ".join(sorted(_V2_FILING_FIELDS))
                                 + "; permits only optional proposed_stubs and persisted plan_sha256")

        text = text.replace("\r\n", "\n")
        marker = "## Complete recommendation mapping\n"
        if text.count(marker) != 1:
            raise ValueError("expected one 'Complete recommendation mapping' section")
        section = text.split(marker, 1)[1].split("\n## ", 1)[0]
        rows = [_plan_cells(line) for line in section.splitlines()
                if line.lstrip().startswith("|")]
        header = ["Ledger row", "Source or review", "Retained recommendation",
                  "Terminal plan mapping"]
        if (len(rows) < 3 or rows[0] != header or len(rows[1]) != 4
                or not all(re.fullmatch(r":?-+:?", cell) for cell in rows[1])):
            raise ValueError("unsupported recommendation table: expected approved four-column format")
        recommendations = {}
        recommendation_cells = {}
        definitions = set(re.findall(
            r"(?m)^\|[ \t]*([PKM]\d+)(?:[ \t]+[^\n|]*)?[ \t]*\|", text))
        for cells in rows[2:]:
            if len(cells) != 4 or not all(cells):
                raise ValueError("recommendation rows require four nonempty cells")
            rid, source, action, terminal = cells
            if rid in recommendations:
                errors.append(f"plan: duplicate recommendation ID {rid}")
            recommendations[rid] = terminal
            recommendation_cells[rid] = (source, action)
            refs = set(re.findall(r"\b[PKM]\d+\b", terminal))
            if refs - definitions:
                errors.append(f"{rid}: undefined terminal references {sorted(refs - definitions)}")
            if not refs and not re.fullmatch(r"decline\s*(?::|→)\s*\S.*", terminal):
                errors.append(f"{rid}: terminal needs a declared P/K/M reference or explicit decline")

        stubs = filing.get("proposed_stubs", [])
        if not isinstance(stubs, list):
            raise ValueError("proposed_stubs must be a list")
        proposed_owners = set()
        for stub in stubs:
            if not isinstance(stub, dict) or set(stub) != {
                "path", "content", "index_file", "index_row",
            }:
                raise ValueError("stub package requires path/content/index_file/index_row")
            path = _handoff_path(stub["path"], root)
            if (path is None or path.parent.name != "active" or path.parent.parent.name != "handoffs"
                    or path in proposed_owners):
                raise ValueError("stub path must name a unique active handoff")
            if v2 and not preapproval:
                if not path.is_file():
                    raise ValueError("Stage-4 packaged stub must resolve to an applied active handoff")
            elif path.exists():
                raise ValueError("stub path must name a unique new active handoff")
            if not _nonempty_text(stub["content"]):
                raise ValueError("stub content must be nonempty text")
            if v2 and not preapproval and path.read_bytes() != stub["content"].encode("utf-8"):
                errors.append(f"Stage-4 packaged stub {stub['path']!r} content does not match the approved stub")
            index_path = _handoff_path(stub["index_file"], root)
            if (not isinstance(stub["index_file"], str)
                    or index_path is None or not index_path.is_file()
                    or not index_path.name.endswith("-index.md")
                    or index_path.parent != path.parent):
                raise ValueError("stub index_file must name an existing domain index")
            row = stub["index_row"]
            if not isinstance(row, str) or len(row.splitlines()) != 1:
                raise ValueError("stub package requires exactly one index row")
            cells = _plan_cells(row)
            if (len(cells) != 5 or not all(cells) or len(cells[3]) > 140
                    or not re.fullmatch(r"[A-Z]+-\d+", cells[0])):
                raise ValueError("stub index_row violates the five-cell thin-row contract")
            link = re.fullmatch(r"\[[^\]]+\]\(([^)]+)\)", cells[2])
            if link is None or (index_path.parent / link.group(1)).resolve() != path and _handoff_path(link.group(1), root) != path:
                raise ValueError("stub index_row must link to its packaged handoff")
            if v2 and not preapproval:
                index_text = (root / stub["index_file"]).read_text(encoding="utf-8")
                if index_text.splitlines().count(row) != 1:
                    errors.append(f"Stage-4 packaged stub {stub['path']!r} requires its exact approved index_row once in the applied index")
            proposed_owners.add(path)

        updates = filing.get("entry_updates")
        if not isinstance(updates, list):
            raise ValueError("stage3_filing.entry_updates must be a list")
        if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
            raise ValueError("index entries must be a list of mappings")
        proposed = copy.deepcopy(entries)
        by_id = {entry.get("id"): entry for entry in proposed}
        patch_fields = {"id", "integration_disposition", "handoffs_updated",
                        "handoffs_created", "disposition_evidence"}
        seen_updates = set()
        for patch in updates:
            if not isinstance(patch, dict) or set(patch) != patch_fields:
                raise ValueError("entry update requires exactly " + ", ".join(sorted(patch_fields)))
            eid = patch["id"]
            if not _nonempty_text(eid) or eid not in by_id or eid in seen_updates:
                raise ValueError(f"unknown or duplicate entry update ID {eid!r}")
            seen_updates.add(eid)
            if not _nonempty_text(patch["integration_disposition"]):
                raise ValueError(f"{eid}: proposed integration_disposition must be text")
            for field in ("handoffs_updated", "handoffs_created", "disposition_evidence"):
                if not isinstance(patch[field], list) or not all(map(_nonempty_text, patch[field])):
                    raise ValueError(f"{eid}: proposed {field} must contain nonempty strings")
            for ref in patch["handoffs_updated"] + patch["handoffs_created"]:
                path = _handoff_path(ref, root)
                if path is None or not (path.is_file() or path in proposed_owners):
                    errors.append(f"{eid}: proposed owner {ref!r} does not resolve")
            if not preapproval:
                for field in patch_fields - {"id"}:
                    if by_id[eid].get(field) != patch[field]:
                        errors.append(f"{eid}: Stage-4 applied index {field} differs from approved entry update")
            by_id[eid].update(copy.deepcopy(patch))
        from validate_intake import validate_index
        errors.extend(validate_index(proposed, categories, strict_evidence=True))

        if v2:
            errors.extend(_validate_v2_coverage(
                session, filing, recommendations, definitions, preapproval, root,
                proposed_owners, recommendation_cells))
        else:
            ledger = session.get("actionable_ledger")
            if not isinstance(ledger, list) or not ledger:
                raise ValueError("session.actionable_ledger must be a nonempty list")
            seen = set()
            for row in ledger:
                if not isinstance(row, dict) or not _nonempty_text(row.get("ledger_id")):
                    raise ValueError("actionable ledger row requires a nonempty ledger_id")
                rid = row["ledger_id"]
                if rid in seen:
                    errors.append(f"session: duplicate recommendation ID {rid}")
                seen.add(rid)
                if not preapproval and (
                        not _nonempty_text(row.get("terminal_mapping"))
                        or row["terminal_mapping"] != recommendations.get(rid)):
                    errors.append(f"{rid}: terminal_mapping must exactly match the approved table")
            if seen != set(recommendations):
                errors.append(f"recommendation coverage mismatch: missing={sorted(set(recommendations) - seen)}, extra={sorted(seen - set(recommendations))}")

        reviews = filing.get("opportunity_reviews")
        if not isinstance(reviews, dict):
            raise ValueError("stage3_filing.opportunity_reviews must be an object")
        required_reviews = definitions if v2 else {packet for packet in definitions if packet.startswith("P")}
        if required_reviews - set(reviews):
            label = "P/K/M" if v2 else "immediate"
            errors.append(f"missing {label} opportunity reviews: {sorted(required_reviews - set(reviews))}")
        fields = ("project_objective", "implementation_ref", "gap", "operational_change",
                  "benefit_direction", "owner", "execution_conditions", "closure_basis")
        for packet, review in reviews.items():
            if packet not in definitions and (v2 or f"**{packet} —" not in text):
                errors.append(f"opportunity review {packet!r} is not declared in the plan")
            if not isinstance(review, dict) or not all(_nonempty_text(review.get(f)) for f in fields):
                errors.append(f"{packet}: opportunity review requires nonempty text in {fields}")
                continue
            path = _handoff_path(review["owner"], root)
            if path is None or not (path.is_file() or path in proposed_owners):
                errors.append(f"{packet}: opportunity review owner does not resolve")

        if v2:
            errors.extend(verify_session_bindings(session, root, config=config))
            return errors

        # Resolve task references from definitions, never from their own mentions
        # in the terminal table. Only declared owners are read; no corpus sweep.
        task_pattern = r"[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+(?:\.[A-Za-z0-9]+)*"
        definition_pattern = rf"\*\*({task_pattern})(?=[ \t]*(?:—|:|\*\*))"
        task_definitions = set(re.findall(definition_pattern, text))
        owner_refs = [
            ref for patch in updates
            for ref in patch["handoffs_updated"] + patch["handoffs_created"]
        ] + [
            review["owner"] for review in reviews.values()
            if isinstance(review, dict) and _nonempty_text(review.get("owner"))
        ]
        for ref in set(owner_refs):
            path = _handoff_path(ref, root)
            if path is not None and path.is_file():
                task_definitions.update(re.findall(
                    definition_pattern, path.read_text(encoding="utf-8")))
        for stub in stubs:
            task_definitions.update(re.findall(definition_pattern, stub["content"]))
        for rid, terminal in recommendations.items():
            tasks = set(re.findall(rf"(?<![A-Za-z0-9-]){task_pattern}(?![A-Za-z0-9-])", terminal))
            missing = tasks - task_definitions
            if missing:
                errors.append(f"{rid}: undefined terminal task references {sorted(missing)}")
    except (OSError, UnicodeError, ValueError, TypeError, KeyError, AttributeError) as exc:
        errors.append(f"plan/session: unsupported format or unreadable input: {exc}")
    return errors

