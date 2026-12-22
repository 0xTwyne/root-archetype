#!/usr/bin/env python3
"""Render deterministic research dive digests or check their freshness."""
from _intake.digests import (main, build, dive_entries, group_runs, render_entry, render_run, run_slug)


if __name__ == "__main__":
    raise SystemExit(main())
