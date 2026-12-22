#!/usr/bin/env python3
"""Stage-2 quality gate CLI (policy ``stage2-quality/v1``); thin wrapper over ``_intake.quality``.

Modes (one implementation of every gate lives in ``_intake/quality.py``):
  --prelaunch --run-dir D --worker W     pre-launch gate on receipts/W_dispatch.json (tier/effort/batch/identity)
  --worker W --run-dir D                 per-worker audit; writes receipts/W_quality.json
  --full-run --run-dir D                 full-run audit (default); writes quality-report.json and the byte-exact
                                         stack_capabilities.snapshot.yaml beside it
  --read-batch SRC --receipt R --worker W --entry E [--all]
                                         emit <=24,000-char chunks with hash-chained chunk receipts (JSONL)
  --verify-receipt REPORT [--expected-sha256 H]
                                         verify a quality receipt (bytes, status, policy, snapshot, check flags, replay)
  --check-capabilities --inventory F --repo-root NAME=PATH
                                         verify the capability inventory (unmapped root => exit 2)

Exit codes (precedence 2 > 3 > 1 > 0): 0 pass, 1 quality failure, 2 input/schema error, 3 worker execution error.
Pure Python 3.11+ standard library; no force/ignore-quality bypass.
"""
from __future__ import annotations

import sys
from pathlib import Path

_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

try:
    from _intake import quality
    from _intake.quality import (POLICY_VERSION, Stage2QualityError, check_worker_contract, depth_budget,  # noqa: F401
                                 exit_code_for, load_policy, main, prose_stats, read_sources_batch,
                                 require_stage2_quality, run_audit, verify_quality_receipt)
except ImportError as exc:  # pragma: no cover - broken install
    print(f"INPUT ERROR: research-intake modules unavailable: {exc}", file=sys.stderr)
    raise SystemExit(2)

if __name__ == "__main__":
    raise SystemExit(main())
