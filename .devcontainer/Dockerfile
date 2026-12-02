# syntax=docker/dockerfile:1.7

# Clean, project-agnostic dev container for governed multi-repo workspaces.
# Includes Claude Code, Codex CLI, GitHub CLI (from upstream apt), Python 3,
# uv, jq, ripgrep, fd, git, and tmux.

ARG NODE_IMAGE=node:22-bookworm-slim
FROM ${NODE_IMAGE} AS node

ARG CLAUDE_CODE_VERSION=latest
ARG CODEX_VERSION=latest

ENV NPM_CONFIG_PREFIX=/usr/local/share/npm-global \
    NPM_CONFIG_FUND=false \
    NPM_CONFIG_AUDIT=false \
    NPM_CONFIG_UPDATE_NOTIFIER=false \
    NPM_CONFIG_PROGRESS=false \
    NPM_CONFIG_CACHE=/root/.npm \
    PATH="/usr/local/share/npm-global/bin:${PATH}"

RUN mkdir -p /usr/local/share/npm-global

RUN --mount=type=cache,target=/root/.npm \
  npm install -g \
    "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}" \
    "@openai/codex@${CODEX_VERSION}" \
  && corepack enable --install-directory /usr/local/share/npm-global/bin

FROM ubuntu:24.04

ARG TZ=UTC
ENV TZ="${TZ}"

RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
  apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    less \
    procps \
    zsh \
    unzip \
    openssh-client \
    jq \
    vim \
    tmux \
    git \
    ripgrep \
    fd-find \
    python3 \
    python3-venv \
  && rm -rf /var/lib/apt/lists/*

# Install GitHub CLI from GitHub's upstream apt repository (distro packages lag
# behind and break `gh pr edit` on retired GraphQL fields).
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
  mkdir -p -m 755 /etc/apt/keyrings \
  && curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg \
       -o /etc/apt/keyrings/githubcli-archive-keyring.gpg \
  && chmod go+r /etc/apt/keyrings/githubcli-archive-keyring.gpg \
  && echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" \
       > /etc/apt/sources.list.d/github-cli.list \
  && apt-get update && apt-get install -y --no-install-recommends gh \
  && rm -rf /var/lib/apt/lists/*

RUN if command -v fdfind >/dev/null 2>&1 && [ ! -e /usr/local/bin/fd ]; then \
    ln -s /usr/bin/fdfind /usr/local/bin/fd; \
  fi

COPY --from=node /usr/local/ /usr/local/
COPY --from=ghcr.io/astral-sh/uv:latest /uv /bin/uv

RUN git config --system worktree.useRelativePaths true \
  && git config --system --add safe.directory /workspace

RUN if ! id -u "node" >/dev/null 2>&1; then \
    useradd -m -s /bin/bash "node"; \
  fi

RUN mkdir -p /usr/local/share/npm-global /commandhistory /workspace \
    /home/node/.claude /home/node/.codex /home/node/.npm /home/node/.config \
  && touch /commandhistory/.bash_history /commandhistory/.zsh_history \
  && chown -R node:node /usr/local/share/npm-global /commandhistory /workspace \
    /home/node/.claude /home/node/.codex /home/node/.npm /home/node/.config

ENV DEVCONTAINER=true \
    HOME=/home/node \
    XDG_CONFIG_HOME=/home/node/.config \
    NPM_CONFIG_PREFIX=/usr/local/share/npm-global \
    NPM_CONFIG_CACHE=/home/node/.npm \
    PATH="/home/node/.local/bin:/usr/local/share/npm-global/bin:${PATH}"

WORKDIR /workspace
USER node
