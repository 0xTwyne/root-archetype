# Utility Scripts

Shared operational helpers used across hooks, skills, and manual workflows.

| Script | Purpose |
|---|---|
| `commit-paths.sh` | Multi-session-safe explicit-path commit via private `GIT_INDEX_FILE` |
| `checkpoint.sh` | Fast deterministic mid-session progress entry + index rebuild + knowledge push |
| `push-logs.sh` | Rebuild knowledge indexes, commit `logs/ notes/ wiki/`, pull-rebase, and push |
| `scan-staged-secrets.sh` | Scan staged added diff lines against `scripts/hooks/lib/secret-patterns.txt` |
| `check_secret_refs.sh` | Verify keystore reference files contain no literal secrets or malformed `op://` refs |
| `init-log-repo.sh` | Initialize a new `<project>-knowledge` repository |
| `generate-readme.sh` | Regenerate concrete `README.md` dynamically from project state |
| `agent_log.sh` | Coarse append-only task/session JSONL logger (targets knowledge repo) |
| `agent_log_analyze.sh` | Summarize and inspect `agent_audit.log` in the knowledge repo |
| `detect-maintainers.sh` | Team mode: infer candidate maintainers from child repo metadata |
| `register-identity.sh` | Team mode: register user aliases in `<knowledge-repo>/identities.json` |
