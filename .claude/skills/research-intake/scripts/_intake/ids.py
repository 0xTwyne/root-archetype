"""Stable live/merged identity lookup and deterministic redirect maps."""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from . import formats

_ID = re.compile(r"([A-Za-z][A-Za-z0-9_-]*?)-(\d+)\Z")


def canonical_id(value: str) -> str:
    if not isinstance(value, str) or not (match := _ID.fullmatch(value)):
        raise ValueError(f"invalid intake ID {value!r}")
    return f"{match[1]}-{int(match[2])}"


def id_sort_key(value: str) -> tuple[str, int, str]:
    match = _ID.fullmatch(value)
    if not match:
        raise ValueError(f"invalid intake ID {value!r}")
    return match[1], int(match[2]), value


def build_maps(entries: list[dict]) -> tuple[dict[str, dict], dict[str, str]]:
    if not isinstance(entries, list):
        raise ValueError("index must be a list of objects")
    live, absorbed, identities, merged_keys = {}, {}, {}, set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("index entry must be an object")
        eid = entry.get("id")
        key = canonical_id(eid)
        if key in identities:
            raise ValueError(f"duplicate live identity {eid!r} / {identities[key]!r}")
        identities[key] = eid
        live[eid] = entry
    for eid, entry in live.items():
        merged = entry.get("merged_ids", [])
        if not isinstance(merged, list):
            raise ValueError(f"{eid}: merged_ids must be a list")
        for mid in merged:
            key = canonical_id(mid)
            if key in identities:
                raise ValueError(f"merged ID {mid!r} is also live (reuse or redirect cycle)")
            if key in merged_keys:
                raise ValueError(f"duplicate merged identity {mid!r}")
            merged_keys.add(key)
            absorbed[mid] = eid
    # Keep traversal explicit so any future redirect adapter inherits cycle refusal.
    for mid in absorbed:
        seen, current = set(), mid
        while current in absorbed:
            if current in seen:
                raise ValueError(f"merge redirect cycle at {current}")
            seen.add(current)
            current = absorbed[current]
        if current not in live:
            raise ValueError(f"merge redirect {mid} has no live terminal")
    return live, absorbed


def default_index(root: Path | None = None) -> Path:
    root = Path(root) if root else Path(__file__).resolve().parents[5]
    from validate_intake import _resolve_knowledge_dir
    know = _resolve_knowledge_dir(root)
    if know:
        return know / "wiki/research/intake_index.yaml"
    return root / "research/intake_index.yaml"


def load(index: Path | None = None) -> tuple[dict, dict]:
    return build_maps(formats.load_index_entries(index or default_index())[0])


def resolve_id(wanted: str, live: dict | list, absorbed: dict | None = None) -> tuple[str, str | None]:
    if isinstance(live, list):
        live, absorbed = build_maps(live)
    absorbed = absorbed or {}
    key = canonical_id(wanted)
    for eid in live:
        if canonical_id(eid) == key:
            return "LIVE", eid
    for mid, survivor in absorbed.items():
        if canonical_id(mid) == key:
            seen = set()
            while survivor in absorbed:
                if survivor in seen:
                    raise ValueError("merge redirect cycle")
                seen.add(survivor)
                survivor = absorbed[survivor]
            if survivor not in live:
                raise ValueError("merge redirect has no live terminal")
            return "MERGED", survivor
    return "UNKNOWN", None


def _why(survivor: dict, wanted: str) -> str:
    for note in survivor.get("merge_history") or []:
        if wanted in str(note):
            return " ".join(str(note).split())
    return ""


def _cell(value) -> str:
    return " ".join(str(value or "").split()).replace("|", r"\|")


def render_map(live: dict | list, absorbed: dict | None = None) -> str:
    if isinstance(live, list):
        live, absorbed = build_maps(live)
    absorbed = absorbed or {}
    lines = ["# Intake merge map", "", "Generated from surviving entries' `merged_ids`; do not edit by hand.",
             "Historical citations retain their original meaning; inspect context before repointing them.", "",
             "| Removed | Resolves to | Title | Merge evidence |", "|---|---|---|---|"]
    for mid, survivor in sorted(absorbed.items(), key=lambda row: id_sort_key(row[0])):
        entry = live[survivor]
        lines.append(f"| `{mid}` | [`{survivor}`](intake_index.yaml) | {_cell(entry.get('title'))} | {_cell(_why(entry, mid))} |")
    if not absorbed:
        lines += ["", "No entries have been merged."]
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("intake_id", nargs="?")
    parser.add_argument("--index", type=Path)
    parser.add_argument("--root", type=Path)
    parser.add_argument("--map", "--map-file", dest="map_file", type=Path)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--write-map", action="store_true")
    modes.add_argument("--check-map", action="store_true")
    modes.add_argument("--audit", action="store_true")
    args = parser.parse_args(argv)
    try:
        index = args.index or default_index(args.root)
        live, absorbed = load(index)
        map_path = args.map_file or index.with_name("intake_merge_map.md")
        if args.write_map or args.check_map:
            text = render_map(live, absorbed)
            if args.check_map:
                if not map_path.is_file() or map_path.read_bytes() != text.encode("utf-8"):
                    print("merge map: STALE", file=sys.stderr)
                    return 1
                print("merge map: current")
            else:
                map_path.parent.mkdir(parents=True, exist_ok=True)
                map_path.write_text(text, encoding="utf-8")
                print(f"wrote {map_path}")
            return 0
        if args.audit:
            print("removed\tsurvivor\tmerge_evidence")
            for mid in sorted(absorbed, key=id_sort_key):
                survivor = absorbed[mid]
                print(f"{mid}\t{survivor}\t{_why(live[survivor], mid)}")
            return 0
        if not args.intake_id:
            parser.error("provide an ID or --write-map/--check-map/--audit")
        status, survivor = resolve_id(args.intake_id, live, absorbed)
        print(f"{args.intake_id}: {status}" + (f" -> {survivor}" if status == "MERGED" else ""))
        if survivor:
            print("  " + str(live[survivor].get("title", "")))
            if status == "MERGED" and (why := _why(live[survivor], args.intake_id)):
                print("  why: " + why)
        return 1 if status == "UNKNOWN" else 0
    except (OSError, ValueError) as exc:
        print(f"ID resolution failed: {exc}", file=sys.stderr)
        return 1
