# Multi-Tier Knowledge Clearance (Optional Pattern)

By default, `init-project.sh` creates **one** `<project>-knowledge` repository shared by the entire team. That single-tier model is ideal for solo owners and flat engineering teams.

For organizations with distinct confidentiality boundaries (external auditors/partners, internal engineering, executive/legal/HR/cap-table), you can extend the same git stack into **multiple clearance-tiered knowledge repositories** without introducing a custom access-control server.

---

## 1. Repo-per-Clearance-Tier Model

Use separate GitHub repositories gated by GitHub team ACLs:

| Tier | Repository Pattern | Typical Audience | GitHub Team Access |
|---|---|---|---|
| **Tier 0 (Partner)** | `<project>-knowledge-partner` | External auditors, integration partners | Partner team + all internal teams |
| **Tier 1 (Internal)** | `<project>-knowledge` | Core engineering, ops, CI/autonomous bots | Internal team + automation tokens |
| **Tier 2 (Restricted)** | `<project>-knowledge-exec` | Founders, legal, cap table, M&A, HR | Restricted leadership team only |

Because `scripts/bootstrap.sh` clones only repos accessible to the caller's credentials (warning without aborting on inaccessible repos), a Tier-1 engineer or autonomous bot **never has Tier-2 files on disk or in its token scope**. That creates a hard OS/ACL boundary with zero prompt-injection surface for reading upward.

---

## 2. Critical Security Invariant: Prevent "Write-Down"

The failure mode of multi-tier knowledge repos is not lower-clearance users reading upward — it is a **higher-clearance user's agent leaking downward**:

- Example: a Tier-2 member clones both Tier-1 and Tier-2 knowledge repos in one workspace, reads a restricted legal or board document during a session, and then `/wrap-up`, `facts.md`, a compiled wiki edit, or an external transcript shipper writes a summary into Tier-1 `<project>-knowledge`.

Enforce one of two mechanical controls:

1. **Workspace / container isolation (simplest, strongest):** Clone Tier-2 repositories **only** inside a dedicated Tier-2 workspace or container whose knowledge target and logs point exclusively to `<project>-knowledge-exec`. Cross-tier bleed cannot happen by construction.
2. **Session-level taint tracking (if sharing one workspace):** Mark a session as tainted the first time a tool reads any path under `repos/*-exec/`. Once tainted, block writes to lower-tier knowledge repos in `scripts/hooks/pre-edit-guard.sh` and disable any shared lower-tier transcript/log shipping.

---

## 3. Safe Cross-Boundary "Agent Office Hours"

Do **not** expose an unmonitored LLM holding Tier-2 context directly to Tier-1 or external callers — an LLM is not a cryptographic access boundary and is vulnerable to prompt injection or iterative probing.

If you need cross-boundary Q&A (e.g., an external partner or auditor consulting your project's agent):

- **Pre-sanitized Tier-0 surface:** Mount the external-facing agent strictly on `<project>-knowledge-partner` (Tier 0) + public code/docs, with zero access to Tier-1/Tier-2 repos.
- **Draft-only human downgrader:** Let the private Tier-2 agent draft answers against full internal context, then require a Tier-2 human to review and approve before the reply crosses the boundary.
