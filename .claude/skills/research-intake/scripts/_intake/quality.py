"""Stage-2 quality engine for research-intake (policy ``stage2-quality/v1``).

Single implementation of the Stage-2/2b worker tier, batching, read-depth, depth-budget, negative-claim,
disposition, expansion-closure, waiver, receipt and replay gates. Pure Python 3.11+ standard library.

Exit codes (precedence 2 > 3 > 1 > 0; the JSON report always lists every finding):
  0  PASS, or WARN_WITH_WAIVER (every warning carries a validated issue-bound waiver)
  1  quality FAIL (including any unwaived warning)
  2  malformed input/schema/config/args, missing manifest/inventory/sidecar, unresolved parser/version
     input, unreadable or hash-mismatched retained artifact, unknown counts, unavailable verification input
  3  worker execution failure: nonzero rc, incomplete attempt, missing provider metadata, budget
     exhaustion, output digest drift

Thresholds are conservative review floors, not proofs of understanding. A read receipt proves delivery of
bytes, not cognition, and passing this gate is never an entailment proof. There is deliberately no
force / ignore-quality bypass.
"""
from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import math
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from _intake import canonical, formats, html_sidecar

POLICY_VERSION = "stage2-quality/v1"
MAX_READ_CHUNK_CHARS = 24_000
GENESIS_SHA = "0" * 64
HEX64 = re.compile(r"^[0-9a-f]{64}$")
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
WORKER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
INVENTORY_SNAPSHOT_NAME = "stack_capabilities.snapshot.yaml"

_MODULE_PATH = Path(__file__).resolve()
SKILL_ROOT = _MODULE_PATH.parents[2]
DEFAULT_POLICY_PATH = SKILL_ROOT / "references" / "policy.json"
DEFAULT_INVENTORY = SKILL_ROOT / "references" / "stack_capabilities.yaml"

CLAIM_REVIEW_STATUSES = frozenset({"CONFIRMED", "OVERTURNED", "PARTIAL", "NOT-FOUND"})
AFFIRMATIVE_STATUSES = frozenset({"CONFIRMED", "PARTIAL"})
MECHANISM_OUTCOMES = frozenset({"adopt", "monitor", "covered", "decline"})
EXPANSION_ELIGIBLE_VERDICTS = frozenset({"worth_investigating", "adopt_patterns", "adopt_component"})
SOURCE_KINDS = frozenset({"html", "markdown", "text", "pdf"})
VERSION_RESOLUTIONS = frozenset({"resolved", "unresolved", "not_applicable"})

# Waivable rule -> allowed reason codes. Every rule not listed here (and every HARD_FAIL_RULES member) is
# an unwaivable hard failure.
DEFAULT_WAIVABLE_REASONS: dict[str, list[str]] = {
    "DEPTH_CLAIMS_BELOW_MIN": ["short_complete_source"],
    "FIGURE_REVIEW_MISSING": ["inaccessible_figure"],
    "PARTIAL_ASSIGNED_FULL": ["approved_narrow_partial"],
    "EXPANSION_WAVE_CAP": ["wave_cap_reached"],
    "VERSION_UNRESOLVED": ["evidence_unavailable"],
    "NEG_ARTIFACT_CONTRADICTION": ["scope_mismatch", "baseline_only", "not_yet_released"],
    "NEG_NOT_YET_PROMISE": ["not_yet_released"],
    "NEG_METRIC_CONTRADICTION": ["scope_mismatch", "baseline_only"],
    "NEG_LICENSE_CONTRADICTION": ["unrelated_license", "scope_mismatch"],
    "NEG_CAPABILITY_CONTRADICTION": ["scope_mismatch"],
}
HARD_FAIL_RULES = frozenset({
    "META_HASH_MISMATCH", "PARSER_IDENTITY_MISMATCH", "OUTPUT_DIGEST_MISMATCH", "OUTPUT_MISSING",
    "OUTPUT_ENTRY_MISSING", "OUTPUT_ENTRY_UNEXPECTED", "OUTPUT_ENTRY_DUPLICATE", "MODEL_DISALLOWED",
    "EFFORT_DISALLOWED", "MAX_TURNS_TOO_LOW", "BATCH_OVERFULL_PAPERS", "BATCH_OVERFULL_UNITS",
    "BATCH_OVERFULL_LIGHT", "BATCH_ASSIGNMENT_MISMATCH", "DISPATCH_IDENTITY_MISMATCH",
    "READ_RECEIPT_FORGED", "READ_RECEIPT_STALE", "REREAD_MANDATORY_SKIPPED", "EXPANSION_UNRESOLVED",
    "EXPANSION_SKIP_INVALID", "EXPANSION_DECISION_INVALID", "FALSE_FULL_WRAPPER", "FALSE_FULL_SKIPPED",
    "FALSE_FULL_UNREAD", "PARSE_INCOMPLETE", "ANCHOR_UNVERIFIED", "ANCHOR_MISSING", "UNVERIFIED_PROMOTION",
    "DEPTH_BYTES_BELOW_MIN", "DEPTH_WORDS_BELOW_MIN", "REPORT_TOTAL_BELOW_SUM", "TABLE_REVIEW_MISSING",
    "CLAIM_REVIEW_MISSING", "ABSTRACT_ONLY_ANCHORS", "AUTHORS_PLACEHOLDER", "BUILD_COST_NOT_CONSTRAINT",
    "DISPOSITION_COVERAGE_MISSING", "UNSUPPORTED_NOISE_CLAIM", "REENCOUNTER_NOTE_MISSING",
    "VERSION_DOWNGRADE", "WORKER_NONZERO_EXIT", "WORKER_INCOMPLETE", "PROVIDER_METADATA_MISSING",
    "WORKER_BUDGET_EXHAUSTED", "WAIVER_INVALID", "WAIVER_UNWAIVABLE", "READ_DEPTH_DIGEST",
    "CAPABILITY_UNAVAILABLE", "CAPABILITY_SYMBOL_MISSING", "CAPABILITY_HASH_DRIFT",
})

FALLBACK_POLICY: dict[str, Any] = {
    "policy_version": POLICY_VERSION,
    "profile": "builtin-fallback",
    "allowed_tiers": ["mid", "top"],
    "rejected_tiers": ["cheap", "fast", "lite", "low"],
    "tier_rank": {"cheap": 0, "fast": 0, "lite": 0, "low": 0, "mid": 1, "top": 2},
    "model_to_tier": {},
    "model_tier_patterns": [],
    "rejected_model_tokens": ["lite", "mini", "nano", "flash", "fast", "cheap", "tiny"],
    "unmapped_model": "declared",
    "authorized_fallbacks": {},
    "allowed_efforts": ["medium", "high", "xhigh", "max"],
    "effort_rank": {"minimal": 0, "low": 0, "medium": 1, "high": 2, "xhigh": 3, "max": 4},
    "min_effort_technical_or_multi_source": "high",
    "min_effort_bounded_single_source": "medium",
    "bounded_task_kinds": ["nontechnical", "non_technical", "bounded_nontechnical"],
    "min_max_turns": 70,
    "max_turns_providers": ["claude"],
    "max_turns_tiers": ["top"],
    "rejected_stop_reasons": ["max_turns", "budget_exhausted", "error", "timeout", "incomplete"],
    "reread_required_counts_as_full": True,
    "require_full_read_coverage": 1.0,
    "skip_admission_phrases": ["did not read", "didn't read", "skipped the section", "skipped the table",
                               "skipped the appendix", "skipped the results", "did not verify", "didn't verify",
                               "abstract-only", "abstract only", "only read", "not re-read", "unchecked results",
                               "did not check"],
    "anchors": {"abstract_only_min_tier": 2, "abstract_only_head_fraction": 0.1, "pdf_custody": "unanchored"},
    "expansion_skip_required_fields": ["skip_reason", "predicate", "expected", "recheck_condition",
                                       "evidence_locator"],
    "unsupported_claim_evidence": {"noise": "noise_evidence", "cost": "cost_evidence"},
    "max_full_papers": 3,
    "max_full_source_units": 3,
    "max_light_reencounters": 3,
    "max_stage2b_waves": 4,
    "size_tier_byte_cutoffs": [100_000, 500_000, 1_000_000],
    "valid_skip_reasons": ["already_expanded", "baseline_or_dependency", "duplicate_alias", "unavailable",
                           "outside_authorized_scope", "wave_cap_reached", "concrete_technical_nontransfer"],
    "forbidden_sole_decline_reasons": ["no_port", "wrong_vendor", "vendor_only", "platform_only",
                                       "no_native_format_support", "format_only", "no_code", "no_weights",
                                       "needs_kernel", "build_cost", "hold", "unsafe_installer",
                                       "already_exists_unmapped"],
    "waivable_reasons": DEFAULT_WAIVABLE_REASONS,
    "hardware_tokens": (r"\b(?:A100|H100|H200|B200|GB200|MI\d{3}X?|V100|L40S?|RTX\s?\d{4}|TPU(?:v\d+)?|GPUs?|"
                        r"CPUs?|Xeon)\b"),
    "require_replay": True,
    "require_raw_binding_for_full": True,
    "required_checks": [],
}

# policy.json spelling -> internal key (the shipped file and the engine share one vocabulary through this map)
_POLICY_ALIASES = {
    "waivable_rules": "waivable_reasons",
    "forbidden_sole_declines": "forbidden_sole_decline_reasons",
    "expansion_skip_reasons": "valid_skip_reasons",
    "max_full_units": "max_full_source_units",
    "unknown_model_policy": "unmapped_model",
}
# legacy reason codes -> vendor-neutral policy codes
_REASON_ALIASES = {"cuda_only": "vendor_only", "fp4_only": "format_only", "no_native_fp4": "no_native_format_support"}

_POLICY_LIST_KEYS = ("allowed_tiers", "rejected_tiers", "rejected_model_tokens", "allowed_efforts",
                     "bounded_task_kinds", "max_turns_providers", "max_turns_tiers", "valid_skip_reasons",
                     "forbidden_sole_decline_reasons", "required_checks", "rejected_stop_reasons",
                     "skip_admission_phrases", "expansion_skip_required_fields")
_POLICY_INT_KEYS = ("min_max_turns", "max_full_papers", "max_full_source_units", "max_light_reencounters",
                    "max_stage2b_waves")


class Stage2QualityError(Exception):
    """Raised by require_stage2_quality() for any nonzero result (``.report`` and ``.exit_code`` set)."""

    def __init__(self, report: dict | str, exit_code: int | None = None):
        if isinstance(report, dict):
            self.report = report
            self.exit_code = int(exit_code if exit_code is not None else report.get("exit_code", 2))
            bad = [f for f in report.get("findings", []) if not f.get("waived") and f.get("severity") != "INFO"]
            head = "; ".join(f"{f['rule_id']}[{f.get('entry_id') or f.get('worker_id') or '-'}]" for f in bad[:8])
            super().__init__(f"stage2 quality exit {self.exit_code}: {head}")
        else:
            self.report = {}
            self.exit_code = int(exit_code if exit_code is not None else 2)
            super().__init__(str(report))


class InputError(Stage2QualityError):
    """Malformed or unavailable input; always maps to exit 2."""

    def __init__(self, message: str):
        super().__init__(message, 2)


@dataclasses.dataclass
class Finding:
    issue_id: str
    rule_id: str
    severity: str  # FAIL | WARN | INFO
    exit_class: int  # 0 | 1 | 2 | 3
    entry_id: str = ""
    worker_id: str = ""
    message: str = ""
    detail: dict = dataclasses.field(default_factory=dict)
    waived: bool = False
    waiver_issue: str = ""

    def to_dict(self) -> dict:
        return json.loads(_canon(dataclasses.asdict(self)))


def _finding(rule: str, message: str, *, entry_id: str = "", worker_id: str = "", severity: str = "FAIL",
             exit_class: int | None = None, key: str = "", **detail: Any) -> Finding:
    if exit_class is None:
        exit_class = 0 if severity == "INFO" else 1
    issue = f"{rule}:{entry_id or worker_id or 'run'}" + (f":{key}" if key else "")
    return Finding(issue, rule, severity, exit_class, entry_id, worker_id, message, detail)


# ----------------------------------------------------------------------------- generic helpers

def _json_default(obj: Any) -> Any:
    if isinstance(obj, (set, frozenset)):
        return sorted(obj, key=str)
    return str(obj)


def _canon(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=_json_default)


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha_file(path: Path | str) -> str:
    return _sha_bytes(Path(path).read_bytes())


def _sha_text(text: str) -> str:
    return _sha_bytes(text.encode("utf-8"))


def _is_int(value: Any) -> bool:
    return type(value) is int


def _nonempty(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _norm(text: Any) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", str(text if text is not None else "").lower()))


def _as_list(value: Any) -> list:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _dicts(value: Any) -> list[dict]:
    return [x for x in value if isinstance(x, dict)] if isinstance(value, list) else []


def _texts(value: Any, _depth: int = 0) -> list[str]:
    """Flatten strings out of nested lists/dicts (bounded depth)."""
    if _depth > 24:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [t for v in value.values() for t in _texts(v, _depth + 1)]
    if isinstance(value, list):
        return [t for v in value for t in _texts(v, _depth + 1)]
    return []


def _claim_text(claim: Any) -> str:
    if isinstance(claim, str):
        return claim
    if isinstance(claim, dict):
        for key in ("claim", "text"):
            if isinstance(claim.get(key), str):
                return claim[key]
    return ""


def _arxiv_version(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if _is_int(value):
        return value
    text = str(value).strip()
    m = re.search(r"v([0-9]+)\s*$", text)
    if m:
        return int(m.group(1))
    return int(text) if re.fullmatch(r"[0-9]+", text) else None


def _url_arxiv(url: Any) -> tuple[str | None, int | None]:
    url = str(url or "")
    m = re.search(r"([0-9]{4}\.[0-9]{4,5})(?:v([0-9]+))?", url) if "arxiv" in url else None
    if not m:
        return None, None
    return m.group(1), int(m.group(2)) if m.group(2) else None


def _int_or(value: Any, default: int = 0) -> int:
    if _is_int(value):
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]+", value.strip()):
        return int(value.strip())
    return default


def _parse_time(value: Any) -> datetime | None:
    if not _nonempty(value):
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _valid_id(entry_id: Any) -> bool:
    """Entry ids double as file names, so they must satisfy both the local and the shared filename rules."""
    return isinstance(entry_id, str) and bool(ID_RE.match(entry_id)) and canonical.safe_id_filename(entry_id) is True


def _id_stem(entry_id: str) -> str:
    return entry_id


def _read_json(path: Path | str) -> Any:
    try:
        return formats.load_json_strict(Path(path))
    except (formats.FormatError, OSError, ValueError, UnicodeError) as exc:
        raise InputError(f"{path}: {exc}") from exc


def _write_json(path: Path, obj: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    formats.write_json_atomic(path, obj)


def _write_bytes_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _loads_strict(text: str) -> Any:
    def hook(pairs):
        out: dict = {}
        for key, value in pairs:
            if key in out:
                raise ValueError(f"duplicate JSON key {key!r}")
            out[key] = value
        return out

    def bad_const(name):
        raise ValueError(f"non-finite JSON constant {name}")

    return json.loads(text, object_pairs_hook=hook, parse_constant=bad_const)


# ----------------------------------------------------------------------------- policy

def validate_policy(policy: Any) -> list[str]:
    errs: list[str] = []
    if not isinstance(policy, dict):
        return ["policy must be an object"]
    if policy.get("policy_version") != POLICY_VERSION:
        errs.append(f"policy_version must be {POLICY_VERSION!r}")
    for key in _POLICY_LIST_KEYS:
        v = policy.get(key)
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            errs.append(f"{key} must be a list of strings")
    for key in _POLICY_INT_KEYS:
        if not _is_int(policy.get(key)) or policy[key] < 0:
            errs.append(f"{key} must be a non-negative integer")
    for key in ("tier_rank", "effort_rank"):
        v = policy.get(key)
        if not isinstance(v, dict) or not all(isinstance(k, str) and _is_int(x) for k, x in v.items()):
            errs.append(f"{key} must map strings to integers")
    for key in ("model_to_tier", "unsupported_claim_evidence"):
        v = policy.get(key)
        if not isinstance(v, dict) or not all(isinstance(k, str) and isinstance(x, str) for k, x in v.items()):
            errs.append(f"{key} must map strings to strings")
    pats = policy.get("model_tier_patterns")
    if not isinstance(pats, list) or not all(isinstance(p, dict) and _nonempty(p.get("pattern"))
                                             and _nonempty(p.get("tier")) for p in pats):
        errs.append("model_tier_patterns must be a list of {pattern, tier}")
    else:
        for p in pats:
            try:
                re.compile(p["pattern"])
            except re.error as exc:
                errs.append(f"model_tier_patterns pattern {p['pattern']!r}: {exc}")
    fb = policy.get("authorized_fallbacks")
    if not isinstance(fb, dict) or not all(isinstance(v, list) for v in fb.values()):
        errs.append("authorized_fallbacks must map a requested model to a list of allowed resolved models")
    wr = policy.get("waivable_reasons")
    if not isinstance(wr, dict) or not all(isinstance(v, list) and all(isinstance(x, str) for x in v)
                                           for v in wr.values()):
        errs.append("waivable_reasons must map rule ids to reason lists")
    cut = policy.get("size_tier_byte_cutoffs")
    if not (isinstance(cut, list) and len(cut) == 3 and all(_is_int(x) and x > 0 for x in cut)
            and cut == sorted(cut)):
        errs.append("size_tier_byte_cutoffs must be three ascending positive integers")
    if policy.get("unmapped_model") not in ("declared", "reject"):
        errs.append("unmapped_model must be 'declared' or 'reject'")
    for key in ("min_effort_technical_or_multi_source", "min_effort_bounded_single_source"):
        if policy.get(key) not in (policy.get("effort_rank") or {}):
            errs.append(f"{key} must name an effort in effort_rank")
    cov = policy.get("require_full_read_coverage")
    if not (isinstance(cov, (int, float)) and not isinstance(cov, bool) and 0 < cov <= 1):
        errs.append("require_full_read_coverage must be in (0, 1]")
    anc = policy.get("anchors")
    if not (isinstance(anc, dict) and _is_int(anc.get("abstract_only_min_tier"))
            and isinstance(anc.get("abstract_only_head_fraction"), (int, float))
            and anc.get("pdf_custody") in ("unanchored", "anchored")):
        errs.append("anchors must define abstract_only_min_tier, abstract_only_head_fraction and pdf_custody")
    for key in ("require_replay", "require_raw_binding_for_full", "reread_required_counts_as_full"):
        if not isinstance(policy.get(key), bool):
            errs.append(f"{key} must be a boolean")
    try:
        re.compile(str(policy.get("hardware_tokens")))
    except re.error as exc:
        errs.append(f"hardware_tokens: {exc}")
    for tier in policy.get("allowed_tiers") or []:
        if isinstance(policy.get("tier_rank"), dict) and tier not in policy["tier_rank"]:
            errs.append(f"allowed tier {tier!r} has no tier_rank")
    return errs


def load_policy(path: Path | str | None = None) -> dict:
    """Load the versioned policy (explicit path required to exist; default path optional, else built-in)."""
    policy = json.loads(json.dumps(FALLBACK_POLICY))
    src = Path(path) if path else DEFAULT_POLICY_PATH
    if path or src.is_file():
        data = _read_json(src)
        if not isinstance(data, dict):
            raise InputError(f"policy {src} must be a JSON object")
        data = dict(data)
        for old, new in _POLICY_ALIASES.items():
            if old in data:
                data.setdefault(new, data.pop(old))
        budget = data.get("depth_budget")
        if isinstance(budget, dict) and "paper_tier_bytes" in budget:
            data.setdefault("size_tier_byte_cutoffs", budget["paper_tier_bytes"])
        if isinstance(data.get("anchors"), dict):
            data["anchors"] = {**policy["anchors"], **data["anchors"]}
        policy.update(data)
        policy["profile"] = str(data.get("profile") or src.name)
        policy["_path"] = str(src.resolve())
    errs = validate_policy(policy)
    if errs:
        raise InputError("invalid policy: " + "; ".join(errs))
    return policy


def _pol(policy: dict | None) -> dict:
    return policy if policy is not None else json.loads(json.dumps(FALLBACK_POLICY))


def policy_digest(policy: dict | None = None) -> str:
    """Digest of the effective policy values plus this engine module (binds both gate data and code)."""
    pol = {k: v for k, v in _pol(policy).items() if k != "_path"}
    pol["module_sha256"] = _sha_file(_MODULE_PATH)
    pol["hard_fail_rules"] = sorted(HARD_FAIL_RULES)
    return _sha_text(_canon(pol))


def waivable_reasons(policy: dict | None = None) -> dict[str, set[str]]:
    return {rule: set(reasons) for rule, reasons in _pol(policy)["waivable_reasons"].items()
            if rule not in HARD_FAIL_RULES}


# ----------------------------------------------------------------------------- artifact identity

def normalize_candidate(url: str) -> str:
    """Normalized artifact identity; prefers the sidecar's normalizer when it exposes one."""
    fn = getattr(html_sidecar, "normalize_link_identity", None)
    if callable(fn):
        try:
            return str(fn(url)[0])
        except Exception:  # noqa: BLE001 - fall back to the local normalizer
            pass
    p = urlsplit(str(url or "").strip())
    host = (p.hostname or "").lower().removeprefix("www.")
    bits = [b for b in p.path.strip("/").split("/") if b]
    if host == "github.com" and len(bits) >= 2:
        bits[1] = bits[1].removesuffix(".git")
        return "github:" + "/".join([bits[0].lower(), bits[1].lower(), *bits[2:]])
    if host == "huggingface.co" and bits:
        kind = {"datasets": "dataset", "spaces": "space"}.get(bits[0], "model")
        if kind != "model":
            bits = bits[1:]
        return f"hf:{kind}:" + "/".join(bits[:2])
    return f"{host}/{'/'.join(bits)}".rstrip("/")


def _is_gh_hf(link: dict) -> bool:
    host = (urlsplit(str(link.get("url") or link.get("href") or "")).hostname or "").lower()
    nid = str(link.get("normalized_id") or "")
    return host.endswith("github.com") or host.endswith("huggingface.co") or nid.startswith(("github:", "hf:"))


def _is_org_link(link: dict) -> bool:
    nid = str(link.get("normalized_id") or "")
    return nid.startswith(("github_org:", "hf:org:")) or link.get("relationship") == "organization"


def current_parser_identity() -> tuple[str, str] | None:
    try:
        return str(html_sidecar.PARSER_ID), str(html_sidecar.parser_sha256())
    except Exception:  # noqa: BLE001 - absence is reported as a typed finding
        return None


# ----------------------------------------------------------------------------- prose metrics

_FENCE = re.compile(r"```.*?```|~~~.*?~~~", re.S)
_LONG_QUOTE = re.compile(r"\"[^\"\n]{40,}\"|“[^”\n]{40,}”")
_BOILERPLATE = re.compile(r"(?i)^\s*(?:[-*]\s*)?(?:\*\*)?[a-z _/-]{1,40}(?:\*\*)?\s*:\s*(?:\*\*)?\s*"
                          r"(?:n/?a|tbd|todo|none|-|\.\.\.|<[^>]*>)?\s*$|^\s*(?:[-*]\s*)?(?:todo|tbd|n/a)\.?\s*$")
_ENTRY_MARK = re.compile(r"<!--\s*ENTRY:\s*([A-Za-z0-9._:-]+)\s*-->")


def _prose_paragraphs(text: str) -> list[str]:
    text = _FENCE.sub("\n", text or "")
    text = re.sub(r"<!--.*?-->", "\n", text, flags=re.S)
    paras: list[str] = []
    for block in re.split(r"\n\s*\n", text):
        kept = []
        for line in block.splitlines():
            s = line.strip()
            if not s or s.startswith((">", "|", "#")) or re.fullmatch(r"[-=*_|: ]+", s):
                continue
            if s.startswith(("{", "}")) or re.fullmatch(r"\]\s*,?|\[\s*", s) or re.fullmatch(r'"[^"]*"\s*:.*', s):
                continue  # JSON dump line
            if _BOILERPLATE.match(s):
                continue
            kept.append(_LONG_QUOTE.sub(" ", s))
        para = " ".join(" ".join(kept).split())
        if para:
            paras.append(para)
    return paras


def prose_stats(text: str, seen: set[str] | None = None) -> tuple[int, int]:
    """(bytes, words) of reviewer prose after stripping quotes/code/tables/JSON/templates/repeats."""
    seen = set() if seen is None else seen
    nbytes = nwords = 0
    for para in _prose_paragraphs(text):
        key = _norm(para)
        if not key or key in seen:
            continue
        seen.add(key)
        nbytes += len(para.encode("utf-8"))
        nwords += len(re.findall(r"[A-Za-z0-9][A-Za-z0-9'._/-]*", para))
    return nbytes, nwords


def split_report_sections(md: str, entry_ids: list[str]) -> dict[str, str]:
    """Split by ``<!-- ENTRY: id -->`` markers, else by headings naming exactly one assigned id."""
    md = md or ""
    marks: list[tuple[int, str]] = [(m.start(), m.group(1)) for m in _ENTRY_MARK.finditer(md)]
    if not marks:
        for m in re.finditer(r"(?m)^#{1,6}[^\n]*$", md):
            ids = [i for i in entry_ids if re.search(rf"(?<![\w-]){re.escape(i)}(?![\w-])", m.group(0))]
            if len(ids) == 1:
                marks.append((m.start(), ids[0]))
            elif ids or re.match(r"#{1,2}\s", m.group(0)):
                marks.append((m.start(), ""))  # boundary that belongs to no single entry
    out: dict[str, str] = {}
    for i, (pos, eid) in enumerate(marks):
        end = marks[i + 1][0] if i + 1 < len(marks) else len(md)
        if eid:
            out[eid] = out.get(eid, "") + md[pos:end]
    return out


# ----------------------------------------------------------------------------- read receipts (hash chain)

def _row_hash(row: dict) -> str:
    return _sha_text(_canon({k: v for k, v in row.items() if k != "row_sha256"}))


def load_read_receipts(path: Path | str) -> tuple[list[dict], list[str]]:
    """Parse ``reads_<worker>.jsonl``; returns (rows, chain errors). Missing file is an empty chain."""
    path = Path(path)
    if not path.exists():
        return [], []
    rows: list[dict] = []
    errs: list[str] = []
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        return [], [f"unreadable: {exc}"]
    prev = GENESIS_SHA
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            errs.append(f"line {n}: blank line inside receipt chain")
            continue
        try:
            row = _loads_strict(line)
        except ValueError as exc:
            errs.append(f"line {n}: {exc}")
            break
        if not isinstance(row, dict):
            errs.append(f"line {n}: row is not an object")
            break
        if row.get("seq") != len(rows):
            errs.append(f"line {n}: seq {row.get('seq')!r} != {len(rows)}")
        if row.get("prev_sha256") != prev:
            errs.append(f"line {n}: prev_sha256 chain broken")
        if row.get("row_sha256") != _row_hash(row):
            errs.append(f"line {n}: row_sha256 does not match row content")
        prev = str(row.get("row_sha256") or "")
        rows.append(row)
    return rows, errs


def read_sources_batch(source_path, receipt_path, *, worker_id: str, entry_id: str, start_char: int = 0,
                       chunk_chars: int = MAX_READ_CHUNK_CHARS, all_chunks: bool = False) -> list[dict]:
    """Return bounded (<=24,000-char) chunks and append tamper-evident chunk receipts.

    Each JSONL row is chained to its predecessor (``prev_sha256`` -> ``row_sha256``); any edit, deletion or
    reorder breaks the chain. Rows record source path+SHA, chunk index/range/total+SHA, entry and worker.
    Receipts prove delivery, not comprehension.
    """
    if not WORKER_RE.match(str(worker_id)) or not _valid_id(entry_id):
        raise InputError("worker/entry identity is malformed")
    source_path, receipt_path = Path(source_path), Path(receipt_path)
    try:
        raw = source_path.read_bytes()
    except OSError as exc:
        raise InputError(f"source unreadable: {exc}") from exc
    if not (_is_int(start_char) and _is_int(chunk_chars)) or start_char < 0 or chunk_chars < 1:
        raise InputError("start_char/chunk_chars must be non-negative integers")
    text = raw.decode("utf-8", errors="replace")
    size = min(chunk_chars, MAX_READ_CHUNK_CHARS)
    if start_char >= len(text) and text:
        raise InputError(f"start_char {start_char} beyond end of source ({len(text)} chars)")
    starts = list(range(start_char, max(len(text), 1), size)) if all_chunks else [start_char]
    rows, errs = load_read_receipts(receipt_path)
    if errs:
        raise InputError(f"refusing to append to a broken read-receipt chain: {errs[0]}")
    prev = rows[-1]["row_sha256"] if rows else GENESIS_SHA
    chunks: list[dict] = []
    for s in starts:
        e = min(len(text), s + size)
        row = {"schema_version": 1, "policy_version": POLICY_VERSION, "seq": len(rows), "prev_sha256": prev,
               "worker_id": worker_id, "entry_id": entry_id, "source_path": str(source_path.resolve()),
               "source_sha256": _sha_bytes(raw), "chunk_index": s // size, "start_char": s, "end_char": e,
               "total_chars": len(text), "chunk_sha256": _sha_text(text[s:e]), "recorded_at": _now()}
        row["row_sha256"] = _row_hash(row)
        prev = row["row_sha256"]
        rows.append(row)
        chunks.append({**row, "text": text[s:e]})
    payload = "".join(_canon(r) + "\n" for r in rows).encode("utf-8")
    _write_bytes_atomic(receipt_path, payload)
    return chunks


def receipt_coverage(rows: list[dict] | None, entry_id: str, source_path: Path | None, *,
                     worker_id: str) -> tuple[float, list[Finding]]:
    """Fraction of current source chars covered by this worker's receipt chunks; flags stale/forged rows."""
    findings: list[Finding] = []
    if not source_path or not Path(source_path).exists():
        return 0.0, findings
    raw = Path(source_path).read_bytes()
    text = raw.decode("utf-8", errors="replace")
    cur_sha = _sha_bytes(raw)
    spans: list[tuple[int, int]] = []
    for row in rows or []:
        if not isinstance(row, dict) or row.get("entry_id") != entry_id:
            continue
        key = str(row.get("chunk_index"))
        if row.get("worker_id") != worker_id:
            findings.append(_finding("READ_RECEIPT_FORGED", "read chunk was delivered to a different worker identity",
                                     entry_id=entry_id, worker_id=worker_id, key=f"worker:{row.get('seq')}",
                                     chunk_worker=row.get("worker_id")))
            continue
        try:
            same = Path(str(row.get("source_path", ""))).resolve() == Path(source_path).resolve()
        except OSError:
            same = False
        if not same and row.get("source_sha256") != cur_sha:
            continue
        if row.get("source_sha256") != cur_sha:
            findings.append(_finding("READ_RECEIPT_STALE", "read receipt hashes an older version of the source",
                                     entry_id=entry_id, worker_id=worker_id, key=key))
            continue
        s, e = row.get("start_char"), row.get("end_char")
        if not (_is_int(s) and _is_int(e) and 0 <= s < e <= len(text) and e - s <= MAX_READ_CHUNK_CHARS
                and row.get("total_chars") == len(text) and row.get("chunk_sha256") == _sha_text(text[s:e])):
            findings.append(_finding("READ_RECEIPT_FORGED", "read receipt chunk does not match source bytes",
                                     entry_id=entry_id, worker_id=worker_id, key=key, start=s, end=e))
            continue
        spans.append((s, e))
    covered, cur = 0, 0
    for s, e in sorted(spans):
        if e > cur:
            covered += e - max(s, cur)
            cur = e
    return (covered / len(text) if text else 1.0), findings


# ----------------------------------------------------------------------------- sidecar schema

def sidecar_schema_errors(meta: Any, entry_id: str, *, expect_current_parser: tuple[str, str] | None) -> tuple[
        list[str], list[str]]:
    """Strict sidecar validation. Returns (schema errors, parser-identity errors)."""
    if not isinstance(meta, dict):
        return ["sidecar is not an object"], []
    errs: list[str] = []
    ids: list[str] = []
    if meta.get("schema_version") != 1 or not _is_int(meta.get("schema_version")):
        errs.append("schema_version must be integer 1")
    if meta.get("entry_id") != entry_id:
        errs.append(f"entry_id {meta.get('entry_id')!r} does not match {entry_id!r}")
    if meta.get("source_kind") not in SOURCE_KINDS:
        errs.append(f"unknown source_kind {meta.get('source_kind')!r}")
    for key in ("source_category", "source_url", "effective_url"):
        if not _nonempty(meta.get(key)):
            errs.append(f"{key} missing or not a non-empty string")
    if not isinstance(meta.get("raw_sha256"), str) or not HEX64.match(meta["raw_sha256"]):
        errs.append("raw_sha256 must be 64 lowercase hex digits")
    for key in ("raw_bytes",):
        if not _is_int(meta.get(key)) or meta[key] < 0:
            errs.append(f"{key} must be a non-negative integer (not bool)")
    for key in ("content_bytes", "data_table_count"):
        v = meta.get(key)
        if key not in meta or not (v is None or (_is_int(v) and v >= 0)):
            errs.append(f"{key} must be a non-negative integer or null (not bool)")
    if "result_figure_count" not in meta or not (meta.get("result_figure_count") is None or (
            _is_int(meta["result_figure_count"]) and meta["result_figure_count"] >= 0)):
        errs.append("result_figure_count must be a non-negative integer or null (not bool)")
    for key in ("parse_complete", "is_abstract_or_error_wrapper"):
        if not isinstance(meta.get(key), bool):
            errs.append(f"{key} must be a boolean")
    if meta.get("version_resolution") not in VERSION_RESOLUTIONS:
        errs.append("bad version_resolution")
    for key in ("links", "tables", "figures"):
        v = meta.get(key)
        if not isinstance(v, list) or not all(isinstance(x, dict) for x in v):
            errs.append(f"{key} must be a list of objects")
    if not isinstance(meta.get("article"), dict):
        errs.append("article must be an object")
    else:
        art = meta["article"]
        if "authors" in art and not (isinstance(art["authors"], list) and all(isinstance(a, str) for a in art["authors"])):
            errs.append("article.authors must be a list of strings")
        if "license_signals" in art and not (isinstance(art["license_signals"], list)
                                             and all(isinstance(s, dict) for s in art["license_signals"])):
            errs.append("article.license_signals must be a list of objects")
    tables, figures = meta.get("tables"), meta.get("figures")
    if isinstance(tables, list):
        for t in tables:
            if isinstance(t, dict) and ("id" not in t or not isinstance(t.get("has_numeric_metrics", False), bool)):
                errs.append("every table needs an id and a boolean has_numeric_metrics")
                break
        if _is_int(meta.get("data_table_count")) and meta["data_table_count"] != len(tables):
            errs.append(f"data_table_count {meta['data_table_count']} != len(tables) {len(tables)}")
    if isinstance(figures, list):
        for f in figures:
            if isinstance(f, dict) and ("id" not in f or not isinstance(f.get("is_result_figure", False), bool)):
                errs.append("every figure needs an id and a boolean is_result_figure")
                break
        n_result = sum(1 for f in figures if isinstance(f, dict) and f.get("is_result_figure") is True)
        if _is_int(meta.get("result_figure_count")) and meta["result_figure_count"] != n_result:
            errs.append(f"result_figure_count {meta['result_figure_count']} != result figures in array {n_result}")
    if not _nonempty(meta.get("parser_id")):
        errs.append("parser_id missing")
    if not isinstance(meta.get("parser_sha256"), str) or not HEX64.match(meta["parser_sha256"]):
        errs.append("parser_sha256 must be 64 lowercase hex digits")
    if not errs:
        if expect_current_parser is None:
            ids.append("current parser identity is unavailable; cannot validate the sidecar parser")
        else:
            pid, psha = expect_current_parser
            if meta["parser_id"] != pid:
                ids.append(f"parser_id {meta['parser_id']!r} is not the current parser {pid!r}")
            elif meta["parser_sha256"] != psha:
                ids.append("sidecar parser digest differs from current parser")
    return errs, ids


def _synth_inline_meta(eid: str, url: str, data: bytes) -> dict:
    return {"schema_version": 1, "entry_id": eid, "source_kind": "text", "source_category": "other",
            "source_url": url, "effective_url": url, "raw_sha256": _sha_bytes(data), "raw_bytes": len(data),
            "content_bytes": len(data), "data_table_count": 0, "result_figure_count": 0, "parse_complete": True,
            "is_abstract_or_error_wrapper": False, "links": [], "tables": [], "figures": [],
            "article": {"authors": [], "license_signals": []}, "version_resolution": "not_applicable",
            "synthesized_inline": True}


# ----------------------------------------------------------------------------- inputs

@dataclasses.dataclass
class Stage2Inputs:
    run_dir: Path
    manifest: list[dict]
    metas: dict[str, dict]
    texts: dict[str, Path]
    capabilities: dict
    dispatch: dict[str, dict]
    reads: dict[str, list[dict]]
    outputs: dict[str, dict]
    reports: dict[str, str]
    expansion_decisions: list[dict]
    waivers: list[dict]
    session: dict
    prior_index: dict[str, dict]
    input_digests: dict[str, str]
    inventory_path: str = ""
    prior_index_path: str = ""
    run_decisions: list = dataclasses.field(default_factory=list)


def _entry_worker(entry: dict) -> str:
    return str(entry.get("worker") or entry.get("dive") or "")


def _assigned_depth(entry: dict) -> str:
    return str(entry.get("assigned_depth") or entry.get("assignment") or "FULL").upper()


def _category(entry: dict, meta: dict | None) -> str:
    cat = (meta or {}).get("source_category") or entry.get("source_category") or entry.get("source_type") or "other"
    return "paper" if cat == "paper" else str(cat)


def _under(base: Path, candidate: Path) -> bool:
    try:
        candidate.resolve().relative_to(base.resolve())
        return True
    except ValueError:
        return False


def resolve_inventory(run_dir: Path, inventory_path=None) -> tuple[list[Path], Path | None]:
    cands = [Path(inventory_path)] if inventory_path else [run_dir / "stack_capabilities.yaml", DEFAULT_INVENTORY]
    return cands, next((p for p in cands if p.exists()), None)


def parse_repo_roots(pairs: list[str] | None, base: Path | None = None) -> dict[str, Path]:
    roots: dict[str, Path] = {}
    for item in pairs or []:
        name, sep, value = str(item).partition("=")
        if not sep or not name.strip() or not value.strip():
            raise InputError(f"--repo-root expects NAME=PATH (got {item!r})")
        p = Path(value.strip())
        roots[name.strip()] = p if p.is_absolute() or base is None else base / p
    return roots


def capability_findings(caps: list, *, strict: bool, repo_roots: dict[str, Path] | None) -> list[Finding]:
    """Verify mapped capability sources. An unmapped/missing root is a typed unavailable error (exit 2)."""
    out: list[Finding] = []
    roots = repo_roots or {}
    for cap in caps:
        if not isinstance(cap, dict) or not cap.get("path"):
            continue
        cid = str(cap.get("id"))
        repo = str(cap.get("repo") or "")
        root = roots.get(repo)
        if root is None or not Path(root).is_dir():
            out.append(_finding("CAPABILITY_UNAVAILABLE", f"capability {cid}: repo root {repo!r} is unmapped or "
                                "missing; capability verification cannot run", exit_class=2, key=cid, repo=repo))
            continue
        fp = Path(root) / str(cap["path"])
        if not _under(Path(root), fp):
            out.append(_finding("CAPABILITY_UNAVAILABLE", f"capability {cid}: path escapes the repo root",
                                exit_class=2, key=cid, path=str(cap["path"])))
            continue
        if not fp.is_file():
            out.append(_finding("CAPABILITY_SYMBOL_MISSING", f"capability {cid} source file missing: {fp}",
                                exit_class=2, key=cid, path=str(fp)))
            continue
        mode = str(cap.get("check_mode") or "symbol").lower()
        sym = cap.get("symbol_or_config")
        if _nonempty(sym) and sym not in fp.read_text("utf-8", errors="replace"):
            out.append(_finding("CAPABILITY_SYMBOL_MISSING", f"capability {cid}: {sym!r} no longer in {cap['path']}",
                                exit_class=2, key=cid, symbol=sym, path=str(fp)))
        if (strict or mode == "hash") and cap.get("source_sha256"):
            got = _sha_file(fp)
            if got != cap["source_sha256"]:
                out.append(_finding("CAPABILITY_HASH_DRIFT", f"capability {cid} source drifted", exit_class=2,
                                    key=cid, recorded=cap["source_sha256"], current=got, mode=mode))
    return out


def validate_capabilities_doc(doc: Any) -> list[str]:
    if not isinstance(doc, dict) or doc.get("schema_version") != 1 or not _is_int(doc.get("schema_version")):
        return ["inventory must be an object with integer schema_version 1"]
    errs: list[str] = []
    caps = doc.get("capabilities")
    if not isinstance(caps, list) or not all(isinstance(c, dict) and _nonempty(c.get("id"))
                                             and _nonempty(c.get("modality")) and _nonempty(c.get("state"))
                                             for c in caps):
        errs.append("capabilities must be a list of {id, modality, state}")
    if not isinstance(doc.get("consumer_revisions"), dict) or not doc.get("consumer_revisions"):
        errs.append("consumer_revisions must be a non-empty object")
    return errs


def _entry_schema_errors(entry: dict) -> list[str]:
    errs: list[str] = []
    for key in ("key_claims", "additional_claims"):
        v = entry.get(key)
        if v is not None and not (isinstance(v, list) and all(isinstance(c, (str, dict)) for c in v)):
            errs.append(f"{key} must be a list of strings/objects")
    for key in ("claim_anchors", "claim_reviews", "table_reviews", "figure_reviews", "mechanism_outcomes"):
        v = entry.get(key)
        if v is not None and not (isinstance(v, list) and all(isinstance(c, dict) for c in v)):
            errs.append(f"{key} must be a list of objects")
    for key in ("claim_anchors", "claim_reviews"):
        for row in _dicts(entry.get(key)):
            if "claim_index" in row and not (_is_int(row["claim_index"]) and row["claim_index"] >= 0):
                errs.append(f"{key}.claim_index must be a non-negative integer")
                break
    if entry.get("read_depth") is not None and not isinstance(entry["read_depth"], str):
        errs.append("read_depth must be a string")
    if entry.get("authors") is not None and not isinstance(entry["authors"], (list, str)):
        errs.append("authors must be a list or string")
    if entry.get("verification") is not None and not isinstance(entry["verification"], str):
        errs.append("verification must be a string")
    return errs


def load_and_verify_inputs(run_dir, *, worker_id: str | None = None, inventory_path=None, prior_index_path=None,
                           verify_capability_hashes: bool = False, repo_roots: dict[str, Path] | None = None,
                           strict_capability_hashes: bool = False,
                           policy: dict | None = None) -> tuple[Stage2Inputs | None, list[Finding]]:
    policy = _pol(policy)
    run_dir = Path(run_dir)
    findings: list[Finding] = []
    digests: dict[str, str] = {}

    def rel(p: Path) -> str:
        try:
            return str(Path(p).resolve().relative_to(run_dir.resolve()))
        except ValueError:
            return str(Path(p).resolve())

    def load_json(path: Path, rule: str, *, required: bool, entry_id: str = "", worker: str = "", default=None):
        if not path.exists():
            if required:
                findings.append(_finding(rule, f"missing required input {rel(path)}", entry_id=entry_id,
                                         worker_id=worker, exit_class=2, key=rel(path)))
            return default
        try:
            digests[rel(path)] = _sha_file(path)
            return formats.load_json_strict(path)
        except (formats.FormatError, OSError, UnicodeError, ValueError) as exc:
            findings.append(_finding("INPUT_MALFORMED", f"{rel(path)}: {exc}", entry_id=entry_id, worker_id=worker,
                                     exit_class=2, key=rel(path)))
            return default

    raw_manifest = load_json(run_dir / "manifest.json", "MANIFEST_MISSING", required=True)
    if raw_manifest is None:
        return None, findings
    entries = raw_manifest.get("entries") if isinstance(raw_manifest, dict) else raw_manifest
    if not isinstance(entries, list) or not all(isinstance(e, dict) and _valid_id(e.get("id"))
                                                for e in entries):
        findings.append(_finding("INPUT_MALFORMED", "manifest must be a list (or {entries: [...]}) of objects with "
                                 "a well-formed string id", exit_class=2, key="manifest"))
        return None, findings
    seen_ids: set[str] = set()
    for e in entries:
        if e["id"] in seen_ids:
            findings.append(_finding("INPUT_MALFORMED", f"duplicate manifest id {e['id']!r}", entry_id=e["id"],
                                     exit_class=2, key="manifest-dup"))
        seen_ids.add(e["id"])
        w = _entry_worker(e)
        if w and not WORKER_RE.match(w):
            findings.append(_finding("INPUT_MALFORMED", f"malformed worker id {w!r}", entry_id=e["id"],
                                     exit_class=2, key="manifest-worker"))
        if not w and worker_id is None:
            findings.append(_finding("INPUT_MALFORMED", "manifest entry has no worker assignment",
                                     entry_id=e["id"], exit_class=2, key="manifest-unassigned"))
    workers = sorted({_entry_worker(e) for e in entries if _entry_worker(e)})
    if worker_id is not None:
        if not WORKER_RE.match(worker_id) or worker_id not in workers:
            findings.append(_finding("INPUT_MALFORMED", f"worker {worker_id!r} has no manifest entries",
                                     worker_id=str(worker_id), exit_class=2))
            return None, findings
        workers = [worker_id]
        scoped = [e for e in entries if _entry_worker(e) == worker_id]
    else:
        scoped = entries

    metas: dict[str, dict] = {}
    texts: dict[str, Path] = {}
    ident = current_parser_identity()
    for e in scoped:
        eid = e["id"]
        stem = _id_stem(eid)
        tp = Path(str(e.get("text_path") or Path("text") / f"{stem}.txt"))
        tp = tp if tp.is_absolute() else run_dir / tp
        if not _under(run_dir, tp):
            findings.append(_finding("INPUT_MALFORMED", "text_path escapes the run directory", entry_id=eid,
                                     exit_class=2, key="text_path"))
            continue
        if tp.exists():
            texts[eid] = tp
            digests[rel(tp)] = _sha_file(tp)
        mp = Path(str(e.get("meta_path") or Path("meta") / f"{stem}.json"))
        mp = mp if mp.is_absolute() else run_dir / mp
        if not _under(run_dir, mp):
            findings.append(_finding("INPUT_MALFORMED", "meta_path escapes the run directory", entry_id=eid,
                                     exit_class=2, key="meta_path"))
            continue
        if not mp.exists() and str(e.get("url", "")).startswith("inline:") and tp.exists():
            metas[eid] = _synth_inline_meta(eid, str(e["url"]), tp.read_bytes())
            continue
        meta = load_json(mp, "SIDECAR_MISSING", required=True, entry_id=eid)
        if meta is None:
            continue
        errs, id_errs = sidecar_schema_errors(meta, eid, expect_current_parser=ident)
        if errs:
            findings.append(_finding("SIDECAR_SCHEMA", "; ".join(errs), entry_id=eid, exit_class=2))
            continue
        if id_errs:
            findings.append(_finding("PARSER_IDENTITY_MISMATCH", "; ".join(id_errs), entry_id=eid, exit_class=2,
                                     recorded=meta.get("parser_sha256"), current=(ident or ("", ""))[1]))
            continue
        want = e.get("raw_sha256")
        if want is not None and want != meta["raw_sha256"]:
            findings.append(_finding("META_HASH_MISMATCH", "manifest raw_sha256 differs from sidecar raw_sha256",
                                     entry_id=eid, exit_class=2, manifest=want, sidecar=meta["raw_sha256"]))
        if meta.get("text_sha256") is not None and tp.exists() and meta["text_sha256"] != digests.get(rel(tp)):
            findings.append(_finding("META_HASH_MISMATCH", "extracted text differs from the sidecar text_sha256",
                                     entry_id=eid, exit_class=2))
        raw_path = e.get("raw_path") or meta.get("raw_path")
        needs_raw = bool(policy["require_raw_binding_for_full"]) and _assigned_depth(e) == "FULL"
        if raw_path is not None and not _nonempty(raw_path):
            findings.append(_finding("INPUT_MALFORMED", "raw_path must be a non-empty string", entry_id=eid,
                                     exit_class=2, key="raw_path"))
        elif raw_path:
            rp = Path(raw_path) if Path(raw_path).is_absolute() else run_dir / raw_path
            try:
                data = rp.read_bytes()
                digests[rel(rp)] = _sha_bytes(data)
                if _sha_bytes(data) != meta["raw_sha256"] or len(data) != meta["raw_bytes"]:
                    findings.append(_finding("META_HASH_MISMATCH", "retained raw artifact differs from the sidecar "
                                             "raw_sha256/raw_bytes", entry_id=eid, exit_class=2,
                                             raw=_sha_bytes(data), sidecar=meta["raw_sha256"]))
            except OSError as exc:
                findings.append(_finding("RAW_UNREADABLE", f"retained raw artifact unreadable: {exc}",
                                         entry_id=eid, exit_class=2))
        elif needs_raw:
            findings.append(_finding("RAW_UNREADABLE", "FULL entry declares no retained raw artifact; the raw -> "
                                     "extraction -> sidecar binding cannot be checked", entry_id=eid, exit_class=2))
        metas[eid] = meta

    # Inventory (strict JSON-compatible document; no YAML dependency)
    inv_candidates, inv_path = resolve_inventory(run_dir, inventory_path)
    capabilities: dict = {}
    if inv_path is None:
        findings.append(_finding("INVENTORY_MISSING", f"stack capabilities inventory not found ({inv_candidates[0]})",
                                 exit_class=2))
    else:
        try:
            inv_key = "inventory" if inv_path.name == INVENTORY_SNAPSHOT_NAME else rel(inv_path)
            digests[inv_key] = _sha_file(inv_path)
            capabilities = formats.load_capabilities(inv_path)
            errs = validate_capabilities_doc(capabilities)
            if errs:
                raise ValueError("; ".join(errs))
            if verify_capability_hashes:
                findings += capability_findings(capabilities["capabilities"], strict=strict_capability_hashes,
                                                repo_roots=repo_roots)
        except (formats.FormatError, OSError, ValueError, UnicodeError) as exc:
            findings.append(_finding("INVENTORY_MALFORMED", f"{inv_path}: {exc}", exit_class=2))
            capabilities = {}

    dispatch: dict[str, dict] = {}
    reads: dict[str, list[dict]] = {}
    outputs: dict[str, dict] = {}
    reports: dict[str, str] = {}
    for w in workers:
        rec = load_json(run_dir / "receipts" / f"{w}_dispatch.json", "DISPATCH_MISSING", required=True, worker=w)
        if isinstance(rec, dict):
            dispatch[w] = rec
        elif rec is not None:
            findings.append(_finding("INPUT_MALFORMED", "dispatch receipt must be an object", worker_id=w,
                                     exit_class=2))
        rp = run_dir / "receipts" / f"reads_{w}.jsonl"
        rows, chain_errs = load_read_receipts(rp)
        if rp.exists():
            digests[rel(rp)] = _sha_file(rp)
        if chain_errs:
            findings.append(_finding("READ_RECEIPT_FORGED", f"read receipt chain invalid: {chain_errs[0]}",
                                     worker_id=w, key="chain", errors=chain_errs[:5]))
        reads[w] = rows
        out = load_json(run_dir / "stage2" / f"{w}.json", "OUTPUT_MISSING", required=True, worker=w)
        if out is not None:
            if not isinstance(out, dict) or not isinstance(out.get("entries"), list) or not all(
                    isinstance(x, dict) and isinstance(x.get("id"), str) for x in out["entries"]):
                findings.append(_finding("INPUT_MALFORMED", "stage2 output must be {entries: [{id, ...}]}",
                                         worker_id=w, exit_class=2))
            elif any(out.get(k) not in (None, w) for k in ("worker_id", "dive", "worker")):
                findings.append(_finding("DISPATCH_IDENTITY_MISMATCH", f"output declares a worker other than {w!r}",
                                         worker_id=w, key="output"))
            else:
                outputs[w] = out
        mdp = run_dir / "stage2" / f"{w}.md"
        if mdp.exists():
            digests[rel(mdp)] = _sha_file(mdp)
            reports[w] = mdp.read_text(encoding="utf-8", errors="replace")
        else:
            findings.append(_finding("OUTPUT_MISSING", f"missing worker report {rel(mdp)}", worker_id=w,
                                     exit_class=2))

    exp = load_json(run_dir / "expansion_decisions.json", "INPUT_MALFORMED", required=False, default=[])
    exp = exp.get("decisions", []) if isinstance(exp, dict) else exp
    if not isinstance(exp, list) or not all(isinstance(d, dict) for d in exp):
        findings.append(_finding("INPUT_MALFORMED", "expansion_decisions must be a list of objects", exit_class=2))
        exp = []
    run_decisions = list(exp)
    exp = run_decisions + [d for out in outputs.values() for d in _dicts(out.get("expansion_decisions"))]
    waivers = load_json(run_dir / "waivers.json", "INPUT_MALFORMED", required=False, default=[])
    waivers = waivers.get("waivers", []) if isinstance(waivers, dict) else waivers
    if not isinstance(waivers, list):
        findings.append(_finding("INPUT_MALFORMED", "waivers must be a list", exit_class=2))
        waivers = []
    session = load_json(run_dir / "session.json", "INPUT_MALFORMED", required=False, default={})
    if not isinstance(session, dict):
        findings.append(_finding("INPUT_MALFORMED", "session.json must be an object", exit_class=2))
        session = {}
    for key in ("stage2b_max_waves", "current_wave", "wave"):
        if key in session and not (_is_int(session[key]) and session[key] >= 0):
            findings.append(_finding("INPUT_MALFORMED", f"session.{key} must be a non-negative integer",
                                     exit_class=2, key=key))
            session = {k: v for k, v in session.items() if k != key}

    prior: dict[str, dict] = {}
    if prior_index_path:
        try:
            pi = Path(prior_index_path)
            digests[rel(pi)] = _sha_file(pi)
            rows = formats.load_index_entries(pi)[0]
            prior = {str(r.get("id")): r for r in rows if isinstance(r, dict)}
        except (formats.FormatError, OSError, ValueError, UnicodeError, TypeError) as exc:
            findings.append(_finding("INPUT_MALFORMED", f"prior index unreadable: {exc}", exit_class=2))

    inputs = Stage2Inputs(run_dir, entries, metas, texts, capabilities, dispatch, reads, outputs, reports, exp,
                          [w for w in waivers], session, prior, digests, str(inv_path or ""),
                          str(prior_index_path or ""), run_decisions)
    return inputs, findings


# ----------------------------------------------------------------------------- worker contract (tier policy)

def resolve_tier(model: Any, declared_tier: Any, policy: dict) -> tuple[str | None, str]:
    """Vendor-neutral tier of a model from policy data. Returns (tier|None, source)."""
    m = str(model or "").strip().lower()
    if not m:
        return None, "empty"
    for tok in policy["rejected_model_tokens"]:
        if re.search(rf"(?<![a-z0-9]){re.escape(tok.lower())}(?![a-z0-9])", m):
            return "cheap", "rejected_token"
    mapping = {str(k).lower(): v for k, v in policy["model_to_tier"].items()}
    if m in mapping:
        return mapping[m], "map"
    for pat in policy["model_tier_patterns"]:
        if re.search(pat["pattern"], m, re.I):
            return pat["tier"], "pattern"
    if policy["unmapped_model"] == "declared" and _nonempty(declared_tier):
        return str(declared_tier).strip().lower(), "declared"
    return None, "unmapped"


def _models_match(requested: str, resolved: str, policy: dict) -> bool:
    a, b = requested.strip().lower(), resolved.strip().lower()
    if not a or not b:
        return False
    if a == b or a.startswith(b) or b.startswith(a):
        return True
    allowed = {str(x).strip().lower() for x in policy["authorized_fallbacks"].get(requested, [])}
    allowed |= {str(x).strip().lower() for x in policy["authorized_fallbacks"].get(a, [])}
    return b in allowed


def _tier_effort_findings(policy: dict, *, label: str, model: Any, declared_tier: Any, effort: Any, worker: str,
                          bounded: bool) -> tuple[list[Finding], str | None]:
    out: list[Finding] = []
    tier, source = resolve_tier(model, declared_tier, policy)
    rank = policy["tier_rank"]
    if tier is None:
        out.append(_finding("MODEL_DISALLOWED", f"{label} model {model!r} maps to no allowed tier (policy "
                            f"unmapped_model={policy['unmapped_model']})", worker_id=worker, key=label,
                            model=model))
    elif tier in policy["rejected_tiers"] or tier not in policy["allowed_tiers"]:
        out.append(_finding("MODEL_DISALLOWED", f"{label} model {model!r} is tier {tier!r}; depth work needs "
                            f"{policy['allowed_tiers']}", worker_id=worker, key=label, model=model, tier=tier))
    if (tier is not None and source in ("map", "pattern") and _nonempty(declared_tier)
            and str(declared_tier).strip().lower() != tier):
        out.append(_finding("MODEL_DISALLOWED", f"{label} declared tier {declared_tier!r} contradicts policy tier "
                            f"{tier!r} of {model!r}", worker_id=worker, key=f"{label}-tier"))
    eff = str(effort or "").strip().lower()
    if eff not in policy["allowed_efforts"]:
        out.append(_finding("EFFORT_DISALLOWED", f"{label} effort {effort!r} not allowed", worker_id=worker, key=label))
    else:
        need = (policy["min_effort_bounded_single_source"] if bounded
                else policy["min_effort_technical_or_multi_source"])
        erank = policy["effort_rank"]
        if eff in erank and need in erank and erank[eff] < erank[need]:
            out.append(_finding("EFFORT_DISALLOWED", f"{'bounded' if bounded else 'technical/multi-source'} dives "
                                f"require effort>={need}", worker_id=worker, key=label))
    _ = rank
    return out, tier


def check_worker_contract(dispatch_record: Any, manifest: Any, *, phase: str = "post", run_dir=None,
                          metas: dict | None = None, policy: dict | None = None,
                          expected_worker: str | None = None) -> list[Finding]:
    """Pre-launch (phase='pre') and post-launch (phase='post') worker contract."""
    policy = _pol(policy)
    if isinstance(manifest, dict):
        manifest = manifest.get("entries", [])
    out: list[Finding] = []
    if not isinstance(dispatch_record, dict):
        return [_finding("INPUT_MALFORMED", "dispatch receipt must be an object", exit_class=2)]
    if not isinstance(manifest, list) or not all(isinstance(e, dict) and isinstance(e.get("id"), str)
                                                  for e in manifest):
        return [_finding("INPUT_MALFORMED", "manifest must be a list of objects with ids", exit_class=2)]
    w = str(dispatch_record.get("worker_id") or dispatch_record.get("worker") or "")
    if not WORKER_RE.match(w) or (expected_worker is not None and w != expected_worker):
        return [_finding("DISPATCH_IDENTITY_MISMATCH", f"dispatch worker {w!r} != expected {expected_worker!r}",
                         worker_id=str(expected_worker or w), exit_class=2, key="worker")]
    if dispatch_record.get("policy_version") not in (None, POLICY_VERSION):
        out.append(_finding("DISPATCH_IDENTITY_MISMATCH", f"dispatch policy_version "
                            f"{dispatch_record.get('policy_version')!r} != {POLICY_VERSION}", worker_id=w,
                            key="policy"))
    metas = metas or {}
    assigned = [e for e in manifest if _entry_worker(e) == w]
    if not assigned:
        return out + [_finding("INPUT_MALFORMED", f"worker {w!r} has no manifest entries", worker_id=w,
                               exit_class=2)]
    ids = dispatch_record.get("assigned_ids")
    manifest_ids = [e["id"] for e in assigned]
    if not isinstance(ids, list) or not ids or not all(isinstance(i, str) for i in ids):
        out.append(_finding("BATCH_ASSIGNMENT_MISMATCH", "dispatch assigned_ids must be a non-empty list of ids",
                            worker_id=w, key="shape"))
    else:
        dups = sorted({i for i in ids if ids.count(i) > 1})
        extra, missing = sorted(set(ids) - set(manifest_ids)), sorted(set(manifest_ids) - set(ids))
        if dups or extra or missing:
            out.append(_finding("BATCH_ASSIGNMENT_MISMATCH", "dispatch assigned_ids differ from the manifest worker "
                                f"assignment (duplicate={dups[:5]} extra={extra[:5]} missing={missing[:5]})",
                                worker_id=w, key="ids", duplicate=dups, extra=extra, missing=missing))
    counts_reread = policy["reread_required_counts_as_full"]
    full = [e for e in assigned if _assigned_depth(e) == "FULL" or (counts_reread and e.get("reread_required"))]
    light = [e for e in assigned if e not in full and _assigned_depth(e) == "LIGHT"]
    papers = [e for e in full if _category(e, metas.get(e["id"])) == "paper"]
    bounded = (str(dispatch_record.get("task_kind", "technical")).lower() in policy["bounded_task_kinds"]
               and len(papers) <= 1)

    ff, req_tier = _tier_effort_findings(policy, label="requested", model=dispatch_record.get("requested_model"),
                                         declared_tier=dispatch_record.get("requested_tier"),
                                         effort=dispatch_record.get("requested_effort"), worker=w, bounded=bounded)
    out += ff
    provider = str(dispatch_record.get("provider") or "").lower()
    mt = dispatch_record.get("max_turns")
    need_turns = provider in policy["max_turns_providers"] or (req_tier in policy["max_turns_tiers"]
                                                               and mt is not None)
    if need_turns and (not _is_int(mt) or mt < policy["min_max_turns"]):
        out.append(_finding("MAX_TURNS_TOO_LOW", f"workers need max_turns>={policy['min_max_turns']} (got {mt!r})",
                            worker_id=w))
    if len(papers) > policy["max_full_papers"]:
        out.append(_finding("BATCH_OVERFULL_PAPERS", f"{len(papers)} full papers > {policy['max_full_papers']}",
                            worker_id=w))
    if len(full) > policy["max_full_source_units"]:
        out.append(_finding("BATCH_OVERFULL_UNITS", f"{len(full)} full source units > "
                            f"{policy['max_full_source_units']}", worker_id=w))
    if len(light) > policy["max_light_reencounters"]:
        out.append(_finding("BATCH_OVERFULL_LIGHT", f"{len(light)} light re-encounters > "
                            f"{policy['max_light_reencounters']}", worker_id=w))
    if phase != "post":
        return out

    rc = dispatch_record.get("exit_code")
    if not _is_int(rc):
        out.append(_finding("WORKER_INCOMPLETE", "coordinator receipt has no integer exit_code", worker_id=w,
                            exit_class=3))
    elif rc != 0:
        out.append(_finding("WORKER_NONZERO_EXIT", f"worker exited rc={rc}", worker_id=w, exit_class=3))
    started, finished = _parse_time(dispatch_record.get("started_at")), _parse_time(dispatch_record.get("finished_at"))
    if finished is None:
        out.append(_finding("WORKER_INCOMPLETE", "coordinator receipt has no valid finished_at", worker_id=w,
                            exit_class=3, key="finished_at"))
    elif started is not None and finished < started:
        out.append(_finding("WORKER_INCOMPLETE", "finished_at precedes started_at", worker_id=w, exit_class=3,
                            key="time_order"))
    rm, reff = dispatch_record.get("resolved_model"), dispatch_record.get("resolved_effort")
    if not _nonempty(rm) or not _nonempty(reff):
        out.append(_finding("PROVIDER_METADATA_MISSING", "resolved model/effort absent from execution receipt",
                            worker_id=w, exit_class=3))
    else:
        requested_model = str(dispatch_record.get("requested_model") or "")
        declared = dispatch_record.get("resolved_tier")
        if declared is None and _models_match(requested_model, rm, policy):
            declared = dispatch_record.get("requested_tier")
        ff, res_tier = _tier_effort_findings(policy, label="resolved", model=rm, declared_tier=declared,
                                             effort=reff, worker=w, bounded=bounded)
        out += ff
        if not _models_match(requested_model, rm, policy):
            out.append(_finding("MODEL_DISALLOWED", f"resolved model {rm!r} differs from requested "
                                f"{requested_model!r} without an authorized fallback", worker_id=w,
                                key="resolved-vs-requested"))
        rank = policy["tier_rank"]
        if req_tier in rank and res_tier in rank and rank[res_tier] < rank[req_tier]:
            out.append(_finding("MODEL_DISALLOWED", f"resolved tier {res_tier!r} is below requested {req_tier!r}",
                                worker_id=w, key="tier-downgrade"))
        erank = policy["effort_rank"]
        qe, se = str(dispatch_record.get("requested_effort") or "").lower(), str(reff).lower()
        if qe in erank and se in erank and erank[se] < erank[qe]:
            out.append(_finding("EFFORT_DISALLOWED", f"resolved effort {reff!r} is below requested {qe!r}",
                                worker_id=w, key="effort-downgrade"))
    stop = str(dispatch_record.get("stop_reason") or "").lower()
    if stop in policy["rejected_stop_reasons"]:
        out.append(_finding("WORKER_BUDGET_EXHAUSTED", f"worker stopped with {stop}", worker_id=w, exit_class=3))
    if run_dir is not None:
        for suffix, key in ((".json", "output_json_sha256"), (".md", "output_md_sha256")):
            p = Path(run_dir) / "stage2" / f"{w}{suffix}"
            want = dispatch_record.get(key)
            if not p.exists():
                out.append(_finding("OUTPUT_MISSING", f"missing worker output {p.name}", worker_id=w,
                                    exit_class=3, key=suffix))
            elif not (isinstance(want, str) and HEX64.match(want)) or _sha_file(p) != want:
                out.append(_finding("OUTPUT_DIGEST_MISMATCH", f"{p.name} digest differs from execution receipt",
                                    worker_id=w, exit_class=3, key=suffix, recorded=want))
    return out


def reconcile_outputs(worker: str, manifest: list[dict], output: dict) -> list[Finding]:
    """Output entries must be unique, assigned to this worker and complete; notes must be assigned ids."""
    out: list[Finding] = []
    assigned = [e["id"] for e in manifest if _entry_worker(e) == worker]
    seen: set[str] = set()
    for e in output.get("entries", []):
        eid = e["id"]
        if eid in seen:
            out.append(_finding("OUTPUT_ENTRY_DUPLICATE", "duplicate entry id in worker output", entry_id=eid,
                                worker_id=worker, exit_class=2))
        seen.add(eid)
        if eid not in assigned:
            out.append(_finding("OUTPUT_ENTRY_UNEXPECTED", "worker output carries an entry not assigned to it",
                                entry_id=eid, worker_id=worker))
    for n in _as_list(output.get("reencounter_notes")):
        if not isinstance(n, dict) or n.get("id") not in assigned:
            out.append(_finding("OUTPUT_ENTRY_UNEXPECTED", "reencounter_notes row is not an assigned id",
                                worker_id=worker, key=f"note:{n.get('id') if isinstance(n, dict) else '?'}"))
    return out


# ----------------------------------------------------------------------------- re-encounters

def _prior_facts(entry: dict, prior: dict | None) -> dict:
    prior = prior or {}
    anchors = _dicts(prior.get("claim_anchors"))
    arts = [a["source_artifact"] for a in anchors if isinstance(a.get("source_artifact"), dict)]
    pv = _arxiv_version(entry.get("prior_arxiv_version"))
    if pv is None:
        pv = _url_arxiv(prior.get("url", ""))[1]
    if pv is None:
        for art in arts:
            pv = _url_arxiv(art.get("effective_url", ""))[1] or pv
    count = entry.get("prior_anchor_count")
    if not _is_int(count):
        count = len({_norm(a.get("quote")) for a in anchors if a.get("quote")} | {
            a.get("quote_sha256") for a in anchors if not a.get("quote") and a.get("quote_sha256")})
    raw_bytes = entry.get("prior_raw_bytes")
    if not _is_int(raw_bytes):
        raw_bytes = max([_int_or(a.get("byte_length")) for a in arts] or [0])
    return {"prior_version": pv, "prior_anchor_count": count, "prior_raw_bytes": raw_bytes,
            "prior_read_depth": str(entry.get("prior_read_depth") or prior.get("read_depth") or "").upper(),
            "prior_receipt": entry.get("prior_read_receipt_sha256") or prior.get("stage2_quality_sha256"),
            "prior_source_sha256": entry.get("prior_source_sha256") or next(
                (a.get("raw_sha256") for a in arts if a.get("raw_sha256")), None),
            "prior_skipped": bool(re.search(r"did not read|skipped|not re-read|abstract only",
                                            " ".join(_texts(prior.get("notes"))), re.I))}


_NOT_REREAD = re.compile(r"not\s+re-?read|no\s+re-?read|without\s+re-?reading|already\s+integrated|light\s+(?:skip|note)",
                         re.I)


def _is_arxiv(entry: dict, meta: dict | None) -> bool:
    return bool((meta or {}).get("arxiv_base") or entry.get("arxiv_base") or _url_arxiv(entry.get("url", ""))[0])


def check_reencounters(current_manifest, prior_index, retained_meta, worker_outputs, *, reads=None,
                       texts=None) -> tuple[list[Finding], set[str]]:
    """Returns (findings, ids whose re-encounter requires a mandatory FULL reread)."""
    if isinstance(current_manifest, dict):
        current_manifest = current_manifest.get("entries", [])
    out: list[Finding] = []
    mandatory: set[str] = set()
    prior_index = prior_index or {}
    entries_by = {str(e.get("id")): (w, e) for w, o in (worker_outputs or {}).items() for e in _dicts(o.get("entries"))}
    notes_by = {str(n.get("id")): (w, n) for w, o in (worker_outputs or {}).items()
                for n in _dicts(o.get("reencounter_notes"))}
    for entry in current_manifest:
        eid = str(entry.get("id"))
        if eid not in (retained_meta or {}):
            continue  # out of scope for this run/worker, or sidecar failure already reported
        meta = retained_meta[eid]
        arxiv = _is_arxiv(entry, meta)
        res = meta.get("version_resolution") or entry.get("version_resolution")
        wo = entries_by.get(eid, (None, {}))[1]
        cur_v = _arxiv_version(meta.get("arxiv_version") if meta.get("arxiv_version") is not None
                               else entry.get("arxiv_version"))
        if arxiv and (res == "unresolved" or (cur_v is None and (entry.get("reencounter") or entry.get("prior_id")))):
            out.append(_finding("VERSION_UNRESOLVED", "arXiv version unresolved; cannot assume v1", entry_id=eid,
                                exit_class=2, no_claim_promotion=not wo.get("claim_anchors")
                                and wo.get("verification") != "dive-verified"))
        if not (entry.get("reencounter") or entry.get("prior_id")):
            continue
        facts = _prior_facts(entry, prior_index.get(str(entry.get("prior_id") or eid)))
        reasons: list[str] = []
        if arxiv:
            if facts["prior_version"] is None:
                out.append(_finding("PRIOR_VERSION_UNKNOWN", "prior arXiv version unknown; resolve before closure",
                                    entry_id=eid, exit_class=2))
            elif cur_v is not None and cur_v < facts["prior_version"]:
                out.append(_finding("VERSION_DOWNGRADE", f"current v{cur_v} < prior v{facts['prior_version']}",
                                    entry_id=eid))
            elif cur_v is not None and cur_v > facts["prior_version"]:
                reasons.append(f"version v{facts['prior_version']}->v{cur_v}")
        if facts["prior_anchor_count"] <= 2 and facts["prior_raw_bytes"] > 100_000:
            reasons.append(f"shallow prior ({facts['prior_anchor_count']} anchors on {facts['prior_raw_bytes']} B)")
        if facts["prior_read_depth"] == "FULL" and (not facts["prior_receipt"] or facts["prior_skipped"]):
            reasons.append("prior FULL lacks a valid quality/read receipt")
        cur_sha = meta.get("raw_sha256")
        if (facts["prior_source_sha256"] and cur_sha and facts["prior_source_sha256"] != cur_sha
                and not reasons and entry.get("reread_required") is not False):
            reasons.append("source digest changed since prior read")
        w_note = notes_by.get(eid)
        note_body = ""
        if w_note:
            note_body = next((str(w_note[1][k]) for k in ("note", "text", "reason") if _nonempty(w_note[1].get(k))), "")
        if not w_note or not note_body.strip():
            out.append(_finding("REENCOUNTER_NOTE_MISSING", "re-encounter has no non-empty reencounter_notes row",
                                entry_id=eid))
        if not reasons:
            continue
        mandatory.add(eid)
        w, wo = entries_by.get(eid, (w_note[0] if w_note else "", {}))
        note_text = " ".join(_texts(w_note[1] if w_note else {})) + " " + " ".join(_texts(wo.get("notes")))
        problems: list[str] = []
        if str(wo.get("read_depth", "")).upper() != "FULL":
            problems.append("entry not re-read at FULL depth")
        if _NOT_REREAD.search(note_text):
            problems.append("note admits light skip / not re-read")
        if w_note and w_note[1].get("reread_required") is False:
            problems.append("note records reread_required=false")
        tp = (texts or {}).get(eid)
        if str(wo.get("read_depth", "")).upper() == "FULL":
            if tp is None:
                problems.append("no source text to cover")
            else:
                cov, _ = receipt_coverage((reads or {}).get(w), eid, tp, worker_id=w)
                if cov < 1.0:
                    problems.append(f"read receipt covers {cov:.1%}")
        if problems:
            out.append(_finding("REREAD_MANDATORY_SKIPPED", "; ".join(problems), entry_id=eid, worker_id=w or "",
                                reasons=reasons, **facts))
    return out, mandatory


# ----------------------------------------------------------------------------- depth budget

def size_tier(content_bytes: int, policy: dict | None = None) -> int:
    a, b, c = _pol(policy)["size_tier_byte_cutoffs"]
    return 0 if content_bytes <= a else 1 if content_bytes <= b else 2 if content_bytes <= c else 3


def depth_budget(meta: dict, *, category: str, light: bool = False, policy: dict | None = None) -> dict:
    """Exact minimum-effort formulas.

    papers: t in 0..3 for <=100k/<=500k/<=1M/>1M content bytes, T=data_table_count, F=result_figure_count
      claims_min = min(16, 3 + 2t + ceil(T/5) + ceil(F/8))
      bytes_min  = 1200 + 500t + 80*min(T,30) + 60*min(F,20)
      words_min  = 180 + 75t + 12*min(T,30) + 9*min(F,20)
    non-papers: <=20k -> 2/800/120; <=100k -> 3/1200/180; larger -> 5/1800/270. LIGHT -> 0/300/45.
    """
    if light:
        return {"tier": None, "claims_min": 0, "bytes_min": 300, "words_min": 45}
    nbytes = meta["content_bytes"]
    if category == "paper":
        T, F = meta["data_table_count"], meta["result_figure_count"] or 0
        t = size_tier(nbytes, policy)
        return {"tier": t,
                "claims_min": min(16, 3 + 2 * t + math.ceil(T / 5) + math.ceil(F / 8)),
                "bytes_min": 1200 + 500 * t + 80 * min(T, 30) + 60 * min(F, 20),
                "words_min": 180 + 75 * t + 12 * min(T, 30) + 9 * min(F, 20)}
    if nbytes <= 20_000:
        return {"tier": 0, "claims_min": 2, "bytes_min": 800, "words_min": 120}
    if nbytes <= 100_000:
        return {"tier": 1, "claims_min": 3, "bytes_min": 1200, "words_min": 180}
    return {"tier": 2, "claims_min": 5, "bytes_min": 1800, "words_min": 270}


_SKIP_ADMISSION = re.compile(r"did\s+not\s+read|didn't\s+read|skipped\s+(?:the\s+)?(?:section|table|appendix|results?)|"
                             r"did\s+not\s+verify|didn't\s+verify|abstract[\s-]only|only\s+read|not\s+re-?read|"
                             r"unchecked\s+results?|did\s+not\s+check", re.I)


def _skip_admission(text: str, policy: dict) -> str:
    m = _SKIP_ADMISSION.search(text)
    if m:
        return m.group(0)
    flat = " ".join(text.lower().split())
    return next((p for p in policy["skip_admission_phrases"] if " ".join(p.lower().split()) in flat), "")


def _distinct_claims(entry: dict) -> int:
    texts = [_claim_text(c) for c in _as_list(entry.get("key_claims")) + _as_list(entry.get("additional_claims"))]
    return len({_norm(t) for t in texts if _norm(t)})


def _anchor_indices(entry: dict) -> set[int]:
    return {a["claim_index"] for a in _dicts(entry.get("claim_anchors")) if _is_int(a.get("claim_index"))}


def check_depth_budget(entry: dict, meta: dict | None, reads: list[dict] | None, report_section: str, *,
                       manifest_entry: dict | None = None, text_path: Path | None = None,
                       mandatory_reread: bool = False, worker_id: str = "", seen: set | None = None,
                       policy: dict | None = None) -> tuple[list[Finding], dict]:
    """Returns (findings, budget-with-measured-prose)."""
    policy = _pol(policy)
    m_entry = manifest_entry or {}
    eid = str(entry.get("id") or m_entry.get("id") or "")
    out: list[Finding] = []
    if meta is None:
        return [_finding("SIDECAR_MISSING", "no sidecar for depth budget", entry_id=eid, exit_class=2)], {}
    cat = _category(m_entry or entry, meta)
    light = (_assigned_depth(m_entry) == "LIGHT" and not mandatory_reread and not m_entry.get("reread_required"))
    if not light and (meta.get("content_bytes") is None or (cat == "paper" and meta.get("data_table_count") is None)):
        return [_finding("TABLE_COUNT_UNKNOWN", "content bytes / table count unknown; never zero-filled",
                         entry_id=eid, exit_class=2)], {}
    budget = depth_budget(meta, category=cat, light=light, policy=policy)
    pb, pw = prose_stats(report_section, seen)
    budget.update(prose_bytes=pb, prose_words=pw, entry_id=eid, light=light)
    if pb < budget["bytes_min"]:
        out.append(_finding("DEPTH_BYTES_BELOW_MIN", f"prose {pb} B < {budget['bytes_min']} B", entry_id=eid,
                            worker_id=worker_id, **{k: budget[k] for k in ("bytes_min", "tier")}))
    if pw < budget["words_min"]:
        out.append(_finding("DEPTH_WORDS_BELOW_MIN", f"prose {pw} words < {budget['words_min']}", entry_id=eid,
                            worker_id=worker_id, words_min=budget["words_min"]))
    if light:
        return out, budget

    depth = str(entry.get("read_depth") or "").upper()
    coverage = 0.0
    if text_path is not None:
        coverage, rf = receipt_coverage(reads, eid, text_path, worker_id=worker_id)
        out.extend(rf)
    budget["coverage"] = coverage
    n_claims = _distinct_claims(entry)
    if n_claims < budget["claims_min"]:
        out.append(_finding("DEPTH_CLAIMS_BELOW_MIN", f"{n_claims} distinct claims < C_min {budget['claims_min']}",
                            entry_id=eid, worker_id=worker_id, tier=budget["tier"], coverage_complete=coverage >= 1.0,
                            category=cat))
    note_text = " ".join(_texts(entry.get("notes"))) + "\n" + (report_section or "")
    if depth == "FULL":
        if meta.get("is_abstract_or_error_wrapper"):
            out.append(_finding("FALSE_FULL_WRAPPER", f"FULL on wrapper source ({meta.get('wrapper_reason')})",
                                entry_id=eid, worker_id=worker_id))
        if meta.get("parse_complete") is not True:
            out.append(_finding("PARSE_INCOMPLETE", "FULL requires a sidecar with parse_complete true",
                                entry_id=eid, worker_id=worker_id, exit_class=2))
        admitted = _skip_admission(note_text, policy)
        if admitted:
            out.append(_finding("FALSE_FULL_SKIPPED", f"FULL but report admits {admitted!r}", entry_id=eid,
                                worker_id=worker_id))
        if coverage < policy["require_full_read_coverage"]:
            out.append(_finding("FALSE_FULL_UNREAD", f"FULL but read receipt covers {coverage:.1%}", entry_id=eid,
                                worker_id=worker_id))
    elif depth == "PARTIAL":
        out.append(_finding("PARTIAL_ASSIGNED_FULL", "assigned full unit closed as PARTIAL", entry_id=eid,
                            worker_id=worker_id, severity="WARN"))
    else:
        out.append(_finding("READ_DEPTH_DIGEST", f"read_depth {depth or 'missing'} cannot close an assigned dive",
                            entry_id=eid, worker_id=worker_id))

    authors = [str(a).strip() for a in _as_list(entry.get("authors")) if str(a).strip()]
    if (meta.get("article") or {}).get("authors") and (not authors or [a.lower() for a in authors] == ["unknown"]):
        out.append(_finding("AUTHORS_PLACEHOLDER", "authors missing/Unknown while sidecar lists authors",
                            entry_id=eid, worker_id=worker_id))

    anchors = _dicts(entry.get("claim_anchors"))
    anchor_pol = policy["anchors"]
    if budget["tier"] is not None and budget["tier"] >= anchor_pol["abstract_only_min_tier"] and cat == "paper" and anchors:
        total = meta.get("extracted_text_bytes") or meta.get("content_bytes") or 0
        offs = [a.get("char_offset", a.get("byte_offset")) for a in anchors]
        head = anchor_pol["abstract_only_head_fraction"]
        if all(_is_int(o) for o in offs) and total and all(o < head * total for o in offs):
            out.append(_finding("ABSTRACT_ONLY_ANCHORS", f"all anchors land in the first {head:.0%} of a tier>="
                                f"{anchor_pol['abstract_only_min_tier']} paper",
                                entry_id=eid, worker_id=worker_id))
        elif all(re.search(r"abstract", str(a.get("locator", "")), re.I) for a in anchors):
            out.append(_finding("ABSTRACT_ONLY_ANCHORS", "all anchors cite the abstract on a tier>=2 paper",
                                entry_id=eid, worker_id=worker_id))

    reviews = _dicts(entry.get("claim_reviews"))
    anchored = _anchor_indices(entry)
    if entry.get("verification") == "dive-verified":
        custody_bad = []
        if not meta.get("raw_sha256") or meta.get("synthesized_inline"):
            custody_bad.append("synthesized or hashless custody")
        if m_entry.get("anchored") is False or str(entry.get("custody", "")).lower() in ("unanchored", "synthesized"):
            custody_bad.append("explicitly unanchored custody")
        if meta.get("source_kind") == "pdf" and (anchor_pol["pdf_custody"] == "unanchored" or not (
                m_entry.get("anchored") is True or meta.get("pdf_anchored") is True)):
            custody_bad.append("PDF source without anchored extraction custody")
        if depth == "DIGEST" or str(m_entry.get("read_depth", "")).upper() == "DIGEST":
            custody_bad.append("DIGEST read depth")
        if custody_bad:
            out.append(_finding("UNVERIFIED_PROMOTION", "cannot be dive-verified: " + "; ".join(custody_bad),
                                entry_id=eid, worker_id=worker_id))
        # Every promoted claim (all key_claims not reviewed away) needs an anchor, even without original_key_claims.
        reviewed_status = {r["claim_index"]: r.get("status") for r in reviews if _is_int(r.get("claim_index"))}
        n_key = len(_as_list(entry.get("key_claims")))
        for i in range(n_key):
            if reviewed_status.get(i) in ("OVERTURNED", "NOT-FOUND"):
                continue
            if i not in anchored:
                out.append(_finding("ANCHOR_MISSING", "promoted claim lacks an anchor", entry_id=eid,
                                    worker_id=worker_id, key=str(i)))
        for i in sorted(anchored):
            if i >= n_key:
                out.append(_finding("ANCHOR_MISSING", f"anchor claim_index {i} is outside key_claims", entry_id=eid,
                                    worker_id=worker_id, key=f"range:{i}"))
        for rv in reviews:
            if rv.get("status") in AFFIRMATIVE_STATUSES and rv.get("claim_index") not in anchored:
                out.append(_finding("ANCHOR_MISSING", "affirmative claim lacks an anchor", entry_id=eid,
                                    worker_id=worker_id, key=f"review:{rv.get('claim_index')}"))
    for a in anchors:
        q, qh = a.get("quote"), a.get("quote_sha256")
        if isinstance(q, str) and q and isinstance(qh, str):
            try:
                ok = canonical.quote_sha256(q) == qh
            except Exception:  # noqa: BLE001 - malformed quote is a binding failure
                ok = False
            if not ok:
                out.append(_finding("ANCHOR_UNVERIFIED", "anchor quote does not match its quote_sha256",
                                    entry_id=eid, worker_id=worker_id, key=f"qhash:{a.get('claim_index')}"))

    originals = m_entry.get("original_key_claims")
    if originals is not None and not isinstance(originals, list):
        out.append(_finding("INPUT_MALFORMED", "original_key_claims must be a list", entry_id=eid, exit_class=2,
                            key="original_key_claims"))
    else:
        n_review = max(len(originals or []), len(_as_list(entry.get("key_claims"))) if originals else 0)
        reviewed = {r["claim_index"] for r in reviews if _is_int(r.get("claim_index"))
                    and r.get("status") in CLAIM_REVIEW_STATUSES}
        missing = [i for i in range(n_review) if i not in reviewed]
        if missing:
            out.append(_finding("CLAIM_REVIEW_MISSING", f"key_claims {missing} lack a recognized review row",
                                entry_id=eid, worker_id=worker_id))

    if (meta.get("data_table_count") or 0) > 0:
        reviewed_t = {str(r.get("table_id")) for r in _dicts(entry.get("table_reviews"))
                      if r.get("conclusion") or r.get("excluded_scope") or r.get("finding")}
        for t in meta.get("tables", []):
            if t.get("has_numeric_metrics") and str(t.get("id")) not in reviewed_t:
                out.append(_finding("TABLE_REVIEW_MISSING", f"quantitative table {t.get('id')} not reviewed",
                                    entry_id=eid, worker_id=worker_id, key=str(t.get("id"))))
    if (meta.get("result_figure_count") or 0) > 0:
        reviewed_f = {str(r.get("figure_id")) for r in _dicts(entry.get("figure_reviews"))
                      if r.get("conclusion") or r.get("excluded_scope") or r.get("finding")}
        for f in meta.get("figures", []):
            if f.get("is_result_figure") and str(f.get("id")) not in reviewed_f:
                out.append(_finding("FIGURE_REVIEW_MISSING", f"result figure {f.get('id')} not reviewed",
                                    entry_id=eid, worker_id=worker_id, key=str(f.get("id"))))
    return out, budget


def check_worker_report_totals(worker_id: str, report_md: str, budgets: list[dict]) -> list[Finding]:
    need_b = sum(b.get("bytes_min", 0) for b in budgets)
    need_w = sum(b.get("words_min", 0) for b in budgets)
    got_b, got_w = prose_stats(report_md)
    if got_b < need_b or got_w < need_w:
        return [_finding("REPORT_TOTAL_BELOW_SUM", f"report prose {got_b} B/{got_w} w < summed minima "
                         f"{need_b} B/{need_w} w", worker_id=worker_id, need_bytes=need_b, need_words=need_w)]
    return []


# ----------------------------------------------------------------------------- negative claims

_NEG = r"(?:\bno\b|\bnot\b|\bwithout\b|\black(?:s|ing)?\b|\bmissing\b|\bnone\b|\babsent\b|\bunavailable\b|n/a|\bnever\b)"
_GAP = r"[^.;\n]{0,40}?"
_NEG_ARTIFACT = r"(?:\bno\b|\bwithout\b|\black(?:s|ing)?\b|\bmissing\b|\babsent\b|\bunavailable\b|\bunreleased\b|\bnever\b)"
_ARTIFACT_AFTER = (r"\s+(?:is|are|was|were|has|have)\s+(?:not|never)\s+(?:yet\s+)?(?:been\s+)?"
                   r"(?:released|available|public|provided|open-?sourced)")
_SUBJECTS = {
    "artifact": r"\b(?:code|repo(?:sitory|sitories|s)?|weights|checkpoints?|implementation)\b",
    "license": r"\blicen[cs]e[sd]?\b",
    "capability": r"\b(?:non-text|multi-?modal|vision|image|audio|speech|voice|stt|tts|asr|layer[- ]split|tensor[- ]split)\b",
    "metric": r"\b(?:(?:gpu|g4)[- ]?hours?|latency|throughput|tok(?:ens)?/s|memory|vram|hardware|benchmarks?|numbers|"
              r"measurements?|speed-?ups?|timings?)\b",
}
_NOT_YET = re.compile(r"not\s+yet|coming\s+soon|will\s+be\s+released|to\s+be\s+released|upon\s+(?:publication|acceptance)",
                      re.I)
_UNITS = {
    "time": re.compile(r"\b\d+(?:\.\d+)?\s?(?:ms|us|µs|μs|ns|sec|seconds)\b|\blatency\b[^.\n]{0,40}\d", re.I),
    "throughput": re.compile(r"\b\d+(?:\.\d+)?\s?(?:tok(?:ens)?/s|tokens per second)\b|\bthroughput\b[^.\n]{0,40}\d",
                             re.I),
    "memory": re.compile(r"\b\d+(?:\.\d+)?\s?(?:GB|GiB|MB|MiB)\b"),
    "gpu_hours": re.compile(r"\b(?:gpu|g4)[- ]?hours?\b|\b\d+(?:\.\d+)?\s?gpu-?h\b", re.I),
}
_CAP_CLASSES = {
    "speech": {"speech", "audio", "voice", "stt", "tts", "asr", "whisper"},
    "vision": {"vision", "image", "multimodal_vision"},
    "layer_split": {"layer_split", "layer-split", "tensor_split", "tensor-split", "split"},
}


def negative_assertions(text: str, field: str = "") -> list[dict]:
    rows = []
    for sent in re.split(r"(?<=[.!?;])\s+|\n+", text or ""):
        for kind, subj in _SUBJECTS.items():
            pats = [(_NEG_ARTIFACT if kind == "artifact" else _NEG) + _GAP + "(" + subj + ")"]
            if kind == "artifact":
                pats.append("(" + subj + ")" + _ARTIFACT_AFTER)
            for m in (m for pat in pats for m in re.finditer(pat, sent, re.I)):
                scope = [s for s in ("own", "baseline", "public", "local", "evaluated", "measured", "snapshot")
                         if re.search(rf"\b{s}\b", sent, re.I)]
                rows.append({"kind": kind, "subject": m.group(1).lower(), "span": m.group(0), "sentence": sent.strip(),
                             "field": field, "scope": scope, "not_yet": bool(_NOT_YET.search(sent))})
    return rows


def _entry_text_fields(entry: dict) -> list[tuple[str, str]]:
    fields = []
    for key in ("key_claims", "claim_corrections", "corrections", "dive_corrections", "notes", "conclusion",
                "disposition_evidence", "decline_reasons", "mechanism_outcomes"):
        for t in _texts(entry.get(key)):
            fields.append((key, t))
    return fields


def _metric_class(subject: str) -> str:
    s = subject.lower()
    if "hour" in s:
        return "gpu_hours"
    if s.startswith("latency") or s.startswith("timing"):
        return "time"
    if s.startswith("throughput") or "/s" in s:
        return "throughput"
    if s in ("memory", "vram"):
        return "memory"
    return "general"


def check_negative_claims(entry: dict, report_text: str, meta: dict | None, capabilities: dict | None, *,
                          entry_id: str = "", source_text: str = "", expansion_rows: list | None = None,
                          worker_id: str = "", policy: dict | None = None) -> list[Finding]:
    policy = _pol(policy)
    hardware = re.compile(policy["hardware_tokens"])
    eid = entry_id or str(entry.get("id") or "")
    meta = meta or {}
    out: list[Finding] = []
    fields = _entry_text_fields(entry) + [("report", report_text or "")]
    fields += [("expansion_decisions", t) for r in (expansion_rows or []) for t in _texts(r)]
    asserts = [a for f, t in fields for a in negative_assertions(t, f)]
    links = _dicts(meta.get("links"))
    gh = [lk for lk in links if _is_gh_hf(lk)]
    own = [lk for lk in gh if lk.get("relationship") in ("own", "unknown") and not _is_org_link(lk)]
    tables_text = " ".join(_texts([{k: t.get(k) for k in ("caption", "heading", "headers", "text_preview", "units_seen")}
                                   for t in _dicts(meta.get("tables"))]))
    fig_text = " ".join(_texts([{k: f.get(k) for k in ("caption", "alt")} for f in _dicts(meta.get("figures"))]))
    corpus = "\n".join([source_text or "", tables_text, fig_text])
    reviewed_t = {str(r.get("table_id")) for r in _dicts(entry.get("table_reviews"))}
    reviewed_f = {str(r.get("figure_id")) for r in _dicts(entry.get("figure_reviews"))}
    unreviewed_results = ([t.get("id") for t in _dicts(meta.get("tables")) if t.get("has_numeric_metrics")
                           and str(t.get("id")) not in reviewed_t]
                          + [f.get("id") for f in _dicts(meta.get("figures")) if f.get("is_result_figure")
                             and str(f.get("id")) not in reviewed_f])
    signals = _dicts((meta.get("article") or {}).get("license_signals"))
    caps = [c for c in _dicts((capabilities or {}).get("capabilities"))
            if str(c.get("state", "")).lower() in ("supported", "experimental", "planned")]
    seen_keys: set[tuple[str, str]] = set()

    def emit(rule: str, a: dict, msg: str, severity: str = "FAIL", **detail: Any) -> None:
        key = f"{a['kind']}:{_norm(a['subject'])}:{_sha_text(a['sentence'])[:8]}"
        if (rule, key) in seen_keys:
            return
        seen_keys.add((rule, key))
        out.append(_finding(rule, msg, entry_id=eid, worker_id=worker_id, severity=severity, key=key,
                            assertion=a, **detail))

    for a in asserts:
        sent = a["sentence"]
        if a["kind"] == "artifact":
            anywhere = bool(re.search(r"\bany(?:where)?\b|\bno\s+(?:repo(?:sitory)?\s+)?(?:url|link|href)", sent, re.I))
            hits = gh if anywhere else own
            if not hits:
                continue
            if a["not_yet"]:
                emit("NEG_NOT_YET_PROMISE", a, "artifact promised 'not yet' while a candidate link exists",
                     severity="WARN", links=[lk.get("url") for lk in hits][:5])
            else:
                emit("NEG_ARTIFACT_CONTRADICTION", a, f"negative artifact claim contradicts {len(hits)} own/unknown "
                     "GH/HF link(s)", links=[lk.get("url") or lk.get("href") for lk in hits][:5])
        elif a["kind"] == "metric":
            cls = _metric_class(a["subject"])
            strong: list[str] = []
            if cls == "general":
                strong = [str(x) for x in unreviewed_results]
                strong += [u for u, rx in _UNITS.items() if u != "gpu_hours" and rx.search(corpus)]
            elif _UNITS[cls].search(corpus):
                strong = [cls]
            if strong:
                emit("NEG_METRIC_CONTRADICTION", a, f"negative metric claim ({a['subject']}) contradicted by {strong[:4]}",
                     evidence=strong[:8])
            elif hardware.search(corpus) or unreviewed_results:
                emit("NEG_METRIC_CONTRADICTION", a, f"ambiguous: '{a['subject']}' absence vs hardware/result tokens; "
                     "needs a typed scope resolution", severity="WARN",
                     hardware=sorted(set(hardware.findall(corpus)))[:6])
        elif a["kind"] == "license":
            if re.search(r"unresolved|unknown|could\s+not\s+(?:be\s+)?(?:inspect|fetch|verif|determin)", sent, re.I):
                continue
            if not signals:
                continue
            code_scope = re.search(r"\b(?:code|software|repo(?:sitory)?|weights|model)\b", sent, re.I)
            paper_only = all(re.search(r"arxiv|paper|cc[- ]by|creative\s+commons", f"{s.get('channel')} {s.get('text')}",
                                       re.I) and not re.search(r"license_file|spdx|badge|LICENSE|COPYING|NOTICE",
                                                               str(s.get("channel")) + str(s.get("url")))
                             for s in signals)
            if code_scope and paper_only:
                continue
            emit("NEG_LICENSE_CONTRADICTION", a, f"negative license claim vs {len(signals)} license signal(s)",
                 signals=signals[:4])
        elif a["kind"] == "capability":
            subj = a["subject"].replace(" ", "-")
            if subj in ("non-text", "multimodal", "multi-modal"):
                wanted = {m for v in _CAP_CLASSES.values() for m in v} | {"multimodal", "non_text"}
            else:
                wanted = next((v for v in _CAP_CLASSES.values() if subj in v or subj.replace("-", "_") in v),
                              {subj, subj.replace("-", "_")})
            hits_c = [str(c["id"]) for c in caps
                      if str(c.get("modality", "")).lower() in wanted
                      or wanted & {str(k).lower() for k in _as_list(c.get("keywords"))}]
            if hits_c:
                emit("NEG_CAPABILITY_CONTRADICTION", a, f"negative workload claim contradicts inventory {hits_c[:4]}",
                     capabilities=hits_c[:8])
    return out


# ----------------------------------------------------------------------------- disposition

_LEX_FORBIDDEN = [
    (re.compile(r"cuda[- ]only|nvidia[- ]only|ptx[- ]only", re.I), "vendor_only"),
    (re.compile(r"fp4[- ]only", re.I), "format_only"),
    (re.compile(r"no\s+native\s+(?:fp4|\w+\s+support)", re.I), "no_native_format_support"),
    (re.compile(r"wrong\s+(?:gpu|vendor|hardware)", re.I), "wrong_vendor"),
    (re.compile(r"\bno\s+(?:public\s+)?code\b", re.I), "no_code"),
    (re.compile(r"\bno\s+(?:\w+\s+)?port\b|needs?\s+(?:a\s+)?port", re.I), "no_port"),
    (re.compile(r"\bno\s+(?:open\s+)?weights\b", re.I), "no_weights"),
    (re.compile(r"\bon\s+hold\b|\bheld\s+(?:by|until|pending)\b", re.I), "hold"),
    (re.compile(r"unsafe\s+installer", re.I), "unsafe_installer"),
    (re.compile(r"needs?\s+(?:a\s+)?(?:new\s+)?kernel", re.I), "needs_kernel"),
    (re.compile(r"build\s+cost", re.I), "build_cost"),
    (re.compile(r"already\s+exists|already\s+(?:have|implemented)", re.I), "already_exists_unmapped"),
]
_NOISE = re.compile(r"below\s+(?:the\s+)?noise|port\s+negates\s+(?:the\s+)?benefit|within\s+noise", re.I)


def _is_terminal_decline(entry: dict) -> bool:
    disp = str(entry.get("terminal_disposition") or entry.get("disposition") or "").lower()
    return disp in ("decline", "declined") or str(entry.get("verdict", "")).lower() in ("not_applicable", "decline")


def _mapped_evidence(ev: Any) -> bool:
    return isinstance(ev, dict) and all(_nonempty(ev.get(k)) for k in ("symbol", "revision")) and any(
        ev.get(k) for k in ("path", "test", "evidence_path", "evidence"))


def check_disposition_coverage(entry: dict, report_text: str, entry_id: str = "", *, worker_id: str = "",
                               policy: dict | None = None) -> list[Finding]:
    forbidden = set(_pol(policy)["forbidden_sole_decline_reasons"])
    eid = entry_id or str(entry.get("id") or "")
    out: list[Finding] = []
    rel = {str(entry.get("relevance", "")).lower(), str(entry.get("pre_downgrade_relevance", "")).lower()}
    important = bool(rel & {"high", "medium"}) or entry.get("verdict") == "adopt_patterns"
    outcomes = _dicts(entry.get("mechanism_outcomes"))
    decline = _is_terminal_decline(entry)
    if important and decline:
        bad = [i for i, o in enumerate(outcomes) if o.get("outcome") not in MECHANISM_OUTCOMES
               or not _nonempty(o.get("mechanism")) or not o.get("target_consumer") or not o.get("evidence")]
        if not outcomes or bad:
            out.append(_finding("DISPOSITION_COVERAGE_MISSING", "high/medium decline needs mechanism_outcomes "
                                "{mechanism, outcome, target_consumer, evidence} per mechanism", entry_id=eid,
                                worker_id=worker_id, bad_rows=bad))
    reasons = [_REASON_ALIASES.get(str(r), str(r)) for r in _as_list(entry.get("decline_reasons"))]
    for o in outcomes:
        if o.get("outcome") == "decline":
            rs = [_REASON_ALIASES.get(str(r), str(r)) for r in _as_list(o.get("reason_codes") or o.get("reason_code"))]
            if rs and set(rs) <= forbidden:
                out.append(_finding("BUILD_COST_NOT_CONSTRAINT", f"mechanism {o.get('mechanism')!r} declined only "
                                    f"for {rs}", entry_id=eid, worker_id=worker_id,
                                    key=_norm(o.get("mechanism"))[:40]))
        if o.get("outcome") == "covered" and not _mapped_evidence(o.get("evidence")):
            out.append(_finding("BUILD_COST_NOT_CONSTRAINT", f"'covered' {o.get('mechanism')!r} lacks "
                                "symbol+revision+evidence mapping (already_exists_unmapped)", entry_id=eid,
                                worker_id=worker_id, key="covered:" + _norm(o.get("mechanism"))[:40]))
    if decline and not reasons and not outcomes:
        text = " ".join(_texts(entry.get("notes")) + _texts(entry.get("conclusion"))
                        + _texts(entry.get("disposition_evidence")))
        reasons = sorted({code for rx, code in _LEX_FORBIDDEN if rx.search(text)})
    if decline and reasons and set(reasons) <= forbidden:
        out.append(_finding("BUILD_COST_NOT_CONSTRAINT", f"terminal decline rests only on {reasons}", entry_id=eid,
                            worker_id=worker_id, key="entry"))
    text = " ".join(t for _, t in _entry_text_fields(entry)) + "\n" + (report_text or "")
    if _NOISE.search(text):
        ev_keys = list(_pol(policy)["unsupported_claim_evidence"].values())
        evid = any(entry.get(k) for k in ev_keys) or any(
            isinstance(o.get("evidence"), dict) and any(o["evidence"].get(k) for k in ev_keys) for o in outcomes)
        if not evid:
            out.append(_finding("UNSUPPORTED_NOISE_CLAIM", "'below noise'/'port negates benefit' lacks matched "
                                "noise/cost evidence; restate as hypothesis", entry_id=eid, worker_id=worker_id))
    return out


# ----------------------------------------------------------------------------- expansion closure

def check_expansion_closure(manifest, sidecars, worker_outputs, session, *, decisions: list | None = None,
                            policy: dict | None = None) -> list[Finding]:
    policy = _pol(policy)
    if isinstance(manifest, dict):
        manifest = manifest.get("entries", [])
    session = session or {}
    cap = policy["max_stage2b_waves"]
    max_w = min(cap, session["stage2b_max_waves"]) if _is_int(session.get("stage2b_max_waves")) else cap  # clamp
    k = session.get("current_wave", session.get("wave", 0))
    k = k if _is_int(k) and k >= 0 else 0
    out: list[Finding] = []
    manifest_ids = {str(e.get("id")) for e in manifest}
    in_run = {normalize_candidate(e.get("url", "")) for e in manifest if e.get("url")}
    rows = [d for d in (decisions or []) if isinstance(d, dict)] + [
        d for o in (worker_outputs or {}).values() for d in _dicts(o.get("expansion_decisions"))]
    by_pair: dict[tuple[str, str], list[dict]] = {}
    for r in rows:
        cand = str(r.get("normalized_id") or normalize_candidate(r.get("candidate") or r.get("url") or ""))
        by_pair.setdefault((str(r.get("from_entry") or ""), cand), []).append(r)
    for w, o in (worker_outputs or {}).items():
        for e in _dicts(o.get("entries")):
            eid = str(e.get("id"))
            rel = {str(e.get("relevance", "")).lower(), str(e.get("pre_downgrade_relevance", "")).lower()}
            if not (e.get("verdict") in EXPANSION_ELIGIBLE_VERDICTS or rel & {"high", "medium"}):
                continue
            for lk in _dicts((sidecars or {}).get(eid, {}).get("links")):
                if not _is_gh_hf(lk) or _is_org_link(lk) or lk.get("relationship") not in ("own", "unknown"):
                    continue
                cand = str(lk.get("normalized_id") or normalize_candidate(lk.get("url") or lk.get("href") or ""))
                if cand in in_run:
                    continue
                cands = by_pair.get((eid, cand), [])
                if not cands:
                    out.append(_finding("EXPANSION_UNRESOLVED", f"eligible {lk.get('relationship')} candidate {cand} "
                                        f"has no expansion decision from {eid} (wave {k}/{max_w})", entry_id=eid,
                                        worker_id=w, key=cand))
                    continue
                row = cands[0]
                miss: list[str] = [f for f in ("relationship", "decision") if not row.get(f)]
                if len({str(c.get("decision")) for c in cands}) > 1:
                    miss.append("conflicting decisions for one candidate")
                dw = row.get("discovered_wave")
                if not (_is_int(dw) and 0 <= dw <= k):
                    miss.append("discovered_wave must be a non-future integer")
                dec = row.get("decision")
                if dec == "expand":
                    tw, te = row.get("target_wave"), row.get("target_entry")
                    if not te and not _is_int(tw):
                        miss.append("target_entry|target_wave")
                    if te and (not isinstance(te, str) or (te not in manifest_ids and not _is_int(tw))):
                        miss.append(f"target_entry {te!r} is not a run entry (give an integer target_wave)")
                    if tw is not None and not (_is_int(tw) and 0 <= tw <= max_w):
                        miss.append(f"target_wave {tw!r} outside 0..stage2b_max_waves {max_w}")
                elif dec == "skip":
                    if row.get("skip_reason") not in policy["valid_skip_reasons"]:
                        miss.append(f"skip_reason {row.get('skip_reason')!r}")
                    miss += [f for f in policy["expansion_skip_required_fields"]
                             if f != "skip_reason" and not _nonempty(row.get(f))]
                else:
                    miss.append("decision must be expand|skip")
                if miss:
                    out.append(_finding("EXPANSION_DECISION_INVALID", f"{cand}: {miss}", entry_id=eid, worker_id=w,
                                        key=cand))
                elif dec == "skip" and row["skip_reason"] == "wave_cap_reached":
                    if k < max_w:
                        out.append(_finding("EXPANSION_SKIP_INVALID", f"{cand}: wave_cap_reached at wave {k} < {max_w}",
                                            entry_id=eid, worker_id=w, key=cand))
                    else:
                        out.append(_finding("EXPANSION_WAVE_CAP", f"{cand}: bounded closure at wave cap {max_w}; "
                                            "unexpanded artifact excluded from proof", entry_id=eid, worker_id=w,
                                            key=cand, severity="WARN"))
    return out


# ----------------------------------------------------------------------------- waivers

_WAIVER_FIELDS = ("issue_id", "rule_id", "entry_id", "source_sha256", "scope", "reason_code", "evidence",
                  "excluded_claim_indices", "resolution_predicate", "recheck_condition")
_LINE_LOCATOR = re.compile(r"^(?:lines?|L)[: ]?(\d+)(?:\s*-\s*(\d+))?$", re.I)


def _evidence_problem(ev: Any, base: Path) -> str:
    if not isinstance(ev, dict):
        return "evidence row is not an object"
    for key in ("path", "sha256", "locator", "expected"):
        if not _nonempty(ev.get(key)):
            return f"evidence.{key} must be a non-empty string"
    if not HEX64.match(ev["sha256"]):
        return "evidence.sha256 must be 64 lowercase hex digits"
    p = Path(ev["path"])
    p = p if p.is_absolute() else base / p
    try:
        data = p.read_bytes()
    except OSError as exc:
        return f"evidence {ev['path']} unreadable: {exc}"
    if _sha_bytes(data) != ev["sha256"]:
        return f"evidence {ev['path']} sha256 mismatch"
    text = data.decode("utf-8", errors="replace")
    expected, locator = ev["expected"], ev["locator"].strip()
    m = _LINE_LOCATOR.match(locator)
    if m:
        lo = int(m.group(1))
        hi = int(m.group(2) or lo)
        lines = text.splitlines()
        if not (1 <= lo <= hi <= len(lines)):
            return f"evidence locator {locator!r} is outside the file"
        window = "\n".join(lines[lo - 1:hi])
    else:
        pos = text.find(locator)
        if pos < 0:
            return f"evidence locator {locator!r} not found in {ev['path']}"
        window = text[pos:pos + len(locator) + 2000]
    if expected not in window:
        return f"evidence {ev['path']} expected text not found at locator {locator!r}"
    return ""


def check_waivers(findings: list[Finding], waivers: list, *, run_dir=None, metas: dict | None = None,
                  claim_counts: dict[str, int] | None = None, policy: dict | None = None) -> list[Finding]:
    """Apply validated issue-bound waivers in place; return new WAIVER_* findings."""
    reasons_by_rule = waivable_reasons(policy)
    out: list[Finding] = []
    by_issue = {f.issue_id: f for f in findings}
    base = Path(run_dir) if run_dir else Path(".")
    seen_issue: set[str] = set()
    for i, w in enumerate(waivers or []):
        wid = str(w.get("issue_id")) if isinstance(w, dict) else f"#{i}"
        if not isinstance(w, dict) or any(k not in w for k in _WAIVER_FIELDS):
            out.append(_finding("WAIVER_INVALID", f"waiver {wid} missing fields", key=wid))
            continue
        if wid in seen_issue:
            out.append(_finding("WAIVER_INVALID", f"duplicate waiver for issue {wid}", key=wid))
            continue
        seen_issue.add(wid)
        f = by_issue.get(w["issue_id"]) if isinstance(w["issue_id"], str) else None
        if f is None or f.rule_id != w["rule_id"] or (f.entry_id or "") != (w.get("entry_id") or ""):
            out.append(_finding("WAIVER_INVALID", f"waiver {wid} not bound to a current finding", key=wid))
            continue
        if f.rule_id in HARD_FAIL_RULES or f.rule_id not in reasons_by_rule:
            out.append(_finding("WAIVER_UNWAIVABLE", f"{f.rule_id} is a hard failure; repair and rerun",
                                entry_id=f.entry_id, key=wid))
            continue
        problems: list[str] = []
        if w["reason_code"] not in reasons_by_rule[f.rule_id]:
            problems.append(f"reason_code {w['reason_code']!r} not valid for {f.rule_id}")
        meta_sha = (metas or {}).get(f.entry_id, {}).get("raw_sha256")
        if not isinstance(w["source_sha256"], str) or not HEX64.match(w["source_sha256"]) or (
                f.entry_id and w["source_sha256"] != meta_sha):
            problems.append("source_sha256 does not bind the current source")
        for key in ("scope", "resolution_predicate", "recheck_condition"):
            if not _nonempty(w[key]):
                problems.append(f"{key} must be a non-empty string")
        idx = w["excluded_claim_indices"]
        n_claims = (claim_counts or {}).get(f.entry_id)
        if not isinstance(idx, list) or not all(_is_int(x) and x >= 0 for x in idx) or len(set(idx)) != len(idx):
            problems.append("excluded_claim_indices must be a list of distinct non-negative integers")
        elif n_claims is not None and any(x >= n_claims for x in idx):
            problems.append(f"excluded_claim_indices outside 0..{n_claims - 1}")
        evs = w["evidence"] if isinstance(w["evidence"], list) else []
        if not evs:
            problems.append("evidence[] required")
        for ev in evs:
            p = _evidence_problem(ev, base)
            if p:
                problems.append(p)
        if f.rule_id == "DEPTH_CLAIMS_BELOW_MIN" and not (f.detail.get("tier") == 0 and f.detail.get("coverage_complete")):
            problems.append("short-source waiver needs a tier-0 source with a 100% read receipt")
        if f.rule_id == "VERSION_UNRESOLVED" and not f.detail.get("no_claim_promotion"):
            problems.append("unresolved-version waiver requires no claim promotion")
        if problems:
            out.append(_finding("WAIVER_INVALID", "; ".join(problems), entry_id=f.entry_id, key=wid))
            continue
        f.waived, f.waiver_issue = True, wid
    return out


# ----------------------------------------------------------------------------- anchors

def check_anchors_for_entries(entries: list[dict]) -> list[Finding]:
    """Run the shared anchor engine and fail every non-verified finding, including unavailable custody."""
    from _intake import anchors  # lazy: the anchor engine is only needed when anchors are re-found

    rows, _errors = anchors.check_anchors(entries)
    out: list[Finding] = []
    for fd in rows or []:
        if not isinstance(fd, dict):
            out.append(_finding("ANCHOR_UNVERIFIED", f"anchor engine returned a non-object finding: {fd!r:.120}",
                                exit_class=2, key="engine"))
        elif fd.get("verdict") != "verified":
            out.append(_finding("ANCHOR_UNVERIFIED", f"anchor {fd.get('index')}: {fd.get('verdict')} "
                                f"{fd.get('detail', '')}", entry_id=str(fd.get("entry", "")), key=str(fd.get("index"))))
    if any(e.get("anchor_marks") for e in entries):
        for msg in anchors.check_anchor_marks(entries, rows) or []:
            out.append(_finding("ANCHOR_UNVERIFIED", f"anchor mark: {msg}", key=f"mark:{_sha_text(str(msg))[:8]}"))
    return out


# ----------------------------------------------------------------------------- orchestration

def exit_code_for(findings: list[Finding]) -> int:
    """Precedence 2 > 3 > 1 > 0 (never an integer max); waived and INFO findings do not count."""
    classes = {f.exit_class if f.severity == "FAIL" else max(f.exit_class, 1)
               for f in findings if not f.waived and f.severity in ("FAIL", "WARN")}
    for c in (2, 3, 1):
        if c in classes:
            return c
    return 0


def _guard(findings: list[Finding], label: str, fn: Callable, *args: Any, _eid: str = "", _wid: str = "",
           **kw: Any) -> Any:
    """Run one check; a crash on malformed nested input becomes a typed exit-2 finding, never a traceback."""
    try:
        return fn(*args, **kw)
    except Exception as exc:  # noqa: BLE001 - this is the typed-error boundary
        findings.append(_finding("INPUT_MALFORMED", f"{label} could not process its input: {type(exc).__name__}: "
                                 f"{exc}", entry_id=_eid, worker_id=_wid, exit_class=2, key=f"crash:{label}"))
        return None


def _report_hash(report: dict) -> str:
    return _sha_text(_canon({k: v for k, v in report.items() if k != "report_sha256"}))


def run_audit(run_dir, *, worker_id: str | None = None, inventory_path=None, prior_index_path=None,
              verify_anchors: bool = False, verify_capabilities: bool = False, strict_capability_hashes: bool = False,
              repo_roots: dict[str, Path] | None = None, policy: dict | None = None) -> dict:
    policy = _pol(policy)
    run_dir = Path(run_dir)
    findings: list[Finding] = []
    inputs: Stage2Inputs | None = None
    try:
        inputs, loaded = load_and_verify_inputs(
            run_dir, worker_id=worker_id, inventory_path=inventory_path, prior_index_path=prior_index_path,
            verify_capability_hashes=verify_capabilities, repo_roots=repo_roots,
            strict_capability_hashes=strict_capability_hashes, policy=policy)
        findings += loaded
    except Exception as exc:  # noqa: BLE001
        findings.append(_finding("INPUT_MALFORMED", f"input loading failed: {type(exc).__name__}: {exc}",
                                 exit_class=2, key="crash:load"))
    budgets: dict[str, list[dict]] = {}
    if inputs is not None:
        mf = inputs.manifest
        for w, rec in inputs.dispatch.items():
            findings += _guard(findings, "worker-contract", check_worker_contract, rec, mf, phase="post",
                               run_dir=run_dir, metas=inputs.metas, policy=policy, expected_worker=w,
                               _wid=w) or []
        for w, o in inputs.outputs.items():
            findings += _guard(findings, "output-reconcile", reconcile_outputs, w, mf, o, _wid=w) or []
        bad_entries: set[str] = set()
        for w, o in inputs.outputs.items():
            for e in o["entries"]:
                errs = _entry_schema_errors(e)
                if errs:
                    bad_entries.add(e["id"])
                    findings.append(_finding("INPUT_MALFORMED", "; ".join(errs), entry_id=e["id"], worker_id=w,
                                             exit_class=2, key="entry-schema"))
        good_outputs = {w: {**o, "entries": [e for e in o["entries"] if e["id"] not in bad_entries]}
                        for w, o in inputs.outputs.items()}
        rf = _guard(findings, "reencounter", check_reencounters, mf, inputs.prior_index, inputs.metas, good_outputs,
                    reads=inputs.reads, texts=inputs.texts)
        mandatory: set[str] = set()
        if rf:
            findings += rf[0]
            mandatory = rf[1]
        sections = {w: split_report_sections(inputs.reports.get(w, ""),
                                             [str(e["id"]) for e in mf if _entry_worker(e) == w])
                    for w in inputs.outputs}
        out_by = {w: {e["id"]: e for e in o["entries"]} for w, o in good_outputs.items()}
        for w, o in good_outputs.items():
            seen: set[str] = set()
            notes_ids = {str(n.get("id")) for n in _dicts(o.get("reencounter_notes"))}
            for me in [e for e in mf if _entry_worker(e) == w]:
                eid = me["id"]
                light = _assigned_depth(me) == "LIGHT" and eid not in mandatory and not me.get("reread_required")
                entry = out_by[w].get(eid)
                if eid in bad_entries:
                    continue
                if entry is None and not (light and eid in notes_ids):
                    findings.append(_finding("OUTPUT_ENTRY_MISSING", "assigned id absent from worker output",
                                             entry_id=eid, worker_id=w))
                    continue
                if eid not in inputs.metas:
                    continue  # SIDECAR_* already reported
                res = _guard(findings, "depth-budget", check_depth_budget, entry or {"id": eid}, inputs.metas[eid],
                             inputs.reads.get(w), sections[w].get(eid, ""), _eid=eid, _wid=w, worker_id=w,
                             manifest_entry=me, text_path=inputs.texts.get(eid), mandatory_reread=eid in mandatory,
                             seen=seen, policy=policy)
                if res:
                    findings += res[0]
                    if res[1]:
                        budgets.setdefault(w, []).append(res[1])
            if w in inputs.reports:
                findings += _guard(findings, "report-totals", check_worker_report_totals, w, inputs.reports[w],
                                   budgets.get(w, []), _wid=w) or []
        claim_counts: dict[str, int] = {}
        for w, o in good_outputs.items():
            for e in o["entries"]:
                eid = e["id"]
                claim_counts[eid] = len(_as_list(e.get("key_claims")))
                tp = inputs.texts.get(eid)
                src = tp.read_text(encoding="utf-8", errors="replace") if tp else ""
                exp_rows = [r for r in inputs.expansion_decisions if str(r.get("from_entry")) == eid]
                section = sections.get(w, {}).get(eid, "")
                findings += _guard(findings, "negative-claims", check_negative_claims, e, section,
                                   inputs.metas.get(eid), inputs.capabilities, entry_id=eid, source_text=src,
                                   expansion_rows=exp_rows, worker_id=w, policy=policy, _eid=eid, _wid=w) or []
                findings += _guard(findings, "disposition", check_disposition_coverage, e, section, eid,
                                   worker_id=w, policy=policy, _eid=eid, _wid=w) or []
        findings += _guard(findings, "expansion", check_expansion_closure, mf, inputs.metas, good_outputs,
                           inputs.session, decisions=inputs.run_decisions, policy=policy) or []
        if verify_anchors:
            ents = [e for o in good_outputs.values() for e in o["entries"] if e.get("claim_anchors")]
            findings += _guard(findings, "anchor-verification", check_anchors_for_entries, ents) or []
        findings += _guard(findings, "waivers", check_waivers, findings, inputs.waivers, run_dir=run_dir,
                           metas=inputs.metas, claim_counts=claim_counts, policy=policy) or []
    code = exit_code_for(findings)
    waived = any(f.waived for f in findings)
    status = {0: "WARN_WITH_WAIVER" if waived else "PASS", 1: "FAIL", 2: "INPUT_ERROR", 3: "EXECUTION_FAILURE"}[code]
    report = {
        "policy_version": POLICY_VERSION, "policy_digest": policy_digest(policy), "status": status,
        "exit_code": code, "run_dir": str(run_dir.resolve()), "worker_id": worker_id,
        "checks": {"scope": "worker" if worker_id else "full_run", "verify_anchors": bool(verify_anchors),
                   "verify_capabilities": bool(verify_capabilities),
                   "strict_capability_hashes": bool(strict_capability_hashes)},
        "context": {"repo_roots": {k: str(v) for k, v in sorted((repo_roots or {}).items())}},
        "inputs": {"inventory_path": inputs.inventory_path if inputs else "",
                   "prior_index_path": inputs.prior_index_path if inputs else "",
                   "policy_path": str(policy.get("_path", "")), "policy_profile": str(policy.get("profile", ""))},
        "input_digests": dict(sorted((inputs.input_digests if inputs else {}).items())),
        "budgets": budgets, "findings": [f.to_dict() for f in findings], "generated_at": _now(),
    }
    report["report_sha256"] = _report_hash(report)
    return report


def write_quality_report(report: dict, path: Path | str) -> str:
    """Atomically write a report and return the SHA-256 of the serialized file bytes (the session binding)."""
    _write_json(Path(path), report)
    return _sha_file(path)


def require_stage2_quality(run_dir, *, out_report=None, inventory_path=None, prior_index_path=None,
                           verify_anchors: bool = False, write: bool = True, verify_capabilities: bool = False,
                           strict_capability_hashes: bool = False, repo_roots: dict[str, Path] | None = None,
                           policy: dict | None = None) -> dict:
    """Re-run every check from current inputs (never trusts a stale green file).

    Writes ``quality-report.json`` (unless write=False) and returns the report when exit 0; otherwise raises
    Stage2QualityError carrying ``.exit_code`` and ``.report``. With write=True the resolved inventory is first
    copied byte-exact to a sibling ``stack_capabilities.snapshot.yaml`` and audited from there, so the receipt
    stays verifiable after the live inventory moves on.
    """
    out = Path(out_report) if out_report else Path(run_dir) / "quality-report.json"
    snap_meta: dict = {}
    if write:
        _, src = resolve_inventory(Path(run_dir), inventory_path)
        if src is not None:
            data = src.read_bytes()
            _write_bytes_atomic(out.parent / INVENTORY_SNAPSHOT_NAME, data)
            inventory_path = out.parent / INVENTORY_SNAPSHOT_NAME
            snap_meta = {"inventory_snapshot": INVENTORY_SNAPSHOT_NAME, "inventory_sha256": _sha_bytes(data),
                         "inventory_source": str(src.resolve())}
    report = run_audit(run_dir, inventory_path=inventory_path, prior_index_path=prior_index_path,
                       verify_anchors=verify_anchors, verify_capabilities=verify_capabilities,
                       strict_capability_hashes=strict_capability_hashes, repo_roots=repo_roots, policy=policy)
    if snap_meta:
        report["inputs"].update(snap_meta)
        report["input_digests"]["inventory"] = snap_meta["inventory_sha256"]
        report["report_sha256"] = _report_hash(report)
    if write:
        write_quality_report(report, out)
    if report["exit_code"] != 0:
        raise Stage2QualityError(report)
    return report


# ----------------------------------------------------------------------------- receipt verification

def _resolve_report_path(raw: Any, bases: list[Path]) -> Path | None:
    if not _nonempty(raw):
        return None
    p = Path(raw)
    if p.is_absolute():
        return p if p.is_file() else None
    for base in bases:
        if (base / p).is_file():
            return base / p
    return p if p.is_file() else None


def _resolve_dir(raw: Any, repo_root: Any) -> Path | None:
    if not raw:
        return None
    p = Path(raw)
    if not p.is_absolute() and repo_root and not p.is_dir() and (Path(repo_root) / p).is_dir():
        return Path(repo_root) / p
    return p


def _verify_receipt(session: Any, expected_arg: str | None, run_dir, repo_root, replay: bool | None,
                    policy: dict | None) -> list[str]:
    errs: list[str] = []
    required: list[str] = []
    if isinstance(session, (str, Path)):
        raw_path, expected = session, expected_arg
    elif isinstance(session, dict):
        raw_path = session.get("stage2_quality_report") or session.get("quality_report")
        expected = session.get("stage2_quality_sha256") or expected_arg
        required = [str(x) for x in _as_list(session.get("stage2_required_checks"))]
        run_dir = run_dir or session.get("stage2_run_dir")
        if not _nonempty(raw_path) or not (isinstance(expected, str) and HEX64.match(expected)):
            return ["session lacks a stage2_quality_report path and a 64-hex stage2_quality_sha256 binding"]
    else:
        return ["session must be an object or a report path"]
    run_dir = _resolve_dir(run_dir, repo_root)
    bases = [Path(b) for b in (run_dir, repo_root) if b]
    if expected is not None and not (isinstance(expected, str) and HEX64.match(expected)):
        return ["expected stage2_quality_sha256 is not 64 lowercase hex digits"]
    path = _resolve_report_path(raw_path, bases)
    if path is None:
        return [f"stage2 quality report not found: {raw_path}"]
    try:
        data = path.read_bytes()
        report = _loads_strict(data.decode("utf-8"))
    except (OSError, ValueError, UnicodeError) as exc:
        return [f"stage2 quality report unreadable: {exc}"]
    if not isinstance(report, dict):
        return ["stage2 quality report is not an object"]
    if expected and _sha_bytes(data) != expected:
        errs.append("stage2_quality_sha256 does not match the quality report bytes on disk")
    if report.get("report_sha256") != _report_hash(report):
        errs.append("report_sha256 does not match the report content (tampered or hand-edited)")
    if (report.get("exit_code") != 0 or not _is_int(report.get("exit_code"))
            or report.get("status") not in ("PASS", "WARN_WITH_WAIVER") or report.get("policy_version") != POLICY_VERSION):
        errs.append(f"stage2 quality report is not green under {POLICY_VERSION}")
    if any(isinstance(f, dict) and not f.get("waived") and f.get("severity") in ("FAIL", "WARN")
           for f in _as_list(report.get("findings"))):
        errs.append("stage2 quality report carries unwaived findings")
    try:
        pol = policy if policy is not None else load_policy(
            (report.get("inputs") or {}).get("policy_path") or None)
    except InputError as exc:
        return errs + [f"policy for replay unavailable: {exc}"]
    if report.get("policy_digest") != policy_digest(pol):
        errs.append("policy or engine changed since the quality receipt; rerun the gate")
    checks = report.get("checks")
    flag_names = ("verify_anchors", "verify_capabilities", "strict_capability_hashes")
    if not isinstance(checks, dict) or not all(isinstance(checks.get(k), bool) for k in flag_names):
        errs.append("report does not record which optional checks ran")
        checks = {}
    for name in sorted(set(required) | set(pol["required_checks"])):
        if checks.get(name) is not True:
            errs.append(f"required check {name!r} was not run for this receipt")
    inp = report.get("inputs") if isinstance(report.get("inputs"), dict) else {}
    inv: Path | None = Path(inp["inventory_path"]) if inp.get("inventory_path") else None
    if checks.get("scope") == "full_run" and not inp.get("inventory_snapshot"):
        errs.append("full-run receipt has no archived inventory snapshot")
    if inp.get("inventory_snapshot"):
        snap = path.parent / str(inp["inventory_snapshot"])
        want = inp.get("inventory_sha256") or (report.get("input_digests") or {}).get("inventory")
        if not snap.is_file():
            return errs + ["stage2 quality inventory snapshot missing"]
        if _sha_file(snap) != want:
            return errs + ["stage2 quality inventory snapshot tampered"]
        inv = snap
    do_replay = pol["require_replay"] if replay is None else replay
    if not do_replay:
        return errs
    rd = Path(run_dir) if run_dir else Path(str(report.get("run_dir") or ""))
    if not (str(rd) and rd.is_dir()):
        return errs + ["replay inputs unavailable: the quality run directory no longer exists "
                       "(retained-receipt checks only; not a full revalidation)"]
    roots = parse_repo_roots([f"{k}={v}" for k, v in ((report.get("context") or {}).get("repo_roots") or {}).items()],
                             Path(repo_root) if repo_root else None)
    kw = dict(inventory_path=inv, prior_index_path=inp.get("prior_index_path") or None,
              verify_anchors=bool(checks.get("verify_anchors")), verify_capabilities=bool(checks.get("verify_capabilities")),
              strict_capability_hashes=bool(checks.get("strict_capability_hashes")), repo_roots=roots, policy=pol)
    try:
        if report.get("worker_id"):
            new = run_audit(rd, worker_id=report["worker_id"], **kw)
            if new["exit_code"] != 0:
                raise Stage2QualityError(new)
        else:
            new = require_stage2_quality(rd, write=False, **kw)
    except Stage2QualityError as exc:
        return errs + [f"stage2 quality revalidation failed (exit {exc.exit_code}): {exc}"]
    old_digests = dict(report.get("input_digests") or {})
    if new["input_digests"] != old_digests:
        changed = sorted(k for k in set(new["input_digests"]) | set(old_digests)
                         if new["input_digests"].get(k) != old_digests.get(k))
        errs.append(f"stage2 inputs changed since the quality receipt ({changed[:5]}); rerun the gate")
    if new["policy_digest"] != report.get("policy_digest"):
        errs.append("stage2 policy digest changed since the quality receipt; rerun the gate")
    return errs


def verify_quality_receipt(session, expected_sha256: str | None = None, *, run_dir=None, repo_root=None,
                           replay: bool | None = None, policy: dict | None = None) -> list[str]:
    """Validate a quality receipt bound by a session (or a bare report path). Returns error strings; never raises.

    ``session`` is the session object (``stage2_quality_report`` + ``stage2_quality_sha256``, optional
    ``stage2_run_dir``) or a bare report path with ``expected_sha256``.

    Checks: serialized-file SHA-256 vs the session binding, internal report_sha256, green status+policy version,
    policy/engine digest, recorded optional-check flags (and any required checks), the archived inventory
    snapshot hash, and - unless replay is disabled - a rerun of the *same* checks against current inputs.
    Unavailable replay inputs are an error, not a silent pass.
    """
    try:
        return _verify_receipt(session, expected_sha256, run_dir, repo_root, replay, policy)
    except Exception as exc:  # noqa: BLE001 - verifier contract: errors, not tracebacks
        return [f"stage2 quality receipt verification failed: {type(exc).__name__}: {exc}"]


# ----------------------------------------------------------------------------- prelaunch / capabilities modes

def prelaunch_check(run_dir, worker_id: str, *, dispatch_path=None, manifest_path=None,
                    policy: dict | None = None) -> dict:
    policy = _pol(policy)
    run_dir = Path(run_dir) if run_dir else None
    findings: list[Finding] = []
    mp = Path(manifest_path) if manifest_path else (run_dir / "manifest.json" if run_dir else None)
    dp = Path(dispatch_path) if dispatch_path else (run_dir / "receipts" / f"{worker_id}_dispatch.json"
                                                    if run_dir else None)
    try:
        if mp is None or dp is None:
            raise InputError("--prelaunch needs --run-dir (or --manifest and --dispatch)")
        raw = _read_json(mp)
        manifest = raw.get("entries") if isinstance(raw, dict) else raw
        if not isinstance(manifest, list) or not all(isinstance(e, dict) and _valid_id(e.get("id"))
                                                      for e in manifest):
            raise InputError("manifest must be a list (or {entries: [...]}) of objects with well-formed ids")
        dup = sorted({e["id"] for e in manifest if [x["id"] for x in manifest].count(e["id"]) > 1})
        if dup:
            raise InputError(f"duplicate manifest ids: {dup[:5]}")
        rec = _read_json(dp)
        metas: dict[str, dict] = {}
        base = run_dir or mp.parent
        for e in manifest:
            if _entry_worker(e) == worker_id:
                cand = base / "meta" / f"{_id_stem(e['id'])}.json"
                if cand.is_file():
                    try:
                        m = formats.load_json_strict(cand)
                        if isinstance(m, dict):
                            metas[e["id"]] = m
                    except (formats.FormatError, OSError, ValueError):
                        pass
        findings += check_worker_contract(rec, manifest, phase="pre", metas=metas, policy=policy,
                                          expected_worker=worker_id)
    except InputError as exc:
        findings.append(_finding("INPUT_MALFORMED", str(exc), worker_id=worker_id, exit_class=2))
    code = exit_code_for(findings)
    return {"policy_version": POLICY_VERSION, "phase": "pre", "worker_id": worker_id, "exit_code": code,
            "findings": [f.to_dict() for f in findings]}


def check_capabilities_mode(inventory_path, repo_roots: dict[str, Path], *, strict: bool = False) -> dict:
    findings: list[Finding] = []
    try:
        doc = formats.load_capabilities(Path(inventory_path))
        errs = validate_capabilities_doc(doc)
        if errs:
            raise ValueError("; ".join(errs))
        findings += capability_findings(doc["capabilities"], strict=strict, repo_roots=repo_roots)
    except (formats.FormatError, OSError, ValueError, UnicodeError) as exc:
        findings.append(_finding("INVENTORY_MALFORMED", f"{inventory_path}: {exc}", exit_class=2))
    code = exit_code_for(findings)
    return {"policy_version": POLICY_VERSION, "phase": "capabilities", "exit_code": code,
            "findings": [f.to_dict() for f in findings]}


# ----------------------------------------------------------------------------- CLI

def _print_report(report: dict) -> None:
    for f in report["findings"]:
        if f["severity"] != "INFO":
            tag = "WAIVED" if f["waived"] else f["severity"]
            print(f"{tag} [{f['exit_class']}] {f['rule_id']} {f['entry_id'] or f['worker_id'] or '-'}: {f['message']}")
    print(f"{report['status']} exit={report['exit_code']} policy={POLICY_VERSION} "
          f"report_sha256={report['report_sha256'][:16]}")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--prelaunch", action="store_true", help="pre-launch gate on a dispatch receipt (needs --worker)")
    ap.add_argument("--worker", metavar="WORKER_ID", help="audit one worker (with --prelaunch/--read-batch: its id)")
    ap.add_argument("--full-run", action="store_true", help="audit the whole run and write quality-report.json (default)")
    ap.add_argument("--read-batch", type=Path, metavar="SOURCE", help="emit <=24,000-char chunks with hash-chained receipts")
    ap.add_argument("--verify-receipt", type=Path, metavar="REPORT_PATH", help="verify a quality receipt")
    ap.add_argument("--check-capabilities", action="store_true", help="verify the capability inventory against repo roots")
    ap.add_argument("--run-dir", type=Path)
    ap.add_argument("--manifest", type=Path)
    ap.add_argument("--dispatch", type=Path)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--policy", type=Path, help="policy JSON (default references/policy.json, else built-in)")
    ap.add_argument("--prior-index", type=Path)
    ap.add_argument("--inventory", type=Path)
    ap.add_argument("--repo-root", action="append", default=[], metavar="NAME=PATH",
                    help="map an inventory repo name to a checkout (repeatable)")
    ap.add_argument("--project-root", type=Path, help="base directory for relative paths in --verify-receipt")
    ap.add_argument("--verify-anchors", action="store_true")
    ap.add_argument("--verify-capabilities", action="store_true")
    ap.add_argument("--strict-capability-hashes", action="store_true")
    ap.add_argument("--expected-sha256", help="expected SHA-256 of the report file for --verify-receipt")
    ap.add_argument("--no-replay", action="store_true", help="--verify-receipt: skip the replay (weaker check)")
    ap.add_argument("--receipt", type=Path, help="--read-batch receipt path (default receipts/reads_<worker>.jsonl)")
    ap.add_argument("--entry")
    ap.add_argument("--chunk-chars", type=int, default=MAX_READ_CHUNK_CHARS)
    ap.add_argument("--start-char", type=int, default=0)
    ap.add_argument("--all", action="store_true")
    return ap


def _run(args: argparse.Namespace) -> int:
    policy = load_policy(args.policy)
    roots = parse_repo_roots(args.repo_root)
    if args.verify_receipt:
        session: Any = ({"stage2_quality_report": str(args.verify_receipt),
                         "stage2_quality_sha256": args.expected_sha256} if args.expected_sha256
                        else str(args.verify_receipt))
        errs = verify_quality_receipt(session, run_dir=args.run_dir, repo_root=args.project_root,
                                      replay=False if args.no_replay else None, policy=policy)
        print(json.dumps({"policy_version": POLICY_VERSION, "ok": not errs, "errors": errs}, indent=2))
        return 0 if not errs else 1
    if args.check_capabilities:
        inv = args.inventory or (resolve_inventory(args.run_dir or Path("."), None)[1])
        if inv is None:
            raise InputError("--check-capabilities needs --inventory (none found)")
        res = check_capabilities_mode(inv, roots, strict=args.strict_capability_hashes)
        print(json.dumps(res, indent=2))
        return res["exit_code"]
    if args.read_batch:
        if not (args.worker and args.entry):
            raise InputError("--read-batch needs --worker and --entry")
        receipt = args.receipt or (args.run_dir / "receipts" / f"reads_{args.worker}.jsonl" if args.run_dir else None)
        if receipt is None:
            raise InputError("--read-batch needs --run-dir or --receipt")
        chunks = read_sources_batch(args.read_batch, receipt, worker_id=args.worker, entry_id=args.entry,
                                    start_char=args.start_char, chunk_chars=args.chunk_chars, all_chunks=args.all)
        for c in chunks:
            print(f"=== CHUNK {c['chunk_index']} chars {c['start_char']}-{c['end_char']}/{c['total_chars']} "
                  f"sha256={c['chunk_sha256'][:16]} ===")
            print(c["text"])
        last = chunks[-1]
        print(f"=== {'COMPLETE' if last['end_char'] >= last['total_chars'] else 'NEXT --start-char ' + str(last['end_char'])} ===")
        return 0
    if args.prelaunch:
        if not args.worker:
            raise InputError("--prelaunch needs --worker")
        res = prelaunch_check(args.run_dir, args.worker, dispatch_path=args.dispatch, manifest_path=args.manifest,
                              policy=policy)
        print(json.dumps(res, indent=2))
        return res["exit_code"]
    if not args.run_dir:
        raise InputError("--run-dir is required")
    flags = dict(inventory_path=args.inventory, prior_index_path=args.prior_index, verify_anchors=args.verify_anchors,
                 verify_capabilities=args.verify_capabilities, strict_capability_hashes=args.strict_capability_hashes,
                 repo_roots=roots, policy=policy)
    if args.worker:
        report = run_audit(args.run_dir, worker_id=args.worker, **flags)
        write_quality_report(report, args.out or args.run_dir / "receipts" / f"{args.worker}_quality.json")
    else:
        try:
            report = require_stage2_quality(args.run_dir, out_report=args.out, **flags)
        except Stage2QualityError as exc:
            if not exc.report:
                raise
            report = exc.report
    _print_report(report)
    return report["exit_code"]


def main(argv: list[str] | None = None) -> int:
    ap = build_parser()
    try:
        args = ap.parse_args(argv)
    except SystemExit as exc:
        return 2 if exc.code else 0
    try:
        return _run(args)
    except Stage2QualityError as exc:
        print(f"INPUT ERROR: {exc}", file=sys.stderr)
        return exc.exit_code
    except Exception as exc:  # noqa: BLE001 - never surface a traceback at the CLI boundary
        print(f"INPUT ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
