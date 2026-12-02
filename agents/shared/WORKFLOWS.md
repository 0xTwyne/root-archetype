# Standard Workflows

## New Feature

1. Understand existing modules and reuse before adding new abstractions
2. Implement cleanly with clear types and error handling
3. Add a feature flag **only** for risky rollouts, gradual migrations, or expensive optional subsystems (avoid accumulating default-OFF dead code)
4. Add targeted tests for the new behavior (and both states if flagged)
5. Update docs when user-facing behavior changes

## Bug Fix

1. Reproduce with a minimal failing test case
2. Identify root cause (do not patch symptoms)
3. Fix with a targeted change
4. Verify the fix and keep the regression test

## System / Infrastructure Change

1. Capture current state and define rollback command
2. Apply change deterministically
3. Validate expected behavior and absence of regressions

## Governance / Harness Change

1. Measure or state the concrete failure mode the rule/hook prevents
2. Prefer a deterministic script, pre-commit check, or CI gate over prose instructions
3. Keep `AGENTS.md` under 24,000 bytes; remove obsolete rules when adding new ones
4. Verify with `scripts/validate/validate_repo.py` and `scripts/validate/test_spawn.sh`

## Handoff Closure

1. Reconcile checklist items against real code and tests
2. Distill durable findings into `wiki/` (if reusable) and record evidence in `logs/progress/<user>/`
3. Move completed handoff from `notes/<user>/handoffs/active/` to `notes/<user>/handoffs/completed/`
4. Rebuild indexes (`bash scripts/build-indexes.sh`) and push (`bash scripts/utils/push-logs.sh`)
