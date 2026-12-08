# Research Intake — Rubrics, Schemas & Customization Reference

Companion reference for `.claude/skills/research-intake/SKILL.md`.

---

## 1. `intake-config.json` Customization Reference

Seeded into every spawned knowledge repo at `repos/<log_repo>/wiki/research/intake-config.json`.

| Field | Default | Allowed Values / Meaning |
|---|---|---|
| `mode` | `"full"` | `"full"` (4-stage pipeline) or `"quick"` (single-pass `<=80`-line reference archiver) |
| `stage1.auto_literature_expansion` | `true` | Automatically surface upstream papers/repos/benchmarks referenced by input sources |
| `stage1.max_expansion_candidates` | `8` | Maximum expansion entries added during Stage 1 (`0..50`) |
| `stage1.run_contradiction_pass` | `true` | Cross-check new claims against existing wiki/handoffs for provisional contradictions |
| `stage1.external_content_quarantine` | `true` | Treat all external text strictly as untrusted data (recommended always `true`) |
| `stage2.selection_policy` | `"accept-all-recommended"` | `"accept-all-recommended"` (zero-friction default), `"top-k"` (auto-run top `stage2.top_k`), or `"operator-select"` (pause after Stage 1 for manual picks) |
| `stage2.top_k` | `5` | Number of top-ranked dives to run when `selection_policy == "top-k"` (`1..30`) |
| `stage2.max_waves` | `2` | Maximum Stage-2 deep-dive waves (`0..4`). Wave 1 dives Stage-1 picks; Wave 2 dives high-signal tangent/upstream sources surfaced in Wave 1. Set `0` to skip Stage 2. |
| `stage2.auto_expand_surfaced_sources` | `true` | Auto-queue high-signal upstream/tangent sources surfaced in Wave `N` into Wave `N+1` (up to `max_waves`) |
| `stage2.max_surfaced_per_wave` | `6` | Cap on newly surfaced sources promoted per wave (`0..25`) |
| `stage2.require_raw_anchors` | `true` | Require exact verbatim raw-text substring anchors verified by `validate_intake.py --check-anchors` |
| `stage2.second_reader_audit` | `true` | Run an independent cheap/fast entailment check (`YES`/`PARTIAL`/`NO`) over claimed anchors |
| `stage2.framing_questions` | 3 default questions | Opening framing questions required at the top of every deep-dive report |
| `stage3.require_operator_approval` | `true` | Require explicit operator approval of `stage3-plan.md` before Stage 4 writes handoffs |
| `stage3.require_codebase_grounding` | `true` | Verify proposed tasks against existing child-repo code and active handoffs before filing |
| `stage3.require_stop_rules` | `true` | Require every proposed experimental/probe task to specify a stop-on-answer / stop-on-futility rule |
| `stage3.include_explicit_declines` | `true` | Record declined items with falsifiable reopen criteria |
| `stage4.auto_create_handoffs` | `true` | File approved Stage-3 tasks into active handoffs during Stage 4 |
| `stage4.handoff_target` | `"notes/<user>/handoffs/active/"` | Target directory inside the knowledge repo for newly filed handoffs |
| `stage4.write_wiki_digest` | `true` | Write a compiled wiki digest (`wiki/research/<date>-intake-<slug>.md`) on Stage-4 completion |
| `stage4.rebuild_indexes_on_close` | `true` | Run `python3 scripts/knowledge.py index` and `lint` at Stage-4 close |
| `index.id_prefix` | `"intake"` | Prefix for sequential entry IDs (`<prefix>-NNNN`) |
| `index.index_scope` | `"wiki"` | `"wiki"` (shared `wiki/research/intake_index.yaml`) or `"user"` (`notes/<user>/research/intake_index.yaml`) |
| `index.session_state_file` | `".research-session.json"` | Checkpoint file written inside `tmp/intake-<run-slug>/` for resumability |
| `project_context.primary_targets` | `[]` | Optional list of project architecture/hardware/platform targets to ground Stage-2 transfer analysis (e.g. `["linux-x86_64", "postgres-16"]`) |
| `project_context.baseline_docs` | `[]` | Optional list of repo-relative baseline/benchmark docs to check before recommending work |
| `project_context.exclusion_rules` | `[]` | Optional standing project exclusions (e.g. `"commercial-only licenses"`, `"requires >100 GPU-hours pretraining"`) |

---

## 2. Stage-1 Scoring Rubric

Score each source 1–5 across four dimensions to rank deep-dive priority:

- **Relevance (1–5):** Directness to active project goals, bottlenecks, or registered child repos.
- **Novelty (1–5):** Introduces a mechanism, empirical result, or failure mode not already in `wiki/` or active handoffs.
- **Feasibility (1–5):** Can be verified or adopted within the project's stack, license, and compute/engineering constraints.
- **Evidence Quality (1–5):** Reproducible code/benchmarks/ablations (`5`) vs. unverified social post or marketing claim (`1–2`).

Recommend a Stage-2 deep dive when `relevance >= 3` and `(novelty + feasibility + evidence_quality) >= 9`, or whenever the user explicitly flagged the source.

---

## 3. `intake_index.yaml` Entry Schema (Flat-YAML Compatible)

Every entry under `entries:` must use flat scalar values or inline `[...]` lists so `scripts/knowledge.py`'s stdlib parser and `scripts/validate/validate_intake.py` read it cleanly:

```yaml
entries:
  - id: intake-0001
    title: "Concise Title of Paper or Repo"
    source: "https://example.org/paper"
    date: "2026-12-08"
    categories: [architecture, research]
    discovered_via: user
    parent_id: ""
    veracity: dive-verified
    status: spike-planned
    disposition: filed
    deep_dive: "wiki/research/deep-dives/2026-12-08-batch/w1-topic.md"
    handoffs_updated: [notes/alice/handoffs/active/2026-12-08_topic.md]
```

Allowed enum values (validated by `scripts/validate/validate_intake.py`):
- `discovered_via`: `user`, `expansion`, `dive-expansion`
- `veracity`: `stage1-unverified`, `dive-verified`, `dive-overturned`, `quick`
- `status`: `reference`, `spike-planned`, `monitor`, `adopted`, `rejected`
- `disposition`: `pending`, `filed`, `monitor`, `declined`, `knowledge-only`, `reference`

---

## 4. Raw Anchor Manifest Format (`tmp/intake-<slug>/anchors.json`)

Checked by `python3 scripts/validate/validate_intake.py --check-anchors tmp/intake-<slug>/anchors.json`:

```json
{
  "schema_version": 1,
  "run_slug": "2026-12-08-batch",
  "anchors": [
    {
      "entry_id": "intake-0001",
      "claim": "Method X reduces p95 latency by 22% on benchmark Y.",
      "verdict": "CONFIRMED",
      "raw_file": "tmp/intake-2026-12-08-batch/raw/intake-0001.txt",
      "raw_sha256": "<64-char hex sha256 of raw_file>",
      "locator": "Section 4.2, Table 2",
      "quote": "verbatim substring copied directly from raw_file"
    }
  ]
}
```

Allowed `verdict` values: `CONFIRMED`, `PARTIAL`, `OVERTURNED`, `NOT-FOUND-IN-SOURCE`.
For `NOT-FOUND-IN-SOURCE`, `quote` may be empty (`""`); for all other verdicts, `quote` must appear verbatim inside `raw_file` (normalized whitespace match allowed only if exact match fails? No — exact substring match is enforced fail-closed).

---

## 5. Stage-3 Filing Payload (`stage3-plan.md`)

Every `stage3-plan.md` must include a `## Stage-3 filing payload` section with a fenced `json` block:

```markdown
## Stage-3 filing payload
```json
{
  "format_version": 1,
  "run_slug": "2026-12-08-batch",
  "proposed_tasks": [
    {
      "id": "TASK-ID-1",
      "packet": "P1",
      "target_handoff": "notes/<user>/handoffs/active/2026-12-08_topic.md",
      "task_text": "- [ ] **TASK-ID-1** Run bounded spike comparing Method X vs baseline.",
      "done_when": "Paired benchmark receipt filed with GO/DROP decision.",
      "gate": "none",
      "stop_rule": "Stop on answer once 95% CI excludes 1.0x; stop on futility if delta < 3%."
    }
  ],
  "monitors": ["M1: Watch upstream repo for v2 release"],
  "declines": ["K1: Method Z declined (requires >100 GPU-h pretraining)"],
  "entry_updates": [
    {
      "id": "intake-0001",
      "status": "spike-planned",
      "disposition": "filed",
      "handoffs_updated": ["notes/<user>/handoffs/active/2026-12-08_topic.md"]
    }
  ],
  "steering_reconciliation": []
}
```
```

---

## 6. Stage-4 Wiki Digest Template (`wiki/research/<YYYY-MM-DD>-intake-<slug>.md`)

```markdown
---
title: Research Intake Digest — <YYYY-MM-DD> (<Topic>)
category: research
scope: [<log_repo_name>]
tags: [research]
sources:
  - repos/<log_repo_name>/wiki/research/deep-dives/<run-slug>/stage3-plan.md
created: <YYYY-MM-DD>
updated: <YYYY-MM-DD>
confidence: verified
---

# Research Intake Digest — <YYYY-MM-DD> (<Topic>)

> One-sentence synthesis of the batch and key decisions taken.

## Key Facts
- Ingested `<N>` entries (`<id_start>..<id_end>`), `<W>` Stage-2 waves, `<A>` raw-anchored claims verified.
- Filed `<T>` action items, `<M>` passive monitors, and `<K>` explicit declines.

## Top Decisions & Actionables
- **`TASK-ID-1`**: concise summary + link to target handoff.

## Monitors & Declines
- **M1 / K1**: concise rationale + reopen trigger.

## Sources
- [Stage-3 Plan](deep-dives/<run-slug>/stage3-plan.md)
```
