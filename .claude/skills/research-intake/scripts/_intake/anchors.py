"""Recomputable source anchors, marks, revision citations and legacy manifests."""
from __future__ import annotations

import hashlib
import re
import subprocess
from pathlib import Path

from .canonical import quote_sha256
from .formats import FormatError, load_json_strict, write_json_atomic
from .machine_anchor import verify_source_anchor
from .raw_anchor_store import MAX_BYTES

VERIFIER_ID = "validate_intake.py/check-anchors/v1"
_CHECKED_NEGATIVE = {
    "unknown: quoted span is absent from the extracted original",
    "unknown: normalized quote digest does not match",
}


def _anchors(entry):
    value = entry.get("claim_anchors", [])
    return value if isinstance(value, list) else []


def _key(finding):
    return (str(finding.get("entry_id", finding.get("entry", ""))),
            finding.get("claim_index", finding.get("index")))


def check_anchors(entries: list[dict], *, root: Path | None = None,
                  check_numeric: bool = False) -> tuple[list[dict], list[str]]:
    owners = {}
    for entry in entries:
        for anchor in _anchors(entry):
            if isinstance(anchor, dict):
                quote = anchor.get("quote")
                if isinstance(quote, str) and quote:
                    owners.setdefault(quote_sha256(quote), set()).add(str(entry.get("id", "")))
    findings, errors = [], []
    for entry in entries:
        eid = str(entry.get("id", ""))
        if "claim_anchors" in entry and not isinstance(entry["claim_anchors"], list):
            errors.append(f"{eid}: claim_anchors must be a list")
        for position, anchor in enumerate(_anchors(entry)):
            index = anchor.get("claim_index", position) if isinstance(anchor, dict) else position
            f = {"entry": eid, "entry_id": eid, "index": position, "claim_index": index,
                 "verdict": "invalid_anchor", "detail": "anchor must be an object", "anchor_mark": None}
            findings.append(f)
            if not isinstance(anchor, dict):
                errors.append(f"{eid}: claim_anchors[{position}] must be an object")
                continue
            quote, digest = anchor.get("quote"), anchor.get("quote_sha256")
            f["quote_sha256"] = digest
            if not isinstance(quote, str) or not quote.strip():
                f.update(verdict="no_quote", detail="anchor carries no quote text")
            elif not isinstance(digest, str) or not digest:
                f.update(verdict="no_quote_sha", detail="anchor carries no quote_sha256")
            elif quote_sha256(quote) != digest:
                f.update(verdict="quote_sha_mismatch", detail="recomputed quote_sha256 differs")
            elif len(owners.get(digest, set())) > 1:
                f.update(verdict="cross_pasted", detail="same quote_sha256 under " + ", ".join(sorted(owners[digest])))
            elif not isinstance(anchor.get("source_artifact"), dict):
                f.update(verdict="no_retained_source", detail="unknown: no source_artifact")
            else:
                artifact = anchor["source_artifact"]
                claim = None
                if check_numeric:
                    claims = entry.get("key_claims", entry.get("claims", []))
                    if (type(index) is not int or not isinstance(claims, list) or not 0 <= index < len(claims)
                            or not isinstance(claims[index], str)):
                        f.update(verdict="source_unavailable", detail="unknown: indexed claim text is unavailable")
                        continue
                    claim = claims[index]
                ok, why = verify_source_anchor(
                    entry.get("url", entry.get("source", "")), anchor.get("source_revision", ""),
                    quote, digest, artifact, root=root, claim=claim)
                if why == "unknown: claim magnitudes are not supported by the verified quote":
                    f.update(verdict="numeric_mismatch", detail=why)
                elif ok or why in _CHECKED_NEGATIVE:
                    f["anchor_mark"] = {"verifier": VERIFIER_ID,
                                        "source_raw_sha256": artifact.get("raw_sha256"), "found": bool(ok)}
                    f.update(verdict="verified" if ok else "quote_not_found", detail=why)
                else:
                    f.update(verdict="source_unavailable", detail=why)
            if f["verdict"] in {"quote_sha_mismatch", "cross_pasted", "quote_not_found", "numeric_mismatch"}:
                errors.append(f"{eid}: claim_anchors[{position}] {f['verdict']}: {f['detail']}")
    return findings, errors


def check_anchor_marks(entries: list[dict], findings: list[dict]) -> list[str]:
    by_key = {_key(f): f for f in findings}
    errors = []
    for entry in entries:
        for pos, anchor in enumerate(_anchors(entry)):
            if not isinstance(anchor, dict) or "anchor_mark" not in anchor:
                continue
            key = (str(entry.get("id", "")), anchor.get("claim_index", pos))
            recomputed = by_key.get(key, {}).get("anchor_mark")
            if recomputed is None or anchor["anchor_mark"] != recomputed:
                errors.append(f"{key[0]}: claim_anchors[{pos}] anchor_mark does not match script recomputation")
    return errors


def write_anchor_marks(ledger_or_json_path: Path, findings: list[dict]) -> int:
    data = load_json_strict(ledger_or_json_path)
    entries = data.get("entries") if isinstance(data, dict) else data
    if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
        raise FormatError("mark ledger must be an entries envelope or list")
    if len({e.get("id") for e in entries}) != len(entries):
        raise FormatError("mark ledger contains duplicate entry IDs")
    by_key = {}
    for finding in findings:
        if finding.get("anchor_mark") is not None:
            key = _key(finding)
            if key in by_key and by_key[key] != finding["anchor_mark"]:
                raise FormatError("conflicting recomputed marks for the same claim")
            by_key[key] = finding["anchor_mark"]
    changed = 0
    for entry in entries:
        for pos, anchor in enumerate(_anchors(entry)):
            if not isinstance(anchor, dict):
                continue
            key = (str(entry.get("id", "")), anchor.get("claim_index", pos))
            if key in by_key and anchor.get("anchor_mark") != by_key[key]:
                anchor["anchor_mark"] = dict(by_key[key])
                changed += 1
    if changed:
        write_json_atomic(ledger_or_json_path, data)
    return changed


_LANE = re.compile(r"(?P<path>[A-Za-z0-9_./-]+):L?(?P<start>[0-9]+)(?:-L?(?P<end>[0-9]+))?\s*@\s*(?P<sha>[0-9a-f]{7,40})\b")


def _git(root, *args):
    try:
        process = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=30)
        return process.returncode, process.stdout
    except (OSError, subprocess.TimeoutExpired):
        return 1, ""


def verify_lane_citations(text: str, repo_root: Path, *, upstream: str = "origin/main") -> list[dict]:
    findings = []
    for match in _LANE.finditer(text):
        path, sha = match["path"], match["sha"]
        f = {"path": path, "sha": sha, "verdict": "ok", "detail": ""}
        findings.append(f)
        start, end = int(match["start"]), int(match["end"] or match["start"])
        if path.startswith("/") or ".." in path.split("/") or start < 1 or end < start:
            f.update(verdict="invalid_locator", detail="citation path or line range is unsafe")
            continue
        rc, _ = _git(repo_root, "cat-file", "-e", f"{sha}^{{commit}}")
        if rc:
            f.update(verdict="revision_unavailable", detail="citation commit is unavailable")
            continue
        rc, blob = _git(repo_root, "show", f"{sha}:{path}")
        if rc:
            f.update(verdict="path_absent_at_sha", detail="citation path is absent at its revision")
            continue
        if end > len(blob.splitlines()):
            f.update(verdict="line_range_absent", detail="citation lines are absent at its revision")
            continue
        prefix = text[max(0, text.rfind("\n", 0, match.start()) + 1):match.start()]
        quotes = re.findall(r'"([^"\n]+)"|“([^”\n]+)”|`([^`\n]+)`', prefix)
        if quotes:
            quote = next(value for value in quotes[-1] if value)
            haystack = " ".join("\n".join(blob.splitlines()[start - 1:end]).split())
            if " ".join(quote.split()) not in haystack:
                f.update(verdict="quote_not_at_sha", detail="quote not found in cited lines")
                continue
        rc, paths = _git(repo_root, "diff", "--name-only", f"{sha}..{upstream}", "--", path)
        if rc or paths.strip():
            f.update(verdict="stale_epoch", detail="citation path changed or upstream is unavailable")
    return findings


def validate_legacy_anchors_manifest(anchors_path: Path, base_dir: Path) -> tuple[list[str], int]:
    errors, count = [], 0
    try:
        data = load_json_strict(anchors_path)
    except (OSError, ValueError) as exc:
        return [f"anchors manifest: {exc}"], 0
    if not isinstance(data, dict) or not isinstance(data.get("anchors"), list):
        return ["anchors manifest must contain an anchors list"], 0
    for i, anchor in enumerate(data["anchors"]):
        count += 1
        label = f"anchors[{i}]"
        if not isinstance(anchor, dict):
            errors.append(f"{label}: anchor must be an object")
            continue
        verdict = anchor.get("verdict")
        if verdict not in {"CONFIRMED", "PARTIAL", "OVERTURNED", "NOT-FOUND-IN-SOURCE"}:
            errors.append(f"{label}: unsupported verdict")
        raw_file = anchor.get("raw_file")
        if not isinstance(raw_file, str) or not raw_file.strip():
            errors.append(f"{label}: raw_file required")
            continue
        path = Path(raw_file)
        if not path.is_absolute():
            path = base_dir / path
        try:
            with path.open("rb") as stream:
                raw = stream.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise ValueError("raw_file exceeds size limit")
        except (OSError, ValueError) as exc:
            errors.append(f"{label}: raw_file unavailable: {exc}")
            continue
        if "raw_sha256" in anchor and anchor["raw_sha256"] != hashlib.sha256(raw).hexdigest():
            errors.append(f"{label}: raw_sha256 mismatch")
        if verdict != "NOT-FOUND-IN-SOURCE":
            quote = anchor.get("quote")
            if not isinstance(quote, str) or not quote.strip() or quote not in raw.decode("utf-8", errors="replace"):
                errors.append(f"{label}: exact quote not found in raw_file")
    return errors, count
