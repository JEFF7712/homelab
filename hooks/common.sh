#!/usr/bin/env bash
set -euo pipefail
HOOKS_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck disable=SC2034
REPO_ROOT=$(cd "$HOOKS_DIR/.." && pwd)
# Seconds each best-effort helper may take before the hook falls open. Short,
# because clients allow a whole PreToolUse hook only 5 s; tests that assert a
# helper's effect raise it, since a loaded machine can exceed it.
HOOK_STEP_TIMEOUT=${AGENT_HOOK_STEP_TIMEOUT:-0.5}
hook_load() {
  [[ ${AGENT_HOOK_ACTIVE:-0} != 1 ]] || return 1
  HOOK_INPUT=$(cat)
  command -v jq >/dev/null 2>&1 || return 1
  jq -e 'type == "object"' >/dev/null 2>&1 <<<"$HOOK_INPUT" || return 1
  hook_trace received
}
hook_trace() {
  [[ ${AGENT_HOOK_TRACE:-0} == 1 ]] || return 0
  [[ -n ${HOOK_INPUT:-} ]] || return 0
  (cd "$REPO_ROOT" && AGENT_HOOK_ACTIVE=1 timeout "$HOOK_STEP_TIMEOUT" python -m scripts.agent.hook_runtime trace "$1" <<<"$HOOK_INPUT" >/dev/null 2>&1) || true
}
hook_housekeeping() {
  [[ ${AGENT_HOUSEKEEPING:-1} == 1 ]] || return 0
  command -v flock >/dev/null 2>&1 || return 0
  mkdir -p "$REPO_ROOT/.agent-state" || return 0
  (cd "$REPO_ROOT" && AGENT_HOOK_ACTIVE=1 setsid flock -n .agent-state/housekeeping.lock \
    python -m scripts.agent.worktree_gc --apply --quiet) </dev/null >/dev/null 2>&1 &
}
hook_event() { jq -r '.hook_event_name // .event // empty' <<<"$HOOK_INPUT"; }
hook_ok() { hook_trace empty; printf '%s\n' '{}'; exit 0; }
hook_context() {
  local event
  hook_trace context
  event=$(hook_event)
  case "$event" in
    sessionStart)
      jq -n --arg value "$1" '{additional_context:$value}'
      ;;
    *)
      jq -n --arg value "$1" \
        '{hookSpecificOutput:{hookEventName:"SessionStart",additionalContext:$value}}'
      ;;
  esac
}
