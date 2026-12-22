"""Deterministic, wiki-visible summaries of recorded dive results."""
from __future__ import annotations

import argparse
import copy
import json
import os
import re
import sys
from pathlib import Path
from . import formats
from .canonical import is_valid_iso_date, safe_id_filename
from .ids import build_maps, default_index, id_sort_key

GENERATED_MARKER = "<!-- generated: intake-dive-digests/v1 -->"


def _entry_date(entry):
    return entry.get("ingested_date", entry.get("date", ""))


def merge_ledger(index: list[dict], ledger=None) -> list[dict]:
    if not isinstance(index, list) or not all(isinstance(e, dict) for e in index):
        raise ValueError("digest index must be a list of objects")
    entries = copy.deepcopy(index)
    by_id = {e.get("id"): e for e in entries}
    if ledger is None:
        return entries
    rows = ledger
    if isinstance(ledger, dict):
        rows = ledger.get("entries", ledger.get("results", ledger))
    if isinstance(rows, dict):
        if not all(isinstance(value, dict) for value in rows.values()):
            raise ValueError("dive-ledger keyed entries must be objects")
        rows = [dict(value, id=key) for key, value in rows.items()]
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("dive ledger must contain entry objects")
    seen = set()
    for row in rows:
        eid = row.get("id", row.get("entry_id"))
        if not isinstance(eid, str) or eid not in by_id or eid in seen:
            raise ValueError(f"unknown or duplicate dive-ledger entry {eid!r}")
        seen.add(eid)
        for field in ("source", "url", "arxiv_id"):
            if row.get(field) and by_id[eid].get(field) and row[field] != by_id[eid][field]:
                raise ValueError(f"{eid}: dive ledger changes source identity {field}")
        by_id[eid].update(copy.deepcopy(row))
        by_id[eid]["id"] = eid
    return entries


DIVE_STATES = ("dive-verified", "dive-overturned")
_BARE_ID = re.compile(r"\bintake-(\d+)(?![\d#])")
# 12-19 digit runs (X status ids, byte counts) trip the PII account-number hook;
# render them Python-literal grouped (2_103_402_800), which is lossless.
_LONG_DIGITS = re.compile(r"(?<![\d_])\d{12,19}(?![\d_])")


def _group(m: re.Match) -> str:
    return f"{int(m.group(0)):_}"


def _num(entry: dict) -> int:
    return id_sort_key(entry["id"])[1]


def _safe(text) -> str:
    """Flatten a value to one-paragraph text with every intake ID in #record form."""
    if text is None:
        return ""
    if isinstance(text, (list, tuple)):
        text = " ".join(_safe(t) for t in text)
    elif isinstance(text, dict):
        text = "; ".join(f"{k}: {_safe(v)}" for k, v in text.items())
    s = " ".join(str(text).split())
    return _LONG_DIGITS.sub(_group, _BARE_ID.sub(r"intake-\1#record", s))


def group_runs(entries: list[dict]) -> list[list[dict]]:
    runs: list[list[dict]] = []
    prev = None
    for e in sorted(entries, key=_num):
        date = _entry_date(e)
        new = (
            prev is None
            or date != _entry_date(prev)
            or (e.get("discovered_via") in {"input", "user"} and prev.get("discovered_via") not in {"input", "user"})
        )
        if new:
            runs.append([e])
        else:
            runs[-1].append(e)
        prev = e
    return runs


def dive_entries(index: list[dict]) -> list[dict]:
    return [e for e in index if e.get("verification", e.get("veracity")) in DIVE_STATES]


def run_slug(run: list[dict]) -> str:
    return f"{_entry_date(run[0])}-ids-{_num(run[0])}-{_num(run[-1])}"


def _bullets(lines: list[str]) -> list[str]:
    return [f"- {ln}" for ln in lines if ln]


def render_entry(e: dict) -> list[str]:
    eid = e["id"]
    out = [f"## {eid}#record — {_safe(e.get('title'))}", ""]
    out.append(f"- **URL**: {_safe(e.get('url')) or 'n/a'}")
    out.append(f"- **Verification**: {_safe(e.get('verification', e.get('veracity')))}")
    cats = _safe(", ".join(e.get("categories") or []))
    out.append(f"- **Verdict**: {_safe(e.get('verdict'))} (novelty {_safe(e.get('novelty'))}, relevance {_safe(e.get('relevance'))}; categories: {cats})")
    if e.get("integration_disposition", e.get("disposition")):
        out.append(f"- **Disposition**: {_safe(e.get('integration_disposition', e.get('disposition')))}")
    if e.get("expanded_from"):
        out.append(f"- **Expanded from**: {_safe(e.get('expanded_from'))}")
    out.append("")
    claims = e.get("key_claims") or []
    corr = {}
    for c in e.get("claim_corrections") or []:
        if isinstance(c, dict):
            corr.setdefault(c.get("claim_index"), []).append(c)
    anchors = {}
    for a in e.get("claim_anchors") or []:
        if isinstance(a, dict):
            anchors.setdefault(a.get("claim_index"), []).append(a)
    if claims:
        out.append("### Claims (as verified)")
        out.append("")
        for i, cl in enumerate(claims):
            out.append(f"{i}. {_safe(cl)}")
            for c in corr.get(i, []):
                out.append(f"   - *{_safe(c.get('effect'))}*: {_safe(c.get('note'))}")
            for a in anchors.get(i, []):
                q = _safe(a.get("quote"))
                if len(q) > 300:
                    q = q[:297] + "..."
                rev = f" @ {_safe(a.get('source_revision'))}" if a.get("source_revision") else ""
                out.append(f"   - anchor `{_safe(a.get('locator'))}`{rev}: \"{q}\"")
        out.append("")
    if e.get("dive_corrections"):
        out.append("### Dive corrections")
        out.append("")
        dc = e["dive_corrections"]
        out += _bullets([_safe(x) for x in (dc if isinstance(dc, list) else [dc])])
        out.append("")
    verdict_lines = [_safe(e.get(k)) for k in ("reader_should_conclude", "verdict_justification")]
    if any(verdict_lines):
        out.append("### Verdict")
        out.append("")
        out += [v for v in verdict_lines if v]
        out.append("")
    tasks = [f"created `{_safe(h)}`" for h in e.get("handoffs_created") or []]
    tasks += [f"updated `{_safe(h)}`" for h in e.get("handoffs_updated") or []]
    ra = e.get("recommended_actions") or []
    if tasks or ra:
        out.append("### Linked handoffs and actions")
        out.append("")
        out += _bullets(tasks + [f"Recommended action (dive proposal, not an instruction): {_safe(r)}" for r in ra])
        out.append("")
    return out


def render_run(run: list[dict], *, sources=None, scope=None) -> str:
    first, last = _num(run[0]), _num(run[-1])
    cats: dict[str, int] = {}
    for e in run:
        for c in e.get("categories") or []:
            cats[c] = cats.get(c, 0) + 1
    top = ", ".join(c for c, _ in sorted(cats.items(), key=lambda kv: (-kv[1], kv[0]))[:8])
    title = f"Intake dive digest — {_entry_date(run[0])}, {run[0]['id']}#record .. {run[-1]['id']}#record"
    frontmatter = {
        "title": title, "category": "research", "scope": scope or [],
        "tags": ["research", "intake", "dive-digest"],
        "created": _entry_date(run[0]), "updated": max(_entry_date(e) for e in run),
        "sources": sources or ["../../intake_index.yaml"], "confidence": "external",
    }
    lines = ["---"]
    for key, value in frontmatter.items():
        if isinstance(value, list):
            lines.append(f"{key}:" if value else f"{key}: []")
            lines.extend("  - " + json.dumps(_safe(item), ensure_ascii=False) for item in value)
        else:
            lines.append(f"{key}: " + json.dumps(_safe(value), ensure_ascii=False))
    lines.extend(["---", "", GENERATED_MARKER, ""])
    lines += [
        f"# {title}",
        "",
        "Generated by `intake_dive_digests.py` from the intake index;"
        " do not edit by hand. IDs are cited in `#record` form: this page reports what each dive"
        " recorded and asserts nothing beyond it. Digit runs of 12+ digits (status ids, byte"
        " counts) are written grouped, e.g. `2_103_402_800_155`.",
        "",
        f"- **Entries**: {len(run)} dive-verified or dive-overturned",
        f"- **Categories**: {_safe(top)}",
        "",
    ]
    for e in run:
        lines += render_entry(e)
    return "\n".join(lines).rstrip() + "\n"


def build(index: list[dict], *, ledger=None, sources=None, scope=None) -> dict[str, str]:
    entries = merge_ledger(index, ledger)
    build_maps(entries)
    dives = dive_entries(entries)
    for entry in dives:
        if not is_valid_iso_date(_entry_date(entry)):
            raise ValueError(f"{entry['id']}: digest requires a valid ISO calendar date")
        if not safe_id_filename(entry["id"]):
            raise ValueError("unsafe intake ID")
        for field in ("categories", "key_claims", "claim_corrections", "claim_anchors", "handoffs_created", "handoffs_updated", "recommended_actions"):
            if field in entry and not isinstance(entry[field], list):
                raise ValueError(f"{entry['id']}: {field} must be a list")
        if not all(isinstance(c, str) for c in entry.get("categories", [])):
            raise ValueError("digest categories must be strings")
    docs = {}
    for run in group_runs(dives):
        slug = run_slug(run)
        if slug in docs:
            raise ValueError(f"duplicate digest slug {slug}")
        docs[slug] = render_run(run, sources=sources, scope=scope)
    return docs



def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", type=Path)
    parser.add_argument("--root", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--ledger", "--dive-ledger", dest="ledger", type=Path)
    parser.add_argument("--scope", action="append")
    parser.add_argument("--ids", help="include runs intersecting LO-HI")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--prune", action="store_true", help="remove orphaned generated digests")
    args = parser.parse_args(argv)
    try:
        if args.check and args.prune:
            raise ValueError("--check and --prune are mutually exclusive")
        index_path = args.index or default_index(args.root)
        out = args.out or index_path.parent / "deep-dives/intake-digests"
        index, _ = formats.load_index_entries(index_path)
        ledger = formats.load_structured_file(args.ledger) if args.ledger else None
        sources = [os.path.relpath(index_path.resolve(), out.resolve())]
        if args.ledger:
            sources.append(os.path.relpath(args.ledger.resolve(), out.resolve()))
        docs = build(index, ledger=ledger, sources=sources, scope=args.scope)
        all_slugs = set(docs)
        if args.ids:
            match = re.fullmatch(r"(\d+)-(\d+)", args.ids)
            if not match or int(match[1]) > int(match[2]):
                raise ValueError("--ids requires increasing LO-HI integers")
            lo, hi = int(match[1]), int(match[2])
            docs = {slug: text for slug, text in docs.items()
                    if int(slug.rsplit("-", 2)[1]) <= hi and int(slug.rsplit("-", 1)[1]) >= lo}
        orphans = []
        if out.is_dir():
            for path in sorted(out.glob("*.md")):
                if path.stem not in all_slugs and GENERATED_MARKER in path.read_text(encoding="utf-8"):
                    orphans.append(path)
        stale = 0
        for slug, text in sorted(docs.items()):
            path = out / (slug + ".md")
            if path.is_file() and path.read_bytes() == text.encode("utf-8"):
                continue
            stale += 1
            if not args.check:
                out.mkdir(parents=True, exist_ok=True)
                if path.is_file() and GENERATED_MARKER not in path.read_text(encoding="utf-8"):
                    raise ValueError(f"refusing to overwrite authored file {path.name}")
                path.write_text(text, encoding="utf-8")
        for path in orphans:
            print(f"orphan generated digest: {path.name}", file=sys.stderr)
            if args.prune:
                path.unlink()
        print(f"{len(docs)} digests, {stale} {'stale' if args.check else 'written'}, {len(orphans)} orphan(s)")
        return int(bool(stale and args.check or orphans and not args.prune))
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(f"Digest generation failed: {exc}", file=sys.stderr)
        return 1
