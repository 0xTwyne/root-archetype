# `intake-config.json` reference

Companion to `SKILL.md`. The config is seeded into every spawned knowledge repo at
`repos/<log_repo>/wiki/research/intake-config.json` from
`templates/log-repo/wiki/research/intake-config.json`.

## Contract

- `schema_version` is the integer `1`. Every key added since the first release is **additive**:
  older configs without the new keys still validate and fall back to the defaults below.
- `init-project.sh --intake-mode quick|full --intake-waves N` rewrites `mode` and
  `stage2.max_waves` with `jq`; nothing else is rewritten at spawn.
- Config is **policy**, not safety. The binding rules in `SKILL.md` (quarantine, the unverified
  contract, the read-depth/DIGEST ban, the per-stage write whitelist, the steering-ledger rule, decline
  completeness, the Stage-2 close-out gate, and the Stage-3 approval gate) are not configurable. A key
  that names one of them exists for backward compatibility and only accepts the safe value.
- Validate after any edit: `python3 scripts/validate/validate_intake.py --config <path>`.
- Stage-2 worker floors (tiers, efforts, turns, load caps, waivers) live in the skill's
  `references/policy.json` (`stage2-quality/v1`). The config can tighten them but never loosen them.

## Top level

| Key | Default | Range / values | Cannot weaken |
|---|---|---|---|
| `schema_version` | `1` | integer `1` exactly (not `true`, not `"1"`) | — |
| `mode` | `"full"` | `"full"` (four stages) or `"quick"` (single pass, `<= 80` lines) | Quick mode keeps quarantine, no-fabrication and the unverified contract (`veracity: quick` is uncitable until dived). |

## `stage1`

| Key | Default | Range / values | Cannot weaken |
|---|---|---|---|
| `auto_literature_expansion` | `true` | bool | — |
| `max_expansion_candidates` | `8` | `0..50`; hard per-run cap on Stage-1 expansion entries | Refusals past the cap are recorded as `expansion_refused`, never dropped. Does not govern Stage-2b. |
| `max_expansion_depth` | `2` | `0..2` | Expansion of an expansion stops at depth 2. |
| `contradiction_queries_per_claim` | `2` | `0..5` | The cheap pass prioritises dives; it never adjudicates. |
| `run_contradiction_pass` | `true` | bool | — |
| `external_content_quarantine` | `true` | **must be `true`** | Quarantine is a binding rule; the validator rejects `false`. |
| `invalid_decline_reasons` | 9 reasons | list of reason slugs | Extending the list is allowed. Removing a reason does not make it valid; the defaults are always invalid as a *sole* decline reason. |

## `stage2`

| Key | Default | Range / values | Cannot weaken |
|---|---|---|---|
| `selection_policy` | `"accept-all-recommended"` | `accept-all-recommended`, `top-k`, `operator-select` | Auto-selection is safe only because Stage 2 cannot write handoffs. The close-out gate before Stage 3 stays operator-facing. |
| `top_k` | `5` | `1..30` | — |
| `max_waves` | `2` | `0..4`. Wave 1 is the initial dive (expansion index `k=0`); waves `2..max_waves` are Stage-2b expansion waves (`k=1..`). `0` skips Stage 2. | Never exceeds `policy.json` `max_stage2b_waves + 1`. Only the operator raises it. |
| `auto_expand_surfaced_sources` | `true` | bool | Within authorized scope only. |
| `max_surfaced_per_wave` | `6` | `0..25` | Overflow becomes a typed `skip` (see next row), never a silent relabel. |
| `surfaced_overflow` | `"typed-skip-with-waiver"` | only `typed-skip-with-waiver` | Overflow and wave-cap leftovers get `skip_reason: wave_cap_reached` plus a waiver and are named in the close-out gate. |
| `require_raw_anchors` | `true` | bool | `false` only for runs that promote nothing to `dive-verified`. |
| `second_reader_audit` | `true` | bool | A cheap second reader never substitutes for source completeness. |
| `second_reader_gate` | `"zero-not-entailed"` | only `zero-not-entailed` | Stage 3 does not start while any claim group is not entailed. |
| `pdf_custody` | `"unanchored"` | `unanchored` (default) or `extracted-text` (explicit operator opt-in; the extractor identity goes in `source_revision`) | A PDF-only source never promotes numeric proof under `unanchored`. |
| `read_chunk_chars` | `24000` | `1000..24000` | FULL still requires 100% chunk coverage. |
| `max_full_sources_per_worker` | `3` | `1..3` | Cannot exceed `policy.json` `max_full_units`. |
| `max_light_reencounters_per_worker` | `3` | `0..3` | Cannot exceed `policy.json` `max_light_reencounters`. |
| `depth_worker_min_tier` | `"mid"` | `mid` or `top` | The cheap tier is always rejected for depth work. |
| `depth_worker_min_effort` | `"medium"` | `medium`, `high`, `xhigh`, `max` | `low` is always rejected for depth work. |
| `require_repo_head_pin` | `true` | bool | In-house locators are `path:Lx-Ly @ sha7`. |
| `anchor_enforced_from` | `""` | `""` (enforce from spawn) or quoted `YYYY-MM-DD` | Grandfathers only entries dived **before** the date; new dives are always held to the anchor rules. |
| `framing_questions` | 3 questions | list of strings | Every dive report opens with them. |

## `stage3`

| Key | Default | Range / values | Cannot weaken |
|---|---|---|---|
| `require_operator_approval` | `true` | bool | Setting `false` removes only the wait; the plan, payload validation and semantic review still run, and the steering-ledger rule still holds. |
| `require_codebase_grounding` | `true` | bool | — |
| `require_stop_rules` | `true` | bool | — |
| `include_explicit_declines` | `true` | bool | Decline completeness still applies. |
| `filing_format_version` | `2` | `1` or `2` | New plans use `2`. `1` exists only to read legacy payloads. |
| `require_min_rigor_controls` | `true` | bool | Empirical screens without the six controls cannot enter the immediate program. |
| `target_packets_min` / `target_packets_max` | `3` / `5` | `1..10` | A target, never a quota; never split a primitive to hit it. |

## `stage4`

| Key | Default | Range / values | Cannot weaken |
|---|---|---|---|
| `auto_create_handoffs` | `true` | bool | Applies exactly the approved plan, nothing more. |
| `handoff_target` | `"notes/<user>/handoffs/active/"` | path inside the knowledge repo | — |
| `write_wiki_digest` | `true` | bool | — |
| `rebuild_indexes_on_close` | `true` | bool | — |
| `commit_session_copy` | `true` | bool | Copies the reconciled checkpoint to `deep-dives/<run-slug>/session.json` so Stage-4 proof survives `tmp/` cleanup. |

## `index`

| Key | Default | Range / values | Cannot weaken |
|---|---|---|---|
| `id_prefix` | `"intake"` | `[a-z][a-z0-9-]*` | IDs are `<id_prefix>-NNNN`; never renumbered or reused. |
| `index_scope` | `"wiki"` | `wiki` or `user` (`notes/<user>/research/intake_index.yaml`) | — |
| `session_state_file` | `".research-session.json"` | filename | Lives in `tmp/intake-<run-slug>/`; written atomically. |
| `session_stale_days` | `7` | `1..90` | Staleness triggers reconciliation, never deletion. |

## `project_context`

| Key | Default | Meaning |
|---|---|---|
| `primary_targets` | `[]` | Architecture/platform targets that ground transfer analysis. |
| `deployment_targets` | `[]` | Every target the multi-target lens must evaluate before a cost-based decline (see `stage3-action-distillation.md`). |
| `baseline_docs` | `[]` | Repo-relative measurement/baseline docs; stronger rules there override the six-control planning floor. |
| `exclusion_rules` | `[]` | The **only** standing declines. They are project-ratified; agent-invented reasons are not. |
| `capabilities_file` | `"wiki/research/stack_capabilities.yaml"` | Capability inventory for negative-capability checks. |
| `cross_reference_map` | `"wiki/research/cross-reference-map.md"` | Category → wiki/handoffs/repos/search-terms map. |

## Environment

| Variable | Meaning |
|---|---|
| `RESEARCH_INTAKE_RAW_ANCHOR_ROOT` | Absolute path of the private raw-anchor vault (outside every git tree, mode `0700`). Unset means machine anchors are unavailable and verification reports `unknown`, never success. See `fetch-and-provenance.md`. |
| `ARCHETYPE_LOG_REPO` | Overrides knowledge-repo resolution for the validator. |
