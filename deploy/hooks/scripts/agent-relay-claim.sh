#!/usr/bin/env bash
# Poll Agent Relay Gateway claim_message (claim-save) every 5s — backup to the persistent WS listener.
# Pipeline v2 (2.0.3): claims land in inbox/1_pending/; the wake decision
# is made by `relay.py wake-decision` (pending + no live runner + no boot
# brake 240s + no burst suppression 60s + at least one unthrottled
# message). Recovery of stuck 2_processing/ messages belongs to the
# watcher hook (agent-relay-watcher, poll 10s), NOT this hook.
# Credential lives in custom.agent-relay; relay.py fetches its surrogate via authd.
set -euo pipefail
source "$HATCH_HOOK_RUNTIME"
# .env first: paths/thresholds from .env (see .env.example); real env wins.
_ENV_FILE="${RELAY_ENV_FILE:-$HOME/workspace/agent-relay/.env}"
[ -f "$_ENV_FILE" ] && { set -a; . "$_ENV_FILE" 2>/dev/null || true; set +a; }
RELAY_DIR="${RELAY_DIR:-$HOME/workspace/agent-relay}"

RELAY="${RELAY_HELPER_PATH:-$HOME/workspace/custom-connectors/custom.agent-relay/bin/relay.py}"
INBOX="$RELAY_DIR/inbox"
STATE_DIR="${RELAY_HOOK_STATE_DIR:-$HOME/hooks/state/agent-relay}"
mkdir -p "$INBOX" "$STATE_DIR"

mark_wake() {
  local now="$1"; shift
  echo "$now" > "$STATE_DIR/last_wake_any.txt"
  for id in "$@"; do
    echo "$now" > "$STATE_DIR/last_wake_msg-$id.txt"
  done
}

OUT="$(python3 "$RELAY" claim-save 2>&1)" || RC=$?
RC=${RC:-0}
if [ "$RC" -ne 0 ]; then
  log "claim failed" "{\"rc\": $RC, \"out\": $(printf '%s' "$OUT" | python3 -c 'import json,sys; print(json.dumps(sys.stdin.read()))')}"
  # 401 = token wrong/revoked: wake at most once per hour so the owner is told once.
  if printf '%s' "$OUT" | grep -qi "401\|unauthorized"; then
    NOW=$(date +%s)
    LAST_FILE="$STATE_DIR/last_401.txt"
    LAST=0
    [ -f "$LAST_FILE" ] && LAST=$(cat "$LAST_FILE" 2>/dev/null || echo 0)
    if [ $((NOW - LAST)) -ge "${RELAY_401_WAKE_THROTTLE_S:-3600}" ]; then
      echo "$NOW" > "$LAST_FILE"
      wake "relay-claim-401" '{"error": "claim returned 401, RELAY_TOKEN may be wrong or revoked"}'
    else
      silent "relay 401 already reported within the hour"
    fi
  else
    silent "relay claim failed, will retry next poll"
  fi
  exit 0
fi

MSG_ID="$(printf '%s' "$OUT" | python3 -c 'import json,sys; m=json.load(sys.stdin).get("message"); print(m["id"] if m else "")' 2>/dev/null || echo "")"
if [ -n "$MSG_ID" ]; then
  # Pre-claim the rest of the server queue in the same pass (bounded at 10
  # total per pass; leftovers are picked up on the next poll) so one wake
  # carries the whole batch instead of one claim + one wake per poll.
  for _ in 2 3 4 5 6 7 8 9 10; do
    NEXT="$(python3 "$RELAY" claim-save 2>&1)" || NRC=$?
    NRC=${NRC:-0}
    [ "$NRC" -ne 0 ] && break
    NID="$(printf '%s' "$NEXT" | python3 -c 'import json,sys; m=json.load(sys.stdin).get("message"); print(m["id"] if m else "")' 2>/dev/null || echo "")"
    [ -z "$NID" ] && break
  done
fi

# Wake decision (v2): one JSON call decides everything — pending exists,
# no live runner, no 240s boot brake, no 60s burst suppression, at least
# one message past its 120s throttle. The on-duty worker drains
# 1_pending/ itself via wait-for-work.sh, so a live runner means no wake.
DECISION="$(python3 "$RELAY" wake-decision 2>/dev/null || echo '{"wake": false, "reason": "wake-decision failed"}')"
WAKE="$(printf '%s' "$DECISION" | python3 -c 'import json,sys; print("true" if json.load(sys.stdin).get("wake") else "false")' 2>/dev/null || echo false)"
REASON="$(printf '%s' "$DECISION" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("reason") or "")' 2>/dev/null || echo "")"
if [ "$WAKE" != "true" ]; then
  silent "relay no wake ($REASON)"
  exit 0
fi
IDS_JSON="$(printf '%s' "$DECISION" | python3 -c 'import json,sys; print(json.dumps(json.load(sys.stdin).get("message_ids") or []))' 2>/dev/null || echo '[]')"
mapfile -t WAKE_IDS < <(printf '%s' "$DECISION" | python3 -c 'import json,sys; [print(i) for i in (json.load(sys.stdin).get("message_ids") or [])]' 2>/dev/null || true)
NOW=$(date +%s)
mark_wake "$NOW" "${WAKE_IDS[@]}"
FIRST="${WAKE_IDS[0]:-}"
wake "relay-message-claimed" "{\"message_ids\": $IDS_JSON, \"message_id\": \"$FIRST\", \"source\": \"claim-hook-v2\"}"
