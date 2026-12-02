# Engineering Standards

## Code Invariants

- Use typed boundaries for external data
- Use enums or constants instead of ad hoc strings
- Log exceptions with context (never silent `except: pass`)
- Guard shared mutable state (file locks, atomic writes, thread safety)
- Reserve feature flags for risky rollouts or genuinely optional subsystems — delete unused flags promptly

## Numeric Parameter Policy

Classify numeric values by ownership:
- **tunable**: runtime behavior control — typed config/dataclass + env override
- **invariant**: stable semantic limit — subsystem-local constant

Do not consolidate unrelated constants into one global file; preserve subsystem ownership.

## Instruction Budget Policy

Every instruction in root agent files (`AGENTS.md`) should be high-signal operational policy or non-obvious toolchain facts — not architecture overviews or style prose that agents can discover directly from the code.

- Keep `AGENTS.md` under **24,000 bytes** (hard cross-harness truncation boundary; enforced by `scripts/validate/validate_repo.py`).
- When adding a new rule, prune obsolete ones so instructions do not ratchet upward.

## Change Style

- One concern per change
- Reuse existing modules before adding helpers
- Follow existing project layout

## Verification Minimum

1. Syntax/lint check for modified files
2. Run targeted tests for touched behavior
3. Update docs when user-facing behavior changes
