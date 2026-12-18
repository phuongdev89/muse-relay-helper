#!/usr/bin/env bash
# Poll Agent Relay Gateway claim_patch every 10 minutes.
# Credential lives in custom.agent-relay; relay.py fetches its surrogate via authd.
# STAGING: hook này đăng ký ở trạng thái disabled, chỉ bật ở cutover.
set -euo pipefail
source "$HATCH_HOOK_RUNTIME"
# .env first: paths/thresholds from .env (see .env.example); real env wins.
_ENV_FILE="${RELAY_ENV_FILE:-$HOME/workspace/agent-relay/.env}"
[ -f "$_ENV_FILE" ] && { set -a; . "$_ENV_FILE" 2>/dev/null || true; set +a; }
RELAY_DIR="${RELAY_DIR:-$HOME/workspace/agent-relay}"

RELAY="${RELAY_HELPER_PATH:-$HOME/workspace/custom-connectors/custom.agent-relay/bin/relay.py}"
PATCH_INBOX="$RELAY_DIR/patches/inbox"
STATE_DIR="${RELAY_HOOK_STATE_DIR:-$HOME/hooks/state/agent-relay}"
mkdir -p "$PATCH_INBOX" "$STATE_DIR"

# If a patch envelope is already waiting, do not claim again.
if ls "$PATCH_INBOX"/*.json >/dev/null 2>&1; then
  silent "relay patch already in inbox, worker has it"
  exit 0
fi

OUT="$(python3 "$RELAY" claim-patch 2>&1)" || RC=$?
RC=${RC:-0}
if [ "$RC" -ne 0 ]; then
  log "claim-patch failed" "{\"rc\": $RC, \"out\": $(printf '%s' "$OUT" | python3 -c 'import json,sys; print(json.dumps(sys.stdin.read()))')}"
  silent "relay claim-patch failed, will retry next poll"
  exit 0
fi

PATCH_ID="$(printf '%s' "$OUT" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d.get("patch_id") or "")' 2>/dev/null || echo "")"
if [ -z "$PATCH_ID" ]; then
  silent "relay patch queue empty"
  exit 0
fi

CLAIM_ID="$(printf '%s' "$OUT" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d.get("claim_id") or "")' 2>/dev/null || echo "")"
LAST_FILE="$STATE_DIR/last_wake_patch-$PATCH_ID.txt"
NOW=$(date +%s)
LAST=0
[ -f "$LAST_FILE" ] && LAST=$(cat "$LAST_FILE" 2>/dev/null || echo 0)
if [ $((NOW - LAST)) -lt 120 ]; then
  silent "wake throttled for patch $PATCH_ID (120s)"
  exit 0
fi
echo "$NOW" > "$LAST_FILE"
wake "relay-patch-claimed" "{\"patch_id\": \"$PATCH_ID\", \"claim_id\": \"$CLAIM_ID\"}"
