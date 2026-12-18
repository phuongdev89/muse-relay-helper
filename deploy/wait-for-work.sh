#!/usr/bin/env bash
# wait-for-work.sh — stay-on waiter for the Relay worker (rev.5, v2 2.0.3).
# Paths and thresholds come from .env (RELAY_DIR, RELAY_HELPER_PATH,
# RELAY_MAX_TURNS, RELAY_SCAN_INTERVAL_S, RELAY_STAY_ON_MAX_S); see .env.example.
# Usage: wait-for-work.sh [max_seconds] [runner_id]  (default 600 = 10 min)
# Each iteration (every SCAN_INTERVAL seconds): claim-save (pull
# server-queued messages into inbox/1_pending/), scan 1_pending/ for new
# messages in drain order, touch the worker-alive heartbeat.
# Prints "NEW <id>..." and exits 0 as soon as work appears; prints "IDLE"
# and exits 0 after max_seconds with nothing.
# STUCK reporting was removed in v2: recovery of stuck 2_processing/
# messages belongs to the watcher hook (agent-relay-watcher, poll 10s),
# not to this waiter — the worker that runs this IS the on-duty worker,
# and a wedged batch is recovered by the watcher, not by re-reporting it.
# Rotation (2026-12-02, owner: 50 turns): relay.py counts 1 turn per
# submitted message in work/turn-count.txt (reset to 0 when the runner
# starts). When the count reaches MAX_TURNS, this script prints "ROTATE"
# at once — the worker reports and exits instead of waiting, so the next
# message wakes a fresh worker with a clean context. Missing count file
# counts as 0. ROTATE wins over NEW: new work waits for the fresh worker.
# Never wakes anyone itself — the worker that runs this IS the on-duty worker.
#
# Runner heartbeat + lifecycle (fix 2026-12-05 — for the 2026-12-05 false
# positive stuck/sleeping flags): the background `relay.py heartbeat`
# loop the worker spawns at boot is fire-and-forget — nothing verifies
# it runs, and it was found NOT running during the 01:02 stay-on wait
# of runner a1990f6c (runner JSON froze at 01:01:20 while the wait ran
# to 01:12, so supervisor-check flagged stuck + sleeping). THIS script
# is the process guaranteed alive during stay-on (the worker blocks on
# it), so it owns the runner heartbeat here:
#  - on entry it sets the runner state idle and posts report_progress
#    stage idle (best-effort, never fails the wait);
#  - every loop iteration it touches the runner file
#    (`runner-status heartbeat`, same lock as the loop) as well as
#    work/worker-alive.txt;
#  - every ~30s it checks that a `relay.py heartbeat` loop is running
#    for this runner and respawns it detached (setsid + nohup) if it
#    is missing, so the loop also covers the processing phase after
#    the wait returns NEW;
#  - on a clean IDLE exit it sets the runner state done and posts
#    report_progress stage sleeping (best-effort) BEFORE exiting, so
#    the dashboard hears the lifecycle directly instead of inferring
#    it from a stale heartbeat; on ROTATE it sets state done only (a
#    fresh worker boots next; the watcher still infers sleeping as
#    backstop). On NEW it changes nothing — collect sets state
#    processing.
# Runner id resolution: $2 first; else work/runner-session.txt, but
# ONLY when a runner file exists for that uuid (the `new` command
# writes a fresh uuid there with no runner file yet — never trust it
# blind). If no runner resolves, the script warns on stderr and waits
# without runner touches. Every lifecycle action is appended as one
# line to work/runner-lifecycle.log (attempt + gateway answer), so a
# post can be audited even while /report_progress is still 404 on
# the gateway. The 15s stuck threshold is NOT relaxed and the
# sleeping rule is NOT relaxed — the heartbeat itself is fixed.
set -uo pipefail
# .env first: every path / threshold below comes from .env when present
# (see .env.example). Real environment wins over .env; .env wins over
# the defaults after the :- below. Never put RELAY_TOKEN in .env.
_ENV_FILE="${RELAY_ENV_FILE:-$HOME/workspace/agent-relay/.env}"
if [ -f "$_ENV_FILE" ]; then
  set -a
  # shellcheck disable=SC1090
  . "$_ENV_FILE" 2>/dev/null || true
  set +a
fi
RELAY_DIR="${RELAY_DIR:-$HOME/workspace/agent-relay}"
RELAY="${RELAY_HELPER_PATH:-$HOME/workspace/custom-connectors/custom.agent-relay/bin/relay.py}"
INBOX="$RELAY_DIR/inbox"
RUNNER_DIR="$RELAY_DIR/inbox/runner"
HEARTBEAT="$RELAY_DIR/work/worker-alive.txt"
LIFECYCLE_LOG="$RELAY_DIR/work/runner-lifecycle.log"
TURN_COUNT="$RELAY_DIR/work/turn-count.txt"
MAX_TURNS="${RELAY_MAX_TURNS:-50}"
SCAN_INTERVAL="${RELAY_SCAN_INTERVAL_S:-5}"
HB_LOOP_CHECK_EVERY="${RELAY_HB_LOOP_CHECK_EVERY:-6}"
MAX="${1:-${RELAY_STAY_ON_MAX_S:-600}}"
START=$(date +%s)

# --- runner resolution (fix 2026-12-05) ---
RUNNER_ID=""
if [ -n "${2:-}" ] && [ -f "$RUNNER_DIR/${2}.json" ]; then
  RUNNER_ID="$2"
elif [ -f "$RELAY_DIR/work/runner-session.txt" ]; then
  _sess="$(tr -d '[:space:]' < "$RELAY_DIR/work/runner-session.txt" 2>/dev/null || echo "")"
  if [ -n "$_sess" ] && [ -f "$RUNNER_DIR/${_sess}.json" ]; then
    RUNNER_ID="$_sess"
  fi
fi
if [ -z "$RUNNER_ID" ]; then
  echo "wait-for-work: WARNING: no live runner file found (arg='${2:-}'), waiting without runner heartbeat/lifecycle posts" >&2
fi

_log_lifecycle() { # $1=action $2=result (single-line JSON, or -)
  printf '%s runner=%s action=%s result=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "${RUNNER_ID:-none}" "$1" "${2:--}" >> "$LIFECYCLE_LOG" 2>/dev/null || true
}

_set_runner_state() { # $1=state — best-effort, never fails the wait
  [ -n "$RUNNER_ID" ] || return 0
  _out="$(python3 "$RELAY" runner-status --action set --runner-id "$RUNNER_ID" --state "$1" 2>/dev/null || echo '{"error":"runner-status set failed"}')"
  _log_lifecycle "state-$1" "$_out"
}

_post_progress() { # $1=stage — best-effort, never fails the wait
  [ -n "$RUNNER_ID" ] || return 0
  _out="$(python3 "$RELAY" report-progress --runner-id "$RUNNER_ID" --stage "$1" 2>/dev/null || echo '{"ok":false,"ignored":true,"error":"report-progress call failed"}')"
  _log_lifecycle "post-$1" "$_out"
}

_touch_runner() { # every loop iteration: keep last_heartbeat <15s old
  [ -n "$RUNNER_ID" ] || return 0
  python3 "$RELAY" runner-status --action heartbeat --runner-id "$RUNNER_ID" >/dev/null 2>&1 || true
}

_ensure_hb_loop() { # respawn the background heartbeat loop if missing
  [ -n "$RUNNER_ID" ] || return 0
  if pgrep -f "relay.py heartbeat --runner-id $RUNNER_ID" >/dev/null 2>&1; then
    return 0
  fi
  setsid nohup python3 "$RELAY" heartbeat --runner-id "$RUNNER_ID" >>"$RELAY_DIR/work/heartbeat-$RUNNER_ID.log" 2>&1 < /dev/null &
  _log_lifecycle "hb-loop-respawn" "{\"pid\":$!}"
}

touch "$HEARTBEAT"
# Entering stay-on: this runner is idle now (fix 2026-12-05).
_set_runner_state idle
_post_progress idle
_ensure_hb_loop
ITER=0
while true; do
  # Rotation check first, before claiming: at the cap, exit at once so the
  # fresh worker (not this one) picks up whatever is waiting.
  TURNS=0
  if [ -f "$TURN_COUNT" ]; then
    TURNS=$(tr -dc '0-9' < "$TURN_COUNT" 2>/dev/null || echo 0)
    [ -z "$TURNS" ] && TURNS=0
  fi
  if [ "$TURNS" -ge "$MAX_TURNS" ]; then
    _set_runner_state done
    echo "ROTATE"
    exit 0
  fi
  python3 "$RELAY" claim-save >/dev/null 2>&1 || true
  # Drain order (v2): relay.py drain-order lists action="command"
  # (stop/new) first, then the rest, oldest first — a command never
  # waits behind ordinary messages in 1_pending/. Fall back to plain
  # glob order if drain-order fails.
  ORDER="$(python3 "$RELAY" drain-order 2>/dev/null | python3 -c 'import json,sys; print(" ".join(json.load(sys.stdin).get("order") or []))' 2>/dev/null || echo "")"
  if [ -z "$ORDER" ]; then
    for f in "$INBOX/1_pending"/*.json; do
      [ -e "$f" ] || break
      base="$(basename "$f")"
      case "$base" in *.meta.json) continue;; esac
      ORDER="$ORDER ${base%.json}"
    done
  fi
  NEW=""
  for id in $ORDER; do NEW="$NEW $id"; done
  if [ -n "$NEW" ]; then
    echo "NEW$NEW"
    exit 0
  fi
  NOW=$(date +%s)
  ELAPSED=$((NOW - START))
  if [ "$ELAPSED" -ge "$MAX" ]; then
    _set_runner_state done
    _post_progress sleeping
    echo "IDLE"
    exit 0
  fi
  touch "$HEARTBEAT"
  _touch_runner
  ITER=$((ITER + 1))
  if [ $((ITER % HB_LOOP_CHECK_EVERY)) -eq 0 ]; then
    _ensure_hb_loop
  fi
  REM=$((MAX - ELAPSED))
  [ "$REM" -gt "$SCAN_INTERVAL" ] && REM="$SCAN_INTERVAL"
  sleep "$REM"
done
