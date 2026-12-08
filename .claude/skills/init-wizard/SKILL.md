---
name: init-wizard
description: Guided post-initialization setup wizard for a newly spawned project. Use when .needs-init exists in project root (flagged by session-start.sh). Do NOT use on already-configured projects.
---

# Init Wizard

Interactive setup walkthrough for projects initialized with `./init-project.sh <name> --guided`.

Read `.archetype-manifest.json` first to inspect `collaboration_mode` (`solo` or `team`), `log_repo_name`, and `template_values`.

## Steps

### 1. Project Description
- Ask the operator for a concise description of this workspace.
- Update `.archetype-manifest.json` → `template_values.description`.

### 2. Register Child Repos
- Ask for child repo paths and short purposes (the knowledge repo `repos/<log_repo_name>/` is already initialized).
- Register each with `bash scripts/repos/register-repo.sh <name> <path> --purpose "<purpose>"` (in `team` mode, pass `--maintainer <email>` if known).

### 3. Team Configuration (`collaboration_mode == "team"` only)
- Skip this step entirely in `solo` mode.
- Confirm `global_maintainers` and `repo_maintainers` in `MAINTAINERS.json` (optionally run `bash scripts/utils/detect-maintainers.sh <name> <path>`).
- Remind collaborators to run `bash scripts/utils/register-identity.sh` once so their aliases resolve to one directory.

### 4. Secrets & Rotation Register
- Ask which keystore backend the project uses (1Password, sops+age, pass, Vault, cloud secrets manager, or none yet) and review `secrets/.secretpaths`.
- Point to `docs/guides/secrets-policy.md`. Add metadata/reference entries (never values) for any existing Tier-1/2 credentials to `docs/rotation-register.json` and run `python3 scripts/validate/validate_rotation_register.py`.

### 5. Knowledge Taxonomy & Research Intake
- Review `repos/<log_repo_name>/wiki/taxonomy.yaml` and replace starter categories with the project's actual domain topics.
- Confirm `repos/<log_repo_name>/wiki/research/intake-config.json` — ships ready out of the box (`mode: "full"`, `selection_policy: "accept-all-recommended"`, `max_waves: 2`, raw-anchor & second-reader checks ON); customize `project_context.primary_targets`, `exclusion_rules`, or `max_waves` only if needed.

### 6. Review Hooks & Branch Protection
- Confirm the 7 default hooks in tracked `.claude/settings.json` (`session-start.sh`, `check_secrets_read.sh`, `check_filesystem_path.sh`, `pre-edit-guard.sh`, `check_destructive_git.sh`, `check_test_safety.sh`, `check_clone_destination.sh`).
- Confirm `.github/CODEOWNERS` names the right GitHub handle(s) and remind the maintainer to enable "Require review from Code Owners" in GitHub branch protection on `main`.

### 7. Finalize
- Run `bash scripts/utils/generate-readme.sh` to refresh `README.md`.
- Run validators:
  ```bash
  bash scripts/session/health_check.sh
  python3 scripts/validate/validate_repo.py
  python3 scripts/validate/validate_skills.py
  python3 scripts/validate/validate_intake.py
  python3 scripts/validate/validate_rotation_register.py
  ```
- Remove `.needs-init` and summarize what was configured.

## Gotchas

- `.claude/settings.json` and `.claude/skills/` are tracked in git — commit any customizations so collaborators receive them on `git pull`.
- Always edit taxonomy at `repos/<log_repo_name>/wiki/taxonomy.yaml`, never under root `knowledge/`.
- Update `.needs-init`'s `steps_remaining` after each completed or skipped step so interrupted setup resumes cleanly.
