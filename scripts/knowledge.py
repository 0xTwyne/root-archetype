#!/usr/bin/env python3
"""Unified, stdlib-only knowledge repo CLI for root-archetype projects.

Replaces separate bash indexers and PyYAML-dependent wiki scripts with one
dependency-free tool that works identically from the governance root or from
inside the knowledge repo itself.

Subcommands:
    index    Rebuild progress, notes, handoffs, and wiki indexes + STALENESS.md
    query    Search compiled wiki articles, handoffs, deep-dives, and intake
    lint     Check handoff hygiene (orphans, staleness via git, status, links)
    sources  List progress/handoff/plan/research sources changed since .last_compile
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SKIP_WIKI_FILES = {"INDEX.md", "STALENESS.md", "USAGE.md", "schema.md", "README.md", ".gitkeep"}
SKIP_NOTE_FILES = {"INDEX.md", "README.md", ".gitkeep"}


def _find_roots(explicit_knowledge: str | None = None) -> tuple[Path, Path]:
    """Return (project_root, knowledge_root)."""
    here = Path(__file__).resolve()
    # Case 1: invoked as <root>/scripts/knowledge.py
    candidate = here.parent.parent
    if explicit_knowledge:
        return candidate, Path(explicit_knowledge).resolve()

    env_log = os.environ.get("ARCHETYPE_LOG_REPO", "").strip()
    if env_log and Path(env_log).is_dir():
        return candidate, Path(env_log).resolve()

    manifest = candidate / ".archetype-manifest.json"
    if manifest.is_file():
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
            log_name = data.get("log_repo_name", "")
            if log_name and (candidate / "repos" / log_name).is_dir():
                return candidate, (candidate / "repos" / log_name).resolve()
        except (ValueError, OSError):
            pass

    # Case 2: invoked as <root>/repos/<knowledge>/scripts/knowledge.py
    if candidate.parent.name == "repos" and (candidate.parent.parent / ".archetype-manifest.json").is_file():
        return candidate.parent.parent.resolve(), candidate.resolve()
    if candidate.parent.name == "repos" and (candidate.parent.parent / "AGENTS.md").is_file():
        return candidate.parent.parent.resolve(), candidate.resolve()

    return candidate.resolve(), candidate.resolve()


def _git_output(repo: Path, args: list[str]) -> str:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if proc.returncode == 0:
            return proc.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return ""


_SHALLOW_CACHE: dict[Path, bool] = {}
_BATCH_DATE_CACHE: dict[tuple[Path, str], tuple[dict[str, str], dict[str, str]]] = {}


def _is_shallow_repo(repo: Path) -> bool:
    key = repo.resolve()
    if key not in _SHALLOW_CACHE:
        _SHALLOW_CACHE[key] = _git_output(key, ["rev-parse", "--is-shallow-repository"]) == "true"
    return _SHALLOW_CACHE[key]


def _git_batch_dates(repo: Path, subdir: str = ".") -> tuple[dict[str, str], dict[str, str]]:
    """Return (last_dates, first_dates) for repo-relative paths via one git log walk."""
    key = (repo.resolve(), subdir)
    if key in _BATCH_DATE_CACHE:
        return _BATCH_DATE_CACHE[key]
    last_dates: dict[str, str] = {}
    first_dates: dict[str, str] = {}
    if _is_shallow_repo(repo):
        _BATCH_DATE_CACHE[key] = (last_dates, first_dates)
        return last_dates, first_dates
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), "log", "--format=__DATE__%cs", "--name-only", "--", subdir],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if proc.returncode == 0:
            cur_date = ""
            for raw in proc.stdout.splitlines():
                if raw.startswith("__DATE__"):
                    cur_date = raw[len("__DATE__"):].strip()
                elif raw and cur_date:
                    if raw not in last_dates:
                        last_dates[raw] = cur_date
                    first_dates[raw] = cur_date
    except (OSError, subprocess.SubprocessError):
        pass
    _BATCH_DATE_CACHE[key] = (last_dates, first_dates)
    return last_dates, first_dates


def _mtime_date(path: Path) -> str:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).strftime("%Y-%m-%d")
    except OSError:
        return "unknown"


def _git_last_date(repo: Path, path: Path) -> str:
    if not _is_shallow_repo(repo):
        out = _git_output(repo, ["log", "-1", "--format=%cs", "--", str(path)])
        if out:
            return out
    return _mtime_date(path)


def _git_created_date(repo: Path, path: Path) -> str:
    if not _is_shallow_repo(repo):
        out = _git_output(repo, ["log", "--diff-filter=A", "--format=%ad", "--date=short", "--", str(path)])
        if out:
            return out.splitlines()[-1].strip()
    return _git_last_date(repo, path)


def _git_last_epoch(repo: Path, path: Path) -> float:
    out = _git_output(repo, ["log", "-1", "--format=%ct", "--", str(path)])
    if out and out.isdigit():
        return float(out)
    try:
        return path.stat().st_mtime
    except OSError:
        return time.time()


def _write_if_changed(path: Path, content: str, ignore_prefix: tuple[str, ...] = ()) -> bool:
    """Write file only when non-timestamp content differs. Returns True if written."""
    def _strip(text: str) -> list[str]:
        return [
            ln for ln in text.splitlines()
            if not any(ln.startswith(p) for p in ignore_prefix)
        ]

    if path.is_file():
        try:
            existing = path.read_text(encoding="utf-8")
            if _strip(existing) == _strip(content):
                return False
        except OSError:
            pass
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return True


def _parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Minimal stdlib YAML frontmatter parser supporting scalars and lists."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text
    end = -1
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end = i
            break
    if end < 0:
        return {}, text

    fm: dict[str, Any] = {}
    current_list_key: str | None = None
    for raw in lines[1:end]:
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if current_list_key and re.match(r"^\s+-\s+", raw):
            item = re.sub(r"^\s+-\s+", "", raw).strip().strip('"').strip("'")
            fm[current_list_key].append(item)
            continue
        current_list_key = None
        if ":" not in raw:
            continue
        key, _, val = raw.partition(":")
        key = key.strip()
        val = val.strip()
        if not val:
            fm[key] = []
            current_list_key = key
        elif val.startswith("[") and val.endswith("]"):
            inner = val[1:-1].strip()
            fm[key] = [
                x.strip().strip('"').strip("'")
                for x in inner.split(",")
                if x.strip()
            ]
        else:
            fm[key] = val.strip('"').strip("'")

    body = "\n".join(lines[end + 1 :])
    return fm, body


def _parse_simple_yaml_list(path: Path) -> list[dict[str, Any]]:
    """Parse a flat YAML list of dicts (intake_index.yaml) using stdlib only."""
    if not path.is_file():
        return []
    raw_text = path.read_text(encoding="utf-8")
    if raw_text.lstrip().startswith(("{", "[")):
        def unique_object(pairs):
            value = {}
            for key, item in pairs:
                if key in value:
                    raise ValueError(f"duplicate intake JSON key: {key}")
                value[key] = item
            return value

        def reject_constant(value):
            raise ValueError(f"invalid intake JSON constant: {value}")

        data = json.loads(raw_text, object_pairs_hook=unique_object, parse_constant=reject_constant)
        entries = data.get("entries") if isinstance(data, dict) else data
        if not isinstance(entries, list) or not all(isinstance(item, dict) for item in entries):
            raise ValueError("intake JSON must be a list of objects or an entries envelope")
        return entries
    entries: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if re.match(r"^entries:\s*$", raw):
            continue
        m_item = re.match(r"^\s*-\s+([A-Za-z0-9_-]+):\s*(.*)$", raw)
        if m_item:
            if cur:
                entries.append(cur)
            cur = {}
            k, v = m_item.group(1), m_item.group(2).strip()
            cur[k] = _parse_yaml_val(v)
            continue
        if cur is not None:
            m_kv = re.match(r"^\s+([A-Za-z0-9_-]+):\s*(.*)$", raw)
            if m_kv:
                k, v = m_kv.group(1), m_kv.group(2).strip()
                cur[k] = _parse_yaml_val(v)
    if cur:
        entries.append(cur)
    return entries


def _parse_yaml_val(v: str) -> Any:
    if v.startswith("[") and v.endswith("]"):
        inner = v[1:-1].strip()
        return [x.strip().strip('"').strip("'") for x in inner.split(",") if x.strip()]
    low = v.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    return v.strip('"').strip("'")


def _first_h1(text: str, fallback: str) -> str:
    m = re.search(r"^#\s+(.+)$", text, re.MULTILINE)
    return m.group(1).strip() if m else fallback


# ---------------------------------------------------------------------------
# Subcommand: index
# ---------------------------------------------------------------------------

def _build_progress_index(know: Path) -> str:
    prog_dir = know / "logs" / "progress"
    if not prog_dir.is_dir():
        return "progress: skipped (no logs/progress/)"
    reports = sorted(
        p for p in prog_dir.rglob("*.md")
        if p.name not in SKIP_NOTE_FILES
    )
    if not reports:
        return "progress: 0 reports"

    cutoff = (datetime.now(timezone.utc) - timedelta(days=14)).strftime("%Y-%m-%d")
    entries: list[tuple[str, str, str, str]] = []
    users: set[str] = set()
    for rep in reports:
        rel_rep = rep.relative_to(prog_dir)
        user = rel_rep.parts[0] if len(rel_rep.parts) > 1 else "unknown"
        users.add(user)
        dt = rep.stem.split("_")[0]
        text = rep.read_text(encoding="utf-8", errors="replace")
        summary = ""
        in_sec = False
        for ln in text.splitlines():
            if re.match(r"^##\s+(Wrap-up|Checkpoint|Session)", ln):
                in_sec = True
                continue
            if in_sec:
                s = ln.strip()
                if not s or s.startswith("#"):
                    continue
                summary = re.sub(r"^-\s*", "", s)
                break
        if not summary:
            summary = _first_h1(text, rep.stem)
        if len(summary) > 120:
            summary = summary[:117] + "..."
        entries.append((dt, user, rel_rep.as_posix(), summary.replace("|", "\\|")))

    entries.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
    recent = [e for e in entries if e[0] >= cutoff]
    older = len(entries) - len(recent)

    lines = [
        "# Progress Report Index",
        "",
        f"*Auto-generated: {date.today().isoformat()} | {len(entries)} total reports across {len(users)} users*",
        "",
        "## Recent Reports (last 14 days)",
        "",
    ]
    if recent:
        lines.extend(["| Date | User | Summary |", "|------|------|---------|"])
        for dt, user, rel_link, summary in recent:
            lines.append(f"| {dt} | {user} | [{summary}]({rel_link}) |")
    else:
        lines.append("No reports in the last 14 days.")
    if older:
        lines.extend(["", "## Older Reports", "", f"{older} report(s) older than 14 days in `logs/progress/<user>/`."])
    lines.append("")

    _write_if_changed(prog_dir / "INDEX.md", "\n".join(lines), ignore_prefix=("*Auto-generated:",))
    return f"progress: {len(recent)} recent, {older} older"


def _build_notes_index(know: Path) -> str:
    notes_dir = know / "notes"
    if not notes_dir.is_dir():
        return "notes: skipped (no notes/)"
    if _is_shallow_repo(know):
        print("knowledge index: shallow clone detected — skipping notes/INDEX.md date rewrite", file=sys.stderr)
        return "notes: skipped (shallow clone)"

    last_dates, _ = _git_batch_dates(know, "notes")
    rows: list[tuple[str, str, str, str, str]] = []
    for f in sorted(notes_dir.rglob("*.md")):
        if f.name in SKIP_NOTE_FILES:
            continue
        rel = f.relative_to(notes_dir)
        parts = rel.parts
        if len(parts) == 1:
            user, cat = "_shared", "root"
        else:
            user = parts[0]
            if user == "handoffs":
                continue
            cat = "/".join(parts[1:-1]) or "general"
        text = f.read_text(encoding="utf-8", errors="replace")
        title = _first_h1(text, f.stem)[:100].replace("|", "\\|")
        repo_rel = f.relative_to(know).as_posix()
        mod = last_dates.get(repo_rel) or _mtime_date(f)
        rows.append((user, cat, mod, rel.as_posix(), title))

    rows.sort(key=lambda r: (r[0], r[2]), reverse=False)
    # Group by user, newest first inside each user
    by_user: dict[str, list[tuple[str, str, str, str]]] = {}
    for user, cat, mod, rel_p, title in rows:
        by_user.setdefault(user, []).append((cat, mod, rel_p, title))
    real_users = [u for u in by_user if u != "_shared"]

    lines = [
        "# Notes Index",
        "",
        f"*Auto-generated: {date.today().isoformat()} | {len(rows)} notes across {len(real_users)} users*",
        "",
    ]
    for user in sorted(by_user):
        heading = "Shared" if user == "_shared" else user
        lines.extend([
            f"## {heading}",
            "",
            "| Category | Updated | File | Title |",
            "|----------|---------|------|-------|",
        ])
        for cat, mod, rel_p, title in sorted(by_user[user], key=lambda x: x[1], reverse=True):
            lines.append(f"| {cat} | {mod} | [{rel_p}]({rel_p}) | {title} |")
        lines.append("")

    _write_if_changed(notes_dir / "INDEX.md", "\n".join(lines), ignore_prefix=("*Auto-generated:",))
    return f"notes: {len(rows)} notes across {len(real_users)} users"


def _build_handoff_index(know: Path) -> str:
    notes_dir = know / "notes"
    if not notes_dir.is_dir():
        return "handoffs: skipped"

    _, first_dates = _git_batch_dates(know, "notes")
    entries: list[dict[str, str]] = []
    for f in sorted(notes_dir.rglob("*.md")):
        if f.name in SKIP_NOTE_FILES:
            continue
        rel = f.relative_to(notes_dir)
        parts = rel.parts
        if len(parts) < 3 or parts[1] != "handoffs":
            continue
        user = parts[0]
        if user == "handoffs":
            continue
        text = f.read_text(encoding="utf-8", errors="replace")
        if "completed" in parts[2:-1]:
            status = "completed"
        elif "active" in parts[2:-1]:
            status = "active"
        else:
            m_st = re.search(r"^\*\*Status\*\*:\s*(.+)$", text, re.MULTILINE)
            st = m_st.group(1).strip().lower() if m_st else "active"
            if any(k in st for k in ("completed", "complete", "done")):
                status = "completed"
            elif "blocked" in st:
                status = "blocked"
            else:
                status = "active"

        title = _first_h1(text, f.name)
        m_cr = re.search(r"^\*\*Created\*\*:\s*([0-9]{4}-[0-9]{2}-[0-9]{2})", text, re.MULTILINE)
        m_fn = re.match(r"^([0-9]{4}-[0-9]{2}-[0-9]{2})_", f.name)
        if m_cr:
            created = m_cr.group(1)
        elif m_fn:
            created = m_fn.group(1)
        else:
            repo_rel = f.relative_to(know).as_posix()
            created = first_dates.get(repo_rel) or _mtime_date(f)

        entries.append({
            "user": user,
            "status": status,
            "created": created,
            "title": title,
            "link": f"../{rel.as_posix()}",
        })

    users = sorted({e["user"] for e in entries})
    lines = [
        "# Handoff Index",
        "",
        "> Auto-generated by `scripts/knowledge.py index`. Do not edit manually.",
        f"> Last updated: {datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}",
    ]
    for user in users:
        lines.extend(["", f"## {user}"])
        for group in ("active", "blocked", "completed"):
            grp = [e for e in entries if e["user"] == user and e["status"] == group]
            if grp:
                lines.extend(["", f"### {group.capitalize()}", ""])
                for e in grp:
                    lines.append(f"- [{e['title']}]({e['link']}) — {e['created']}")
    lines.append("")

    idx = notes_dir / "handoffs" / "INDEX.md"
    _write_if_changed(idx, "\n".join(lines), ignore_prefix=("> Last updated:",))
    return f"handoffs: {len(entries)} entries, {len(users)} users"


def _build_wiki_index(root: Path, know: Path) -> str:
    wiki_dir = know / "wiki"
    if not wiki_dir.is_dir():
        return "wiki: skipped (no wiki/)"
    if _is_shallow_repo(know):
        print("knowledge index: shallow clone detected — skipping wiki/STALENESS.md & wiki/INDEX.md date rewrite", file=sys.stderr)
        return "wiki: skipped (shallow clone)"

    know_resolved = know.resolve()
    know_last_dates, _ = _git_batch_dates(know_resolved, ".")
    articles: list[dict[str, Any]] = []
    stale_items: list[tuple[str, str, str, list[tuple[str, str]]]] = []
    scope_map: dict[str, list[tuple[str, str]]] = {}

    for f in sorted(wiki_dir.rglob("*.md")):
        if f.name in SKIP_WIKI_FILES:
            continue
        rel = f.relative_to(wiki_dir).as_posix()
        # Skip raw research deep-dives from compiled wiki index
        if rel.startswith("research/deep-dives/") and not rel.startswith("research/deep-dives/intake-digests/"):
            continue
        text = f.read_text(encoding="utf-8", errors="replace")
        fm, _ = _parse_frontmatter(text)
        title = str(fm.get("title") or _first_h1(text, f.stem))
        category = str(fm.get("category") or "uncategorized")
        updated = str(fm.get("updated") or "unknown")
        tags = fm.get("tags") or []
        if isinstance(tags, str):
            tags = [t.strip() for t in tags.split(",") if t.strip()]
        scope = fm.get("scope") or []
        if isinstance(scope, str):
            scope = [s.strip() for s in scope.split(",") if s.strip()]
        sources = fm.get("sources") or []
        if isinstance(sources, str):
            sources = [s.strip() for s in sources.split(",") if s.strip()]

        changed_sources: list[tuple[str, str]] = []
        if re.match(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$", updated):
            for src in sources:
                if not src or src.startswith(("http://", "https://")):
                    continue
                resolved = (f.parent / src).resolve()
                if not resolved.is_file():
                    resolved = (root / src).resolve()
                if not resolved.is_file():
                    continue
                try:
                    know_rel = resolved.relative_to(know_resolved).as_posix()
                    src_date = know_last_dates.get(know_rel, "")
                except ValueError:
                    if _is_shallow_repo(resolved.parent):
                        continue
                    src_date = _git_output(resolved.parent, ["log", "-1", "--format=%cs", "--", str(resolved)])
                if src_date and src_date > updated:
                    changed_sources.append((src, src_date))

        status = "STALE" if changed_sources else "FRESH"
        if changed_sources:
            stale_items.append((updated, rel, title, changed_sources))

        for s in scope:
            scope_map.setdefault(s, []).append((title, rel))

        dir_label = str(Path(rel).parent.as_posix())
        if dir_label == ".":
            dir_label = "root"
        articles.append({
            "dir": dir_label,
            "category": category,
            "title": title,
            "rel": rel,
            "tags": ", ".join(tags),
            "updated": updated,
            "status": status,
        })

    today_str = date.today().isoformat()
    if not articles:
        idx_text = "\n".join([
            "# Wiki Index",
            "",
            "*Auto-generated by `scripts/knowledge.py index` — do not edit by hand.*",
            "",
            "No articles yet. Create one with `/project-wiki create <topic>`, or compile from session logs with `/project-wiki compile`. See [schema.md](schema.md).",
            "",
        ])
        stale_text = "\n".join([
            "# Wiki Staleness Report",
            "",
            "*Auto-generated by `scripts/knowledge.py index` — do not edit by hand.*",
            "",
            "No articles yet, so nothing can be stale.",
            "",
        ])
        _write_if_changed(wiki_dir / "INDEX.md", idx_text)
        _write_if_changed(wiki_dir / "STALENESS.md", stale_text)
        return "wiki: 0 articles"

    idx_lines = [
        "# Wiki Index",
        "",
        "*Auto-generated by `scripts/knowledge.py index` — do not edit by hand.*",
        "",
        f"{len(articles)} articles | {len(stale_items)} stale | updated {today_str}",
        "",
    ]
    by_dir: dict[str, list[dict[str, Any]]] = {}
    for a in articles:
        by_dir.setdefault(a["dir"], []).append(a)
    for d in sorted(by_dir):
        idx_lines.extend([
            f"### {d}/",
            "",
            "| Article | Category | Tags | Updated | Status |",
            "|---------|----------|------|---------|--------|",
        ])
        for a in sorted(by_dir[d], key=lambda x: x["title"].lower()):
            mark = "**STALE**" if a["status"] == "STALE" else "FRESH"
            idx_lines.append(
                f"| [{a['title']}]({a['rel']}) | {a['category']} | {a['tags']} | {a['updated']} | {mark} |"
            )
        idx_lines.append("")

    if scope_map:
        idx_lines.extend(["## Scope Lookup", "", "Which articles cover which repo.", ""])
        for repo in sorted(scope_map):
            idx_lines.extend([f"**{repo}**", ""])
            for title, rel in sorted(scope_map[repo], key=lambda x: x[0].lower()):
                idx_lines.append(f"- [{title}]({rel})")
            idx_lines.append("")

    stale_lines = [
        "# Wiki Staleness Report",
        "",
        "*Auto-generated by `scripts/knowledge.py index` — do not edit by hand.*",
        "",
        "An article is STALE when a frontmatter source has a git commit newer than `updated:`. Consumed by `/project-wiki refresh`.",
        "",
    ]
    if not stale_items:
        stale_lines.append(f"All {len(articles)} articles are fresh as of {today_str}.")
    else:
        stale_lines.extend([f"{len(stale_items)} of {len(articles)} articles are stale as of {today_str}, stalest first.", ""])
        for updated, rel, title, srcs in sorted(stale_items, key=lambda x: (x[0], x[1])):
            stale_lines.extend([f"## [{title}]({rel})", "", f"Article `updated:` {updated} — sources modified since:", ""])
            for src, sdate in srcs:
                stale_lines.append(f"  - `{src}` changed {sdate}")
            stale_lines.append("")

    _write_if_changed(
        wiki_dir / "INDEX.md",
        "\n".join(idx_lines),
        ignore_prefix=(f"{len(articles)} articles |",),
    )
    _write_if_changed(
        wiki_dir / "STALENESS.md",
        "\n".join(stale_lines) + "\n",
        ignore_prefix=(f"All {len(articles)} articles are fresh", f"{len(stale_items)} of {len(articles)} articles are stale"),
    )
    return f"wiki: {len(articles)} articles ({len(stale_items)} stale)"


def cmd_index(root: Path, know: Path) -> int:
    msgs = [
        _build_progress_index(know),
        _build_notes_index(know),
        _build_handoff_index(know),
        _build_wiki_index(root, know),
    ]
    for m in msgs:
        print(f"knowledge index: {m}")
    return 0


# ---------------------------------------------------------------------------
# Subcommand: query
# ---------------------------------------------------------------------------

def _score_terms(terms: list[str], text: str) -> int:
    low = text.lower()
    score = 0
    for t in terms:
        if t in low:
            score += 1
    return score


def cmd_query(know: Path, query: str, category: str | None, max_results: int, human: bool) -> int:
    terms = [t.lower() for t in re.split(r"\s+", query.strip()) if len(t) > 1]
    if not terms:
        print("Query must contain at least one term (>1 char).", file=sys.stderr)
        return 2

    wiki_matches: list[dict[str, Any]] = []
    wiki_dir = know / "wiki"
    if wiki_dir.is_dir():
        for f in sorted(wiki_dir.rglob("*.md")):
            if f.name in SKIP_WIKI_FILES:
                continue
            rel = f.relative_to(wiki_dir).as_posix()
            if rel.startswith("research/deep-dives/") and not rel.startswith("research/deep-dives/intake-digests/"):
                continue
            text = f.read_text(encoding="utf-8", errors="replace")
            fm, body = _parse_frontmatter(text)
            if category and str(fm.get("category", "")) != category:
                continue
            title = str(fm.get("title") or _first_h1(text, f.stem))
            tags = " ".join(fm.get("tags") or []) if isinstance(fm.get("tags"), list) else str(fm.get("tags") or "")
            score = _score_terms(terms, title) * 3 + _score_terms(terms, tags) * 2 + _score_terms(terms, body)
            if score > 0:
                wiki_matches.append({
                    "path": f"wiki/{rel}",
                    "title": title,
                    "category": fm.get("category", "uncategorized"),
                    "updated": fm.get("updated", "unknown"),
                    "_score": score,
                })
    wiki_matches.sort(key=lambda x: x["_score"], reverse=True)
    wiki_matches = wiki_matches[:max_results]

    handoff_matches: list[dict[str, Any]] = []
    notes_dir = know / "notes"
    if notes_dir.is_dir():
        for f in sorted(notes_dir.rglob("*.md")):
            if f.name in SKIP_NOTE_FILES:
                continue
            rel = f.relative_to(notes_dir)
            if len(rel.parts) < 3 or rel.parts[1] != "handoffs":
                continue
            text = f.read_text(encoding="utf-8", errors="replace")
            score = _score_terms(terms, f.stem.replace("-", " ")) * 3 + _score_terms(terms, text[:600]) * 2 + _score_terms(terms, text)
            if score > 0:
                m_st = re.search(r"\*\*Status\*\*:\s*(.+)", text)
                handoff_matches.append({
                    "path": f"notes/{rel.as_posix()}",
                    "title": _first_h1(text, f.stem),
                    "status": m_st.group(1).strip()[:60] if m_st else "unknown",
                    "_score": score,
                })
    handoff_matches.sort(key=lambda x: x["_score"], reverse=True)
    handoff_matches = handoff_matches[:max_results]

    intake_matches: list[dict[str, Any]] = []
    idx_candidates = [wiki_dir / "research" / "intake_index.yaml"]
    if notes_dir.is_dir():
        idx_candidates.extend(sorted(notes_dir.glob("*/research/intake_index.yaml")))
    for idx_path in idx_candidates:
        for entry in _parse_simple_yaml_list(idx_path):
            if category:
                cats = entry.get("categories") or []
                if isinstance(cats, list) and category not in cats:
                    continue
            blob = " ".join(str(v) for v in entry.values())
            score = _score_terms(terms, str(entry.get("title", ""))) * 3 + _score_terms(terms, blob)
            if score > 0:
                intake_matches.append({
                    "title": entry.get("title"),
                    "source": entry.get("source"),
                    "date": entry.get("date"),
                    "categories": entry.get("categories"),
                    "index": str(idx_path.relative_to(know)),
                    "_score": score,
                })
    intake_matches.sort(key=lambda x: x["_score"], reverse=True)
    intake_matches = intake_matches[:max_results]

    result = {
        "query": query,
        "wiki_matches": wiki_matches,
        "handoff_matches": handoff_matches,
        "intake_matches": intake_matches,
        "totals": {
            "wiki": len(wiki_matches),
            "handoffs": len(handoff_matches),
            "intake": len(intake_matches),
        },
    }

    if human:
        print(f"Query: {query}\n")
        if wiki_matches:
            print(f"### Wiki Articles ({len(wiki_matches)})")
            for m in wiki_matches:
                print(f"  [{m['path']}] {m['title']} (category={m['category']}, updated={m['updated']}, score={m['_score']})")
            print()
        if handoff_matches:
            print(f"### Handoffs ({len(handoff_matches)})")
            for m in handoff_matches:
                print(f"  [{m['path']}] {m['title']} (status={m['status']}, score={m['_score']})")
            print()
        if intake_matches:
            print(f"### Research Intake ({len(intake_matches)})")
            for m in intake_matches:
                print(f"  [{m['index']}] {m['title']} ({m.get('date')}, score={m['_score']})")
            print()
        total = sum(result["totals"].values())
        print(f"Total: {total} match(es)")
    else:
        print(json.dumps(result, indent=2))
    return 0


# ---------------------------------------------------------------------------
# Subcommand: lint
# ---------------------------------------------------------------------------

def cmd_lint(know: Path, aging_days: int, stale_days: int) -> int:
    notes_dir = know / "notes"
    if not notes_dir.is_dir():
        print("Knowledge lint: no notes/ directory — nothing to check.")
        return 0

    active_files = sorted(notes_dir.glob("*/handoffs/active/*.md"))
    completed_files = sorted(notes_dir.glob("*/handoffs/completed/*.md"))
    if not active_files and not completed_files:
        print("Knowledge lint: no handoffs found — clean.")
        return 0

    issues: list[tuple[str, str, str]] = []
    agg_idx = notes_dir / "handoffs" / "INDEX.md"
    indexed_names: set[str] = set()
    if agg_idx.is_file():
        for link in re.findall(r"\[[^\]]*\]\(([^)]+\.md)\)", agg_idx.read_text(encoding="utf-8", errors="replace")):
            indexed_names.add(Path(link).name)

    now = time.time()
    done_re = re.compile(r"^(completed|archived|done)\b", re.IGNORECASE)
    active_re = re.compile(r"\b(active|in.progress)\b", re.IGNORECASE)

    for f in active_files:
        rel = f.relative_to(know).as_posix()
        text = f.read_text(encoding="utf-8", errors="replace")
        # 1. Orphan check
        if agg_idx.is_file() and f.name not in indexed_names:
            issues.append(("WARNING", rel, "Not referenced in notes/handoffs/INDEX.md (run scripts/build-indexes.sh)"))
        # 2. Staleness via git commit timestamp (clone-safe)
        age = int((now - _git_last_epoch(know, f)) / 86400)
        if age > stale_days:
            issues.append(("ERROR", rel, f"Stale active handoff ({age}d > {stale_days}d)"))
        elif age > aging_days:
            issues.append(("WARNING", rel, f"Aging active handoff ({age}d > {aging_days}d)"))
        # 3. Contradictory status
        m_st = re.search(r"\*\*Status\*\*:\s*(.+)", text)
        if m_st and done_re.search(m_st.group(1).strip()):
            issues.append(("ERROR", rel, f"In active/ but Status says '{m_st.group(1).strip()}' — move to completed/"))
        # 4. Broken relative markdown links
        for link in re.findall(r"\[[^\]]*\]\(([^)]+\.md)\)", text):
            if link.startswith(("http://", "https://", "#", "/")):
                continue
            if not (f.parent / link).resolve().exists():
                issues.append(("ERROR", rel, f"Broken link: {link}"))

    for f in completed_files:
        rel = f.relative_to(know).as_posix()
        text = f.read_text(encoding="utf-8", errors="replace")
        m_st = re.search(r"\*\*Status\*\*:\s*(.+)", text)
        if m_st:
            st = m_st.group(1).strip()
            if active_re.search(st) and not done_re.search(st):
                issues.append(("WARNING", rel, f"In completed/ but Status says '{st}'"))

    errs = [i for i in issues if i[0] == "ERROR"]
    warns = [i for i in issues if i[0] == "WARNING"]
    for sev, target, msg in issues:
        print(f"  [{sev}] {target}: {msg}")
    print(f"Knowledge lint: {len(errs)} error(s), {len(warns)} warning(s)")
    return 1 if errs else 0


# ---------------------------------------------------------------------------
# Subcommand: sources
# ---------------------------------------------------------------------------

def cmd_sources(know: Path, full: bool, since_str: str | None, user_filter: str | None, touch: bool) -> int:
    watermark = know / ".last_compile"
    since_ts = 0.0
    last_iso: str | None = None
    if not full:
        if since_str:
            since_ts = datetime.strptime(since_str, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()
        elif watermark.is_file():
            raw = watermark.read_text(encoding="utf-8").strip()
            if raw:
                last_iso = raw
                try:
                    since_ts = datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
                except ValueError:
                    since_ts = 0.0

    source_specs = [
        ("logs/progress", None, "progress"),
        ("notes", "handoffs/active", "handoff-active"),
        ("notes", "handoffs/completed", "handoff-completed"),
        ("notes", "plans", "plan"),
        ("notes", "research", "research"),
    ]
    sources: list[dict[str, Any]] = []
    seen: set[Path] = set()
    for base, sub, stype in source_specs:
        base_dir = know / base
        if not base_dir.is_dir():
            continue
        for udir in sorted(base_dir.iterdir()):
            if not udir.is_dir() or udir.name == "handoffs":
                continue
            if user_filter and udir.name != user_filter:
                continue
            scan_dir = (udir / sub) if sub else udir
            if not scan_dir.is_dir():
                continue
            for md in sorted(scan_dir.glob("*.md")):
                if md.name in SKIP_NOTE_FILES:
                    continue
                res = md.resolve()
                if res in seen:
                    continue
                seen.add(res)
                mtime = md.stat().st_mtime
                if mtime <= since_ts:
                    continue
                text = md.read_text(encoding="utf-8", errors="replace")
                sources.append({
                    "path": md.relative_to(know).as_posix(),
                    "user": udir.name,
                    "type": stype,
                    "modified": datetime.fromtimestamp(mtime, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "title": _first_h1(text, md.stem),
                })

    digest_dir = know / "wiki/research/deep-dives/intake-digests"
    if digest_dir.is_dir() and not user_filter:
        for md in sorted(digest_dir.rglob("*.md")):
            if md.name in SKIP_NOTE_FILES or md.resolve() in seen:
                continue
            seen.add(md.resolve())
            mtime = md.stat().st_mtime
            if mtime <= since_ts:
                continue
            text = md.read_text(encoding="utf-8", errors="replace")
            sources.append({
                "path": md.relative_to(know).as_posix(),
                "user": "shared",
                "type": "research-digest",
                "modified": datetime.fromtimestamp(mtime, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "title": _first_h1(text, md.stem),
            })

    if touch:
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        watermark.write_text(ts + "\n", encoding="utf-8")

    print(json.dumps({
        "knowledge_repo": str(know),
        "last_compile": last_iso,
        "total_new": len(sources),
        "sources": sources,
    }, indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Knowledge repo index, query, lint, and compile-source CLI")
    parser.add_argument("--knowledge-dir", help="Explicit knowledge repo path (overrides manifest)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("index", help="Rebuild progress, notes, handoff, and wiki indexes")

    p_q = sub.add_parser("query", help="Search compiled wiki, handoffs, and research intake")
    p_q.add_argument("query", help="Search terms")
    p_q.add_argument("--category", "-c", help="Filter by category")
    p_q.add_argument("--max-results", "-n", type=int, default=15)
    p_q.add_argument("--human", action="store_true")

    p_l = sub.add_parser("lint", help="Lint handoffs for orphans, staleness, contradictory status, broken links")
    p_l.add_argument("--aging-days", type=int, default=14)
    p_l.add_argument("--stale-days", type=int, default=30)

    p_s = sub.add_parser("sources", help="List source files modified since .last_compile")
    p_s.add_argument("--full", action="store_true")
    p_s.add_argument("--since", help="Override YYYY-MM-DD cutoff")
    p_s.add_argument("--user", help="Filter by username")
    p_s.add_argument("--touch", action="store_true", help="Update .last_compile watermark")

    args = parser.parse_args()
    root, know = _find_roots(args.knowledge_dir)

    if args.cmd == "index":
        return cmd_index(root, know)
    if args.cmd == "query":
        return cmd_query(know, args.query, args.category, args.max_results, args.human)
    if args.cmd == "lint":
        return cmd_lint(know, args.aging_days, args.stale_days)
    if args.cmd == "sources":
        return cmd_sources(know, args.full, args.since, args.user, args.touch)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
