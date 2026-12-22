#!/usr/bin/env python3
"""Claim-grouped SC76 second-reader audit CLI; thin wrapper over ``_intake.sc76``.

  run_sc76_audit.py prepare  --run-dir RUN [--shards N]          groups + shards (no provider needed)
  run_sc76_audit.py execute  --run-dir RUN --provider claude|codex|custom [--provider-cmd CMD] --model M --effort E
  run_sc76_audit.py merge    --run-dir RUN                       merge result_<i>.json -> sc76/summary.json
  run_sc76_audit.py validate --run-dir RUN | --summary F | --session S

Sources for prepare/execute: stage2/*.json under --run-dir, --input rows.json, --ledger dive-ledger.json, or
--index FILE --ids IDS. Exit: 0 pass, 1 audit/execution/coverage failure, 2 malformed or empty input.
Pure Python 3.11+ standard library; only ``execute`` runs an external provider.
"""
from __future__ import annotations

import sys
from pathlib import Path

_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

try:
    from _intake import sc76
    from _intake.sc76 import (SCHEMA_VERSION, build_groups, main, validate_sc76_summary_obj,  # noqa: F401
                              verify_sc76_session_binding)
except ImportError as exc:  # pragma: no cover - broken install
    print(f"INPUT ERROR: research-intake modules unavailable: {exc}", file=sys.stderr)
    raise SystemExit(2)

if __name__ == "__main__":
    raise SystemExit(main())
