#!/usr/bin/env bash
# User identity canonicalization — sourced by hook-utils.sh (used in team mode).
#
# Maps multiple forms of one person's identity (gh login, git user.name, $USER)
# to ONE canonical directory name using <knowledge-repo>/identities.json:
#
#   gh authenticated        -> "alice-gh"
#   gh missing, git config  -> "AliceSmith"  (from "Alice Smith")
#   neither                 -> "alice"       (from $USER)

# CR-safe jq (Windows jq emits CRLF; the CR survives $( ) and corrupts values).
_CRSAFE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
while [[ "$_CRSAFE" != "/" && ! -f "$_CRSAFE/scripts/lib/cr-safe-jq.sh" ]]; do
  _CRSAFE="$(dirname "$_CRSAFE")"
done
[[ -f "$_CRSAFE/scripts/lib/cr-safe-jq.sh" ]] && source "$_CRSAFE/scripts/lib/cr-safe-jq.sh"

# Canonicalize a raw username. Echoes canonical name, or raw name if unregistered.
hook_canonical_user() {
  local raw="${1:-}"
  [[ -n "$raw" ]] || { echo ""; return 0; }

  hook_resolve_log_repo 2>/dev/null || { echo "$raw"; return 0; }
  local registry="${LOG_REPO_DIR:-}/identities.json"
  [[ -f "$registry" ]] || { echo "$raw"; return 0; }
  command -v jq >/dev/null 2>&1 || { echo "$raw"; return 0; }

  # Match on the RESOLVED NAME ONLY (case-insensitive) so shared container
  # $USER / inherited git email never collapses two humans onto one user.
  local canonical
  canonical="$(jq -r --arg raw "$raw" '
    def norm: ascii_downcase | gsub("[^a-z0-9_@.-]"; "");
    ($raw | norm) as $me
    | [ .users[]?
        | select(
            (([.canonical // ""] + (.aliases // [])) | map(norm) | index($me) != null)
          )
        | .canonical ]
    | if length == 1 then .[0] else "" end
  ' "$registry" 2>/dev/null || echo "")"

  if [[ -n "$canonical" && "$canonical" != "null" ]]; then
    echo "$canonical"
  else
    echo "$raw"
  fi
}

# Echoes the canonical user who has claimed <string>, or empty if unclaimed.
hook_identity_owner() {
  local raw="${1:-}"
  [[ -n "$raw" ]] || { echo ""; return 0; }

  hook_resolve_log_repo 2>/dev/null || { echo ""; return 0; }
  local registry="${LOG_REPO_DIR:-}/identities.json"
  [[ -f "$registry" ]] || { echo ""; return 0; }
  command -v jq >/dev/null 2>&1 || { echo ""; return 0; }

  jq -r --arg raw "$raw" '
    def norm: ascii_downcase | gsub("[^a-z0-9_@.-]"; "");
    ($raw | norm) as $me
    | [ .users[]?
        | select(
            (([.canonical // ""] + (.aliases // [])) | map(norm) | index($me) != null)
          )
        | .canonical ]
    | if length == 1 then .[0] else "" end
  ' "$registry" 2>/dev/null || echo ""
}

# Warn in team mode when a user is unregistered and could resolve differently elsewhere.
hook_identity_warning() {
  local name="${1:-}"
  [[ -n "$name" ]] || return 0

  hook_resolve_log_repo 2>/dev/null || return 0
  local registry="${LOG_REPO_DIR:-}/identities.json"
  [[ -f "$registry" ]] || return 0
  command -v jq >/dev/null 2>&1 || return 0

  local known
  known="$(jq -r --arg n "$name" '
    def norm: ascii_downcase;
    [ .users[]? | select(((.canonical // "") | norm) == ($n | norm)) ] | length
  ' "$registry" 2>/dev/null || echo "0")"
  [[ "$known" == "0" ]] || return 0

  local gh_login="" git_name="" sanitized_git=""
  if command -v gh >/dev/null 2>&1; then
    gh_login="$(gh api user --jq '.login' 2>/dev/null || echo "")"
  fi
  git_name="$(git config user.name 2>/dev/null || echo "")"
  sanitized_git="$(printf '%s' "$git_name" | tr -cd 'a-zA-Z0-9_-')"

  if [[ -z "$gh_login" ]]; then
    echo "IDENTITY: gh is not authenticated, so '$name' came from a fallback. Run: bash scripts/utils/register-identity.sh"
  elif [[ -n "$sanitized_git" && "$sanitized_git" != "$gh_login" ]]; then
    echo "IDENTITY: '$name' is not in identities.json, and git user.name would resolve to '$sanitized_git' without gh. Run: bash scripts/utils/register-identity.sh"
  fi
}
