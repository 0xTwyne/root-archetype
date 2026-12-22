# Rubrics and templates

Companion to `SKILL.md`. Config keys are in `config-reference.md`; index and sidecar schemas are in
`intake-schema.md`; the filing payload is in `session-and-filing.md`.

## 1. Stage-1 rubric (persisted on every entry)

| Field | Values | Guidance |
|---|---|---|
| `novelty` | `high`, `medium`, `low` | Mechanism, result or failure mode not already in the wiki or handoffs. (`duplicate` is legacy-read only; duplicates are never persisted.) |
| `relevance` | `high`, `medium`, `low`, `none` | Directness to active goals, bottlenecks, child repos and every deployment target. |
| `credibility` | integer `0..6` | Arithmetic below. Omit for repos/blogs with no empirical claims. |
| `verdict` | 7-value enum | Below. |

**Credibility arithmetic** (clamp to `0..6`): peer-reviewed venue `+2`; published ≤ 12 months ago `+1`,
> 24 months `−1`; established lab or maintainer `+1`; commercial bias toward the result `−1`; each
independent corroboration `+1` (max `+2`). Restatements (vendor blogs, press, newsletters) are not
corroboration.

**Verdicts:**

| Verdict | Meaning |
|---|---|
| `new_opportunity` | New, relevant, not covered anywhere. |
| `worth_investigating` | Relevant; needs a dive before any conclusion. |
| `adopt_patterns` | Ideas or methods to adopt; no component dependency. |
| `adopt_component` | A concrete artifact (library, model, dataset) to adopt. |
| `already_integrated` | Already covered; name where (wiki article, handoff, code path). |
| `superseded` | In scope but out-competed; **name the successor**. |
| `not_applicable` | Out of scope. Needs the most justification of any verdict; in-domain but worse is `superseded`, not this. |

**Dive priority** (ranking only, not persisted): score relevance, novelty, feasibility and evidence
quality 1–5 each. Recommend a dive when relevance ≥ 3 and the other three sum to ≥ 9, or whenever the
operator flagged the source.

**Decline completeness.** Every entry with relevance ≥ `medium` or verdict `adopt_patterns` is either
recommended for a dive or declined with an entry-specific reason. A silent drop is a defect. The
reasons in `stage1.invalid_decline_reasons` are invalid as a sole reason (overlap with existing work,
weak evidence, training-heavy, platform/vendor mismatch, license, missing feature or plumbing,
build/port cost, no reference code, no published weights). Unwritten code is a task, not a blocker.
Only `project_context.exclusion_rules` are standing declines.

## 2. Stage-1 report

```markdown
## Research Intake Report — Stage 1 — {YYYY-MM-DD} ({run-slug})

### Processed entries
| ID | Title | Type | Novelty | Relevance | Cred. | Verdict | Custody | Notes |

### Literature expansion
{N} added (depth ≤ {max_expansion_depth}, cap {max_expansion_candidates}). Refused: {seed → reason} ...

### Cheap contradiction pass (provisional; for dive priority only)
| ID | Claim | Query | Finding | Independent or restatement |

### Recommended deep dives (ranked)
1. {ID} — {why; framing question it answers}

### Preliminary actionables [ALL UNVERIFIED — hypotheses, not commitments]
| Row | Entry | Hypothesis (no numbers from unverified entries) |

### Explicit declines
| ID | Entry-specific reason |

### Steering ledger
{N} rows recorded verbatim; {M} pending disposition.
```

The report is written by reading back from the index, not from memory.

## 3. Dive report (`deep-dives/<run-slug>/w<k>-<cluster>.md`)

```markdown
---
title: Deep dive — {cluster} ({run-slug})
category: research
scope: [{log_repo_name}]
tags: [research]
sources:
  - {source URL per entry}
created: {YYYY-MM-DD}
updated: {YYYY-MM-DD}
confidence: verified
---

# Deep dive — {cluster}

<!-- ENTRY: {id} -->
## {id} — {title}

**Framing questions:** {the configured questions, answered briefly}
**Read depth:** FULL | PARTIAL (not read: ...) · **Custody:** anchored · **Revision:** {source_revision}

### Claim verification
| # | Claim | Verdict | Locator | Anchor (quarantined excerpt or quote hash) |

### Adversarial pass
{replications, failed reproductions, contested baselines; independent vs restatement}

### Derived-actionables ledger
| Row | Action (draft task) | Proposed owner | Disposition (proposed / declined + reason) |

### Dive-surfaced sources
| Candidate | Why it matters | Recommendation (ingest-and-dive / decline + reason) |

Artifact audit: clean
```

## 4. Operator brief (`deep-dives/<run-slug>/operator-brief.md`)

- Top decisions (3–5 lines), packet list with postures, and sub-agent count per tier.
- Gate status: quality receipt (exit, SHA), second reader (`total`, `entailed`, `partial`,
  `not_entailed` — must be 0), close-out gate closed (yes/no), payload validation (exit).
- Steering reconciliation: every row with its disposition and plan ref or reason.
- Declines and monitors with their triggers.
- What approval authorizes: exactly the plan's named edits, nothing else.

## 5. Handoff stub (from `templates/handoff-template.md`)

```markdown
# {Technique Name}

**Status**: stub
**Created**: {YYYY-MM-DD} (via research intake, operator-approved {plan date})
**Categories**: {cat1}, {cat2}
**Owner**: {owning user or role}

## Track: {track name}

### Backlog
- [ ] **{TASK-ID}** [{class}] {task text}
  · done when: {condition}
  · gate: {IDs or none}

## Objective
{the project decision this serves}

## Research Context
| Intake | Title | Relevance | Verdict | Anchored claims used |

## Open Questions

## Notes
```

Each new handoff gets exactly one index entry; after filing, `python3 scripts/knowledge.py index`
regenerates `notes/handoffs/INDEX.md` and `python3 scripts/knowledge.py lint` must report no orphan.

## 6. Wiki digest (`wiki/research/<YYYY-MM-DD>-intake-<run-slug>.md`)

```markdown
---
title: Research Intake Digest — {YYYY-MM-DD} ({Topic})
category: research
scope: [{log_repo_name}]
tags: [research]
sources:
  - repos/{log_repo_name}/wiki/research/deep-dives/{run-slug}/stage3-plan.md
created: {YYYY-MM-DD}
updated: {YYYY-MM-DD}
confidence: verified
---

# Research Intake Digest — {YYYY-MM-DD} ({Topic})

> One-sentence synthesis of the batch and the decisions taken.

## Key Facts
- Ingested {N} entries ({first}..{last}), {W} Stage-2 waves, {A} anchored claims verified.
- Filed {T} tasks, {M} monitors, {K} declines.

## Top Decisions & Actionables
- **{TASK-ID}**: summary + link to owner handoff.

## Monitors & Declines
- **{M1 / K1}**: rationale + reopen trigger (no IDs in decline reopen text).

## Sources
- [Stage-3 Plan](deep-dives/{run-slug}/stage3-plan.md)
```

Dive-ledger fields are rendered separately by
`python3 .claude/skills/research-intake/scripts/intake_dive_digests.py` into
`wiki/research/deep-dives/intake-digests/`.

## 7. Stage-4 report

```markdown
## Research Intake — Stage 4 — {YYYY-MM-DD} ({run-slug})
- Files changed: {list}; only own files staged.
- Checkbox flips / new tasks: {per owner: +N new, M refined, K ticked}.
- New handoffs: {paths}, each with one index entry.
- Entries updated: {IDs → integration_disposition}.
- Declines / monitors recorded: {count}.
- Validation: validate_intake.py {exit}; knowledge.py index {exit}; lint {exit}; digests --check {exit}.
- Durable records: {deep-dives/<run-slug>/ files committed}; session reconciled: {true/false}.
- Dive files reaching the wiki: {all / missing: ...}.
```
