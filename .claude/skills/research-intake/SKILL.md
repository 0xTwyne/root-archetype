---
name: research-intake
description: Ingest high-signal external research (papers, repos, articles, benchmarks) into the knowledge repo when tied to a concrete project question. Use when user says "research intake", "ingest this", or provides external links to archive. Do NOT use for querying existing knowledge (use project-wiki) or speculative bulk crawling.
---

# Research Intake

Capture high-signal external sources in the knowledge repository without turning research into an unbounded markdown backlog.

## Scope & Anti-Bloat Discipline

- **Tie every intake to a concrete project question or hypothesis.** Before authoring a long deep-dive, ask whether a short empirical spike (<1–2 hours) would answer the question faster than more reading.
- **No recursive literature sweeps by default.** Ingest the provided source(s) only; do not recursively expand citations unless the operator explicitly asks.
- **Do not create placeholder handoffs just to clear a checklist.** Only open a handoff if concrete work is actually scheduled.

## Where to Write

Resolve `LOG_REPO` from `.archetype-manifest.json` (`log_repo_name` → `repos/<name>`):

- Deep-dive summary → `repos/<log_repo>/notes/<user>/research/<kebab-slug>.md`
- Per-user index → `repos/<log_repo>/notes/<user>/research/intake_index.yaml`
- Curated shared index (promoted during wiki review) → `repos/<log_repo>/wiki/research/intake_index.yaml`

## Workflow

1. **Deduplicate:** check `notes/<user>/research/intake_index.yaml` and `wiki/research/intake_index.yaml` for the URL or title.
2. **Extract:** write a concise summary (`<= 80` lines) focusing on concrete mechanisms, measured tradeoffs, and direct applicability to this project:
   ```markdown
   # <Title>

   **Source**: <URL or citation>
   **Ingested**: <YYYY-MM-DD>
   **Categories**: <taxonomy categories from wiki/taxonomy.yaml>
   **Confidence**: external

   ## Key Takeaways
   - <Concrete finding or mechanism>

   ## Project Relevance & Next Step
   <What question this informs, and the smallest concrete test or decision it enables (or "archive as reference only")>
   ```
3. **Index:** append to `notes/<user>/research/intake_index.yaml`:
   ```yaml
   - title: "<Title>"
     source: "<URL>"
     date: "<YYYY-MM-DD>"
     categories: [<cat1>, <cat2>]
     deep_dive: "<kebab-slug>.md"
     status: reference
   ```
   (`status`: `reference`, `spike-planned`, `adopted`, or `rejected`.)

## Gotchas

- Never write to root `knowledge/` — root `knowledge/` does not exist in spawned projects.
- Mark unverified third-party claims `Confidence: external` until validated against project code.
- Keep deep-dives concise; link to the primary source instead of paraphrasing whole papers.
