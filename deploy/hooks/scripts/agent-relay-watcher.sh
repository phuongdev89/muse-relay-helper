#!/usr/bin/env bash
# Agent Relay watcher — SILENT hook, poll 10s. One tick: recover stuck
# 2_processing/ messages (dead runner -> 1_pending, retries>3 or no
# runner -> 0_exception) and post runner status changes to the gateway
# report_progress endpoint (on change + every 60s while processing;
# sleeping when no live runner and no recent wake).
# Pipeline v2 (2.0.3). Never fails: `relay.py watcher-tick` always
# exits 0 and ignores report_progress errors (the endpoint does not
# exist on the gateway yet). This hook never wakes anyone.
set -euo pipefail
source "$HATCH_HOOK_RUNTIME"
# .env first: paths/thresholds from .env (see .env.example); real env wins.
_ENV_FILE="${RELAY_ENV_FILE:-$HOME/workspace/agent-relay/.env}"
[ -f "$_ENV_FILE" ] && { set -a; . "$_ENV_FILE" 2>/dev/null || true; set +a; }
RELAY_DIR="${RELAY_DIR:-$HOME/workspace/agent-relay}"

RELAY="${RELAY_HELPER_PATH:-$HOME/workspace/custom-connectors/custom.agent-relay/bin/relay.py}"
OUT="$(python3 "$RELAY" watcher-tick 2>&1)" || RC=$?
RC=${RC:-0}
if [ "$RC" -ne 0 ]; then
  log "watcher-tick failed" "{\"rc\": $RC, \"out\": $(printf '%s' "$OUT" | python3 -c 'import json,sys; print(json.dumps(sys.stdin.read()))')}"
  exit 0
fi
silent "relay watcher tick ok"
