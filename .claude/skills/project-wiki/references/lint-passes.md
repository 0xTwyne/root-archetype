# Lint Passes Reference

Detailed documentation for each lint pass in `python3 scripts/knowledge.py lint`.

## Pass 1: Orphan Handoff Detection

- **Severity:** WARNING
- **Logic:** Compare active handoff files in `repos/<log_repo>/notes/*/handoffs/active/` against links in `notes/handoffs/INDEX.md`.
- **Fix:** Run `bash scripts/build-indexes.sh` (`python3 scripts/knowledge.py index`).

## Pass 2: Stale Active Handoffs

- **Severity:** WARNING (`> 14d` default), ERROR (`> 30d` default)
- **Logic:** Uses `git log -1 --format=%ct` on each active handoff (falling back to file mtime only for untracked files, so fresh clones never reset dates). Override via `--aging-days` / `--stale-days`.
- **Fix:** Advance the handoff, record current state, or move to `handoffs/completed/`.

## Pass 3: Contradictory Status

- **Severity:** ERROR (`active/` file declaring `completed`/`archived`/`done`), WARNING (`completed/` file declaring `active`/`in progress`)
- **Logic:** Inspects `**Status**: ...` in each handoff file.
- **Fix:** Move the file to the matching directory or update its `**Status**:` line.

## Pass 4: Broken Relative Cross-References

- **Severity:** ERROR
- **Logic:** Checks local relative `[text](path.md)` links inside active handoffs resolve on disk. External URLs (`http://`, `https://`) and anchors (`#...`) are skipped.
- **Fix:** Correct or remove the broken link.
