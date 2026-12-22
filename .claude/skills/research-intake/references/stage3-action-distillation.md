# Stage 3 action distillation

Use this reference during Stage 3 after the Stage-2 close-out gate has closed. It supplements the
coverage and approval rules in `SKILL.md`; it does not change the four-stage write boundaries.

## Goal

Independently review selected verified mechanisms against current consumers, then convert retained
and newly discovered actionables into the smallest execution program that can change a project
decision or produce a reusable project capability. Preserve every source row by mapping it to an
immediate packet, a trigger record, `knowledge-only`, or `decline`.

## Source-first opportunity scan

Before generating new actionable IDs, read the selected verified passages and pin the current
consumer implementation. List mechanisms and their concrete applications independently of the
retained ledger and recommendation table. Comparing those two ID inventories alone cannot discover
an application omitted from both. Record the selected read scope; do not imply corpus completeness.

Each `opportunity_scan` row records `scan_id`, `source_ref`, `implementation_ref`, `mechanism`,
`consumer`, `application`, `disposition`, `ledger_ids` and `basis`. Choose `actionable`, `covered`,
`context-only` or `declined` by reviewing the source and current behavior, never by text classification.
After listing the mechanisms, compare with existing actionables: add a full plan-only ledger row
for each uncovered useful action and bind actionable scan rows to nonempty resolved IDs. Other
dispositions require explicit bases and may refer to existing actions. Cover every recommendation
with a scan row; a scan reference absent from both inventories must fail structural coverage.

Use `actionable_additions` and full `steering_reconciliation` in the v2 filing payload; Stage 3
forms the retained-plus-added union only in memory. The schema, template and approved Stage-4
reconciliation rules are in [session-and-filing.md](session-and-filing.md).

## Execution postures

### Context and opportunity before compression

For each packet, record the current project objective, pinned implementation gap, smallest useful
operational change/probe, expected benefit direction, owner and exact execution conditions. Read both
implementation and documentation: a historical gap may already be repaired, while a filed enabling
task may leave its operational consumer unimplemented. Trace objective → pinned gap → changed
consumer behavior → deciding evidence.

Choose an enabling primitive after this review. Reuse existing receipts, contracts, evaluators and
adapters; additional wiring needs a concrete missing capability and a consumer. Preserve distinct
operational and enabling recommendations when the source ledger distinguishes them. A capture or
projection task does not discharge the evaluation that produces its findings.

Record an `outcome_reviews` entry for every recommendation, naming the required operational outcome
and whether the exact owner-bound task and its recorded acceptance preserve it. Bind to the full
checkbox line and extracted task ID, using current owner text or an exact proposed task package.
An ID mentioned in another owner, plan prose, a table or JSON is insufficient. Existing machinery
may fulfill the outcome, enable only one component, or serve another objective; review what it
actually does. Acceptance records that review, without automatic keyword or semantic grading.

For a `monitor`, `knowledge-only` or `decline` closure, record which useful immediate step was considered and
why none remains. Name an observable trigger for `monitor`, or the retained contextual use for
`knowledge-only`. Nondeployment, missing full reproduction, or high/critical risk alone does not
settle the opportunity. Specify safeguards and genuine execution/approval conditions, including
whether an isolated probe is permitted before production activation.

Record implementation, isolated-probe and production-activation conditions separately. A freeze on
activation does not by itself close useful implementation or a permitted probe; a genuine earlier
gate applies to that step. Review gate scope rather than weakening it or treating all steps as frozen.

Immediate outcome reviews require `preserved` with nonempty task references. Closures may have no
task targets but require `closed-with-basis` and a grounded review; referenced K/M packets need the
same opportunity-review fields as P packets. A decline without a packet still needs an outcome
review. The main session independently checks each task's operational purpose and closure premises.
Read-only validation checks structure, declared references and evidence presence; a structural record
can lie. It cannot prove truth, ROI, outcome equivalence or permission, and creates no grading rule.

| Posture | Use when | Stage-3 result |
|---|---|---|
| `primitive-now` | The context review identifies a missing contract, receipt, fixture, adapter, preflight or shadow capability with a concrete consumer and immediate project value. | One owned task plus its consumer map and separately mapped operational follow-through. |
| `cheap-screen-now` | Existing records or a small controlled probe can decide whether broader work is justified. | One minimum-rigor experiment with a predeclared stop/promotion rule. |
| `full-reproduction-now` | A named escalation trigger has already fired and no cheaper probe can settle the project decision. | The smallest claim-bearing reproduction needed for that decision, with the fired trigger recorded. |
| `monitor` | No immediate work remains; an observable future condition would justify it. | Durable trigger prose with an owner; no active checkbox or index next action. |
| `knowledge-only` | The result informs architecture or methodology but creates no work or trigger. | Disposition evidence explaining its retained use. |
| `decline` | The reviewed action should be closed. | Explicit rationale. |

**Stage 3 must not default to paper-faithful reproduction.** Full training recipes, large seed
grids, paper-wide benchmark recreations, and paper-specific infrastructure beyond the reusable
primitive enter the immediate plan only when a named escalation trigger has already fired and no
cheaper probe can answer the project question.

Several source rows may map to one primitive or screen. Record the complete mapping so compression
does not become silent deletion.

The posture labels describe Stage-3 planning. When writing intake metadata, map `knowledge-only` to
`integration_disposition: knowledge_only` and `decline` to `integration_disposition: declined`.

### Multi-target lens

Evaluate every target in `project_context.deployment_targets` (and `primary_targets`) before closing
an opportunity on cost. A cost that rules a technique out on one target is not a decline until its
implication on the other targets has been evaluated. "Only implemented for another vendor or
platform" is not a decline either: estimate value and port cost for our targets and decide on that.
A monitor trigger whose only blocker is "upstream has not done it" is a task, not a trigger:
unwritten code is never a blocker.

## Minimum viable rigor

Every immediate empirical experiment or replay has these six controls:

1. **Frozen input manifest** — identify the inputs and retain a digest or immutable revision.
2. **Current baseline** — name the production system or policy being compared.
3. **Per-item raw outputs** — retain outputs, errors, decisions, and enough identity to replay them.
4. **Holdout** — use a held-out split or a later time window that was not used to choose the method.
5. **Complete denominator** — count failures, invalids, and abstentions rather than dropping them.
6. **Predeclared decision rule** — state the stop, reject, shadow, or promotion threshold before the run.

An empirical screen missing an applicable control cannot enter the immediate program. Repair its design
in the plan, or assign `monitor` or `decline` with a reason.

This is a planning floor subordinate to the measurement protocols named in
`project_context.baseline_docs`. Stronger domain rules govern when they apply. It creates no evidence
grade and authorizes no deployment.

For deterministic infrastructure, do not invent a holdout. Name the applicable conformance fixtures,
provenance bindings, mutation cases, refusal branches, or deterministic replay checks, and state why
any empirical control is inapplicable.

### Measurement sufficiency block

Draft every measurement task with a sufficiency block:

- **Question / decision:** the single decision the measurement informs.
- **Effect versus error:** the expected effect size against the sample-size error; if the expected
  effect is inside the error band at the planned size, resize or drop the measurement.
- **Checkpoints:** where results are inspected before the full run completes.
- **Stop on answer / stop on futility:** the predeclared rules that end the run early.
- **Evidence reused first:** existing receipts or records checked before new runs are scheduled.

## Consumer discovery

Consumer completeness means identifying every presently discoverable subsystem that can use the
artifact. It does not mean duplicating its implementation task into every handoff.

For each primitive:

1. Search active and completed handoffs, experiments, registries, schemas, adapters, and implementation
   repositories for the contract, data shape, task family, and expected output. Use
   `wiki/research/cross-reference-map.md` and `python3 scripts/knowledge.py query "<term>" --human`.
2. Record the search terms and surfaces inspected in the plan.
3. Name one primary implementation owner. Check the owner is not frozen or a pointer to another
   handoff before naming it.
4. Classify consumers as:
   - **direct** — calls, imports, or executes the artifact;
   - **evidence** — records or reads its receipts and outcomes;
   - **policy/evaluation** — uses its result in a gate or comparison; or
   - **prospective** — consumes it only after a named trigger fires.
5. Create a consumer-side checkbox only for distinct code, schema, migration, acceptance, or rollout
   work. Otherwise record the supported interface or dependency at the primary owner.

## Trigger quality

A broader reproduction trigger must be observable and falsifiable. Valid trigger classes include:

- a held-out cheap screen clears its predeclared improvement threshold;
- a measured project bottleneck matches the resource or failure mode the technique addresses;
- the external artifact is about to support a promotion, policy, benchmark, or authoritative claim;
- a live consumer requires behavior that the reusable primitive alone cannot provide; or
- an external result conflicts with current project measurements and replay cannot resolve the conflict.

"Interesting," "state of the art," "promising," and "might help later" are not triggers. An unfired
trigger is dormant, not blocked. It remains prose under an owner until a reviewed session confirms the
condition and materializes a task.

## Plan item template

```markdown
### {Plan item ID} — {Immediate project action}

- **Project decision:** {current project choice, risk, bottleneck, or missing capability}
- **Pinned implementation gap:** {revision, files and current behavior; existing fulfilled work}
- **Operational opportunity:** {smallest useful change/probe and changed consumer behavior}
- **Expected benefit direction:** {what should improve and what must remain correct; no invented gain}
- **Implementation conditions:** {scope, safeguards and actual gates for making the change}
- **Isolated-probe conditions:** {permitted evaluation surface, prerequisites and resource gates}
- **Production-activation conditions:** {separate admission, freeze/cutover and approval conditions}
- **Targets evaluated:** {each deployment target and its implication}
- **Sources and ledger rows:** {complete source-to-action mapping}
- **Opportunity scan refs:** {source-first scan rows, including any plan-only actionable additions}
- **Required outcome:** {operational consumer behavior this recommendation must preserve}
- **Outcome review:** {preserved with exact owner/task ID/checkbox text/acceptance, or grounded
  closed-with-basis; map every recommendation in outcome_reviews}
- **Primary owner:** `{handoff}`
- **Execution posture:** `{primitive-now | cheap-screen-now | full-reproduction-now}`
- **Enabling primitive:** {specific missing capability, or existing artifact reused/no new primitive}
- **Operational versus enabling mappings:** {distinct recommendation IDs and their task/trigger refs}
- **Consumers:**
  - `{direct consumer}` — {interface used}
  - `{evidence or policy consumer}` — {receipt or decision use}
  - `{prospective consumer}` — {activation trigger}
- **Consumer search evidence:** {repositories, files, registries, and terms searched}
- **Immediate deliverable:** `- [ ] **{TASK-ID}** [{class}] {paste-ready task line}`
- **Frozen input:** {manifest and digest, or deterministic inapplicability reason/check}
- **Incumbent baseline:** {current production system or policy}
- **Per-item evidence:** {retained output path or schema}
- **Holdout:** {split/later window, or deterministic inapplicability reason/check}
- **Denominator:** {failure, invalid, and abstention treatment}
- **Stop/promotion rule:** {predeclared decision}
- **Sufficiency:** {question, effect vs error, checkpoints, stop-on-answer/futility, evidence reused}
- **Dependencies and concurrency:** {critical predecessors and independent lanes}
- **Broader-reproduction trigger:** {observable condition}
- **Broader follow-on if unfired:** {owned trigger prose with no checkbox for that broader step}
- **Closure opportunity review:** {for monitor/knowledge-only/decline, considered immediate step and grounded
  reason none remains; reference the proposed filing payload}
```

Package new plans with `format_version: 2` using the complete recommendation table and JSON fence
template in [session-and-filing.md](session-and-filing.md). Keep new checkbox lines paste-ready
in `proposed_tasks`; a same-ID refinement also carries the exact incumbent `previous_task_text`.
Stage 4 verifies the new lines against applied owner text.

Target three to five immediate work packets (`stage3.target_packets_min`/`max`) when that many
independent units survive compression. If fewer remain, present fewer and state why; never split a
primitive merely to reach the target. Put shared enabling primitives before the evaluations that
consume them. Show independent lanes as concurrent; if all packets are dependency ordered, state that
no safe parallel lane exists.

## Transformation examples

### Decision model paper

**Avoid:** recreate the paper's full benchmark matrix, training recipe, and seed grid because its
headline result is promising.

**Prefer:** where the pinned typed-decision path already supplies receipts and calibration, reuse
them. If existing cases prescribe the tool and cannot test operation selection, extend those cases
with a tool-choice step and compare against the current choice-and-arguments path. Keep proposed
versus executed actions distinct; an original action's outcome does not label an unused
alternative. Freeze inputs, retain per-case outcomes and failures, hold out tool/state families and
predeclare the decision rule. Name the permitted sidecar/window and separate activation conditions.
Broader reproduction follows only its own fired trigger.

### Evolutionary selector paper

**Avoid:** launch a new candidate-generation campaign for every published selector.

**Prefer:** identify the current selection failure and reuse the journal, candidate graph, replay
adapter and output carrier where present. Compare selectors on untouched continuation groups with
the six controls. Repair only a demonstrated adapter gap. Stop under the predeclared rule if no useful
selection improvement remains; broader reproduction needs its own deciding result or claim need.

### Specialized multimodal model

**Avoid:** download and benchmark the full model family before a relevant bottleneck exists.

**Prefer:** review the selected consumer and its current modality path first (check
`wiki/research/stack_capabilities.yaml`). A text-only workload with no current visual consumer can
support knowledge-only retention with that explicit rationale. A live visual consumer with a
documented bottleneck can justify a bounded comparison now, even while deployment remains gated.
Record the actual artifact/runtime conditions and six controls; keep only the genuinely future step
under an owned observable trigger.

### One owner, many consumers

**Avoid:** copy the same receipt-implementation checkbox into routing, evaluation, and evidence
handoffs for visibility.

**Prefer:** give the receipt one implementation owner, list routing and evaluation as interface
consumers, list the evidence substrate as a receipt consumer, and create separate tasks only where a
consumer needs an adapter or acceptance test.

## Independent review

Before presenting the plan, the main session reviews it independently of how it was produced: read
the selected passages and current consumers again, and check owner suitability, each accepted task's
operational purpose against its `required_outcome`, benefit direction, gate scope and closure
premises. If a separate reviewer is used, give it the workflow references and raw artifacts with
minimal task instructions and without prior conclusions or intended answers, so its read is not
anchored on the plan. Worked examples are bounded illustrations, not classifier inputs. Structural
success cannot establish preservation.
