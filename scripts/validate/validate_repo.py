#!/usr/bin/env python3
"""Consolidated repository integrity validator for root-archetype projects.

Checks:
1. Required governance directories and files exist (respecting solo vs team mode)
2. AGENTS.md exists, is <= 24,000 bytes (cross-harness ceiling), and CLAUDE.md resolves to it
3. Every hook command in .claude/settings.json references an existing script and timeout <= 120s
4. Local markdown links and backtick paths across all governance docs & skills resolve on disk
5. No references to retired paths (agents/skills/, generate-engine.sh)
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
AGENTS_MAX_BYTES = 24_000
SKILL_FRONTMATTER_MAX_BYTES = 8_000
VALID_HOOK_EVENTS = (
    "PreToolUse", "PostToolUse", "UserPromptSubmit",
    "SessionStart", "SubagentStart", "Stop", "SubagentStop",
)

REQUIRED_DIRS = [
    "agents/shared",
    "scripts/hooks",
    "scripts/githooks",
    "scripts/validate",
    "scripts/utils",
    ".claude/skills",
]

REQUIRED_FILES = [
    "AGENTS.md",
    "CLAUDE.md",
    ".claude/settings.json",
    ".github/CODEOWNERS",
    "secrets/.secretpaths",
    "scripts/githooks/pre-commit",
    "scripts/utils/scan-staged-secrets.sh",
    "scripts/knowledge.py",
]

RETIRED_LITERALS = [
    "agents/skills/",
    "generate-engine.sh",
    "SANGHA_SKIP_GUARDS",
]


def _collab_mode() -> str:
    manifest = REPO_ROOT / ".archetype-manifest.json"
    if manifest.is_file():
        try:
            mode = json.loads(manifest.read_text(encoding="utf-8")).get("collaboration_mode", "")
            if mode in ("solo", "team"):
                return mode
        except (ValueError, OSError):
            pass
    return "team" if (REPO_ROOT / "MAINTAINERS.json").is_file() else "solo"


def _gitignored(refs: list[str]) -> set[str]:
    if not refs:
        return set()
    try:
        proc = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "check-ignore", "--stdin"],
            input="\n".join(refs),
            capture_output=True,
            text=True,
            timeout=15,
        )
        if proc.returncode in (0, 1):
            return {ln.strip() for ln in proc.stdout.splitlines() if ln.strip()}
    except Exception:
        pass
    return set()


def check_structure() -> list[str]:
    errors: list[str] = []
    for d in REQUIRED_DIRS:
        if not (REPO_ROOT / d).is_dir():
            errors.append(f"Missing required directory: {d}/")
    for f in REQUIRED_FILES:
        if not (REPO_ROOT / f).exists():
            errors.append(f"Missing required file: {f}")

    if _collab_mode() == "team" and not (REPO_ROOT / "MAINTAINERS.json").is_file():
        errors.append("Team mode requires MAINTAINERS.json")

    agents_md = REPO_ROOT / "AGENTS.md"
    if agents_md.is_file():
        sz = agents_md.stat().st_size
        if sz > AGENTS_MAX_BYTES:
            errors.append(f"AGENTS.md is {sz} bytes (exceeds {AGENTS_MAX_BYTES}-byte cross-harness cap)")

    claude_md = REPO_ROOT / "CLAUDE.md"
    if claude_md.exists() and agents_md.exists():
        if claude_md.resolve() != agents_md.resolve():
            errors.append("CLAUDE.md must be a symlink to AGENTS.md (single source of truth)")

    return errors


def check_settings_hooks() -> list[str]:
    settings = REPO_ROOT / ".claude" / "settings.json"
    if not settings.is_file():
        return []
    errors: list[str] = []
    try:
        data = json.loads(settings.read_text(encoding="utf-8"))
    except ValueError as exc:
        return [f".claude/settings.json invalid JSON: {exc}"]

    hooks = data.get("hooks", {})
    for event_name, groups in hooks.items():
        if not isinstance(groups, list):
            continue
        for group in groups:
            if not isinstance(group, dict):
                continue
            for hook in group.get("hooks", []):
                if not isinstance(hook, dict):
                    continue
                timeout = hook.get("timeout")
                if isinstance(timeout, int) and timeout > 120:
                    errors.append(f".claude/settings.json [{event_name}]: timeout={timeout} exceeds 120s (unit is seconds)")
                cmd = hook.get("command", "")
                # Strip quotes and ${CLAUDE_PROJECT_DIR:-.}/ prefix properly
                for raw_tok in cmd.split():
                    tok = raw_tok.strip("\"'")
                    tok = re.sub(r"^\$\{?CLAUDE_PROJECT_DIR(?::-[^}]*)?\}?/", "", tok)
                    if tok.endswith((".sh", ".py")):
                        if not (REPO_ROOT / tok).is_file():
                            errors.append(f".claude/settings.json [{event_name}]: missing hook script '{tok}'")
    return errors


def _is_placeholder_ref(ref: str) -> bool:
    if any(c in ref for c in ("<", ">", "{", "}", "*", " ", "$")):
        return True
    if ref.startswith(("http://", "https://", "#", "~", "/")):
        return True
    if "YYYY" in ref or "your-" in ref or "my-" in ref or "example" in ref.lower():
        return True
    return False


def check_doc_references() -> list[str]:
    errors: list[str] = []
    doc_files: list[Path] = []
    for rel in ("AGENTS.md", "README.md", "scripts/hooks/README.md", "scripts/utils/README.md"):
        p = REPO_ROOT / rel
        if p.is_file() and not p.is_symlink():
            doc_files.append(p)
    for folder in ("agents/shared", "docs/guides"):
        d = REPO_ROOT / folder
        if d.is_dir():
            doc_files.extend(sorted(d.glob("*.md")))
    skills_dir = REPO_ROOT / ".claude" / "skills"
    if skills_dir.is_dir():
        doc_files.extend(sorted(skills_dir.glob("*/SKILL.md")))

    missing_refs: list[tuple[str, str]] = []
    for doc in doc_files:
        rel_doc = doc.relative_to(REPO_ROOT).as_posix()
        text = doc.read_text(encoding="utf-8", errors="replace")

        for retired in RETIRED_LITERALS:
            if retired in text:
                errors.append(f"{rel_doc}: contains retired reference '{retired}'")

        # Check markdown links [text](target)
        for target in re.findall(r"\[[^\]]*\]\(([^)]+)\)", text):
            target_clean = target.split("#", 1)[0].strip()
            if not target_clean or _is_placeholder_ref(target_clean):
                continue
            if (doc.parent / target_clean).exists() or (REPO_ROOT / target_clean).exists():
                continue
            missing_refs.append((rel_doc, target_clean))

        # Check explicit repo-rooted backtick paths containing a slash
        for ref in re.findall(r"`([^`]+/[^`]+\.(?:md|sh|py|json|yaml|yml))`", text):
            if _is_placeholder_ref(ref):
                continue
            # Skip knowledge-repo internal paths documented without repos/<name>/
            if ref.startswith(("logs/", "notes/", "wiki/", "repos/", "local/", "tmp/")):
                continue
            if (doc.parent / ref).exists() or (REPO_ROOT / ref).exists():
                continue
            missing_refs.append((rel_doc, ref))

    if missing_refs:
        ignored = _gitignored(sorted({r for _, r in missing_refs}))
        for src, ref in missing_refs:
            if ref in ignored:
                continue
            # Allow MAINTAINERS.json reference in solo-mode docs
            if ref == "MAINTAINERS.json" and _collab_mode() == "solo":
                continue
            errors.append(f"{src}: broken local reference '{ref}'")

    return errors


def check_skill_frontmatter_budget() -> list[str]:
    skills_dir = REPO_ROOT / ".claude" / "skills"
    if not skills_dir.is_dir():
        return []
    total = 0
    for skill_md in sorted(skills_dir.glob("*/SKILL.md")):
        txt = skill_md.read_text(encoding="utf-8", errors="replace")
        m = re.match(r"^---\n(.*?)\n---\n", txt, re.S)
        if m:
            total += len(m.group(1).encode("utf-8"))
    if total > SKILL_FRONTMATTER_MAX_BYTES:
        return [
            f".claude/skills/ frontmatter totals {total} bytes "
            f"(exceeds {SKILL_FRONTMATTER_MAX_BYTES}-byte per-turn context budget; move repo-specific skills to child repos)"
        ]
    return []


def check_hook_envelopes() -> list[str]:
    """Prevent regression to bare top-level {"additionalContext": ...} (silently dropped by harnesses)."""
    hooks_dir = REPO_ROOT / "scripts" / "hooks"
    if not hooks_dir.is_dir():
        return []
    errors: list[str] = []
    ev_pat = "|".join(VALID_HOOK_EVENTS)
    for sh in sorted(hooks_dir.rglob("*.sh")):
        rel = sh.relative_to(REPO_ROOT).as_posix()
        if "/tests/" in rel:
            continue
        for lineno, raw in enumerate(sh.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            stripped = raw.lstrip()
            if stripped.startswith("#"):
                continue
            if re.search(r'\{"?additionalContext"?\s*:', raw) and "hookSpecificOutput" not in raw:
                errors.append(f"{rel}:{lineno}: bare top-level additionalContext (wrap in hookSpecificOutput via hook_warn/hook_emit_context)")
            if rel.endswith("/hook-utils.sh"):
                continue
            if re.search(r"(^|[;&|({\s])hook_(warn|emit_context)\s", raw):
                if re.search(r"declare\s+-[fF]\s+hook_(warn|emit_context)\b", raw):
                    continue
                if re.search(r"hook_(warn|emit_context)\(\)", raw):
                    continue
                if not re.search(rf'hook_(warn|emit_context)\s+"?({ev_pat})"?\b', raw):
                    errors.append(f"{rel}:{lineno}: hook_warn/hook_emit_context call missing hook event name as first argument")
    return errors


def main() -> int:
    errors: list[str] = []
    errors.extend(check_structure())
    errors.extend(check_settings_hooks())
    errors.extend(check_skill_frontmatter_budget())
    errors.extend(check_hook_envelopes())
    errors.extend(check_doc_references())

    if errors:
        print("Repository validation FAILED:")
        for e in errors:
            print(f"  - {e}")
        return 1

    print(f"Repository validation passed (mode={_collab_mode()})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
