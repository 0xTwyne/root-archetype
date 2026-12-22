# Intake index schema, sidecars, dedup and lifecycles

Companion to `SKILL.md`. Covers `wiki/research/intake_index.yaml` (flat), the committed per-run
sidecars under `wiki/research/deep-dives/<run-slug>/`, identity rules and the lifecycles that
govern what an entry may claim.

Validated by `python3 scripts/validate/validate_intake.py` (a thin wrapper around
`.claude/skills/research-intake/scripts/validate_intake.py`). The validator checks structure and
evidence presence; it cannot prove that a value is true.

## 1. Flat index format

The index is parsed by stdlib flat parsers (`scripts/knowledge.py` and the validator), so:

- `entries:` followed by `- id:` items. Values are scalars or inline `[a, b]` lists. **No nested
  maps, no block scalars, no commas inside an inline list item.**
- **Append as text.** Write new entries by appending serialized text to the end of the file; edit
  existing entries with targeted in-place string edits. Never load the file with a YAML library and
  dump it back: that strips comments, reflows every entry and destroys review diffs and blame.
- **Dates are quoted strings:** `date: '2026-01-31'`. An unquoted date is an error (YAML loaders turn
  it into a date object, which breaks consumers that expect strings).
- A strict-JSON index (`{"schema_version": 1, "entries": [...]}`) is also accepted by the tooling.
- **Permissive consumption.** Unknown keys are preserved by every tool and ignored by checks that do
  not know them. Add fields additively; never rename an existing field or enum value.

### Required fields

| Field | Type | Rule |
|---|---|---|
| `id` | string | `<id_prefix>-NNNN` (prefix from config, default `intake`). Stable forever (§4). |
| `title` | string | Title of the work as it appears in the source. |
| **locator** | — | At least one of: non-empty `source` (URL), non-empty `arxiv_id`, or `locator_note` (§3). |
| `date` | quoted string | Ingest date `'YYYY-MM-DD'`; must be a real calendar date. |
| `categories` | inline list | 1+ category names from `wiki/taxonomy.yaml`. |
| `discovered_via` | enum | `user`, `expansion`, `dive-expansion`, `search`, `stage2b`. |

`source_type` (`paper`, `blog`, `repo`) is required on every entry created after the
`stage2.anchor_enforced_from` cutoff. PRs, code, model cards, datasets and collections map to `repo`.

### Enumerations (additive — legacy values always remain valid)

| Field | Values |
|---|---|
| `veracity` | `stage1-unverified`, `dive-verified`, `dive-overturned`, `quick` |
| `status` | `reference`, `spike-planned`, `monitor`, `adopted`, `rejected` |
| `disposition` | legacy `pending`, `filed`, `monitor`, `declined`, `knowledge-only`, `reference`; additive `awaiting-dive`, `integrated`, `knowledge_only` |
| `read_depth` | `FULL`, `PARTIAL`, `DIGEST` |
| `custody` | `anchored`, `pdf-unanchored`, `digest`, `unreachable` |
| `novelty` | `high`, `medium`, `low` (legacy `duplicate` is read, never written) |
| `relevance` | `high`, `medium`, `low`, `none` |
| `credibility` | integer `0..6` (not a bool); rubric in `rubrics-and-templates.md` |
| `verdict` | `new_opportunity`, `already_integrated`, `worth_investigating`, `not_applicable`, `superseded`, `adopt_patterns`, `adopt_component` |

### Optional flat fields

| Group | Fields |
|---|---|
| Provenance | `arxiv_id`, `source_revision` (effective URL or `sha` actually read), `read_depth`, `custody`, `parent_id`, `locator_note` |
| Rubric | `novelty`, `relevance`, `credibility`, `verdict` |
| Dive pointers | `deep_dive` (report path), `dive_ledger` (path to `dive-ledger.json`), `claim_anchor_count`, `depends_on` (bare IDs), `cross_refs` (bare IDs only), `cross_ref_notes` (scalar prose) |
| IDs and history | `merged_ids` (bare IDs absorbed into this entry), `merge_history` (scalar prose), `re_encounters` (integer) |
| Conclusions | `reader_should_conclude`, `disposition_evidence` (scalar; **required whenever `disposition` is not `pending`** on entries created after the cutoff), `dive_corrections` (dated, append-only scalar) |
| Filing | `handoffs_updated`, `handoffs_created` (inline lists of knowledge-repo paths) |

Nested data (`claim_anchors`, `claim_reviews`, `claim_corrections`, `depends_on` reasons,
`expansion_decisions`, `table_reviews`, `figure_reviews`, `mechanism_outcomes`) **never** goes in the
index. It goes in the run's `dive-ledger.json` (§6) and the entry points to it with `dive_ledger`.

Example:

```yaml
entries:
  - id: <id_prefix>-0001
    title: 'Concise Title of Paper'
    source: 'https://arxiv.org/abs/2601.00001'
    arxiv_id: '2601.00001'
    source_type: paper
    date: '2026-01-31'
    categories: [architecture, research]
    discovered_via: user
    novelty: medium
    relevance: high
    credibility: 3
    verdict: worth_investigating
    veracity: dive-verified
    read_depth: FULL
    custody: anchored
    source_revision: 'https://arxiv.org/html/2601.00001v2'
    deep_dive: 'wiki/research/deep-dives/2026-01-31-batch/w1-topic.md'
    dive_ledger: 'wiki/research/deep-dives/2026-01-31-batch/dive-ledger.json'
    claim_anchor_count: 6
    status: spike-planned
    disposition: integrated
    disposition_evidence: 'Routed to the owner handoff as one cheap screen; reproduction trigger recorded there'
    reader_should_conclude: 'Cite the measured latency table only for the stated batch range; do not carry the throughput claim'
    handoffs_updated: [notes/alice/handoffs/active/2026-01-31_topic.md]
```

## 2. Deduplication and canonical identity

Dedup runs **unbounded** across every index in scope (`wiki/research/intake_index.yaml` plus
`notes/*/research/intake_index.yaml`). Never truncate the sweep with `head`/`tail` or a result limit.

**Normalization classes** (these are one source):

- arXiv: `arxiv_id`, `/abs/<id>`, `/abs/<id>vN`, `/pdf/<id>`, `/html/<id>vN` and the ar5iv mirror all
  collapse to the base ID. Compare base IDs; record the version read in `source_revision`.
- URLs compare without scheme, without a leading `www.` and without a trailing `/`; the host is
  case-insensitive, the **path is case-sensitive**.
- Follow redirects (`curl -sIL` or the fetcher's effective URL) and dedup against both the submitted
  and the resolved URL.

**Canonical storage at write time:** arXiv as `https://arxiv.org/abs/<id>` with `arxiv_id` set
(**never** omit `arxiv_id` for an arXiv URL); GitHub as the post-redirect `owner/repo`; model hubs as
`org/name`.

**Companion artifacts are distinct sources.** A repo, weights, dataset card or project page is not a
duplicate of its paper. `duplicate` requires an exact ID or normalized-URL collision. Link companions
with `cross_refs`.

**A duplicate is never persisted.** Note the re-encounter on the existing entry (`re_encounters`
increment, plus a dated note of what changed in `dive_corrections` or `merge_history`).

## 3. Locatability (`locator_note`)

The rule is locatability, not URL presence. An entry carries a non-empty `source`, a non-empty
`arxiv_id`, **or** a `locator_note` explaining why neither exists and where the material came from
(operator-pasted digest, screenshot, local archive). Never invent a URL to satisfy a check: a fake
locator is worse than an honest note. An entry whose only locator is a note is unanchored by
construction and stays `stage1-unverified`.

## 4. IDs, gaps and merges

- IDs are assigned sequentially from the highest existing ID (including `merged_ids`), never reused.
- **Gaps are permanent.** Never renumber; IDs are cited from handoffs, plans and digests. A reused ID
  is worse than a gap.
- A merge keeps the surviving entry, lists absorbed IDs in its `merged_ids`, and explains it in
  `merge_history`. Resolve an ID with
  `python3 .claude/skills/research-intake/scripts/resolve_intake_id.py <id>` (LIVE, MERGED or UNKNOWN);
  the same tool writes and checks the generated merge map.
- `cross_refs` and `depends_on` hold **bare IDs only**. Annotations go in `cross_ref_notes`.

## 5. Lifecycles

### Verification lifecycle (`veracity`)

| State | Set by | Meaning |
|---|---|---|
| `stage1-unverified` | Stage 1 persist | Provisional. Extracted from fetch/summary. |
| `quick` | Quick mode | Archived without a dive. Same citation rules as unverified. |
| `dive-verified` | Stage 2/2b | Claims checked against retained primary source, with durable anchors. |
| `dive-overturned` | Stage 2/2b | A load-bearing claim was falsified; see `dive_corrections` and `claim_corrections`. |

**The unverified contract.** No number, metric or named mechanism from a `stage1-unverified` or
`quick` entry may appear in a Stage-3 plan item or a handoff task. Promote it with a dive first.

**Promotion requirements.** `dive-verified`/`dive-overturned` requires `read_depth` `FULL` or
`PARTIAL` (never `DIGEST`), `custody: anchored` (or the explicit `extracted-text` PDF opt-in), and
`claim_anchors` in the dive ledger for every CONFIRMED/PARTIAL claim. Entries dived before
`stage2.anchor_enforced_from` are grandfathered; new dives are not.

### `reader_should_conclude`

A directive to a future agent, not a summary: what to carry and, above all, what **not** to carry
("Cite the ablation table only for the small-model range; never cite the headline speedup"). On an
unverified entry the only legitimate value is a prohibition ("unverified — cite nothing"). It never
contradicts `verdict` or `dive_corrections`; if it would, the dive is incomplete.

### Integration disposition lifecycle

Stage 4 writes the v2 payload's `integration_disposition` into `disposition`, plus
`disposition_evidence`, on every affected entry.

| Value | Meaning | Required evidence |
|---|---|---|
| `integrated` (legacy `filed`) | Routed to a durable owner handoff. Not a claim of deployed code. | `handoffs_updated`/`handoffs_created` + `disposition_evidence` |
| `knowledge_only` (legacy `knowledge-only`) | Retained as context; no task, no trigger. | the retained use |
| `monitor` | No current task; a named observable trigger would justify one. | the trigger and its owner |
| `declined` | Reviewed and closed. | an entry-specific reason (never only an invalid decline reason) |
| `awaiting-dive` | Plausibly actionable; not yet verified. | `veracity: stage1-unverified` + why |

An entry whose every ledger row is a decline gets `knowledge_only` or `declined`, never silence. A
wiki citation is discovery evidence, not implementation evidence: it cannot alone justify
`integrated`. `status: adopted` requires `disposition_evidence` pointing at the adopting change.

**Stage-3 ROI mapping.** When an entry supports an immediate primitive or cheap screen while its
full reproduction stays trigger-gated: mark it `integrated` once the primitive or screen is routed,
record the broader trigger and its owner in `disposition_evidence`, and do not open a second task
until a reviewed session confirms the trigger fired.

## 6. Committed per-run sidecars (`wiki/research/deep-dives/<run-slug>/`)

| File | Contents |
|---|---|
| `README.md` | Run summary in Markdown (dives must reach the wiki). |
| `w<k>-<cluster>.md` | Dive reports with `<!-- ENTRY: <id> -->` section delimiters. |
| `dive-ledger.json` | Nested per-claim data (below). Strict JSON, schema_version 1. |
| `anchors.json` | Committed anchor manifest: quotes, hashes, locators, **no raw text**. |
| `second-reader-audit.json` | Claim-grouped second-reader summary (gate: `not_entailed == 0`). |
| `quality-report.json` + `stack_capabilities.snapshot.yaml` | Stage-2 quality receipt and the inventory it audited. |
| `stage3-plan.md`, `operator-brief.md` | Plan with the filing payload fence; operator brief. |
| `session.json` | Stage-4 durable copy of the reconciled checkpoint. |

Raw fetched bytes, extracted text, receipts and worker scratch stay in gitignored
`tmp/intake-<run-slug>/`; raw anchor bytes live in the private vault (`fetch-and-provenance.md`).

### `dive-ledger.json`

```json
{
  "schema_version": 1,
  "run_slug": "2026-01-31-batch",
  "entries": {
    "<id_prefix>-0001": {
      "claim_anchors": [{
        "claim_index": 0, "kind": "heading-and-hash", "locator": "Section 4.2, Table 3",
        "quote": "verbatim span", "quote_sha256": "<sha256 of normalized quote>",
        "source_revision": "<sidecar effective_url>", "verified_by": "<tool id>",
        "located_by": "machine", "setup_scope": "optional", "cost_note": "optional",
        "anchor_mark": "written by the validator only"
      }],
      "claim_reviews": [{"claim_index": 0, "status": "CONFIRMED", "evidence": "Section 4.2, Table 3"}],
      "claim_corrections": [{"claim_index": 1, "correction": "narrowed", "note": "holds only below batch 8"}],
      "depends_on": [{"entry": "<id_prefix>-0002", "claim_index": 0, "why": "counterfactual: retracting it changes our claim 0"}],
      "table_reviews": [{"table_id": "t3", "finding": "..."}],
      "figure_reviews": [{"figure_id": "f2", "finding": "..."}],
      "mechanism_outcomes": [{"mechanism": "...", "outcome": "adopt", "target_consumer": "...",
                              "evidence": {"path": "...", "symbol": "...", "revision": "<sha7>"}}]
    }
  },
  "actionable_ledger": [],
  "surfaced_sources": [],
  "expansion_decisions": [],
  "expansion_refused": []
}
```

- `claim_corrections[].correction`: `overturned`, `narrowed`, `reattributed`, `unaffected`,
  `uncertain`; `note` is required. `dive_corrections` on the index stays dated and append-only.
- `depends_on` is written during the dive by a counterfactual test: "if that claim were retracted,
  would ours change?" A citation alone is not a dependency.
- `anchor_mark` is written only by `validate_intake.py --check-anchors --write-marks`, never by hand.
- `actionable_ledger`, `surfaced_sources` and `expansion_decisions` row shapes are in
  `stage2-worker-contract.md`.

### `anchors.json` (legacy v1, extended additively)

The original manifest stays valid: `{schema_version: 1, run_slug, anchors: [{entry_id, claim, verdict,
raw_file, raw_sha256, locator, quote}]}`. `verdict` is `CONFIRMED`, `PARTIAL`, `OVERTURNED` or
`NOT-FOUND-IN-SOURCE`; the quote must be an **exact substring** of `raw_file` (fail-closed; no
whitespace-normalized fallback), except that `NOT-FOUND-IN-SOURCE` may carry an empty quote. New
optional keys: `claim_index`, `kind`, `quote_sha256`, `source_revision`, `located_by`, `setup_scope`.
The committed copy under `deep-dives/<run-slug>/` drops nothing but the raw text itself.

**Retention.** After `tmp/` cleanup an anchor can still be re-verified: re-fetch `source_revision`,
compare `raw_sha256`, re-find the quote. A digest mismatch is drift and calls for a re-dive; an anchor
is never silently re-anchored to new text.
