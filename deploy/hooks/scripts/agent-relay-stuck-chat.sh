#!/usr/bin/env bash
# Agent Relay stuck-chat fast path (spec 10/11 "mì tôm"): the MAIN agent
# answers simple chat messages that sit too long, even when the owner is
# away from the main chat. Polls every 30s, reads LOCAL state only.
# Pipeline v2 (2.0.3): `relay.py stuck-scan` lists the stuck messages
# (1_pending/ chat >60s old outside any running batch; 2_processing/
# >240s old with a dead runner). Wakes the main chat once per stuck
# message, throttled 120s/message. First submit wins server-side
# (idempotent per message_id+claim_id), so racing a slow worker is safe;
# a retry must reuse the held payload verbatim when one exists.
set -euo pipefail
source "$HATCH_HOOK_RUNTIME"
# .env first: paths/thresholds from .env (see .env.example); real env wins.
_ENV_FILE="${RELAY_ENV_FILE:-$HOME/workspace/agent-relay/.env}"
[ -f "$_ENV_FILE" ] && { set -a; . "$_ENV_FILE" 2>/dev/null || true; set +a; }
RELAY_DIR="${RELAY_DIR:-$HOME/workspace/agent-relay}"

RELAY="${RELAY_HELPER_PATH:-$HOME/workspace/custom-connectors/custom.agent-relay/bin/relay.py}"
STATE_DIR="${RELAY_HOOK_STATE_DIR:-$HOME/hooks/state/agent-relay}"
mkdir -p "$STATE_DIR"
NOW=$(date +%s)

throttle_wake() {
  local key="$1" reason="$2" payload="$3"
  local f="$STATE_DIR/last_wake_${key}.txt"
  local last=0
  [ -f "$f" ] && last=$(cat "$f" 2>/dev/null || echo 0)
  if [ $((NOW - last)) -lt 120 ]; then
    silent "wake throttled for $key (120s)"
    return 0
  fi
  echo "$NOW" > "$f"
  wake "$reason" "$payload"
}

SCAN="$(python3 "$RELAY" stuck-scan 2>/dev/null || echo '{"stuck_chat": [], "stuck_processing": []}')"

while IFS= read -r line; do
  [ -z "$line" ] && continue
  mid="${line%% *}"; age="${line##* }"
  throttle_wake "stuck-$mid" "relay-chat-stuck" "{\"message_id\": \"$mid\", \"source\": \"stuck-hook\", \"age_seconds\": $age}"
done < <(printf '%s' "$SCAN" | python3 -c 'import json,sys; [print(s["message_id"], s["age_seconds"]) for s in json.load(sys.stdin).get("stuck_chat") or []]' 2>/dev/null || true)

while IFS= read -r line; do
  [ -z "$line" ] && continue
  mid="${line%% *}"; rest="${line#* }"; age="${rest%% *}"; held="${rest##* }"
  throttle_wake "stuck-$mid" "relay-processing-stuck" "{\"message_id\": \"$mid\", \"source\": \"stuck-hook\", \"age_seconds\": $age, \"held_payload\": $held}"
done < <(printf '%s' "$SCAN" | python3 -c 'import json,sys; [print(s["message_id"], s["age_seconds"], "true" if s.get("held_payload") else "false") for s in json.load(sys.stdin).get("stuck_processing") or []]' 2>/dev/null || true)

silent "relay stuck-chat: no stuck simple chat message"
