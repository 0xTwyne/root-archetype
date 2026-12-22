#!/usr/bin/env python3
"""Stable intake-ID lookup and merge-map CLI."""
from _intake.ids import (main, build_maps, canonical_id, load, render_map, resolve_id)


if __name__ == "__main__":
    raise SystemExit(main())
