#!/usr/bin/env bash
# Agent Relay Gateway watchdog — SILENT hook (spec 11), replaces the 5-min cron.
# Polls every 120s, reads LOCAL state only (no credential, no claim).
# Pipeline v2 (2.0.3): wakes the worker ONLY when: a 1_pending/ message
# is unprocessed for >240s (younger files belong to a worker still
# booting — the claim hook wakes it; waking a second worker would only
# split the batch), a 2_processing/ file is past its claim_expires_at,
# a patch envelope waits, or the WS listener heartbeat is stale (>180s).
# Wake throttle: 120s per key. Worker refresh happens per job or when
# idle — never on heartbeat.
# (Fix 2026-12-05) Heartbeat-loop backstop (no wake): when an agent is on duty
# (worker-alive.txt fresh <90s) but a live runner's heartbeat loop is
# missing and its last_heartbeat is stale >15s, respawn the loop
# detached. Never touches a runner file while its agent is gone — a
# dead runner must stay inferable as stuck/gone for the watcher.
set -euo pipefail
source "$HATCH_HOOK_RUNTIME"
# .env first: paths/thresholds from .env (see .env.example); real env wins.
_ENV_FILE="${RELAY_ENV_FILE:-$HOME/workspace/agent-relay/.env}"
[ -f "$_ENV_FILE" ] && { set -a; . "$_ENV_FILE" 2>/dev/null || true; set +a; }
RELAY_DIR="${RELAY_DIR:-$HOME/workspace/agent-relay}"

INBOX="$RELAY_DIR/inbox"
PATCH_INBOX="$RELAY_DIR/patches/inbox"
HEARTBEAT="$RELAY_DIR/work/ws-heartbeat.json"
RELAY="${RELAY_HELPER_PATH:-$HOME/workspace/custom-connectors/custom.agent-relay/bin/relay.py}"
STATE_DIR="${RELAY_HOOK_STATE_DIR:-$HOME/hooks/state/agent-relay}"
mkdir -p "$STATE_DIR"
NOW=$(date +%s)

throttle_wake() {
  local key="$1" reason="$2" payload="$3"
  local f="$STATE_DIR/last_wake_${key}.txt"
  local now last=0
  now=$(date +%s)
  [ -f "$f" ] && last=$(cat "$f" 2>/dev/null || echo 0)
  if [ $((now - last)) -lt 120 ]; then
    silent "wake throttled for $key (120s)"
    exit 0
  fi
  echo "$now" > "$f"
  wake "$reason" "$payload"
}

# 1. Unprocessed 1_pending/ jobs older than 240s — younger ones are being
#    picked up by the worker the claim hook already woke (boot takes
#    ~3 min); waking another one here would only split the batch.
for f in "$INBOX/1_pending"/*.json; do
  [ -e "$f" ] || break
  base="$(basename "$f")"
  case "$base" in *.meta.json) continue;; esac
  mid="${base%.json}"
  age=$((NOW - $(stat -c %Y "$f")))
  [ "$age" -lt "${RELAY_STUCK_PROCESSING_AGE_S:-240}" ] && continue
  throttle_wake "msg-$mid" "relay-inbox-pending" "{\"message_id\": \"$mid\", \"source\": \"watchdog\"}"
done

# 2. 2_processing/ past claim_expires_at (sidecar .meta.json holds it)
for f in "$INBOX/2_processing"/*.json; do
  [ -e "$f" ] || break
  base="$(basename "$f")"
  case "$base" in *.meta.json) continue;; esac
  mid="${base%.json}"
  exp="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("claim_expires_at") or "")' "$INBOX/2_processing/$mid.meta.json" 2>/dev/null || echo "")"
  [ -z "$exp" ] && continue
  if python3 -c 'import sys; from datetime import datetime, timezone; exp=datetime.fromisoformat(sys.argv[1]); sys.exit(0 if datetime.now(timezone.utc) > exp else 1)' "$exp" 2>/dev/null; then
    throttle_wake "msg-$mid-expired" "relay-processing-expired" "{\"message_id\": \"$mid\", \"source\": \"watchdog\", \"claim_expires_at\": \"$exp\"}"
  fi
done

# 3. Patch envelope waiting
for f in "$PATCH_INBOX"/*.json; do
  [ -e "$f" ] || break
  pid="$(basename "$f" .json)"
  throttle_wake "patch-$pid" "relay-patch-pending" "{\"patch_id\": \"$pid\", \"source\": \"watchdog\"}"
done

# 4. WS listener heartbeat stale (>180s) or missing
if [ -f "$HEARTBEAT" ]; then
  hb="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("checked_at") or "")' "$HEARTBEAT" 2>/dev/null || echo "")"
  stale=1
  if [ -n "$hb" ]; then
    python3 -c 'import sys; from datetime import datetime, timezone; hb=datetime.fromisoformat(sys.argv[1]); sys.exit(0 if (datetime.now(timezone.utc)-hb).total_seconds() > 180 else 1)' "$hb" 2>/dev/null || stale=0
  fi
  [ "$stale" -eq 1 ] && throttle_wake "ws" "relay-ws-stale" '{"source": "watchdog", "reason": "ws heartbeat stale over 180s, restart listener"}'
else
  throttle_wake "ws" "relay-ws-stale" '{"source": "watchdog", "reason": "ws heartbeat missing, start listener"}'
fi

# 5. Heartbeat-loop backstop (fix 2026-12-05, no wake): a live runner whose
# heartbeat loop died leaves last_heartbeat frozen — the stay-on waiter
# covers the wait itself, but during a long processing step nothing
# else touches the runner file. Respawn the loop ONLY when an agent is
# demonstrably on duty (worker-alive.txt fresh <90s) AND the runner is
# alive (state booting/processing/idle) AND its heartbeat is stale
# (>15s, or missing) AND no `relay.py heartbeat` process runs for it.
# If worker-alive is stale the agent is gone: do nothing, so the
# watcher can still infer stuck/gone and recover the runner's messages.
ALIVE_TXT="$RELAY_DIR/work/worker-alive.txt"
if [ -f "$ALIVE_TXT" ] && [ $((NOW - $(stat -c %Y "$ALIVE_TXT"))) -lt 90 ]; then
  for rf in "$INBOX/runner"/*.json; do
    [ -e "$rf" ] || break
    _uuid="$(basename "$rf" .json)"
    _state="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("state") or "")' "$rf" 2>/dev/null || echo "")"
    case "$_state" in booting|processing|idle) ;; *) continue;; esac
    _hb="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("last_heartbeat") or "")' "$rf" 2>/dev/null || echo "")"
    _stale=0
    if [ -z "$_hb" ]; then
      _stale=1
    elif python3 -c 'import sys; from datetime import datetime, timezone; hb=datetime.fromisoformat(sys.argv[1]); sys.exit(0 if (datetime.now(timezone.utc)-hb).total_seconds() > 15 else 1)' "$_hb" 2>/dev/null; then
      _stale=1
    fi
    if [ "$_stale" -eq 1 ] && ! pgrep -f "relay.py heartbeat --runner-id $_uuid" >/dev/null 2>&1; then
      setsid nohup python3 "$RELAY" heartbeat --runner-id "$_uuid" >>"$RELAY_DIR/work/heartbeat-$_uuid.log" 2>&1 < /dev/null &
      log "watchdog respawned heartbeat loop for runner $_uuid" "{\"pid\": $!}"
    fi
  done
fi

silent "relay watchdog: inbox empty, no expired processing, no patch, ws alive"
