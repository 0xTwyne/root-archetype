#!/usr/bin/env bash
set -euo pipefail

# Agent audit log analyzer — resolves the knowledge repo automatically.
# Usage: ./agent_log_analyze.sh [--summary|--errors|--sessions|--timeline N|--loops|--commands|--files]

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(git -C "$SCRIPT_DIR" rev-parse --show-toplevel 2>/dev/null || (cd -- "$SCRIPT_DIR/../.." && pwd))"

if [[ -f "$ROOT_DIR/scripts/hooks/lib/hook-utils.sh" ]]; then
  PROJECT_DIR="$ROOT_DIR"
  source "$ROOT_DIR/scripts/hooks/lib/hook-utils.sh" 2>/dev/null || true
  hook_resolve_log_repo "$ROOT_DIR" 2>/dev/null || true
fi

LOG_DIR="${AGENT_LOG_DIR:-${LOG_REPO_DIR:-$ROOT_DIR}/logs}"
LOG_FILE="${LOG_DIR}/agent_audit.log"

RED='\033[0;31m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

if [[ ! -f "$LOG_FILE" ]]; then
  echo "No audit log found at ${LOG_FILE}"
  exit 0
fi

case "${1:---summary}" in
  --summary)
    echo -e "${BLUE}=== Agent Audit Summary ===${NC}"
    echo ""
    local_sessions="$(jq -r '.session' "$LOG_FILE" | sort -u | wc -l | tr -d ' ')"
    total_entries="$(wc -l < "$LOG_FILE" | tr -d ' ')"
    errors="$(grep -c '"ERROR"' "$LOG_FILE" 2>/dev/null || true)"
    warnings="$(grep -c '"WARN"' "$LOG_FILE" 2>/dev/null || true)"
    [[ "$errors" =~ ^[0-9]+$ ]] || errors=0
    [[ "$warnings" =~ ^[0-9]+$ ]] || warnings=0
    echo "Log file:  ${LOG_FILE}"
    echo "Sessions:  ${local_sessions}"
    echo "Entries:   ${total_entries}"
    echo -e "Errors:    ${RED}${errors}${NC}"
    echo -e "Warnings:  ${YELLOW}${warnings}${NC}"
    echo ""
    echo "Recent activity:"
    tail -5 "$LOG_FILE" | jq -r '"\(.ts) [\(.level)] \(.cat): \(.msg)"'
    ;;
  --errors)
    echo -e "${RED}=== Errors and Warnings ===${NC}"
    (grep -E '"(ERROR|WARN)"' "$LOG_FILE" || true) | jq -r '"\(.ts) [\(.level)] \(.msg) | \(.details)"'
    ;;
  --sessions)
    echo -e "${BLUE}=== Sessions ===${NC}"
    jq -r '.session' "$LOG_FILE" | sort -u | while read -r sid; do
      [[ -n "$sid" ]] || continue
      count="$(grep -c "\"${sid}\"" "$LOG_FILE" || true)"
      first="$(grep "\"${sid}\"" "$LOG_FILE" | head -1 | jq -r '.ts' || true)"
      last="$(grep "\"${sid}\"" "$LOG_FILE" | tail -1 | jq -r '.ts' || true)"
      echo "${sid}: ${count} entries (${first} -> ${last})"
    done
    ;;
  --timeline)
    N="${2:-20}"
    echo -e "${BLUE}=== Last ${N} entries ===${NC}"
    tail -n "$N" "$LOG_FILE" | jq -r '"\(.ts) [\(.level)] \(.cat): \(.msg)"'
    ;;
  --loops)
    echo -e "${YELLOW}=== Loop Detection ===${NC}"
    echo "Commands repeated 3+ times in same session:"
    jq -r 'select(.cat == "CMD_INTENT") | "\(.session)|\(.msg)"' "$LOG_FILE" | \
      sort | uniq -c | sort -rn | awk '$1 >= 3 {print "  " $1 "x: " $2}'
    ;;
  --commands)
    echo -e "${BLUE}=== Command Frequency ===${NC}"
    jq -r 'select(.cat == "CMD_INTENT") | .msg' "$LOG_FILE" | sort | uniq -c | sort -rn | head -20
    ;;
  --files)
    echo -e "${BLUE}=== File Modifications ===${NC}"
    jq -r 'select(.cat == "FILE_MODIFY") | "\(.ts) \(.msg) \(.details)"' "$LOG_FILE"
    ;;
  *)
    echo "Usage: $0 [--summary|--errors|--sessions|--timeline N|--loops|--commands|--files]"
    ;;
esac
