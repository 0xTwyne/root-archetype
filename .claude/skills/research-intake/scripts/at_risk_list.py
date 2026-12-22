#!/usr/bin/env python3
"""Report heuristic intake re-verification risks as deterministic TSV."""
from __future__ import annotations
import argparse
import re
import sys
from pathlib import Path
from _intake import formats
from _intake.ids import default_index, id_sort_key

KEYS = ("notes", "dive_corrections", "dive_notes", "source_revision", "source_fetch_gaps",
        "unverifiable_from_stage2", "verification_notes")
BAD = re.compile(r"webfetch|digest|abs page", re.I)
GOOD = re.compile(r"\bPDF\b|pages?\b|Table|\bEq\b|\bline|clone|§|Section|Appendix|Figure|html|sha", re.I)


def risk_rows(entries: list[dict]) -> list[tuple[str, str, str, str, str]]:
    rows = []
    for entry in entries:
        state = entry.get("verification", entry.get("veracity"))
        if state not in ("dive-verified", "dive-overturned"):
            continue
        text = " ".join(str(entry.get(key, "")) for key in KEYS)
        risks = (not entry.get("claim_anchors"), bool(BAD.search(text)),
                 entry.get("read_depth") not in ("FULL", "PARTIAL") and not GOOD.search(text))
        flags = "".join(k for k, value in zip("ABC", risks) if value)
        if flags:
            rows.append((entry["id"], str(entry.get("ingested_date", entry.get("date", ""))),
                         state, str(entry.get("verdict", "")), flags))
    return sorted(rows, key=lambda row: id_sort_key(row[0]))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("index_path", nargs="?", type=Path)
    parser.add_argument("--index", type=Path)
    parser.add_argument("--root", type=Path)
    parser.add_argument("--fail-on-risk", action="store_true")
    args = parser.parse_args(argv)
    try:
        entries, _ = formats.load_index_entries(args.index or args.index_path or default_index(args.root))
        rows = risk_rows(entries)
        print("id\tingested\tverification\tverdict\tflags")
        for row in rows:
            print("\t".join(" ".join(value.split()) for value in row))
        dived = sum(e.get("verification", e.get("veracity")) in ("dive-verified", "dive-overturned") for e in entries)
        counts = " ".join(f"{flag}={sum(flag in row[4] for row in rows)}" for flag in "ABC")
        print(f"# dived={dived} at_risk={len(rows)} {counts}", file=sys.stderr)
        return int(args.fail_on_risk and bool(rows))
    except (OSError, ValueError, KeyError) as exc:
        print(f"Risk inventory failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
