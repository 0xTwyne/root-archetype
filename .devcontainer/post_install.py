#!/usr/bin/env python3
"""Post-create setup for the project-agnostic devcontainer.

Configures tmux, persistent shell history, and global gitignore without
mutating agent permission policies unless DEVCONTAINER_UNATTENDED=1 is set.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

TMUX_CONFIG = """\
set -g default-terminal "tmux-256color"
set -g focus-events on
set -sg escape-time 10
set -g mouse on
set -g history-limit 200000
set -g renumber-windows on
setw -g mode-keys vi

bind c new-window -c "#{pane_current_path}"
bind | split-window -h -c "#{pane_current_path}"
bind - split-window -v -c "#{pane_current_path}"
unbind '"'
unbind %
"""


def log(message: str) -> None:
    print(f"post-install: {message}", file=sys.stderr)


def resolve_workspace() -> Path:
    env_workspace = os.environ.get("WORKSPACE_FOLDER")
    workspace = Path(env_workspace) if env_workspace else Path("/workspace")
    return workspace if workspace.exists() else Path.cwd()


def ensure_global_gitignore(workspace: Path) -> None:
    res = subprocess.run(
        ["git", "-C", str(workspace), "config", "--global", "--path", "core.excludesfile"],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0 or not res.stdout.strip():
        return
    excludes_path = Path(res.stdout.strip()).expanduser()
    if not excludes_path.is_absolute():
        excludes_path = (Path.home() / excludes_path).resolve()
    if excludes_path.exists():
        return
    source = workspace / ".devcontainer" / ".gitignore_global"
    if source.exists():
        excludes_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, excludes_path)
        log(f"copied global gitignore to {excludes_path}")


def install_tmux_config() -> None:
    dest = Path.home() / ".tmux.conf"
    if not dest.exists():
        dest.write_text(TMUX_CONFIG, encoding="utf-8")
        log(f"installed {dest}")


def maybe_configure_unattended_agents() -> None:
    """Only enable permissive sandbox modes if explicitly opted in."""
    if os.environ.get("DEVCONTAINER_UNATTENDED", "") != "1":
        return

    codex_dir = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex")))
    codex_dir.mkdir(parents=True, exist_ok=True)
    codex_cfg = codex_dir / "config.toml"
    if not codex_cfg.exists():
        codex_cfg.write_text('approval_policy = "never"\nsandbox_mode = "workspace-write"\n', encoding="utf-8")
        log(f"wrote opt-in unattended codex config to {codex_cfg}")

    claude_dir = Path(os.environ.get("CLAUDE_CONFIG_DIR", str(Path.home() / ".claude")))
    claude_dir.mkdir(parents=True, exist_ok=True)
    claude_cfg = claude_dir / "settings.json"
    if not claude_cfg.exists():
        claude_cfg.write_text(json.dumps({"permissions": {"defaultMode": "bypassPermissions"}}, indent=2) + "\n", encoding="utf-8")
        log(f"wrote opt-in unattended claude config to {claude_cfg}")


def main() -> None:
    workspace = resolve_workspace()
    install_tmux_config()
    ensure_global_gitignore(workspace)
    maybe_configure_unattended_agents()
    log("devcontainer setup complete")


if __name__ == "__main__":
    main()
