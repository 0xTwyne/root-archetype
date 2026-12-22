#!/usr/bin/env python3
"""Check a repository revision before a dive; linked worktrees are opt-in."""
from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path


GIT_TIMEOUT = 30


def _git(root: Path, *args: str) -> tuple[int, str]:
    try:
        process = subprocess.run(["git", "-C", str(root), *args], capture_output=True,
                                 text=True, timeout=GIT_TIMEOUT)
        return process.returncode, process.stdout.strip()
    except subprocess.TimeoutExpired:
        return 124, "git_timeout"
    except OSError:
        return 127, "git_unavailable"


def preflight(root: Path, upstream: str = "origin/main", *, require_worktree: bool = False,
              fetch: bool = False) -> tuple[bool, str, str | None]:
    root = Path(root)
    rc, top = _git(root, "rev-parse", "--show-toplevel")
    if rc:
        return False, "not_a_git_root" if rc not in {124, 127} else top, None
    if root.resolve() != Path(top).resolve():
        return False, "not_repository_toplevel", None
    rc, head = _git(root, "rev-parse", "--verify", "HEAD")
    if rc:
        return False, "no_head", None
    if require_worktree:
        rc1, gitdir = _git(root, "rev-parse", "--absolute-git-dir")
        rc2, common = _git(root, "rev-parse", "--path-format=absolute", "--git-common-dir")
        if rc1 or rc2:
            return False, "git_dir_unresolvable", head
        if Path(gitdir).resolve() == Path(common).resolve():
            return False, "shared_clone_not_lane_worktree", head
    if not upstream or upstream.startswith("-"):
        return False, "invalid_upstream", head
    if fetch:
        remote = upstream.split("/", 1)[0]
        if remote.startswith("-"):
            return False, "invalid_upstream", head
        rc, _ = _git(root, "fetch", "-q", "--", remote)
        if rc:
            return False, f"fetch_failed:{remote}:rc={rc}", head
    rc, behind = _git(root, "rev-list", "--count", f"HEAD..{upstream}", "--")
    if rc:
        return False, f"upstream_unresolvable:{upstream}", head
    try:
        count = int(behind)
    except ValueError:
        return False, "invalid_revision_count", head
    if count:
        return False, f"head_behind_{upstream}_by_{count}", head
    return True, "ok", head


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", "--root", type=Path, default=Path.cwd(), dest="repo")
    parser.add_argument("--upstream", default="origin/main")
    parser.add_argument("--require-worktree", action=argparse.BooleanOptionalAction, default=False)
    parser.add_argument("--fetch", action="store_true", help="fetch upstream and refuse on fetch failure")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    ok, reason, head = preflight(args.repo, args.upstream, require_worktree=args.require_worktree, fetch=args.fetch)
    if args.json:
        print(json.dumps({"ok": ok, "reason": reason, "lane_head": head, "head": head,
                          "repo": str(args.repo.resolve()), "upstream": args.upstream,
                          "require_worktree": args.require_worktree}, indent=2, allow_nan=False))
    else:
        print(f"{'OK' if ok else 'REFUSED'}: {reason}" + (f" lane_head={head}" if head else ""))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
