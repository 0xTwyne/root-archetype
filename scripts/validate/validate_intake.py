#!/usr/bin/env python3
"""Compatibility entrypoint for the portable research-intake validator."""
from pathlib import Path
import runpy
import sys


def main(argv=None):
    scripts = Path(__file__).resolve().parents[2] / ".claude/skills/research-intake/scripts"
    target = scripts / "validate_intake.py"
    if not target.is_file():
        print(f"Missing intake validator: {target}", file=sys.stderr)
        return 1
    sys.path.insert(0, str(scripts))
    try:
        return runpy.run_path(str(target))["main"](argv)
    finally:
        sys.path.remove(str(scripts))


if __name__ == "__main__":
    raise SystemExit(main())
