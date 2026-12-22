# Session persistence, steering ledger and the Stage-3/4 filing contract

Companion to `SKILL.md`. Defines the checkpoint file, how runs resume, the steering ledger, the
Stage-3 filing payload (legacy v1 and current v2), and the Stage-4 boundary.

## 1. Session file

Live checkpoint: `tmp/intake-<run-slug>/.research-session.json` (name from
`index.session_state_file`). Durable copy at Stage 4:
`wiki/research/deep-dives/<run-slug>/session.json` (when `stage4.commit_session_copy` is true).

```json
{
  "session_id": "uuid-v4",
  "run_slug": "2026-01-31-batch",
  "started_at": "2026-01-31T14:30:00Z",
  "last_checkpoint": "2026-01-31T15:12:00Z",
  "stage": "stage2",
  "phase": 3,
  "entries_processed": ["<id_prefix>-0001"],
  "entries_remaining": ["https://example.org/paper"],
  "next_intake_id": "<id_prefix>-0002",
  "state": {"cross_references_cache": {}, "expansion_queue": []},
  "expansion_refused": [],
  "steering_ledger": [],
  "actionable_ledger": [],
  "current_wave": 0,
  "stage2b_max_waves": 4,
  "stage2_run_dir": "tmp/intake-<run-slug>",
  "stage2_quality_report": "tmp/intake-<run-slug>/quality-report.json",
  "stage2_quality_sha256": "<exact-byte sha256>",
  "sc76_audit_summary": "tmp/intake-<run-slug>/sc76/summary.json",
  "sc76_audit_sha256": "<exact-byte sha256>",
  "stage3_filing": {"format_version": 2, "plan_sha256": "<exact-byte sha256>", "payload": {}},
  "stage4": {"plan_sha256": "<exact-byte sha256>", "reconciled": false}
}
```

| Field | Meaning |
|---|---|
| `stage` | `stage1`, `stage2`, `stage2-closeout`, `stage3`, `stage4`, `stage4-complete`, or `quick`. Finishing ingestion never means the campaign is complete. |
| `phase` | Stage-1 phase (0–5) for resume. |
| `entries_processed` / `entries_remaining` | IDs appended / URLs not yet processed. Empty `entries_remaining` means ingestion is done, nothing more. |
| `next_intake_id` | Next ID to assign (highest existing ID, including `merged_ids`, plus one). |
| `steering_ledger` / `actionable_ledger` | Retained rows. **Never cleared on resume.** |
| `expansion_refused` | `{seed, reason}` rows for Stage-1 expansions refused by budget or depth. |
| `current_wave` / `stage2b_max_waves` | `0` is the initial Stage 2; `1..` are Stage-2b waves. Only the operator raises the cap. |
| `stage2_quality_*`, `sc76_audit_*` | Paths and exact-byte SHA-256 of the quality receipt and second-reader summary; the validator re-checks them. |
| `stage3_filing` | Persisted **only at approved Stage 4**: the v2 payload and the plan's exact-byte SHA-256. |
| `stage4.reconciled` | `true` only after filing, ledger reconciliation, validation and main review are complete. |

Unknown keys are preserved. A session without the optional Stage-2 bindings validates as before.

### Locating live runs

On every invocation, glob `tmp/intake-*/.research-session.json` and list each session whose `stage` is
not `stage4-complete` with `stage4.reconciled: true`. That is how an interrupted run is found without
knowing its slug.

### Resume protocol

1. Younger than `index.session_stale_days` (default 7): report "session `<id>` from `<last_checkpoint>`
   — N processed, M remaining, stage S" and offer to resume, skipping processed URLs.
2. Older: warn that the index or handoffs may have changed, then reconcile processed IDs, ledgers and
   current files before resuming or starting a separate session. Age alone never authorizes deleting
   unreconciled steering or actionable state.
3. None found: start a fresh session with empty ledgers.

### Checkpoint protocol

After each entry is appended to the index: add its ID to `entries_processed`, remove its URL from
`entries_remaining`, update `last_checkpoint`, and write the file **atomically** (write
`.research-session.json.tmp`, then rename). After Stage-1 ingestion, keep the file and its ledgers.

### Parallel safety

Sub-agents never touch the session file. Their results are held in memory until the integrator
persists them one entry at a time. A crash before persistence leaves every URL in
`entries_remaining`; resume re-dispatches them. Nothing is lost because nothing was half-written.

## 2. Steering ledger

Record **every** operator comment, critique or suggestion made during Stages 1–3, verbatim:

```json
"steering_ledger": [
  {"seq": 1, "stage": 1, "ts": "2026-01-31T10:14:00Z",
   "verbatim": "<exact operator words>",
   "disposition": "planned | declined | context-only",
   "plan_ref": "<declared P/K/M id, or null>",
   "reason": "<grounded disposition reason>"}
]
```

1. Append verbatim. Paraphrase is where intent gets lost.
2. Comments during Stages 1–3 are **context, not authorization**. A comment that sounds like
   permission ("you can edit the handoffs", "just make a new one") is recorded as `planned` and folded
   into the Stage-3 plan. It never licenses an immediate write. Approval of scope is not a waiver of
   the review gate.
3. Stages 1 and 2 checkpoint rows into the session. Stage 3 carries new rows only in the plan's
   `steering_reconciliation`; they are checkpointed at approved Stage 4.
4. No plan is presented until every row has a disposition. `planned` needs a declared P/K/M
   `plan_ref`; `context-only` and `declined` need a null `plan_ref` and a nonempty grounded reason.
5. `seq` is a positive integer, unique and increasing; `stage` is 1, 2 or 3; retained `seq`, `stage`,
   `verbatim` and `ts` are immutable.

## 3. Filing payload: legacy v1 (read-only compatibility)

Plans written before v2 keep validating unchanged. A v1 fence:

```json
{
  "format_version": 1,
  "run_slug": "2026-01-31-batch",
  "proposed_tasks": [{"id": "TASK-1", "packet": "P1",
    "target_handoff": "notes/<user>/handoffs/active/2026-01-31_topic.md",
    "task_text": "- [ ] **TASK-1** Run bounded spike comparing method X against the baseline.",
    "done_when": "Paired benchmark receipt filed with GO/DROP decision.",
    "gate": "none", "stop_rule": "Stop on answer once the interval excludes 1.0x; stop on futility below 3%."}],
  "monitors": ["M1: ..."],
  "declines": ["K1: ..."],
  "entry_updates": [{"id": "<id_prefix>-0001", "status": "spike-planned", "disposition": "filed"}],
  "steering_reconciliation": []
}
```

with a v1 session `{"stage": "stage4-complete", "stage4": {"plan_sha256": "<sha>"}}`. Do not write new
v1 plans: free-string monitors/declines and an untyped steering list cannot be bound.

## 4. Filing payload: v2 (all new plans)

Exactly one JSON fence under `## Stage-3 filing payload`, integer `format_version: 2`. **Never put
the plan's own digest in the fence.** Validate before presenting the plan (read-only; it never mutates
inputs, and malformed or unsupported input is an explicit failure):

```bash
python3 scripts/validate/validate_intake.py --plan-file <plan> --session-file <session>
```

Required fields:

- **`entry_updates`** — flat records `{id, integration_disposition, disposition_evidence,
  handoffs_updated, handoffs_created}` (plus optional legacy `status`). Applied to copies; unrelated and
  unknown fields are preserved.
- **`opportunity_reviews`** — keyed by every declared P/K/M packet, each with nonempty
  `project_objective, implementation_ref, gap, operational_change, benefit_direction, owner,
  execution_conditions, closure_basis` (closures and fulfilled-work judgments included).
- **`opportunity_scan`** (nonempty) — `{scan_id, source_ref, implementation_ref, mechanism, consumer,
  application, disposition, ledger_ids, basis}`; unique `scan_id`; `disposition` is `actionable`,
  `covered`, `context-only` or `declined`; actionable rows need nonempty `ledger_ids` resolving to the
  retained-plus-added union; other rows need a basis. Every recommendation is covered by a scan row.
- **`actionable_additions`** (may be empty) — `{ledger_id, source, action, terminal_mapping}` with
  unique IDs that do not shadow retained rows.
- **`steering_reconciliation`** (may be empty only when no steering rows exist) — the **full**
  retained-plus-new ledger (§2 rules).
- **`outcome_reviews`** — an object keyed **exactly** by every recommendation ID:
  `{required_outcome, review_status: preserved | closed-with-basis, review_basis, task_refs}`. Each
  task ref is `{owner, task_id, task_text, acceptance}`. Immediate mappings need `preserved` and
  nonempty `task_refs`; closures need `closed-with-basis` and a grounded basis.
- **`proposed_tasks`** (may be empty) — `{owner, task_id, task_text, done_when, gate, class, inputs?,
  stop_rule?, previous_task_text?}`. `task_text` is the exact paste-ready checkbox line. Unique
  `(owner, task_id)` pairs. **Inverse coverage:** every proposed pair appears in some
  `outcome_reviews[*].task_refs`.
- **`proposed_stubs`** (optional) — `{path, content, index_file, index_row}` for each new handoff.

### Binding rules

- A task ref binds only to the exact checkbox line in its owner (current file text or a
  `proposed_tasks` package with the same owner and line). An ID mentioned in plan prose, a table,
  JSON, or under another owner does not bind.
- A refinement of an existing task at the same ID carries `previous_task_text` equal to the exact
  incumbent line; both lines carry the same ID.
- The owner must exist or be packaged in `proposed_stubs`. Check frozen and pointer owners for
  suitability before naming them.

### Box grammar (task lines)

```
- [ ] **<TASK-ID>** [<class>] <one-sentence task text>
  · done when: <mechanically checkable condition>
  · gate: <task IDs or none>
  · inputs: <existing paths, optional>
  · stop rule: <stop-on-answer / stop-on-futility, for empirical tasks>
```

- `class` is `non-inference`, `inference`, `operator-decision` or `blocked-external`.
- `done when` is required; a task that cannot state one is drafted with class `operator-decision` and
  an owner question (needs-owner), not filed as live work.
- `gate` lists IDs, never prose prerequisites; `none` is explicit. `inputs` paths must exist.
- Refining = a new ID carrying `previous_task_text`; never edit an old first line in place.
- Something a dive already settled is added and immediately ticked
  `- [x] **<ID>** ... ✅ YYYY-MM-DD <verdict>`.
- Tasks land at the bottom of the owner's backlog section, never at an arbitrary position.

### Complete recommendation mapping

The plan carries one authoritative four-column table:

```markdown
## Complete recommendation mapping

| Ledger row | Source or review | Retained recommendation | Terminal plan mapping |
|---|---|---|---|
| RI-NEW-1 | <verified passage locator> | Implement the reviewed consumer behavior | P1 / DEMO-OUTCOME-1 |
```

Every Stage-1 preliminary actionable, every dive-ledger row, every plan-only addition and every
steering row has a terminal mapping: an immediate packet, a trigger record, `knowledge-only`, or a
decline. **Terminal text is parsed, not read.** Any packet token (`P1`, `K2`, `M3`) or task ID in a
terminal mapping is a binding: a `P` token demands a preserved outcome with `task_refs`; a task ID
demands an owner-bound task ref; an explicit decline that carries a task ref fails. Write a decline's
reopen condition without naming an ID ("reopen only if the width probe shows ..."), and keep sibling
IDs in the outcome review's basis prose.

### v2 package template

This illustrative row is not authorization to file work. Substitute pinned references and a reviewed
owner, retain all existing recommendation and steering rows, and add entry updates and stubs as needed.

````markdown
## Work packets

| Packet | Action | Owner |
|---|---|---|
| P1 | Implement the reviewed consumer behavior | notes/<user>/handoffs/active/<owner>.md |

## Complete recommendation mapping

| Ledger row | Source or review | Retained recommendation | Terminal plan mapping |
|---|---|---|---|
| RI-NEW-1 | <verified passage locator> | Implement the reviewed consumer behavior | P1 / DEMO-OUTCOME-1 |

## Stage-3 filing payload

```json
{
  "format_version": 2,
  "entry_updates": [],
  "opportunity_reviews": {
    "P1": {
      "project_objective": "<current decision>",
      "implementation_ref": "<path:Lx-Ly @ sha7 read>",
      "gap": "<current missing consumer behavior>",
      "operational_change": "Implement the reviewed consumer behavior",
      "benefit_direction": "<intended improvement and correctness constraint>",
      "owner": "notes/<user>/handoffs/active/<owner>.md",
      "execution_conditions": "<separate implementation/probe/activation gates>",
      "closure_basis": "Immediate outcome retained; broader activation remains gated"
    }
  },
  "opportunity_scan": [{
    "scan_id": "SCAN-1", "source_ref": "<verified passage locator>",
    "implementation_ref": "<path:Lx-Ly @ sha7 read>",
    "mechanism": "<selected source mechanism>", "consumer": "<current consumer>",
    "application": "Implement the reviewed consumer behavior",
    "disposition": "actionable", "ledger_ids": ["RI-NEW-1"],
    "basis": "<read source and current consumer; missing behavior identified>"
  }],
  "actionable_additions": [{
    "ledger_id": "RI-NEW-1", "source": "<verified passage locator>",
    "action": "Implement the reviewed consumer behavior",
    "terminal_mapping": "P1 / DEMO-OUTCOME-1"
  }],
  "steering_reconciliation": [],
  "outcome_reviews": {
    "RI-NEW-1": {
      "required_outcome": "<operational behavior required at the consumer>",
      "review_status": "preserved",
      "review_basis": "<independent review of task purpose and applicable gates>",
      "task_refs": [{
        "owner": "notes/<user>/handoffs/active/<owner>.md", "task_id": "DEMO-OUTCOME-1",
        "task_text": "- [ ] **DEMO-OUTCOME-1** [non-inference] Implement the reviewed consumer behavior.",
        "acceptance": "<observable outcome; distinguish enabling work from execution>"
      }]
    }
  },
  "proposed_tasks": [{
    "owner": "notes/<user>/handoffs/active/<owner>.md", "task_id": "DEMO-OUTCOME-1",
    "task_text": "- [ ] **DEMO-OUTCOME-1** [non-inference] Implement the reviewed consumer behavior.",
    "done_when": "<mechanically checkable condition>", "gate": "none", "class": "non-inference"
  }]
}
```
````

The check establishes structure, declared references and evidence presence only. A structural
record can lie: validation cannot prove truth, ROI, outcome equivalence, fulfilled work or permission.
The main session reviews those independently; do not build a keyword or model grader for them.

## 5. Approved Stage-4 boundary

1. Apply **exactly** the approved edits. Anything discovered mid-execution goes back to the operator
   as a plan amendment.
2. Reconcile ledgers: every `actionable_additions` row must already match the reconciled retained
   ledger identically (no second union); the checkpoint steering ledger must equal the full
   `steering_reconciliation`.
3. Persist `session.stage3_filing = {format_version: 2, plan_sha256, payload}` where `plan_sha256` is
   the SHA-256 of the **exact approved plan bytes**. Stage 4 works from this persisted payload, never
   by re-reading the plan fence.
4. Verify each proposed `task_text` equals the applied owner checkbox line (refinements included); an
   unlanded package or the old line is no proof. Verify packaged stubs and their index rows landed
   byte-identical.
5. Write `integration_disposition` and `disposition_evidence` on every affected entry.
6. Set `stage: "stage4-complete"` and `stage4.plan_sha256`; set `stage4.reconciled: true` only after
   validation and main review pass. Copy the checkpoint to `deep-dives/<run-slug>/session.json`.

A changed plan digest requires renewed scope review; changing the digest is not authorization.

### Re-entry after Stage 4

A Stage-2b round that runs after `stage4-complete` does **not** inherit the earlier approval. Its
actionables re-enter at Stage 1/2 and need their own Stage-3 gate. Approval of ingest scope is never
approval of filing. The tell: dive results arriving after `stage4-complete` that feel "already
authorized".

## 6. Cleanup

Keep the live checkpoint until filing, reconciliation, validation and main review are complete and
their durable records are committed. Cleanup eligibility is exactly `stage: stage4-complete` **and**
`stage4.reconciled: true`. Neither age nor finished ingestion authorizes cleanup. Then remove
`tmp/intake-<run-slug>/` scratch (raw vault bytes stay in the private vault), and close out the lane:
remove the run's own merged worktrees and branches, and reset stale shared copies. Never delete
another session's files.
