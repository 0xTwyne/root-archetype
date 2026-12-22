---
title: Research Intake Cross-Reference Map
category: research
scope: []
tags: [research]
sources:
  - wiki/taxonomy.yaml
  - wiki/research/intake_index.yaml
created: 2026-01-01
updated: 2026-01-01
confidence: inferred
---

# Research Intake Cross-Reference Map

> Where to look before concluding that an external technique is new, uncovered or unowned.
> Used by research-intake Stage 1 (cross-reference) and Stage 3 (consumer discovery).

## How to use this map

- One `###` block per category in `wiki/taxonomy.yaml`. Keep the two in sync: add a block when a
  category is added, and never invent categories here.
- Search **both** `notes/*/handoffs/active/` **and** `notes/*/handoffs/completed/`. A completed
  handoff often already settled the question an intake raises.
- Resolve renamed, folded or pointer handoffs before concluding a topic is uncovered. A handoff that
  says it was merged elsewhere is a pointer; follow it to the live owner.
- Record the search terms and surfaces you actually inspected in the Stage-3 plan. A search that
  found nothing is a bounded negative, not proof of absence.
- Ground capability claims in `wiki/research/stack_capabilities.yaml`, not in this map.
- Also run `python3 scripts/knowledge.py query "<topic>" --human` from the governance root.

## Categories

### architecture

- **Wiki:** `wiki/concepts/`, `wiki/repos/` (fill in the articles that matter)
- **Handoffs:** (active and completed handoff files that own this area)
- **Child repos:** (registered repos under `repos/` and the key paths to inspect)
- **Search terms:** (project-specific vocabulary, aliases and abbreviations)

### operations

- **Wiki:** `wiki/operations/`
- **Handoffs:**
- **Child repos:**
- **Search terms:**

### governance

- **Wiki:** `wiki/operations/`, `wiki/tooling/`
- **Handoffs:**
- **Child repos:**
- **Search terms:**

### tooling

- **Wiki:** `wiki/tooling/`
- **Handoffs:**
- **Child repos:**
- **Search terms:**

### research

- **Wiki:** `wiki/research/`, `wiki/research/deep-dives/intake-digests/`
- **Handoffs:**
- **Child repos:**
- **Search terms:**
