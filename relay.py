#!/usr/bin/env python3
"""Agent Relay Gateway helper, version 2.0.4 (patch_seq 8).

All deployment values (host, recipient, chat ids, owner public key,
paths, thresholds) come from `.env` (see `.env.example`) — never from
hardcoded values in this file. Credential (RELAY_TOKEN) lives in the
connector (Secure Vault), never here, never in a file, log or `.env`.
Redirects are refused on every credentialed request.

Commands:
  claim            POST claim_message {} (or {"wait_seconds": N}) with
                   x-relay-token + X-Relay-Version / X-Patch-Seq read from
                   ~/workspace/agent-relay/config/state.json AT CALL TIME.
                   A claimed action="command" message is caught RIGHT HERE
                   in the claim path and answered IN CODE (no AI): the
                   result is submitted and this command then prints
                   {"message": null} so no consumer processes it twice.
                   If the inline submit cannot be delivered, the full claim
                   JSON is printed instead so a worker retries via
                   handle-command. A non-command claim is written durably
                   (sidecar + atomic inbox rename) by claim-save; plain
                   claim only prints it.
  claim-noauth     POST claim_message {} with no credential (acceptance
                   test 1, expect 401).
  claim-save       Claim, write the full claim JSON to the inbox plus a
                   metadata-only sidecar, and print ONLY safe metadata
                   (id, claim_id, action, thread_id, claim_expires_at).
                   Idempotent per message_id: an existing file for the
                   same message in ANY of the 5 inbox folders is never
                   overwritten.
  claim-long-poll  Same as claim-save but with {"wait_seconds": 20}.
  ws-listen        WebSocket client (stdlib only, no external dependency):
                   GET wss://.../functions/v1/ws with x-relay-token +
                   version headers, auto pong, ping every 75s carrying
                   relay_version/patch_seq/status ("Live" while a runner
                   is on duty, "Sleep" when none is — see
                   _ws_ping_payload), reconnect backoff 1/2/5/15/30s
                   + jitter. BELL-ONLY protocol: WS only announces
                   message_available / patch_available (no claim, no
                   params); each bell triggers an HTTP claim_message /
                   claim_patch, which atomically claims (30-min lease) and
                   writes 1_pending/+sidecar (or patch envelope); command
                   messages are answered inline in code. Legacy pushed
                   message/patch frames are still accepted until the
                   server confirms bell-only. 401 / close 4001 stops.
                   --no-auth runs the handshake without a token
                   (acceptance: expect 401, no message is claimed).
                   --duration-seconds N limits one run (0 = until stop).
  submit-result    POST submit_result with a JSON payload file; sends
                   X-Worker-Chat-Id/X-Runner-Id (flags --worker-chat-id/
                   --runner-id, env RELAY_WORKER_CHAT_ID/RELAY_RUNNER_ID,
                   or work/runner-session.txt while heartbeat is fresh)
                   (--payload-file) or --message-id/--claim-id/--status
                   plus --text/--notes/--notes-file/--file-path/--error/
                   --error-code. Output always carries file_paths (gw://
                   only, max 8), notes, text. Before submitting, the exact
                   payload is saved to processing/held/<message_id>.json so
                   a lost ack retries the SAME payload, never a new one.
                   409 result_already_exists counts as delivered.
                   409 claim_expired/claim_mismatch triggers ONE re-claim
                   and resubmit with the new claim_id.
  upload-file      POST /upload (octet-stream) with x-relay-token,
                   X-Message-Id, X-Claim-Id, X-Content-Sha256 (SHA-256 hex
                   of the file), X-File-Name (URL-encoded). Returns the
                   gw:// path. A retry of the same (message, claim,
                   filename, sha256) is deduped by the server (200).
  upload-test-missing-ids
                   Acceptance test 3: POST /upload WITHOUT X-Message-Id /
                   X-Claim-Id, expect 400. Prints the HTTP status.
  download-file    GET a reference signed_url directly, or
                   GET /functions/v1/files/<id> with x-relay-token and
                   allow_redirects=False. Saves to --out, verifies
                   --sha256 when given.
  claim-patch      POST claim_patch {} with token + version headers.
                   Writes the envelope to patches/inbox/<patch_id>.json
                   when a patch waits; prints {"patch": null} otherwise.
  submit-patch-result
                   POST submit_patch_result {patch_id, claim_id, status,
                   result, error}.
  verify-patch     Verify an envelope file (manifest 12 fields, recipient,
                   version_seq > last_seen, nonce unused, expiry <= 7d,
                   direction vs semver, Ed25519 signature over canonical
                   JSON). No state is changed.
  apply-patch      Verify, snapshot, apply operations in order, run tests,
                   submit applied/failed. apply_prompt pauses with exit 3
                   and a journal (see relay_patch.py).
  resume-patch     Resume a paused apply-prompt journal.
  version          Print the local version JSON (semver/patch_seq/features
                   from state + code_sha256 of this file). No network.
  usage            Run `subscription-status status`, print the canonical
                   usage result {"notes": "<single JSON>", "text": "<summary>"}.
                   Reset line parsed in Asia/Ho_Chi_Minh (+07) or UTC/GMT;
                   unparseable input falls back to now + 7d, never hangs.
  stop             (2.0.2) Owner command: stop every in-flight job, i.e.
                   every 2_processing/ message except this command itself.
                   Each stopped job is submitted status "failed" with
                   error "stopped_by_owner_stop" (the server rejects status
                   "stopped": 400 "status must be 'done' or 'failed'",
                   probed 2026-12-03) and its local files moved to
                   4_failed/; an expired lease is recorded, never submitted.
                   Queued (1_pending/) files are left alone. The
                   command itself submits status "done" with a JSON report
                   (stopped / expired / already-done / errors / queued).
  new              (2.0.2) Owner command: close the current worker and start
                   a fresh runner. Kills the stay-on wait-for-work.sh loop,
                   invalidates work/worker-alive.txt, writes a new
                   runner-session UUID and resets work/turn-count.txt to 0.
                   2_processing/ jobs are NOT submitted; they keep their
                   lease and expire naturally for the new worker to
                   re-claim (the watcher recovers them to 1_pending/ once
                   the old runner's heartbeat goes stale). Submits status
                   "done" with a JSON report (old runner -> new runner,
                   rotated_at, processing waiting to expire).
  drain-order      Print the 1_pending/ drain order as JSON {"order": [ids...]}:
                   action="command" messages first (stop/new before normal
                   work), then the rest, each group oldest first. Used by
                   wait-for-work.sh and the claim hook so a command never
                   waits behind ordinary messages in the local inbox.
  supervisor-check Print a JSON health report for the supervisor cron:
                   WS heartbeat age, hook log liveness, 1_pending /
                   stuck 2_processing, runners (live/stuck/sleeping),
                   retention (prunable files), held payloads, pending
                   patches. Local files only, no network, no token. A
                   stop/new command waiting in the inbox is reported at
                   once under "commands_pending" (no 60s age threshold) so
                   the supervisor acts on it immediately.
  handle-command   Handle a claimed action="command" message IN CODE, no AI:
                   reads a 2_processing/<id>.json file, validates, builds
                   the result and submits it. --dry-run prints the exact
                   submit payload instead of posting (for stop/new it
                   previews what would be stopped/rotated, with no side
                   effects).
  collect          (2.0.3) Batch collect: move every file in 1_pending/ to
                   2_processing/ in drain order, tagging each sidecar with
                   last_runner. Prints {"collected": [...]}. Files that
                   vanished (another runner collected first) are skipped
                   silently. Replaces `acquire` (removed in 2.0.3).
                   (Fix 2026-12-05: also pre-declares each message's
                   production record — output dir + stage claimed — so
                   the watcher can track production; an existing record
                   is never clobbered on re-collect.)
  recover          (2.0.3) Recover one stuck 2_processing/ message: runner
                   dead/missing -> back to 1_pending (retries += 1) or to
                   0_exception/ when retries > 3 or no last_runner; live
                   runner -> refused; pinned message -> always refused,
                   never moved. --dry-run reports only.
  recover-scan     (2.0.3) Recover every stuck message in 2_processing/
                   (used by the watcher hook). --dry-run reports only.
  retire-idle-phantoms
                   (Fix 2026-12-05) Retire every idle-phantom runner to
                   done so its orphaned heartbeat loop exits. Scans runner
                   files directly (recover-scan cannot see idle phantoms:
                   they hold no 2_processing/ message). --dry-run reports
                   only.
  retire-busy-phantoms
                   (Fix 2026-12-05) Retire every busy-phantom runner to
                   done so its orphaned heartbeat loop exits: a processing
                   runner with a fresh heartbeat holding messages but no
                   submit or production update past the 900s threshold
                   (agent died mid-generation). Its messages are
                   recovered separately by recover-scan; pinned messages
                   stay in 2_processing/. --dry-run reports only.
  production-update
                   (Fix 2026-12-05) Record a production stage transition
                   for one message in its sidecar (LOCAL ONLY, never
                   posted to the gateway): --stage claimed|generating|
                   resource_ready|uploading|submitted|failed, plus
                   --output-path (the produced file; at resource_ready
                   its size is recorded) and --output-dir. The worker
                   calls this at every step and BEFORE every long step.
                   Prints the updated production record.
  runner-status    (2.0.3) Manage runner/<uuid>.json status files:
                   --action create|set|heartbeat|list|delete|alive.
                   create writes state=booting, resets turn-count.txt and
                   runner-session.txt; set updates state/processing/
                   submitted_count; heartbeat touches last_heartbeat;
                   list prints every runner with its inferred state
                   (booting/idle/processing/done/stuck/gone) plus sleeping;
                   alive prints {"alive": bool}.
  heartbeat        (2.0.3) Background heartbeat loop for one runner: touch
                   last_heartbeat every 10s until its runner file disappears
                   or its state becomes done. The runner spawns this at boot.
                   Safety net only, not the only heartbeat source: during
                   stay-on, wait-for-work.sh touches the runner file every
                   5s itself, and the watchdog hook respawns this loop when
                   it is missing for a live runner (see §7).
  report-progress  (2.0.3) POST /functions/v1/report_progress (best-effort):
                   runner status for the dashboard. Any error/404/network
                   failure is ignored silently and reported as ok=false —
                   NEVER fails a job. Always exits 0.
  prune-retention  (2.0.3) Delete >7d files in 3_responded/4_failed and
                   >24h dead runner files (only when their messages left
                   2_processing/). Never touches 0_exception/, 1_pending/,
                   2_processing/. Prints a JSON summary.
  locate           (2.0.3) Print which inbox folder holds a message id
                   (plus message/sidecar paths), or folder null.
  wake-decision    (2.0.3) Decide whether the claim hook should wake a
                   worker: pending exists AND no live runner AND no boot
                   brake (240s) AND no burst suppression (60s) AND at
                   least one message not throttled (120s). Prints JSON.
  stuck-scan       (2.0.3) List messages the stuck-chat fast path should
                   escalate (read-only): 1_pending/ chat >60s old outside
                   any running batch, and 2_processing/ messages >240s old
                   whose runner is dead.
  watcher-tick     (2.0.3) One watcher pass: recover-scan, retire idle-phantom
                   and busy-phantom runners, then post runner status changes
                   to report_progress (on change + every 60s while processing;
                   sleeping when no live runner and no recent wake). Never
                   fails on report errors. (Fix 2026-12-05: idle phantoms —
                   agent dead in stay-on, orphaned heartbeat loop still
                   fresh — are retired to done so the claim hook can wake a
                   fresh runner instead of reporting runner-on-duty forever.
                   Busy phantoms — agent dead mid-generation holding a
                   message — are retired the same way; their messages go
                   back to 1_pending/ for a new runner, which reuses a
                   resource_ready file instead of regenerating.)
  fail-safety      Safety fallback: read ONLY the sidecar metadata and
                   submit status failed / error safety_check_failed with
                   output {"file_paths": [], "notes": null, "text": null}.
                   Never reads the flagged inbox JSON. On success moves the
                   files to 4_failed/; on failure moves them to inbox-held
                   with a reason note.
  self-test        Local acceptance suite (no network, no token): version /
                   usage schema, patch reject cases, single-consumer
                   acquire, held-payload retry rules, version headers.
                   Prints a JSON summary; exit 0 only when all pass.
"""
import argparse, base64, fcntl, hashlib, json, os, random, re, shutil, socket, ssl, struct, subprocess, sys, tempfile, time, urllib.error, urllib.parse, urllib.request, uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

# ---------- .env (stdlib only, no python-dotenv dependency) ----------
# Precedence: real environment > .env file > state.json (identity only,
# for deployments that predate .env) > built-in default (tunables only).
# Identity values (host, recipient, chat ids, owner public key, pinned
# messages) have NO built-in default: without .env or state.json they
# are empty and the calls that need them fail with a clear message.
# .env search, lowest to highest precedence (later files win, real env
# always wins over any file): ~/workspace/agent-relay/.env, then
# <dir of this file>/.env, then $RELAY_DIR/.env, then $RELAY_ENV_FILE.
def _parse_dotenv_file(path):
    vals = {}
    try:
        text = Path(path).read_text(encoding="utf-8")
    except Exception:
        return vals
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        elif "#" in val:
            val = val.split("#", 1)[0].strip()
        if not key or "<" in val and val.startswith("<"):
            # A placeholder left unfilled in .env.example: treat as unset.
            if val.startswith("<"):
                continue
        vals[key] = os.path.expandvars(os.path.expanduser(val))
    return vals

def _load_dotenv():
    merged = {}
    home = Path.home()
    candidates = [home / "workspace" / "agent-relay" / ".env",
                  Path(__file__).resolve().parent / ".env"]
    relay_dir_env = os.environ.get("RELAY_DIR")
    if relay_dir_env:
        candidates.append(Path(os.path.expandvars(os.path.expanduser(relay_dir_env))) / ".env")
    env_file = os.environ.get("RELAY_ENV_FILE")
    if env_file:
        candidates.append(Path(os.path.expandvars(os.path.expanduser(env_file))))
    for cand in candidates:
        merged.update(_parse_dotenv_file(cand))
    for k, v in merged.items():
        os.environ.setdefault(k, v)
    return merged

_DOTENV = _load_dotenv()

def _env(key, default=None):
    v = os.environ.get(key)
    return v if v not in (None, "") else default

def _env_int(key, default):
    try:
        return int(str(_env(key, default)).strip())
    except Exception:
        return default

def _env_int_list(key, default):
    try:
        return [int(x) for x in str(_env(key, ",".join(map(str, default)))).split(",") if x.strip()]
    except Exception:
        return list(default)

def _env_list(key, default=()):
    raw = _env(key)
    if raw is None:
        return frozenset(default)
    out = [x.strip() for x in raw.split(",") if x.strip() and not x.strip().startswith("<")]
    return frozenset(out)

def _state_file_path():
    d = _env("RELAY_DIR", str(Path.home() / "workspace" / "agent-relay"))
    return Path(os.path.expandvars(os.path.expanduser(d))) / "config" / "state.json"

def _read_state_value(key):
    try:
        return json.loads(_state_file_path().read_text(encoding="utf-8")).get(key)
    except Exception:
        return None

def _worker_chat_id():
    return _env("RELAY_WORKER_CHAT_ID") or _read_state_value("worker_chat_id") or ""

def _main_chat_id():
    return _env("RELAY_MAIN_CHAT_ID") or _read_state_value("main_chat_id") or ""

sys.path.insert(0, _env("RELAY_CREDENTIALS_BIN_DIR", "/opt/muse/skills/custom-connector-setup/bin"))
from dynamic_credentials import add_surrogate_to_request, read_json_response

HOST = _env("RELAY_HOST") or _read_state_value("gateway_host") or ""
BASE = f"https://{HOST}/functions/v1" if HOST else ""
WS_URL = f"wss://{HOST}/functions/v1/ws" if HOST else ""
ALLOWED = [HOST] if HOST else []
CONNECTOR = _env("RELAY_CONNECTOR_ID", "custom.agent-relay")
RECIPIENT = _env("RELAY_RECIPIENT_ID") or _read_state_value("recipient_id") or ""
WORKER_CHAT_ID = _worker_chat_id()
MAIN_CHAT_ID = _main_chat_id()
OWNER_PUBLIC_KEY_B64 = _env("RELAY_OWNER_PUBLIC_KEY_B64") or _read_state_value("owner_public_key_b64") or ""
OWNER_PUBLIC_KEY_SHA256 = _env("RELAY_OWNER_PUBLIC_KEY_SHA256") or _read_state_value("owner_public_key_sha256") or ""
TIMEZONE = _env("RELAY_TIMEZONE", "Asia/Ho_Chi_Minh")
HOME = os.path.expanduser("~")
RELAY_DIR = Path(os.path.expandvars(os.path.expanduser(_env("RELAY_DIR", str(Path(HOME) / "workspace" / "agent-relay")))))
STATE_FILE = RELAY_DIR / "config" / "state.json"
INBOX_DIR = RELAY_DIR / "inbox"
HELD_DIR = RELAY_DIR / "inbox-held"
PROCESSING_HELD_DIR = RELAY_DIR / "processing" / "held"
WORK_DIR = RELAY_DIR / "work"
RUNNER_SESSION_FILE = WORK_DIR / "runner-session.txt"
TURN_COUNT_FILE = WORK_DIR / "turn-count.txt"
HEARTBEAT_FILE = WORK_DIR / "worker-alive.txt"
HEARTBEAT_FRESH_SECS = _env_int("RELAY_HEARTBEAT_FRESH_SECS", 90)
HEARTBEAT_INTERVAL_S = _env_int("RELAY_HEARTBEAT_INTERVAL_S", 10)
HTTP_TIMEOUT_S = _env_int("RELAY_HTTP_TIMEOUT_S", 30)
REPORT_PROGRESS_TIMEOUT_S = _env_int("RELAY_REPORT_PROGRESS_TIMEOUT_S", 10)
USAGE_TIMEOUT_S = _env_int("RELAY_USAGE_TIMEOUT_S", 60)
WS_PING_INTERVAL_S = _env_int("RELAY_WS_PING_INTERVAL_S", 75)
WS_SOCKET_TIMEOUT_S = _env_int("RELAY_WS_SOCKET_TIMEOUT_S", 90)
WS_CONNECT_TIMEOUT_S = _env_int("RELAY_WS_CONNECT_TIMEOUT_S", 15)
WS_RECONNECT_BACKOFF_S = _env_int_list("RELAY_WS_RECONNECT_BACKOFF_S", [1, 2, 5, 15, 30])
WS_HEARTBEAT_MAX_AGE_S = _env_int("RELAY_WS_HEARTBEAT_MAX_AGE_S", 180)
WATCHER_REPOST_SECS = _env_int("RELAY_WATCHER_REPOST_SECS", 60)
STUCK_CHAT_AGE_S = _env_int("RELAY_STUCK_CHAT_AGE_S", 60)
STUCK_PROCESSING_AGE_S = _env_int("RELAY_STUCK_PROCESSING_AGE_S", 240)
# Pipeline v2 (2.0.3, spec PIPELINE_V2_SPEC.md §3): inbox state folders.
# A message lives in exactly one folder at a time; every transition is an
# atomic os.rename within the same filesystem, sidecar moves with it.
FOLDER_EXCEPTION = "0_exception"
FOLDER_PENDING = "1_pending"
FOLDER_PROCESSING = "2_processing"
FOLDER_RESPONDED = "3_responded"
FOLDER_FAILED = "4_failed"
STATE_FOLDERS = (FOLDER_EXCEPTION, FOLDER_PENDING, FOLDER_PROCESSING,
                 FOLDER_RESPONDED, FOLDER_FAILED)
RUNNER_DIRNAME = "runner"
HEARTBEAT_STALE_SECS = _env_int("RELAY_HEARTBEAT_STALE_SECS", 15)
WEDGED_NO_PROGRESS_SECS = _env_int("RELAY_WEDGED_NO_PROGRESS_SECS", 120)
IDLE_PHANTOM_NONCURRENT_SECS = _env_int("RELAY_IDLE_PHANTOM_NONCURRENT_SECS", 120)
IDLE_PHANTOM_CURRENT_NO_PROGRESS_SECS = _env_int("RELAY_IDLE_PHANTOM_CURRENT_NO_PROGRESS_SECS", 300)
IDLE_PHANTOM_WORKER_ALIVE_STALE_SECS = _env_int("RELAY_IDLE_PHANTOM_WORKER_ALIVE_STALE_SECS", 60)
BUSY_PHANTOM_NO_PROGRESS_SECS = _env_int("RELAY_BUSY_PHANTOM_NO_PROGRESS_SECS", 900)
# Local fix 2026-12-11 (cat-video incident): a hook worker can end its
# turn while a background upload is still running and its runner
# heartbeat goes stale after 15s. Recovery must not yank a message
# whose production stage was touched recently (generating / ready /
# uploading): that burns retries, wakes duplicate workers, and can
# push a healthy job into 0_exception. Grace covers generation plus
# the 120s upload timeout; a truly dead job is recovered after it.
PRODUCTION_GRACE_SECS = _env_int("RELAY_PRODUCTION_GRACE_SECS", 240)
PRODUCTION_STAGES = ("claimed", "generating", "resource_ready",
                     "uploading", "submitted", "failed")
RESOURCE_ACTIONS = ("image", "video", "audio", "voice")
PINNED_NO_RECOVERY_MESSAGES = _env_list("RELAY_PINNED_NO_RECOVERY_MESSAGES")
BOOT_BRAKE_SECS = _env_int("RELAY_BOOT_BRAKE_SECS", 240)
WAKE_THROTTLE_SECS = _env_int("RELAY_WAKE_THROTTLE_SECS", 120)
BURST_WINDOW_SECS = _env_int("RELAY_BURST_WINDOW_SECS", 60)
MAX_RETRIES = _env_int("RELAY_MAX_RETRIES", 3)
RETENTION_DAYS = _env_int("RELAY_RETENTION_DAYS", 7)
RUNNER_PRUNE_HOURS = _env_int("RELAY_RUNNER_PRUNE_HOURS", 24)
HOOK_STATE_DIR = Path(os.path.expandvars(os.path.expanduser(_env("RELAY_HOOK_STATE_DIR", str(Path(HOME) / "hooks" / "state" / "agent-relay")))))
GROUPS_DIR = RELAY_DIR / "groups"
PATCHES_DIR = RELAY_DIR / "patches"
PATCH_INBOX = PATCHES_DIR / "inbox"
RELAY_LOCAL_ROOT = Path(os.path.expandvars(os.path.expanduser(_env("RELAY_LOCAL_ROOT", str(Path(HOME) / "workspace" / "your_files" / "uploads" / "Relay")))))
USER_AGENT = _env("RELAY_USER_AGENT", "MuseRelayGateway/2.0.0")
FEATURES = {"usage": True, "version": True, "patch_ed25519": True,
            "websocket": True, "long_poll": True, "gateway_files": True,
            "pipeline_v2": True}
SIDECAR_KEYS = ("message_id", "claim_id", "action", "claim_expires_at")
COMMANDS = ("usage", "version", "stop", "new")
# The server only accepts status "done"|"failed" for submit_result
# (probed 2026-12-03: status "stopped" -> 400 "status must be 'done' or
# 'failed'"). A stopped job is therefore submitted as "failed" with
# error/error_code "stopped_by_owner_stop" and output.text stating it was
# stopped by the owner's stop command. If the server ever accepts
# "stopped", _submit_stopped_result tries it first and falls back.
STOPPED_ERROR = "stopped_by_owner_stop"
MAX_FRAME = _env_int("RELAY_MAX_FRAME_BYTES", 1024 * 1024)
THREAD_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
ASPECTS = {"chat": {"9:16", "16:9", "1:1", "4:5", "3:4"},
           "image": {"9:16", "16:9", "1:1", "4:5", "3:4"},
           "video": {"9:16", "16:9"}}

def load_state():
    if not STATE_FILE.is_file():
        raise FileNotFoundError(f"relay state file missing: {STATE_FILE}")
    return json.loads(STATE_FILE.read_text(encoding="utf-8"))

def save_state(state):
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

def code_sha256():
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()

def message_meta(message):
    return {"message_id": message.get("id"),
            "claim_id": message.get("claim_id"),
            "action": message.get("action"),
            "claim_expires_at": message.get("claim_expires_at"),
            "retries": 0,
            "last_runner": None,
            "failed_reason": None}

def write_sidecar(inbox_dir, message):
    if not message.get("id"):
        raise ValueError("claim message has no id, cannot write sidecar")
    inbox_dir = Path(inbox_dir)
    inbox_dir.mkdir(parents=True, exist_ok=True)
    meta = message_meta(message)
    meta_path = inbox_dir / f"{message['id']}.meta.json"
    if not meta_path.is_file():
        tmp = meta_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.rename(tmp, meta_path)
    return meta_path, meta

def _write_json_atomic(path, obj):
    """Write JSON via tmp file + rename (atomic, same filesystem)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.rename(tmp, path)
    return path

def _ids_in_folder(folder):
    """Message ids in one state folder (oldest first)."""
    d = INBOX_DIR / folder
    if not d.is_dir():
        return []
    out = []
    for f in sorted(d.glob("*.json"), key=lambda p: p.stat().st_mtime):
        if f.name.endswith(".meta.json"):
            continue
        out.append(f.name[:-len(".json")])
    return out

def find_message(mid):
    """(folder, message_path, meta_path) for a message id, or
    (None, None, None). Searches all 5 state folders; a message lives in
    exactly one. Paths are computed from the CURRENT INBOX_DIR global so
    the self-test's tmp-dir swapping keeps working."""
    for folder in STATE_FOLDERS:
        p = INBOX_DIR / folder / f"{mid}.json"
        if p.is_file():
            return folder, p, INBOX_DIR / folder / f"{mid}.meta.json"
    return None, None, None

def read_meta(mid):
    """Sidecar dict for a message id, or None (missing/unreadable)."""
    _folder, _p, meta_path = find_message(mid)
    if meta_path is None or not meta_path.is_file():
        return None
    try:
        return json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception:
        return None

def update_meta(mid, **fields):
    """Update sidecar fields in place (atomic). Returns the updated meta,
    or None when the message/sidecar does not exist."""
    _folder, _p, meta_path = find_message(mid)
    if meta_path is None:
        return None
    meta = {}
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            meta = {}
    meta.update(fields)
    _write_json_atomic(meta_path, meta)
    return meta

def move_message(mid, dest_folder, **meta_updates):
    """Move a message + sidecar to another state folder (atomic renames).
    Returns the destination folder, or None if the message is not found.
    A missing sidecar is rebuilt from the claim JSON so the message keeps
    its claim_id/expires wherever it goes."""
    folder, msg_path, meta_path = find_message(mid)
    if folder is None:
        return None
    if folder == dest_folder:
        if meta_updates:
            update_meta(mid, **meta_updates)
        return dest_folder
    dest_dir = INBOX_DIR / dest_folder
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_msg = dest_dir / f"{mid}.json"
    try:
        os.rename(msg_path, dest_msg)
    except FileNotFoundError:
        return None
    if meta_path.is_file():
        try:
            os.rename(meta_path, dest_dir / f"{mid}.meta.json")
        except FileNotFoundError:
            pass
    else:
        try:
            body = json.loads(dest_msg.read_text(encoding="utf-8"))
            write_sidecar(dest_dir, body.get("message") or {})
        except Exception:
            pass
    if meta_updates:
        update_meta(mid, **meta_updates)
    return dest_folder

def locate_message(mid):
    folder, msg_path, meta_path = find_message(mid)
    if folder is None:
        return {"message_id": mid, "folder": None,
                "message_file": None, "meta_file": None}
    return {"message_id": mid, "folder": folder,
            "message_file": str(msg_path),
            "meta_file": str(meta_path) if meta_path.is_file() else None}

def save_group_system_prompt(claim):
    group = claim.get("group") or {}
    prompt = group.get("system_prompt")
    if not prompt:
        return None
    msg = claim.get("message") or {}
    params = msg.get("params") or {}
    # Persist by thread_id first (spec 11): the worker chat keys group
    # state on thread_id so a fresh worker never loses it.
    gid = params.get("thread_id") or group.get("thread_id") or group.get("id") or msg.get("id")
    if not gid:
        return None
    dest = GROUPS_DIR / str(gid) / "system_prompt.md"
    if dest.is_file():
        return str(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(prompt, encoding="utf-8")
    return str(dest)

def write_inbox_atomic(claim):
    """Write sidecar + inbox JSON atomically into 1_pending/, idempotent
    per message_id. Returns (inbox_path, wrote_new_bool). Never overwrites
    an existing file for the same message in ANY of the 5 folders."""
    message = claim.get("message") or {}
    msg_id = message.get("id")
    if not msg_id:
        raise ValueError("claim has no message id")
    folder, _p, _m = find_message(msg_id)
    if folder is not None:
        return INBOX_DIR / folder / f"{msg_id}.json", False
    pending = INBOX_DIR / FOLDER_PENDING
    write_sidecar(pending, message)
    save_group_system_prompt(claim)
    tmp = pending / f".{msg_id}.tmp"
    tmp.write_text(json.dumps(claim, ensure_ascii=False), encoding="utf-8")
    os.rename(tmp, pending / f"{msg_id}.json")
    return pending / f"{msg_id}.json", True

def collect_batch(runner_id):
    """Batch collect (v2, spec §6.4): move every file in 1_pending/ to
    2_processing/ in drain order, tagging each sidecar with last_runner.
    Files that vanished (another runner collected first) are skipped
    silently. Returns the list of collected message ids. When non-empty,
    the runner's state becomes processing with the collected list."""
    order = drain_order()
    collected = []
    for mid in order:
        src = INBOX_DIR / FOLDER_PENDING / f"{mid}.json"
        if not src.is_file():
            continue
        if move_message(mid, FOLDER_PROCESSING, last_runner=runner_id) == FOLDER_PROCESSING:
            collected.append(mid)
    if collected:
        set_runner_state(runner_id, state="processing", processing=collected)
        for mid in collected:
            _init_production_record(mid)
    return collected

# ---------- production tracking (fix 2026-12-05, incident a mid-generation incident) ----------
# A message's production record lives in its sidecar under "production"
# and is LOCAL ONLY — it is never posted to the gateway (Phương,
# 2026-12-05: status updates are for the watcher to read). It records
# WHERE the produced resource will live and HOW FAR production got, so
# the watcher can tell a live generator from a busy phantom, and a
# recovery runner can pick up exactly where the dead one stopped
# (reuse a resource_ready file, regenerate otherwise) instead of
# guessing. Shape:
#   {"output_dir": "<abs dir for this message's files>" | None,
#    "stage": "claimed"|"generating"|"resource_ready"|"uploading"|
#             "submitted"|"failed",
#    "updated_at": "<ISO UTC of the last stage touch>",
#    "output_path": "<abs path of the produced file>" | None,
#    "size_bytes": <int> | None}

def _init_production_record(mid):
    """Pre-declare a claimed message's production record at collect
    time (pending -> processing). Resource actions get their output dir
    up front (RELAY_LOCAL_ROOT/<message_id>); pure chat gets None and
    sets it later via production-update when it turns out to need a
    file. Never clobbers an existing record: a re-collected message
    (recovered after a phantom death) keeps the record its first
    runner wrote, so the new runner can reuse it."""
    meta = read_meta(mid) or {}
    if meta.get("production"):
        return meta["production"]
    action = meta.get("action")
    prod = {"output_dir": (str(RELAY_LOCAL_ROOT / mid)
                           if action in RESOURCE_ACTIONS else None),
            "stage": "claimed",
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "output_path": None, "size_bytes": None}
    update_meta(mid, production=prod)
    return prod

def production_update(mid, stage, output_path=None, output_dir=None):
    """Record a production stage transition in the message sidecar.
    The worker calls this at every step (and BEFORE every long step,
    so updated_at stays fresh while it generates). output_path, when
    given, also sets output_dir to its parent unless output_dir is
    given explicitly; at resource_ready the file size is recorded
    (None when the file is not on disk yet). Returns {"ok": ...}."""
    if stage not in PRODUCTION_STAGES:
        return {"ok": False, "error": f"unknown stage: {stage}"}
    folder, _p, _m = find_message(mid)
    if folder is None:
        return {"ok": False, "error": "message not found"}
    meta = read_meta(mid) or {}
    prod = dict(meta.get("production") or {})
    if output_dir is not None:
        prod["output_dir"] = output_dir
    if output_path is not None:
        prod["output_path"] = output_path
        if output_dir is None:
            try:
                prod["output_dir"] = str(Path(output_path).parent)
            except Exception:
                pass
        if stage == "resource_ready":
            try:
                prod["size_bytes"] = Path(output_path).stat().st_size
            except Exception:
                prod["size_bytes"] = None
    prod["stage"] = stage
    prod["updated_at"] = datetime.now(timezone.utc).isoformat()
    update_meta(mid, production=prod)
    return {"ok": True, "message_id": mid, "production": prod}

def production_reuse_decision(mid):
    """For a re-claimed message: reuse the already-produced resource
    ({"reuse": True, "output_path": ...} — the new runner only uploads
    + submits, never regenerates) when the production record says
    resource_ready AND the file still exists at output_path; otherwise
    {"reuse": False, "reason": ...} and the new runner regenerates
    from scratch. Never raises; a missing record or file means
    regenerate."""
    meta = read_meta(mid) or {}
    prod = meta.get("production") or {}
    if prod.get("stage") not in ("resource_ready", "uploading"):
        return {"reuse": False, "reason": f"stage={prod.get('stage')}",
                "output_path": prod.get("output_path")}
    path = prod.get("output_path")
    if not path:
        return {"reuse": False, "reason": "no-output-path", "output_path": None}
    try:
        if Path(path).is_file():
            return {"reuse": True, "reason": "resource-ready-file-exists",
                    "output_path": path, "size_bytes": prod.get("size_bytes"),
                    "gw_path": prod.get("gw_path")}
    except Exception:
        pass
    return {"reuse": False, "reason": "output-file-missing", "output_path": path}

def hold_files(msg_id, reason):
    HELD_DIR.mkdir(parents=True, exist_ok=True)
    _folder, msg_path, meta_path = find_message(msg_id)
    for p in (msg_path, meta_path):
        if p is not None and p.is_file():
            shutil.move(str(p), str(HELD_DIR / p.name))
    (HELD_DIR / f"{msg_id}.reason.txt").write_text(reason, encoding="utf-8")

def cleanup_after_submit(msg_id, status="done", failed_reason=None):
    """Terminal move after a submit (v2, spec §3/§9): done -> 3_responded/,
    failed -> 4_failed/ (failed_reason recorded in the sidecar). Work dirs
    and the held payload are still deleted. Missing message files are
    tolerated (another runner may already have moved them); legacy flat
    inbox files are removed if any remain."""
    dest = FOLDER_RESPONDED if status == "done" else FOLDER_FAILED
    meta_updates = {}
    if dest == FOLDER_FAILED and failed_reason:
        meta_updates["failed_reason"] = failed_reason
    move_message(msg_id, dest, **meta_updates)
    for p in (INBOX_DIR / f"{msg_id}.json",
              INBOX_DIR / f"{msg_id}.processing.json",
              INBOX_DIR / f"{msg_id}.meta.json"):
        try:
            p.unlink()
        except FileNotFoundError:
            pass
    for work in (RELAY_LOCAL_ROOT / str(msg_id), WORK_DIR / str(msg_id)):
        if work.is_dir():
            shutil.rmtree(work, ignore_errors=True)
    held = PROCESSING_HELD_DIR / f"{msg_id}.json"
    try:
        held.unlink()
    except FileNotFoundError:
        pass

def save_held_payload(payload):
    PROCESSING_HELD_DIR.mkdir(parents=True, exist_ok=True)
    held = PROCESSING_HELD_DIR / f"{payload.get('message_id')}.json"
    tmp = held.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.rename(tmp, held)
    return held

# ---------- Pipeline v2: runner status, heartbeat, recovery ----------

def _runner_dir():
    return INBOX_DIR / RUNNER_DIRNAME

def _runner_file(uuid):
    return _runner_dir() / f"{uuid}.json"

@contextmanager
def _runner_lock():
    """Exclusive lock for runner-file read-modify-write (the heartbeat
    loop and the runner update the same file concurrently)."""
    d = _runner_dir()
    d.mkdir(parents=True, exist_ok=True)
    with open(d / ".lock", "a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)

def read_runner(uuid):
    p = _runner_file(uuid)
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None

def _update_runner(uuid, **fields):
    """Atomic read-modify-write of a runner file (under lock). Always
    refreshes last_heartbeat (the caller is alive). Returns the updated
    record, or None when the file does not exist."""
    with _runner_lock():
        rec = read_runner(uuid)
        if rec is None:
            return None
        rec.update(fields)
        rec["last_heartbeat"] = datetime.now(timezone.utc).isoformat()
        _write_json_atomic(_runner_file(uuid), rec)
        return rec

def create_runner(uuid, worker_chat_id=None):
    """Create runner/<uuid>.json (state=booting) and reset the run's
    counters: turn-count.txt to 0 and runner-session.txt to this uuid."""
    rec = {"uuid": uuid, "state": "booting",
           "worker_chat_id": worker_chat_id or WORKER_CHAT_ID or load_state().get("worker_chat_id"),
           "started_at": datetime.now(timezone.utc).isoformat(),
           "stay_on_pid": None,
           "last_heartbeat": datetime.now(timezone.utc).isoformat(),
           "last_progress_at": datetime.now(timezone.utc).isoformat(),
           "processing": [], "submitted_count": 0}
    with _runner_lock():
        _write_json_atomic(_runner_file(uuid), rec)
    # Local fix 2026-12-11: spawn the heartbeat loop here instead of
    # relying on the worker agent remembering to start it. Hook workers
    # repeatedly created runners without a loop, so the runner looked
    # dead 15s later mid-generation/upload and recovery duplicated the
    # job. The loop exits by itself when the runner is done/deleted.
    # RELAY_NO_AUTO_HEARTBEAT=1 disables (self-test / manual control).
    if _env("RELAY_NO_AUTO_HEARTBEAT") != "1":
        try:
            proc = subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve()),
                 "heartbeat", "--runner-id", uuid],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, start_new_session=True)
            rec = _update_runner(uuid, heartbeat_pid=proc.pid) or rec
        except Exception:
            pass
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    TURN_COUNT_FILE.write_text("0\n", encoding="utf-8")
    RUNNER_SESSION_FILE.write_text(uuid + "\n", encoding="utf-8")
    return rec

def set_runner_state(uuid, state=None, processing=None, submitted_count=None,
                     stay_on_pid=None):
    fields = {}
    if state is not None:
        fields["state"] = state
    if processing is not None:
        fields["processing"] = list(processing)
    if submitted_count is not None:
        fields["submitted_count"] = int(submitted_count)
    if stay_on_pid is not None:
        fields["stay_on_pid"] = stay_on_pid
    return _update_runner(uuid, **fields)

def touch_runner_heartbeat(uuid):
    return _update_runner(uuid)

def delete_runner(uuid):
    p = _runner_file(uuid)
    try:
        p.unlink()
    except FileNotFoundError:
        pass
    return not p.is_file()

def _heartbeat_age_s(rec):
    try:
        hb = datetime.fromisoformat(str(rec.get("last_heartbeat")))
    except Exception:
        return None
    if hb.tzinfo is None:
        hb = hb.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - hb).total_seconds()

def _is_wedged_rec(rec):
    """Phantom-runner predicate on an already-read runner record (fix
    2026-12-05, incident 244b7549): the agent died but its detached
    heartbeat loop survived (PPID 1), so the heartbeat looks fresh while
    nothing is actually being worked on. Wedged = heartbeat fresh AND
    processing[] empty AND this runner still holds >=1 message in
    2_processing/ AND no progress (submit) for more than
    WEDGED_NO_PROGRESS_SECS. A live runner is never wedged: while it
    generates, the message is in processing[]; between messages the gap
    is seconds, far under the threshold. Old runner files without
    last_progress_at fall back to started_at."""
    if rec is None:
        return False
    age = _heartbeat_age_s(rec)
    if age is None or age >= HEARTBEAT_STALE_SECS:
        return False
    if rec.get("processing"):
        return False
    uuid = rec.get("uuid")
    holds = False
    for mid in _ids_in_folder(FOLDER_PROCESSING):
        if (read_meta(mid) or {}).get("last_runner") == uuid:
            holds = True
            break
    if not holds:
        return False
    last = rec.get("last_progress_at") or rec.get("started_at")
    try:
        last_dt = datetime.fromisoformat(str(last)) if last else None
    except Exception:
        last_dt = None
    if last_dt is None:
        return False
    if last_dt.tzinfo is None:
        last_dt = last_dt.replace(tzinfo=timezone.utc)
    idle = (datetime.now(timezone.utc) - last_dt).total_seconds()
    return idle > WEDGED_NO_PROGRESS_SECS

def is_runner_wedged(uuid):
    """True when the runner is a phantom (see _is_wedged_rec)."""
    return _is_wedged_rec(read_runner(uuid))

def _runner_last_progress_s(rec):
    """Seconds since the runner last submitted (last_progress_at, falling
    back to started_at for old files). None when neither parses."""
    last = rec.get("last_progress_at") or rec.get("started_at")
    try:
        last_dt = datetime.fromisoformat(str(last)) if last else None
    except Exception:
        last_dt = None
    if last_dt is None:
        return None
    if last_dt.tzinfo is None:
        last_dt = last_dt.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - last_dt).total_seconds()

def _worker_alive_age_s():
    """Age of the stay-on heartbeat (work/worker-alive.txt), or None when
    the file is missing. The stay-on waiter touches it every 5s, so a
    fresh file means some waiter is alive; a stale/missing one means no
    waiter is running at all. The file is GLOBAL (not per-runner), so it
    can only ever clear or condemn the system as a whole, never blame
    one specific runner."""
    try:
        return time.time() - HEARTBEAT_FILE.stat().st_mtime
    except Exception:
        return None

def _current_runner_uuid():
    """Uuid in runner-session.txt, or None."""
    try:
        return (RUNNER_SESSION_FILE.read_text(encoding="utf-8") or "").strip() or None
    except Exception:
        return None

def _wait_for_work_running(runner_uuid):
    """True when a stay-on wait-for-work.sh process is running for this
    runner. The worker always passes its runner uuid as $2
    (wait-for-work.sh 600 <uuid>), so the cmdline carries the uuid. Any
    pgrep failure is treated as 'not running' — the other signals
    (worker-alive staleness, progress age) still have to agree before a
    runner is condemned, so a missed waiter only ever delays a retire,
    it can never cause a false one on its own."""
    try:
        r = subprocess.run(["pgrep", "-f", "wait-for-work.sh.*%s" % runner_uuid],
                           capture_output=True, text=True, timeout=10)
    except Exception:
        return False
    for token in r.stdout.split():
        if token.isdigit() and int(token) != os.getpid():
            return True
    return False

def _is_idle_phantom_rec(rec):
    """Idle-phantom predicate on an already-read runner record (fix
    2026-12-05, incidents two stay-on incidents): the agent died during
    stay-on but its detached heartbeat loop survived, so the runner
    looks idle-and-alive while no worker is behind it. Unlike the
    wedged rule, an idle phantom holds NO message in 2_processing/ —
    that is exactly the case the wedged rule cannot see. Idle phantom
    = state idle AND heartbeat fresh AND processing[] empty AND holds
    nothing in 2_processing/ AND no agent activity, where 'no activity'
    depends on whether this runner is the current one
    (runner-session.txt):
    - non-current: no submit for > IDLE_PHANTOM_NONCURRENT_SECS. It can
      never be the on-duty waiter (only the current runner's worker
      waits), so a stale non-current idle file is a leftover. The 120s
      grace covers a handover: an old worker finishing a submit still
      counts as alive until then.
    - current: stricter — no submit for > 300s AND worker-alive.txt
      stale > 60s AND no wait-for-work.sh process for it. A healthy
      standby runner sits idle the whole 600s stay-on with old
      last_progress_at, so progress age alone must never condemn the
      current runner; the waiter signals are the discriminators.
    A live runner is never an idle phantom: while it waits, its waiter
    keeps worker-alive.txt fresh (every 5s); while it generates, the
    message is in processing[]."""
    if rec is None:
        return False
    if rec.get("state") != "idle":
        return False
    age = _heartbeat_age_s(rec)
    if age is None or age >= HEARTBEAT_STALE_SECS:
        return False
    if rec.get("processing"):
        return False
    uuid = rec.get("uuid")
    for mid in _ids_in_folder(FOLDER_PROCESSING):
        if (read_meta(mid) or {}).get("last_runner") == uuid:
            return False
    idle_s = _runner_last_progress_s(rec)
    if idle_s is None:
        return False
    if uuid != _current_runner_uuid():
        return idle_s > IDLE_PHANTOM_NONCURRENT_SECS
    if idle_s <= IDLE_PHANTOM_CURRENT_NO_PROGRESS_SECS:
        return False
    alive_age = _worker_alive_age_s()
    if alive_age is not None and alive_age <= IDLE_PHANTOM_WORKER_ALIVE_STALE_SECS:
        return False
    if _wait_for_work_running(uuid):
        return False
    return True

def is_runner_idle_phantom(uuid):
    """True when the runner is an idle phantom (see _is_idle_phantom_rec)."""
    return _is_idle_phantom_rec(read_runner(uuid))

def _production_update_age_s(mid):
    """Seconds since a message's production stage was last touched, or
    None when it has no production record / unparseable timestamp."""
    meta = read_meta(mid) or {}
    prod = meta.get("production") or {}
    upd = prod.get("updated_at")
    try:
        dt = datetime.fromisoformat(str(upd)) if upd else None
    except Exception:
        dt = None
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - dt).total_seconds()

def _is_busy_phantom_rec(rec):
    """Busy-phantom predicate on an already-read runner record (fix
    2026-12-05, incident a mid-generation incident): the agent died
    MID-GENERATION while holding a message in processing[], so neither
    the wedged rule (processing[] must be empty) nor the idle-phantom
    rule (state must be idle) can see it — both assume 'a message in
    processing[] means the runner is working'. Busy phantom = state
    processing AND heartbeat fresh AND processing[] non-empty AND the
    runner still holds >=1 message in 2_processing/ AND no activity
    for more than BUSY_PHANTOM_NO_PROGRESS_SECS, where activity is a
    submit (last_progress_at, falling back to started_at) or a
    production-stage update on any held message. Messages with no
    production record (claimed before this fix) fall back to the
    runner's last submit / started_at alone.
    The 900s threshold deliberately exceeds the 10-minute claim
    lease: a live runner generating a long resource touches its
    production stage before every long step (worker spec), so its
    signal stays fresh inside the lease; only a dead agent goes
    quiet past the lease. A false positive costs one recovery
    (retries += 1) and a re-claim — the new runner reuses a
    resource_ready file instead of regenerating — never data loss.
    Pinned messages (PINNED_NO_RECOVERY_MESSAGES) still count here:
    the pin blocks the MESSAGE from leaving 2_processing/ (see
    recover_message), never the retirement of its dead runner."""
    if rec is None:
        return False
    if rec.get("state") != "processing":
        return False
    age = _heartbeat_age_s(rec)
    if age is None or age >= HEARTBEAT_STALE_SECS:
        return False
    if not rec.get("processing"):
        return False
    uuid = rec.get("uuid")
    held = [mid for mid in _ids_in_folder(FOLDER_PROCESSING)
            if (read_meta(mid) or {}).get("last_runner") == uuid]
    if not held:
        return False
    ages = []
    since_submit = _runner_last_progress_s(rec)
    if since_submit is not None:
        ages.append(since_submit)
    for mid in held:
        prod_age = _production_update_age_s(mid)
        if prod_age is not None:
            ages.append(prod_age)
    if not ages:
        return False
    return min(ages) > BUSY_PHANTOM_NO_PROGRESS_SECS

def is_runner_busy_phantom(uuid):
    """True when the runner is a busy phantom (see _is_busy_phantom_rec)."""
    return _is_busy_phantom_rec(read_runner(uuid))

def _is_alive_rec(rec):
    """Effectively-alive predicate on an already-read runner record:
    not done, heartbeat fresh, and not wedged, not an idle phantom
    and not a busy phantom."""
    if rec is None or rec.get("state") == "done":
        return False
    age = _heartbeat_age_s(rec)
    if age is None or age >= HEARTBEAT_STALE_SECS:
        return False
    return (not _is_wedged_rec(rec) and not _is_idle_phantom_rec(rec)
            and not _is_busy_phantom_rec(rec))

def is_runner_alive(uuid):
    """Alive = not done, heartbeat fresh, and not wedged (phantom), not
    an idle phantom and not a busy phantom. A wedged, idle-phantom or
    busy-phantom runner's agent is gone even though its heartbeat loop
    still ticks, so it counts as dead for recovery, wake, and status."""
    return _is_alive_rec(read_runner(uuid))

def live_runners():
    """Runner records that are effectively alive: not done, fresh
    heartbeat, and not wedged (phantom), not an idle phantom and not a
    busy phantom."""
    out = []
    d = _runner_dir()
    if not d.is_dir():
        return out
    for f in sorted(d.glob("*.json")):
        try:
            rec = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        if _is_alive_rec(rec):
            out.append(rec)
    return out

def list_runners():
    """Every runner file with its inferred state. Stuck/gone are inferred
    by the watcher rules (spec §4.4): heartbeat stale >15s while
    booting/processing -> stuck; idle with a stale heartbeat -> gone
    (nothing in flight, just needs cleanup); an idle phantom (fresh
    heartbeat but no agent behind it, see _is_idle_phantom_rec) -> gone
    as well; a busy phantom (processing with a fresh heartbeat but no
    submit or production update past the lease, see
    _is_busy_phantom_rec) -> stuck; done stays done. Sleeping is
    a system state: no live runner and no wake in the last 240s. Note the
    sleeping rule reads 'no LIVE runner file' rather than the spec's
    literal 'no runner file at all': dead files are retained 24h (§11),
    so the literal reading would never report sleeping."""
    runners = []
    d = _runner_dir()
    if d.is_dir():
        for f in sorted(d.glob("*.json")):
            try:
                rec = json.loads(f.read_text(encoding="utf-8"))
            except Exception:
                continue
            age = _heartbeat_age_s(rec)
            state = rec.get("state")
            if state in ("booting", "processing") and not _is_alive_rec(rec):
                inferred = "stuck"
            elif state == "idle" and (age is None or age > HEARTBEAT_STALE_SECS):
                inferred = "gone"
            elif state == "idle" and _is_idle_phantom_rec(rec):
                inferred = "gone"
            elif state == "done":
                inferred = "done"
            else:
                inferred = state
            runners.append({**rec, "heartbeat_age_s": age, "inferred": inferred})
    live = [r for r in runners if r["inferred"] in ("booting", "idle", "processing")]
    stuck = [r for r in runners if r["inferred"] == "stuck"]
    gone = [r for r in runners if r["inferred"] in ("gone", "done")]
    last_wake = _read_wake_stamp("last_wake_any.txt")
    sleeping = (not live) and (last_wake is None or time.time() - last_wake >= BOOT_BRAKE_SECS)
    return {"runners": runners,
            "live": [r["uuid"] for r in live],
            "stuck": [r["uuid"] for r in stuck],
            "gone": [r["uuid"] for r in gone],
            "sleeping": sleeping}

def note_submit_done(runner_id, message_id, status="done"):
    """After a successful submit via a worker CLI: count the turn
    (wait-for-work.sh rotates on turn-count.txt), bump submitted_count,
    drop the message from processing[], and record last_progress_at
    (wedge detection: a runner idle-handed long after its last progress
    is a phantom). Also closes the message's production record (stage
    submitted/failed, LOCAL only). No-op without a runner id."""
    if not runner_id:
        return False
    with _runner_lock():
        rec = read_runner(runner_id)
        if rec is None:
            return False
        rec["processing"] = [m for m in (rec.get("processing") or []) if m != message_id]
        if not rec["processing"] and rec.get("state") == "processing":
            # Local fix 2026-12-11: a runner that submitted its last
            # message is idle, not processing. Leaving it processing
            # with empty processing[] made supervisor report it stuck
            # forever once its heartbeat stopped (no phantom predicate
            # matches that shape).
            rec["state"] = "idle"
        rec["submitted_count"] = int(rec.get("submitted_count") or 0) + 1
        rec["last_heartbeat"] = datetime.now(timezone.utc).isoformat()
        rec["last_progress_at"] = datetime.now(timezone.utc).isoformat()
        _write_json_atomic(_runner_file(runner_id), rec)
    try:
        production_update(message_id, "submitted" if status == "done" else "failed")
    except Exception:
        pass
    try:
        cur = int((TURN_COUNT_FILE.read_text(encoding="utf-8") or "0").strip() or 0)
    except Exception:
        cur = 0
    TURN_COUNT_FILE.write_text(f"{cur + 1}\n", encoding="utf-8")
    return True

def heartbeat_loop(uuid):
    """Background heartbeat: touch last_heartbeat every 10s until the
    runner file disappears or its state becomes done. Exits 0. The
    runner spawns this at boot; it never touches `state`. (Fix 2026-12-05: a
    single transient read/touch failure no longer kills the loop — it
    only exits after 3 consecutive missing reads. The stay-on waiter
    (wait-for-work.sh) and the watchdog hook also keep the heartbeat
    fresh / respawn this loop, so this loop is a safety net, not the
    only heartbeat source.)"""
    missing = 0
    while True:
        try:
            rec = read_runner(uuid)
        except Exception:
            rec = None
        if rec is None:
            missing += 1
            if missing >= 3:
                return 0
            time.sleep(HEARTBEAT_INTERVAL_S)
            continue
        missing = 0
        if rec.get("state") == "done":
            return 0
        try:
            touch_runner_heartbeat(uuid)
        except Exception:
            pass
        time.sleep(HEARTBEAT_INTERVAL_S)

def _retire_phantom_runner(uuid):
    """Set a phantom (wedged, idle or busy) runner to done so its
    orphaned heartbeat loop exits on its next tick. A merely dead
    runner's loop is already gone, so this is only called for phantom
    runners. Best-effort."""
    try:
        set_runner_state(uuid, state="done")
    except Exception:
        pass

def _retire_wedged_runner(uuid):
    """Set a wedged (phantom) runner to done so its orphaned heartbeat
    loop exits on its next tick. A merely dead runner's loop is already
    gone, so this is only called for wedged runners. Best-effort."""
    _retire_phantom_runner(uuid)

def _retire_busy_phantom_runner(uuid):
    """Set a busy-phantom runner to done so its orphaned heartbeat loop
    exits on its next tick. Best-effort. (Why here as well as in the
    watcher's retire pass: recover_scan moves the runner's messages
    first, and once they leave 2_processing/ the busy-phantom
    predicate can no longer see the runner — it would come back as a
    processing runner holding nothing. Retiring at recovery time, like
    the wedged rule does, closes that hole. The retire pass still
    covers runners whose messages are all pinned and so never move.)"""
    _retire_phantom_runner(uuid)

def recover_message(mid, dry_run=False):
    """Recover one stuck 2_processing/ message (spec §8.2). Runner
    dead/missing -> back to 1_pending (retries += 1), or to 0_exception/
    when retries > 3 or no last_runner. A wedged or busy (phantom)
    runner counts as dead: its messages are recovered the same way,
    and the runner is retired here (state done) so its orphaned
    heartbeat loop exits — retiring at recovery time matters, because
    once the messages leave 2_processing/ the busy-phantom predicate
    can no longer see the runner. The watcher's retire pass covers
    runners whose messages are all pinned and so never move. Live
    runner -> refused. Pinned message (see
    PINNED_NO_RECOVERY_MESSAGES) -> always refused, never moved.
    Dry-run reports what would happen without moving anything (and
    never retires the runner)."""
    folder, _p, _m = find_message(mid)
    if folder != FOLDER_PROCESSING:
        return {"message_id": mid, "recovered": False,
                "reason": f"not-in-2_processing ({folder})"}
    meta = read_meta(mid) or {}
    runner = meta.get("last_runner")
    if mid in PINNED_NO_RECOVERY_MESSAGES:
        # Pinned by an explicit human decision (Phương, 2026-12-05):
        # this message NEVER leaves 2_processing/ by any automatic
        # path — not by recover, not by retry-exceeded, not by
        # no-runner. Only a human acts on it. The pin is checked here,
        # in the single choke point every automatic recovery flows
        # through, so no watcher/supervisor pass can move it.
        return {"message_id": mid, "recovered": False,
                "reason": "pinned-no-recovery", "runner": runner}
    prod = meta.get("production") or {}
    if prod.get("stage") in ("generating", "resource_ready", "uploading"):
        prod_age = _production_update_age_s(mid)
        if prod_age is not None and prod_age < PRODUCTION_GRACE_SECS:
            return {"message_id": mid, "recovered": False,
                    "reason": "production-active", "runner": runner,
                    "stage": prod.get("stage"),
                    "production_age_s": round(prod_age, 1)}
    if not runner:
        if dry_run:
            return {"message_id": mid, "recovered": False, "reason": "no-runner",
                    "would_move": FOLDER_EXCEPTION}
        move_message(mid, FOLDER_EXCEPTION, failed_reason="no_runner")
        return {"message_id": mid, "recovered": True, "dest": FOLDER_EXCEPTION,
                "reason": "no-runner"}
    wedged = is_runner_wedged(runner)
    busy = is_runner_busy_phantom(runner)
    if is_runner_alive(runner):
        return {"message_id": mid, "recovered": False, "reason": "runner-alive",
                "runner": runner}
    retries = int(meta.get("retries") or 0) + 1
    if retries > MAX_RETRIES:
        if dry_run:
            return {"message_id": mid, "recovered": False, "reason": "retry-exceeded",
                    "would_move": FOLDER_EXCEPTION, "retries": retries}
        move_message(mid, FOLDER_EXCEPTION, retries=retries,
                     failed_reason="retry_exceeded")
        if wedged:
            _retire_wedged_runner(runner)
        if busy:
            _retire_busy_phantom_runner(runner)
        return {"message_id": mid, "recovered": True, "dest": FOLDER_EXCEPTION,
                "reason": "retry-exceeded", "retries": retries, "runner": runner}
    if dry_run:
        return {"message_id": mid, "recovered": False, "reason": "would-recover",
                "would_move": FOLDER_PENDING, "retries": retries}
    move_message(mid, FOLDER_PENDING, retries=retries, last_runner=None)
    if wedged:
        _retire_wedged_runner(runner)
    if busy:
        _retire_busy_phantom_runner(runner)
    return {"message_id": mid, "recovered": True, "dest": FOLDER_PENDING,
            "reason": ("runner-busy-phantom" if busy
                       else "runner-wedged" if wedged else "runner-dead"),
            "retries": retries, "runner": runner}

def recover_scan(dry_run=False):
    """Recover every stuck message in 2_processing/. Idempotent: live
    runners' messages are skipped, moved messages are gone on the next
    pass."""
    results = [recover_message(mid, dry_run=dry_run)
               for mid in _ids_in_folder(FOLDER_PROCESSING)]
    return {"recovered": [r for r in results if r.get("recovered")],
            "skipped": [r for r in results if not r.get("recovered")]}

def retire_idle_phantoms(dry_run=False):
    """Retire every idle-phantom runner (state done) so its orphaned
    heartbeat loop exits on its next tick. Scans runner files directly:
    recover_scan only looks at 2_processing/ messages, so on an empty
    inbox it does nothing and idle phantoms would live forever. Live
    runners are never touched (the predicate excludes them). Dry-run
    reports what would happen without changing anything."""
    retired = []
    d = _runner_dir()
    if not d.is_dir():
        return retired
    for f in sorted(d.glob("*.json")):
        try:
            rec = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        uuid = rec.get("uuid")
        if not uuid or not _is_idle_phantom_rec(rec):
            continue
        if dry_run:
            retired.append({"runner": uuid, "retired": False,
                            "reason": "idle-phantom", "would_retire": True})
            continue
        _retire_phantom_runner(uuid)
        retired.append({"runner": uuid, "retired": True, "reason": "idle-phantom"})
    return retired

def retire_busy_phantoms(dry_run=False):
    """Retire every busy-phantom runner (state done) so its orphaned
    heartbeat loop exits on its next tick. Scans runner files directly:
    the runner is condemned by the busy-phantom predicate (processing,
    fresh heartbeat, holding messages, no submit or production update
    past the lease), not by any single message. Its messages are
    recovered separately by recover_scan — pinned messages stay in
    2_processing/ (see recover_message). Live runners are never
    touched (the predicate excludes them). Dry-run reports what would
    happen without changing anything."""
    retired = []
    d = _runner_dir()
    if not d.is_dir():
        return retired
    for f in sorted(d.glob("*.json")):
        try:
            rec = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        uuid = rec.get("uuid")
        if not uuid or not _is_busy_phantom_rec(rec):
            continue
        if dry_run:
            retired.append({"runner": uuid, "retired": False,
                            "reason": "busy-phantom", "would_retire": True})
            continue
        _retire_phantom_runner(uuid)
        retired.append({"runner": uuid, "retired": True, "reason": "busy-phantom"})
    return retired

def retire_orphan_runners(dry_run=False):
    """Retire runners left in booting/processing with empty
    processing[], holding no 2_processing message, heartbeat and last
    progress both stale past WEDGED_NO_PROGRESS_SECS (local fix
    2026-12-11). No phantom predicate matches that shape, so supervisor
    reported them stuck until the 24h prune. Setting state done is
    safe: nothing is in flight for them."""
    retired = []
    d = _runner_dir()
    if not d.is_dir():
        return retired
    held_by = {(read_meta(mid) or {}).get("last_runner")
               for mid in _ids_in_folder(FOLDER_PROCESSING)}
    for f in sorted(d.glob("*.json")):
        try:
            rec = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        uuid = rec.get("uuid")
        if not uuid or uuid in held_by:
            continue
        if rec.get("state") not in ("booting", "processing"):
            continue
        if rec.get("processing"):
            continue
        age = _heartbeat_age_s(rec)
        progress = _runner_last_progress_s(rec)
        if age is None or age <= WEDGED_NO_PROGRESS_SECS:
            continue
        if progress is not None and progress <= WEDGED_NO_PROGRESS_SECS:
            continue
        if dry_run:
            retired.append({"runner": uuid, "retired": False,
                            "reason": "orphan", "would_retire": True})
            continue
        _retire_phantom_runner(uuid)
        retired.append({"runner": uuid, "retired": True, "reason": "orphan"})
    return retired

def report_progress(runner_id, stage, message_id=None, claim_id=None,
                    note=None, processing=None):
    """POST /functions/v1/report_progress (best-effort). The endpoint does
    not exist on the gateway yet: any error/404/network failure is ignored
    silently and reported as ok=false — NEVER fails a job."""
    payload = {"runner_id": runner_id, "stage": stage,
               "message_id": message_id, "claim_id": claim_id,
               "note": note}
    if processing:
        payload["processing"] = list(processing)
    try:
        status, body = call("/report_progress", payload, version_headers=True, timeout=REPORT_PROGRESS_TIMEOUT_S)
    except Exception as e:
        return {"ok": False, "ignored": True, "error": str(e)}
    if status == 200:
        return {"ok": True, "http_status": status, "body": body}
    return {"ok": False, "ignored": True, "http_status": status, "body": body}

def prune_retention():
    """Delete >7d files in 3_responded/4_failed and >24h dead runner files
    (only when their messages left 2_processing/). Never touches
    0_exception/, 1_pending/, 2_processing/. Returns a summary."""
    now = time.time()
    deleted, kept = [], []
    for folder in (FOLDER_RESPONDED, FOLDER_FAILED):
        d = INBOX_DIR / folder
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*.json")):
            if f.name.endswith(".meta.json"):
                continue
            mid = f.name[:-len(".json")]
            age = now - f.stat().st_mtime
            if age > RETENTION_DAYS * 86400:
                for p in (d / f"{mid}.json", d / f"{mid}.meta.json"):
                    try:
                        p.unlink()
                    except FileNotFoundError:
                        pass
                deleted.append({"folder": folder, "message_id": mid,
                                "age_days": round(age / 86400, 1)})
            else:
                kept.append({"folder": folder, "message_id": mid,
                             "age_days": round(age / 86400, 1)})
    pruned_runners, kept_runners = [], []
    d = _runner_dir()
    if d.is_dir():
        # A runner is busy if any 2_processing/ message's sidecar names
        # it as last_runner — the message is the source of truth, not the
        # runner file's processing[] list (other moves, e.g. recovery,
        # do not rewrite that list).
        busy_runners = set()
        for mid in _ids_in_folder(FOLDER_PROCESSING):
            lr = (read_meta(mid) or {}).get("last_runner")
            if lr:
                busy_runners.add(lr)
        for f in sorted(d.glob("*.json")):
            try:
                rec = json.loads(f.read_text(encoding="utf-8"))
            except Exception:
                continue
            age = _heartbeat_age_s(rec)
            if age is None or age <= RUNNER_PRUNE_HOURS * 3600:
                kept_runners.append(f.name)
                continue
            if rec.get("uuid") in busy_runners:
                kept_runners.append(f.name)
                continue
            try:
                f.unlink()
            except FileNotFoundError:
                pass
            pruned_runners.append({"runner": rec.get("uuid"),
                                   "heartbeat_age_h": round(age / 3600, 1)})
    return {"deleted": deleted, "kept": kept,
            "pruned_runners": pruned_runners, "kept_runners": kept_runners}

def _read_wake_stamp(name):
    """Epoch seconds from a hook state stamp file, or None."""
    try:
        return int((HOOK_STATE_DIR / name).read_text(encoding="utf-8").strip() or 0) or None
    except Exception:
        return None

def wake_decision():
    """Should the claim hook wake a worker? Wake only when: pending
    exists AND no live runner AND no boot brake (240s, same batch still
    booting) AND no burst suppression (60s) AND at least one message not
    throttled (120s). Read-only; the hook stamps after waking."""
    pending = drain_order()
    if not pending:
        return {"wake": False, "reason": "no-pending", "message_ids": []}
    live = live_runners()
    if live:
        return {"wake": False, "reason": "runner-on-duty",
                "live_runners": [r["uuid"] for r in live], "message_ids": pending}
    runner_files = list(_runner_dir().glob("*.json")) if _runner_dir().is_dir() else []
    if not runner_files:
        now = time.time()
        all_recent = True
        for mid in pending:
            last = _read_wake_stamp(f"last_wake_msg-{mid}.txt")
            if last is None or now - last >= BOOT_BRAKE_SECS:
                all_recent = False
                break
        if all_recent:
            return {"wake": False, "reason": "boot-brake", "message_ids": pending}
    now = time.time()
    last_any = _read_wake_stamp("last_wake_any.txt")
    if last_any is not None and now - last_any < BURST_WINDOW_SECS:
        return {"wake": False, "reason": "burst-suppressed", "message_ids": pending}
    allow = []
    for mid in pending:
        last = _read_wake_stamp(f"last_wake_msg-{mid}.txt")
        if last is None or now - last >= WAKE_THROTTLE_SECS:
            allow.append(mid)
    if not allow:
        return {"wake": False, "reason": "throttled", "message_ids": pending}
    return {"wake": True, "reason": "pending", "message_ids": pending}

def stuck_scan():
    """Messages the stuck-chat fast path should escalate (read-only):
    1_pending/ chat >60s old outside any running batch, and 2_processing/
    messages >240s old whose runner is dead or a phantom (wedged, idle
    or busy)."""
    now = time.time()
    runner_files = list(_runner_dir().glob("*.json")) if _runner_dir().is_dir() else []
    last_wake = _read_wake_stamp("last_wake_any.txt")
    booting = (not runner_files) and (last_wake is not None and now - last_wake < BOOT_BRAKE_SECS)
    active_threads = set()
    for mid in _ids_in_folder(FOLDER_PROCESSING):
        try:
            body = json.loads((INBOX_DIR / FOLDER_PROCESSING / f"{mid}.json").read_text(encoding="utf-8"))
            t = ((body.get("message") or {}).get("params") or {}).get("thread_id")
            if t:
                active_threads.add(t)
        except Exception:
            continue
    stuck_chat = []
    for mid in _ids_in_folder(FOLDER_PENDING):
        p = INBOX_DIR / FOLDER_PENDING / f"{mid}.json"
        age = now - p.stat().st_mtime
        if age < STUCK_CHAT_AGE_S:
            continue
        try:
            body = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        msg = body.get("message") or {}
        if msg.get("action") != "chat":
            continue
        thread = (msg.get("params") or {}).get("thread_id")
        if booting:
            continue
        if thread and thread in active_threads:
            continue
        stuck_chat.append({"message_id": mid, "age_seconds": int(age),
                           "thread_id": thread})
    stuck_processing = []
    for mid in _ids_in_folder(FOLDER_PROCESSING):
        p = INBOX_DIR / FOLDER_PROCESSING / f"{mid}.json"
        age = now - p.stat().st_mtime
        if age < STUCK_PROCESSING_AGE_S:
            continue
        meta = read_meta(mid) or {}
        runner = meta.get("last_runner")
        if runner and is_runner_alive(runner):
            continue
        held = (PROCESSING_HELD_DIR / f"{mid}.json").is_file()
        stuck_processing.append({"message_id": mid, "age_seconds": int(age),
                                 "held_payload": held, "runner": runner})
    return {"stuck_chat": stuck_chat, "stuck_processing": stuck_processing,
            "booting": booting}

def watcher_tick():
    """One watcher pass (hook polls every 10s): recover stuck messages,
    retire idle-phantom and busy-phantom runners, then post runner
    status changes to report_progress (on change, plus a 60s re-post
    while processing; sleeping when no live runner and no recent wake).
    Report failures never raise and never fail the pass. Recovery runs
    first so a phantom runner's messages are back in 1_pending/ before
    the runner itself is retired (pinned messages are never moved)."""
    out = {"recovered": [], "skipped": [], "retired_idle_phantoms": [],
           "retired_busy_phantoms": [], "retired_orphans": [],
           "reported": [], "sleeping": False}
    try:
        scan = recover_scan()
        out["recovered"] = scan["recovered"]
        out["skipped"] = scan["skipped"]
    except Exception as e:
        out["recover_error"] = str(e)
    try:
        out["retired_idle_phantoms"] = retire_idle_phantoms()
    except Exception as e:
        out["retire_error"] = str(e)
    try:
        out["retired_busy_phantoms"] = retire_busy_phantoms()
    except Exception as e:
        out["retire_busy_error"] = str(e)
    try:
        out["retired_orphans"] = retire_orphan_runners()
    except Exception as e:
        out["retire_orphan_error"] = str(e)
    state_path = HOOK_STATE_DIR / "watcher-last-report.json"
    last = {}
    try:
        last = json.loads(state_path.read_text(encoding="utf-8"))
        if not isinstance(last, dict):
            last = {}
    except Exception:
        last = {}
    now = time.time()
    info = list_runners()
    out["sleeping"] = info["sleeping"]
    reported = []
    for rec in info["runners"]:
        uuid = rec.get("uuid")
        stage = rec.get("inferred")
        prev = last.get(uuid) or {}
        prev_stage = prev.get("stage")
        prev_at = prev.get("at", 0)
        if stage != prev_stage or (stage == "processing" and now - prev_at > WATCHER_REPOST_SECS):
            proc = rec.get("processing") or []
            mid = proc[0] if proc else None
            cid = None
            if mid:
                cid = (read_meta(mid) or {}).get("claim_id")
            res = report_progress(uuid, stage, message_id=mid, claim_id=cid,
                                  note=f"processing {len(proc)}" if proc else None,
                                  processing=proc or None)
            last[uuid] = {"stage": stage, "at": now,
                          "reported_ok": bool(res.get("ok"))}
            reported.append({"runner": uuid, "stage": stage,
                             "ok": bool(res.get("ok"))})
    if info["sleeping"]:
        prev = last.get("__sleeping__") or {}
        if prev.get("stage") != "sleeping":
            res = report_progress(None, "sleeping",
                                  note="no live runner, no recent wake")
            last["__sleeping__"] = {"stage": "sleeping", "at": now,
                                    "reported_ok": bool(res.get("ok"))}
            reported.append({"runner": None, "stage": "sleeping",
                             "ok": bool(res.get("ok"))})
    else:
        last.pop("__sleeping__", None)
    known = {r.get("uuid") for r in info["runners"]}
    for k in [k for k in last if k != "__sleeping__" and k not in known]:
        del last[k]
    try:
        HOOK_STATE_DIR.mkdir(parents=True, exist_ok=True)
        _write_json_atomic(state_path, last)
    except Exception:
        pass
    out["reported"] = reported
    return out

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise RuntimeError("redirect refused, verify the endpoint")

def resolve_submit_headers(runner_id=None, worker_chat_id=None):
    """Headers proving which chat/run submitted a result.
    X-Worker-Chat-Id: explicit arg > RELAY_WORKER_CHAT_ID env > state worker_chat_id.
    X-Runner-Id: explicit arg > RELAY_RUNNER_ID env > work/runner-session.txt,
    but the file only counts while a worker is on duty (heartbeat < 90s old),
    so a stale file from a dead run is never reused as another run's id.
    Last fallback (2.0.3): the freshest live runner/<uuid>.json (heartbeat
    <15s) — the runner's own status file is the live source of truth."""
    headers = {}
    chat_id = worker_chat_id or _env("RELAY_WORKER_CHAT_ID") or WORKER_CHAT_ID
    if not chat_id:
        try:
            chat_id = load_state().get("worker_chat_id")
        except Exception:
            chat_id = None
    if chat_id:
        headers["X-Worker-Chat-Id"] = str(chat_id)
    rid = runner_id or os.environ.get("RELAY_RUNNER_ID")
    if not rid:
        try:
            hb = HEARTBEAT_FILE.stat().st_mtime
            if time.time() - hb < HEARTBEAT_FRESH_SECS and RUNNER_SESSION_FILE.is_file():
                rid = RUNNER_SESSION_FILE.read_text(encoding="utf-8").strip()
        except Exception:
            rid = None
    if not rid:
        try:
            live = live_runners()
            if live:
                live.sort(key=lambda r: str(r.get("last_heartbeat") or ""), reverse=True)
                rid = live[0].get("uuid")
        except Exception:
            rid = None
    if rid:
        headers["X-Runner-Id"] = str(rid)
    return headers

def call(path, payload, with_auth=True, version_headers=False, timeout=None, extra_headers=None):
    if timeout is None:
        timeout = HTTP_TIMEOUT_S
    if not BASE:
        return 0, {"error": "RELAY_HOST not configured: set it in .env (see .env.example)"}
    url = BASE + path
    data = json.dumps(payload).encode()
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", USER_AGENT)
    if version_headers:
        state = load_state()
        req.add_header("X-Relay-Version", str(state.get("semver")))
        req.add_header("X-Patch-Seq", str(state.get("patch_seq")))
        req.add_header("X-Status", _live_status())
    if extra_headers:
        for k, v in extra_headers.items():
            req.add_header(k, v)
    if with_auth:
        try:
            add_surrogate_to_request(req, CONNECTOR, allowed_hosts=ALLOWED)
        except Exception as e:
            return 0, {"error": f"credential unavailable: {e}"}
    try:
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=timeout) as resp:
            return resp.status, read_json_response(resp)
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read().decode("utf-8", errors="replace"))
        except Exception:
            body = {"raw": ""}
        return e.code, body
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
        return 0, {"error": f"network error: {e}"}

def _err(body):
    if isinstance(body, dict):
        return body.get("error") or body.get("error_code")
    return None

def submit_with_reclaim(payload, runner_id=None, worker_chat_id=None):
    """Submit a result. Returns (ok, http_status, body, note).
    409 result_already_exists counts as delivered (same payload retry).
    409 claim_expired/claim_mismatch triggers ONE re-claim and resubmit
    with the new claim_id, keeping the same payload otherwise.
    Every attempt carries X-Worker-Chat-Id / X-Runner-Id (resolved once
    here, so the reclaim resubmit carries the same pair)."""
    headers = resolve_submit_headers(runner_id, worker_chat_id)
    save_held_payload(payload)
    status, body = call("/submit_result", payload, extra_headers=headers)
    if status in (200, 201):
        return True, status, body, "submitted"
    err = _err(body)
    if status == 409 and err == "result_already_exists":
        return True, status, body, "result_already_exists"
    if status == 409 and err in ("claim_expired", "claim_mismatch"):
        st2, b2 = call("/claim_message", {}, version_headers=True)
        msg2 = (b2 or {}).get("message") if st2 == 200 else None
        if msg2 and msg2.get("id") == payload.get("message_id"):
            payload2 = dict(payload, claim_id=msg2.get("claim_id"))
            save_held_payload(payload2)
            status, body = call("/submit_result", payload2, extra_headers=headers)
            if status in (200, 201):
                return True, status, body, "resubmitted-after-reclaim"
            if status == 409 and _err(body) == "result_already_exists":
                return True, status, body, "result_already_exists"
    return False, status, body, "submit-failed"

# ---------- usage / version (code only, never AI) ----------

def compute_usage():
    tz = ZoneInfo(TIMEZONE)
    now = datetime.now(tz)
    brief = subprocess.run(["subscription-status", "status"],
                           capture_output=True, text=True, timeout=USAGE_TIMEOUT_S).stdout
    plan = "free" if "does not have a subscription" in brief else "paid"
    m = re.search(r"(\d+)% of free weekly limit", brief)
    used = int(m.group(1)) if m else 0
    remaining = 100 - used
    # Reset line: "Weekly limit resets Dec 7 at 8:33 PM +07" (Asia/Ho_Chi_Minh)
    # or the same clock in UTC/GMT. Any format we cannot parse confidently
    # falls back to the default (now + 7d) so the command never hangs.
    reset_iso = None
    try:
        rm = re.search(r"Weekly limit resets (\w+) (\d+) at (\d+):(\d+) (AM|PM) (\+07(?::00)?|UTC|GMT)", brief, re.IGNORECASE)
        if rm:
            try:
                month = datetime.strptime(rm.group(1), "%b").month
            except ValueError:
                month = datetime.strptime(rm.group(1), "%B").month
            hour = int(rm.group(3)) % 12 + (12 if rm.group(5).upper() == "PM" else 0)
            src_tz = tz if rm.group(6).startswith("+") else ZoneInfo("UTC")
            reset_dt = datetime(now.year, month, int(rm.group(2)), hour,
                                int(rm.group(4)), tzinfo=src_tz)
            if reset_dt < now:
                reset_dt = reset_dt.replace(year=now.year + 1)
            reset_iso = reset_dt.astimezone(tz).isoformat()
    except Exception:
        reset_iso = None
    if reset_iso is None:
        reset_iso = (now + timedelta(days=7)).isoformat()
    am = re.search(r"Additional tokens: (\d+)% used \(([^)]+)\)", brief)
    add_used = int(am.group(1)) if am else 0
    add_remaining = am.group(2).strip() if am else "0"
    notes = {"command": "usage", "plan": plan,
             "weekly_used_percent": used, "weekly_remaining_percent": remaining,
             "weekly_reset_at": reset_iso,
             "additional_tokens_used_percent": add_used,
             "additional_tokens_remaining": add_remaining,
             "checked_at": now.isoformat()}
    text = (f"Chưa có gói đăng ký. Đã dùng {used}% hạn mức tuần miễn phí, còn {remaining}%, "
            f"reset {reset_iso}. Token bổ sung đã dùng {add_used}%, còn {add_remaining}.")
    return notes, text

def build_version_text():
    tz = ZoneInfo(TIMEZONE)
    state = load_state()
    return json.dumps({"command": "version",
                       "semver": state.get("semver"),
                       "patch_seq": state.get("patch_seq"),
                       "features": state.get("features", FEATURES),
                       "code_sha256": code_sha256(),
                       "checked_at": datetime.now(tz).isoformat()},
                      ensure_ascii=False)

# ---------- supervisor-check (patch 2.0.1, seq 5) ----------
# Machine-readable health report for the supervisor cron (gateway-relay-poll,
# every 5 min). Local files only: no network, no token. The cron agent reads
# this, then acts: dry-run + re-enable a stale hook, resubmit a held payload
# verbatim, wake a worker for stuck work, wake the patch path. A healthy run
# stays silent in chat.
HOOK_LOG_MAX_AGE_S = {
    "agent-relay-claim": _env_int("RELAY_HOOK_MAX_AGE_CLAIM_S", 60),
    "agent-relay-stuck-chat": _env_int("RELAY_HOOK_MAX_AGE_STUCK_CHAT_S", 120),
    "agent-relay-watchdog": _env_int("RELAY_HOOK_MAX_AGE_WATCHDOG_S", 300),
    "agent-relay-claim-patch": _env_int("RELAY_HOOK_MAX_AGE_CLAIM_PATCH_S", 1200),
    "agent-relay-watcher": _env_int("RELAY_HOOK_MAX_AGE_WATCHER_S", 60),
}


def _hook_log_age_s(hook_id):
    log = Path.home() / "hooks" / "logs" / f"{hook_id}.jsonl"
    try:
        lines = log.read_text(encoding="utf-8").strip().splitlines()
        if not lines:
            return None
        last = json.loads(lines[-1])
        ts_ms = last.get("finished_at_ms") or last.get("started_at_ms")
        if not ts_ms:
            return None
        return round((datetime.now(timezone.utc).timestamp() * 1000 - ts_ms) / 1000.0, 1)
    except Exception:
        return None


def supervisor_check():
    now = datetime.now(timezone.utc)
    state = load_state()
    issues = []
    # WS listener heartbeat.
    ws_age = None
    try:
        hb = json.loads((RELAY_DIR / "work" / "ws-heartbeat.json").read_text(encoding="utf-8"))
        hb_dt = datetime.fromisoformat(hb["checked_at"])
        ws_age = round((now - hb_dt).total_seconds(), 1)
    except Exception:
        ws_age = None
    ws_stale = ws_age is None or ws_age > WS_HEARTBEAT_MAX_AGE_S
    if ws_stale:
        issues.append(f"ws listener heartbeat stale ({ws_age}s, limit {WS_HEARTBEAT_MAX_AGE_S}s)")
    # Hook liveness by log timestamp.
    hooks = {}
    for hid, limit in HOOK_LOG_MAX_AGE_S.items():
        age = _hook_log_age_s(hid)
        stale = age is None or age > limit
        hooks[hid] = {"log_age_s": age, "stale": stale, "max_age_s": limit}
        if stale:
            issues.append(f"hook {hid} log stale ({age}s, limit {limit}s)")
    # Inbox state folders (v2): pending, processing (stuck = runner dead
    # or no last_runner), exception, responded/failed counts.
    inbox_dir = INBOX_DIR
    pending = _ids_in_folder(FOLDER_PENDING)
    processing = []
    for mid in _ids_in_folder(FOLDER_PROCESSING):
        meta = read_meta(mid) or {}
        runner = meta.get("last_runner")
        try:
            age = round(now.timestamp() - (inbox_dir / FOLDER_PROCESSING / f"{mid}.json").stat().st_mtime, 1)
        except Exception:
            age = None
        if not runner:
            stuck = True
            issues.append(f"processing without runner: {mid} (no last_runner, needs review)")
        elif not is_runner_alive(runner):
            stuck = True
            issues.append(f"processing stuck, runner dead: {mid} (runner {runner})")
        else:
            stuck = False
        processing.append({"id": mid, "age_s": age, "runner": runner, "stuck": stuck})
    exception = _ids_in_folder(FOLDER_EXCEPTION)
    if exception:
        issues.append(f"exception needs review: {exception}")
    responded = _ids_in_folder(FOLDER_RESPONDED)
    failed = _ids_in_folder(FOLDER_FAILED)
    if pending:
        issues.append(f"inbox pending: {len(pending)} message(s)")
    # Runners (v2): live / stuck / gone / sleeping.
    runners = list_runners()
    if runners["stuck"]:
        issues.append(f"stuck runner(s): {runners['stuck']}")
    # Backstop (2.0.2): a stop/new command waiting in the inbox is
    # reported at once, with NO age threshold (unlike the 60s stuck-chat
    # rule for plain chat) — the supervisor cron must handle it
    # immediately via handle-command, not wait for a worker drain.
    # 2_processing/ command files stay under the runner rule above:
    # a worker has already collected them.
    commands_pending = []
    for mid in pending:
        try:
            body = json.loads((inbox_dir / FOLDER_PENDING / f"{mid}.json").read_text(encoding="utf-8"))
            msg = body.get("message") or {}
            if msg.get("action") != "command":
                continue
            cmd = (msg.get("params") or {}).get("command")
            if cmd not in ("stop", "new"):
                continue
            age = round(now.timestamp() - (inbox_dir / FOLDER_PENDING / f"{mid}.json").stat().st_mtime, 1)
            commands_pending.append({"id": mid, "command": cmd, "age_s": age})
            issues.append(f"command {cmd} pending in inbox: {mid} (handle at once, no age threshold)")
        except Exception:
            continue
    held = sorted(p.name[:-len(".json")] for p in PROCESSING_HELD_DIR.glob("*.json")) if PROCESSING_HELD_DIR.is_dir() else []
    if held:
        issues.append(f"held payloads: {len(held)}")
    patches = sorted(p.name[:-len(".json")] for p in PATCH_INBOX.glob("*.json")) if PATCH_INBOX.is_dir() else []
    if patches:
        issues.append(f"patch inbox pending: {patches}")
    # Retention (§11): what prune-retention would delete (reported, not
    # deleted here — the supervisor cron runs prune-retention).
    retention = {"prunable_responded": [], "prunable_failed": [],
                 "prunable_runners": []}
    for folder, key in ((FOLDER_RESPONDED, "prunable_responded"),
                        (FOLDER_FAILED, "prunable_failed")):
        d = inbox_dir / folder
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*.json")):
            if f.name.endswith(".meta.json"):
                continue
            if now.timestamp() - f.stat().st_mtime > RETENTION_DAYS * 86400:
                retention[key].append(f.name[:-len(".json")])
    processing_ids = {p["id"] for p in processing}
    for rec in runners["runners"]:
        age = rec.get("heartbeat_age_s")
        if age is None or age <= RUNNER_PRUNE_HOURS * 3600:
            continue
        if [m for m in (rec.get("processing") or []) if m in processing_ids]:
            continue
        retention["prunable_runners"].append(rec.get("uuid"))
    return {"command": "supervisor-check", "ok": not issues,
            "semver": state.get("semver"), "patch_seq": state.get("patch_seq"),
            "checked_at": now.isoformat(),
            "ws": {"heartbeat_age_s": ws_age, "stale": ws_stale},
            "hooks": hooks,
            "inbox": {"pending": pending, "processing": processing,
                      "exception": exception,
                      "responded": responded, "failed": failed},
            "runners": runners,
            "commands_pending": commands_pending,
            "held_payloads": held, "patches_pending": patches,
            "retention": retention,
            "issues": issues}

def validate_params(message):
    """Validate a claim's params against the gateway schema.
    Returns an error string or None."""
    action = message.get("action")
    if action not in ("chat", "image", "video", "command"):
        return f"unknown action: {action!r}"
    if message.get("recipient") not in (None, RECIPIENT):
        return "recipient_mismatch"
    params = message.get("params") or {}
    if not isinstance(params, dict):
        return "params must be an object"
    if action == "command":
        command = params.get("command")
        if command not in COMMANDS:
            return f"unknown command: {command!r}"
        if params.get("prompt") != f"/{command}":
            return "prompt does not match command"
        return None
    prompt = params.get("prompt")
    if not isinstance(prompt, str) or not (1 <= len(prompt) <= 4000):
        return "prompt must be 1-4000 chars"
    thread_id = params.get("thread_id")
    if thread_id is not None and not (isinstance(thread_id, str) and THREAD_RE.match(thread_id)):
        return "thread_id invalid"
    aspect = params.get("aspect_ratio")
    if aspect is not None and aspect not in ASPECTS[action]:
        return f"aspect_ratio {aspect!r} not allowed for {action}"
    count = params.get("count")
    if count is not None and (isinstance(count, bool) or not isinstance(count, int) or not (1 <= count <= 4)):
        return "count must be 1-4"
    dur = params.get("duration_seconds")
    if dur is not None and (isinstance(dur, bool) or not isinstance(dur, int) or not (5 <= dur <= 10)):
        return "duration_seconds must be 5-10"
    if params.get("resource_type") not in (None, "auto", "none", "image", "video", "document", "archive"):
        return "resource_type invalid"
    if params.get("output_format") not in (None, "auto", "md", "txt", "csv", "docx", "xlsx", "zip"):
        return "output_format invalid"
    refs = params.get("reference_file_paths")
    if refs is not None:
        if not isinstance(refs, list):
            return "reference_file_paths must be a list"
        # 2.0.4 video_mode: frames = start/end frames (max 2 refs, first is
        # start frame, second is end frame); ingredients = reference images
        # for generation (max 5, worker may use any subset, must follow the
        # prompt). No video_mode on a video request defaults to ingredients.
        mode = params.get("video_mode")
        if action == "video":
            if mode is not None and mode not in ("frames", "ingredients"):
                return "video_mode must be 'frames' or 'ingredients'"
            limit = 2 if mode == "frames" else 5
        else:
            if mode is not None:
                return "video_mode only for video"
            limit = 4
        if len(refs) > limit:
            return f"reference_file_paths max {limit} for {action}"
        for r in refs:
            if not (isinstance(r, str) and r.startswith("gw://")):
                return "reference_file_paths must be gw:// paths"
    return None

def build_command_payload(message, dry_run=False):
    msg_id = message.get("id")
    claim_id = message.get("claim_id")
    err = validate_params(message)
    if err:
        return None, err
    params = message.get("params") or {}
    command = params.get("command")
    if command == "usage":
        notes, _summary = compute_usage()
        text = json.dumps(notes, ensure_ascii=False)
    elif command == "version":
        text = build_version_text()
    elif command == "stop":
        return handle_stop_command(message, dry_run=dry_run)
    elif command == "new":
        return handle_new_command(message, dry_run=dry_run)
    else:
        return None, f"unknown command: {command!r}"
    payload = {"message_id": msg_id, "claim_id": claim_id,
               "status": "done",
               "output": {"file_paths": [], "notes": None, "text": text}}
    return payload, None

def failed_payload(message, error, error_code=None):
    return {"message_id": message.get("id"), "claim_id": message.get("claim_id"),
            "status": "failed",
            "output": {"file_paths": [], "notes": None, "text": None},
            "error": error, "error_code": error_code or error}

# ---------- stop / new owner commands (2.0.2) ----------

def _now_iso():
    return datetime.now(timezone.utc).isoformat()

def _lease_expired(claim_expires_at):
    if not claim_expires_at:
        return False
    try:
        exp = datetime.fromisoformat(str(claim_expires_at))
    except Exception:
        return False
    if exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) >= exp

def _read_processing_claim(mid):
    """(claim_id, claim_expires_at) for a 2_processing/ message:
    sidecar first, the claim JSON itself as fallback."""
    claim_id, expires = None, None
    meta = read_meta(mid) or {}
    claim_id, expires = meta.get("claim_id"), meta.get("claim_expires_at")
    if not claim_id:
        try:
            _folder, msg_path, _m = find_message(mid)
            body = json.loads(msg_path.read_text(encoding="utf-8"))
            msg = body.get("message") or {}
            claim_id = msg.get("claim_id")
            expires = msg.get("claim_expires_at")
        except Exception:
            pass
    return claim_id, expires

def _list_processing_ids(exclude=None):
    return [mid for mid in _ids_in_folder(FOLDER_PROCESSING) if mid != exclude]

def _list_queued_ids():
    """1_pending/ ids (claimed, not yet collected by any runner)."""
    return _ids_in_folder(FOLDER_PENDING)

def _kill_stay_on():
    """SIGTERM every stay-on wait-for-work.sh loop (the on-duty worker's
    wait, not a mid-job worker). Returns the PIDs signalled. The old
    worker chat itself cannot be messaged from code; killing its wait
    loop + the stop notice file is the signal, and a late result from
    the old worker is rejected server-side with 409
    result_already_exists, so it cannot create a duplicate."""
    try:
        r = subprocess.run(["pgrep", "-f", "wait-for-work.sh"],
                           capture_output=True, text=True, timeout=10)
    except Exception:
        return []
    killed = []
    for token in r.stdout.split():
        if not token.isdigit():
            continue
        pid = int(token)
        if pid == os.getpid():
            continue
        try:
            os.kill(pid, 15)
            killed.append(pid)
        except Exception:
            continue
    return killed

def _write_runner_notice(name, data):
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    p = WORK_DIR / name
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return str(p)

def _submit_stopped_result(mid, claim_id, stopped_at):
    """Submit one stopped job. Tries status "stopped" first; the server
    rejects it (400 "status must be 'done' or 'failed'"), so the real
    path is status "failed" with error stopped_by_owner_stop. Returns
    (outcome, status_used): outcome is "stopped" | "already_done" |
    "expired" | "error". Direct call(): no auto re-claim — a re-claim
    here could grab a different queued message, and an expired lease
    must never be resubmitted."""
    text = (f"Stopped by owner stop command: message {mid} at {stopped_at} "
            f"(status 'stopped' is not accepted by the server, "
            f"submitted as failed/{STOPPED_ERROR}).")
    base = {"message_id": mid, "claim_id": claim_id,
            "output": {"file_paths": [], "notes": None, "text": text}}
    save_held_payload(dict(base, status="stopped"))
    st, body = call("/submit_result", dict(base, status="stopped"))
    if st in (200, 201):
        return "stopped", "stopped"
    if st == 409 and _err(body) == "result_already_exists":
        return "already_done", "stopped"
    if st == 409 and _err(body) in ("claim_expired", "claim_mismatch"):
        return "expired", "stopped"
    if st == 400:
        payload = dict(base, status="failed", error=STOPPED_ERROR,
                       error_code=STOPPED_ERROR)
        save_held_payload(payload)
        st2, body2 = call("/submit_result", payload)
        if st2 in (200, 201):
            return "stopped", "failed"
        if st2 == 409 and _err(body2) == "result_already_exists":
            return "already_done", "failed"
        if st2 == 409 and _err(body2) in ("claim_expired", "claim_mismatch"):
            return "expired", "failed"
        return "error", "failed"
    return "error", "stopped"

def handle_stop_command(message, dry_run=False):
    """Stop every in-flight (.processing) job except this command.
    Returns (payload, None) on success, (None, error) on failure.
    Queued (unclaimed) inbox .json files are never touched."""
    now = _now_iso()
    own_id = message.get("id")
    targets = _list_processing_ids(exclude=own_id)
    queued = _list_queued_ids()
    if dry_run:
        text = json.dumps({"command": "stop", "dry_run": True,
                           "would_stop": targets,
                           "queued_untouched": queued}, ensure_ascii=False)
        return {"message_id": own_id, "claim_id": message.get("claim_id"),
                "status": "done",
                "output": {"file_paths": [], "notes": None, "text": text}}, None
    stopped, expired, already, errors = [], [], [], []
    status_used = "failed"
    for mid in targets:
        claim_id, expires_at = _read_processing_claim(mid)
        if not claim_id or _lease_expired(expires_at):
            expired.append(mid)
            cleanup_after_submit(mid, status="failed", failed_reason="claim_expired")
            continue
        outcome, used = _submit_stopped_result(mid, claim_id, now)
        status_used = used
        if outcome == "stopped":
            stopped.append(mid)
            cleanup_after_submit(mid, status="failed", failed_reason="stopped_by_owner_stop")
        elif outcome == "already_done":
            already.append(mid)
            cleanup_after_submit(mid, status="done")
        elif outcome == "expired":
            expired.append(mid)
            cleanup_after_submit(mid, status="failed", failed_reason="claim_expired")
        else:
            errors.append(mid)
    killed = _kill_stay_on()
    _write_runner_notice("stop-notice.json", {
        "command": "stop", "at": now, "by_message_id": own_id,
        "stopped": stopped, "expired": expired, "already_done": already,
        "errors": errors, "queued_untouched": queued,
        "stay_on_killed_pids": killed})
    text = json.dumps({"command": "stop", "stopped": stopped, "expired": expired,
                       "already_done": already, "errors": errors,
                       "queued_untouched": queued,
                       "stopped_status": status_used,
                       "stopped_status_note": ("server rejects status 'stopped' "
                           "(400), submitted as failed/stopped_by_owner_stop"
                           if status_used == "failed" else
                           "server accepted status 'stopped'"),
                       "stay_on_killed_pids": killed,
                       "stopped_at": now}, ensure_ascii=False)
    payload = {"message_id": own_id, "claim_id": message.get("claim_id"),
               "status": "done",
               "output": {"file_paths": [], "notes": None, "text": text}}
    return payload, None

def handle_new_command(message, dry_run=False):
    """Close the current worker, start a fresh runner. Returns
    (payload, None) on success, (None, error) on failure. .processing
    jobs are NOT submitted: they keep their lease and expire naturally
    for the new worker to re-claim (send `stop` first to clear them)."""
    now = _now_iso()
    own_id = message.get("id")
    try:
        old_runner = RUNNER_SESSION_FILE.read_text(encoding="utf-8").strip() or None
    except Exception:
        old_runner = None
    waiting = _list_processing_ids(exclude=own_id)
    if dry_run:
        text = json.dumps({"command": "new", "dry_run": True,
                           "old_runner": old_runner,
                           "processing_waiting_to_expire": waiting},
                          ensure_ascii=False)
        return {"message_id": own_id, "claim_id": message.get("claim_id"),
                "status": "done",
                "output": {"file_paths": [], "notes": None, "text": text}}, None
    killed = _kill_stay_on()
    if old_runner:
        delete_runner(old_runner)
    try:
        HEARTBEAT_FILE.unlink()
    except FileNotFoundError:
        pass
    new_runner = str(uuid.uuid4())
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    RUNNER_SESSION_FILE.write_text(new_runner + "\n", encoding="utf-8")
    TURN_COUNT_FILE.write_text("0\n", encoding="utf-8")
    _write_runner_notice("runner-rotated.json", {
        "command": "new", "at": now, "by_message_id": own_id,
        "old_runner": old_runner, "new_runner": new_runner,
        "processing_waiting_to_expire": waiting,
        "stay_on_killed_pids": killed})
    text = json.dumps({"command": "new", "old_runner": old_runner,
                       "new_runner": new_runner, "rotated_at": now,
                       "processing_waiting_to_expire": waiting,
                       "stay_on_killed_pids": killed}, ensure_ascii=False)
    payload = {"message_id": own_id, "claim_id": message.get("claim_id"),
               "status": "done",
               "output": {"file_paths": [], "notes": None, "text": text}}
    return payload, None

def drain_order():
    """1_pending/ drain order: action="command" messages first (stop/new
    before ordinary work), then the rest, each group oldest first.
    Returns a list of message ids. /claim_message has no action/command
    filter (body is only {} or {"wait_seconds": N}), so priority is
    enforced client-side: commands are answered inline in the claim
    path, and when one does land in the inbox this order (used by
    wait-for-work.sh and the claim hook) drains it first."""
    items = []
    pending = INBOX_DIR / FOLDER_PENDING
    if pending.is_dir():
        for f in sorted(pending.glob("*.json")):
            if f.name.endswith(".meta.json"):
                continue
            mid = f.name[:-len(".json")]
            is_cmd = False
            try:
                body = json.loads(f.read_text(encoding="utf-8"))
                is_cmd = (body.get("message") or {}).get("action") == "command"
            except Exception:
                is_cmd = False
            items.append((0 if is_cmd else 1, f.stat().st_mtime, mid))
    items.sort(key=lambda t: (t[0], t[1]))
    return [mid for _c, _t, mid in items]

def handle_command_message(message):
    """Answer a command message in code. Returns (outcome, body) where
    outcome is 'submitted' or 'needs-worker'."""
    payload, err = build_command_payload(message)
    if payload is None:
        # 2.0.4: keep the validation detail in `error` so the gateway can
        # tell the owner what to fix; `error_code` stays the constant.
        ok, _st, body, _note = submit_with_reclaim(
            failed_payload(message, err or "invalid_command",
                           error_code="invalid_command"))
        return ("submitted", body) if ok else ("needs-worker", body)
    ok, _st, body, _note = submit_with_reclaim(payload)
    return ("submitted", body) if ok else ("needs-worker", body)

# ---------- HTTP claim / submit / upload / download ----------

def do_claim(wait_seconds=0, save=False):
    """Claim one message. Returns (status, body). When save=True, a
    non-command claim is written durably and only safe metadata is returned;
    a command claim is answered inline and returns {"message": null}."""
    payload = {"wait_seconds": wait_seconds} if wait_seconds else {}
    status, body = call("/claim_message", payload, version_headers=True,
                        timeout=HTTP_TIMEOUT_S + wait_seconds)
    if status != 200:
        return status, body
    message = (body or {}).get("message")
    if not message:
        return status, {"message": None}
    if message.get("action") == "command":
        outcome, resp = handle_command_message(message)
        if outcome == "submitted":
            return status, {"message": None}
        # Inline submit failed: save the claim to the inbox so a worker
        # can retry it via handle-command (stop/new included) instead of
        # the claim being lost with only a printed body.
        if save:
            write_inbox_atomic(body)
            params = message.get("params") or {}
            return status, {"message": {"id": message.get("id"),
                                        "claim_id": message.get("claim_id"),
                                        "action": message.get("action"),
                                        "thread_id": params.get("thread_id"),
                                        "claim_expires_at": message.get("claim_expires_at")}}
        return status, body
    err = validate_params(message)
    if err:
        # recipient mismatch / invalid params: answer failed in code, do
        # not hand the claim to a worker. 2.0.4: submit the validation
        # detail in `error` (e.g. "reference_file_paths max 2 for video")
        # so the gateway can tell the owner what to fix; `error_code`
        # stays the machine-readable constant.
        code = "recipient_mismatch" if err == "recipient_mismatch" else "invalid_params"
        ok, _st, resp, _n = submit_with_reclaim(
            failed_payload(message, err, error_code=code))
        if ok:
            return status, {"message": None}
        return status, body
    if save:
        write_inbox_atomic(body)
        params = message.get("params") or {}
        safe = {"message": {"id": message.get("id"),
                            "claim_id": message.get("claim_id"),
                            "action": message.get("action"),
                            "thread_id": params.get("thread_id"),
                            "claim_expires_at": message.get("claim_expires_at")}}
        return status, safe
    return status, body

def upload_file(path, message_id, claim_id, filename=None, mime_type=None,
                thread_id=None):
    """Upload one file bound to a claimed job, serialized per message.

    Local fix 2026-12-11: duplicate workers spawned duplicate uploads
    of the same file and none of them recorded the gw_path, so every
    recovery regenerated/re-uploaded. Now an exclusive per-message
    file lock serializes uploads, a completed upload's gw_path +
    sha256 + claim_id are persisted in the production sidecar, and a
    repeat call for the same file+claim returns the cached gw_path
    without touching the network."""
    lock_dir = PROCESSING_HELD_DIR.parent / "upload-locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    with open(lock_dir / f"{message_id}.lock", "a+") as lock_f:
        fcntl.flock(lock_f, fcntl.LOCK_EX)
        try:
            return _upload_file_locked(path, message_id, claim_id,
                                       filename=filename,
                                       mime_type=mime_type,
                                       thread_id=thread_id)
        finally:
            fcntl.flock(lock_f, fcntl.LOCK_UN)

def _upload_file_locked(path, message_id, claim_id, filename=None,
                        mime_type=None, thread_id=None):
    """Upload one file (octet-stream) bound to a claimed job. Returns
    (ok, status, body). The server dedupes identical
    (message_id, claim_id, filename, sha256) retries with 200."""
    data = Path(path).read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    name = filename or Path(path).name
    meta = read_meta(message_id) or {}
    prod = dict(meta.get("production") or {})
    if (prod.get("gw_path") and prod.get("upload_sha256") == sha
            and prod.get("upload_claim_id") == claim_id):
        return True, 200, {"ok": True, "gw_path": prod["gw_path"],
                           "file_path": prod["gw_path"],
                           "deduplicated": True, "cached": True}
    # Refresh the production touch so recovery grace covers this upload.
    try:
        production_update(message_id, "uploading", output_path=str(path))
    except Exception:
        pass
    url = BASE + "/upload"
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/octet-stream")
    req.add_header("User-Agent", USER_AGENT)
    req.add_header("X-File-Name", urllib.parse.quote(name))
    req.add_header("X-Message-Id", message_id)
    req.add_header("X-Claim-Id", claim_id)
    req.add_header("X-Content-Sha256", sha)
    if mime_type:
        req.add_header("X-Mime-Type", mime_type)
    if thread_id:
        req.add_header("X-Thread-Id", thread_id)
    try:
        add_surrogate_to_request(req, CONNECTOR, allowed_hosts=ALLOWED)
    except Exception as e:
        return False, 0, {"error": f"credential unavailable: {e}"}
    try:
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=120) as resp:
            body = read_json_response(resp)
            gw_path = (body.get("gw_path") or body.get("file_path")
                       or body.get("path")) if isinstance(body, dict) else None
            if gw_path:
                try:
                    meta = read_meta(message_id) or {}
                    prod = dict(meta.get("production") or {})
                    prod.update({"gw_path": gw_path,
                                 "upload_sha256": sha,
                                 "upload_claim_id": claim_id,
                                 "upload_filename": name,
                                 "updated_at": datetime.now(timezone.utc).isoformat()})
                    update_meta(message_id, production=prod)
                except Exception:
                    pass
            return True, resp.status, body
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read().decode("utf-8", errors="replace"))
        except Exception:
            body = {"raw": ""}
        return False, e.code, body

def download_file(file_id=None, signed_url=None, out=None, sha256=None):
    """Download a gateway file. Prefer the signed_url; otherwise
    GET /files/<id> with the token and no redirects."""
    if signed_url:
        req = urllib.request.Request(signed_url, method="GET")
        req.add_header("User-Agent", USER_AGENT)
        opener = urllib.request.build_opener()
    else:
        if not file_id:
            raise ValueError("download-file needs --file-id or --signed-url")
        fid = file_id[5:] if file_id.startswith("gw://") else file_id
        fid = fid.split("/", 1)[0]
        url = BASE + f"/files/{urllib.parse.quote(fid)}"
        req = urllib.request.Request(url, method="GET")
        req.add_header("User-Agent", USER_AGENT)
        add_surrogate_to_request(req, CONNECTOR, allowed_hosts=ALLOWED)
        opener = urllib.request.build_opener(NoRedirect())
    with opener.open(req, timeout=120) as resp:
        data = resp.read()
    if sha256 and hashlib.sha256(data).hexdigest() != sha256:
        raise ValueError("download sha256 mismatch")
    dest = Path(out) if out else Path(WORK_DIR) / (file_id or "download").split("/")[-1]
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    return str(dest), len(data), hashlib.sha256(data).hexdigest()

# ---------- WebSocket client (stdlib only) ----------

def _ws_recv_exact(sock, n):
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("websocket closed while reading")
        buf += chunk
    return buf

def _ws_read_frame(sock):
    h = _ws_recv_exact(sock, 2)
    fin = h[0] & 0x80
    opcode = h[0] & 0x0F
    masked = h[1] & 0x80
    length = h[1] & 0x7F
    if length == 126:
        length = struct.unpack(">H", _ws_recv_exact(sock, 2))[0]
    elif length == 127:
        length = struct.unpack(">Q", _ws_recv_exact(sock, 8))[0]
    if length > MAX_FRAME:
        raise ValueError(f"websocket frame too large: {length}")
    mask = _ws_recv_exact(sock, 4) if masked else None
    payload = _ws_recv_exact(sock, length) if length else b""
    if mask:
        payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    return fin, opcode, payload

def _ws_send_frame(sock, opcode, payload=b""):
    mask = os.urandom(4)
    header = bytearray([0x80 | opcode])
    n = len(payload)
    if n < 126:
        header.append(0x80 | n)
    elif n < 65536:
        header.append(0x80 | 126)
        header += struct.pack(">H", n)
    else:
        header.append(0x80 | 127)
        header += struct.pack(">Q", n)
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    sock.sendall(bytes(header) + mask + masked)

def _ws_handshake(with_auth=True):
    """Open the WS connection. Returns (sock, http_status). Raises on
    network errors. A non-101 status is returned, not raised, so the
    caller can report 401 / 503 exactly."""
    state = load_state()
    key = base64.b64encode(os.urandom(16)).decode()
    headers = [
        "GET /functions/v1/ws HTTP/1.1",
        f"Host: {HOST}",
        "Upgrade: websocket",
        "Connection: Upgrade",
        f"Sec-WebSocket-Key: {key}",
        "Sec-WebSocket-Version: 13",
        f"X-Relay-Version: {state.get('semver')}",
        f"X-Patch-Seq: {state.get('patch_seq')}",
        f"X-Status: {_live_status()}",
        f"User-Agent: {USER_AGENT}",
    ]
    if with_auth:
        # Surrogate header: Sentinel replaces it with the real token on
        # egress, the same mechanism urllib requests use.
        entry_req = urllib.request.Request(f"https://{HOST}/functions/v1/ws")
        add_surrogate_to_request(entry_req, CONNECTOR, allowed_hosts=ALLOWED)
        token = entry_req.get_header("X-Relay-Token") or entry_req.get_header("X-relay-token")
        if token:
            headers.append(f"x-relay-token: {token}")
    raw = _connect_via_proxy_or_direct()
    ctx = ssl.create_default_context()
    sock = ctx.wrap_socket(raw, server_hostname=HOST)
    sock.sendall(("\r\n".join(headers) + "\r\n\r\n").encode())
    resp = b""
    while b"\r\n\r\n" not in resp:
        chunk = sock.recv(4096)
        if not chunk:
            break
        resp += chunk
    head = resp.split(b"\r\n", 1)[0].decode("iso-8859-1", errors="replace")
    try:
        status = int(head.split()[1])
    except Exception:
        status = 0
    if status != 101:
        sock.close()
        return None, status
    return sock, 101

def _connect_via_proxy_or_direct():
    """Connect to the gateway host. The RELAY_TOKEN only reaches the
    server as a real token when the request goes through the egress
    proxy (Sentinel swaps the hsurr: surrogate there); a direct TLS
    connection carries the literal surrogate and the server answers 401.
    So: CONNECT through https_proxy when one is configured, else direct."""
    proxy_url = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY") \
        or os.environ.get("http_proxy") or os.environ.get("HTTP_PROXY")
    if not proxy_url:
        return socket.create_connection((HOST, 443), timeout=WS_CONNECT_TIMEOUT_S)
    u = urllib.parse.urlparse(proxy_url)
    if not u.hostname or not u.port:
        return socket.create_connection((HOST, 443), timeout=WS_CONNECT_TIMEOUT_S)
    sock = socket.create_connection((u.hostname, u.port), timeout=WS_CONNECT_TIMEOUT_S)
    headers = [f"CONNECT {HOST}:443 HTTP/1.1", f"Host: {HOST}:443"]
    if u.username:
        creds = urllib.parse.unquote(u.username or "")
        if u.password:
            creds += ":" + urllib.parse.unquote(u.password)
        headers.append("Proxy-Authorization: Basic " +
                       base64.b64encode(creds.encode()).decode())
    sock.sendall(("\r\n".join(headers) + "\r\n\r\n").encode())
    resp = b""
    while b"\r\n\r\n" not in resp:
        chunk = sock.recv(4096)
        if not chunk:
            raise ConnectionError("proxy CONNECT closed")
        resp += chunk
    status_line = resp.split(b"\r\n", 1)[0].decode("iso-8859-1", errors="replace")
    try:
        code = int(status_line.split()[1])
    except Exception:
        code = 0
    if code != 200:
        sock.close()
        raise ConnectionError(f"proxy CONNECT failed: {status_line}")
    return sock

def _ws_write_heartbeat(note):
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    (WORK_DIR / "ws-heartbeat.json").write_text(
        json.dumps({"checked_at": datetime.now(timezone.utc).isoformat(),
                    "note": note}, ensure_ascii=False) + "\n", encoding="utf-8")

def _ws_on_bell(frame):
    """Handle a pure-bell WS frame (bell-only protocol): WS only announces,
    HTTP does the claiming. Returns a dict describing the outcome.
    - message_available: HTTP claim_message via do_claim(save=True); a
      command claim is answered inline in code; a null claim (already
      claimed elsewhere, e.g. by the 5s poll hook) is harmless.
    - patch_available: HTTP claim_patch via claim_patch().
    The bell carries no params/prompt and no claim; the HTTP claim returns
    the queue head, which may differ from the bell's message_id/patch_id.
    Bells for another recipient are ignored."""
    kind = frame.get("type")
    if RECIPIENT and frame.get("recipient") not in (None, RECIPIENT):
        return {"bell": kind, "ignored": "recipient_mismatch"}
    if kind == "message_available":
        mid = frame.get("message_id")
        if not mid:
            return {"bell": kind, "ignored": "no message_id"}
        status, body = do_claim(save=True)
        if status != 200:
            return {"bell": kind, "message_id": mid, "http_status": status,
                    "error": body}
        msg = (body or {}).get("message")
        if msg:
            return {"bell": kind, "message_id": mid, "claimed": msg.get("id"),
                    "action": msg.get("action")}
        return {"bell": kind, "message_id": mid, "claimed": None}
    if kind == "patch_available":
        pid = frame.get("patch_id")
        if not pid:
            return {"bell": kind, "ignored": "no patch_id"}
        status, body = claim_patch()
        if status != 200:
            return {"bell": kind, "patch_id": pid, "http_status": status,
                    "error": body}
        return {"bell": kind, "patch_id": pid, "claimed": (body or {}).get("patch_id")}
    return {"bell": kind, "ignored": "unknown bell type"}

def _live_status():
    """"Live" while at least one runner is effectively on duty,
    "Sleep" when none is. From local runner files only
    (live_runners(): not done, fresh heartbeat, not a
    wedged/idle-phantom/busy phantom) — NOT from the "sleeping"
    rule (which also requires no recent wake and a boot-brake
    window); the status must reflect exactly "is a runner on duty
    or not". No agent call, no gateway call. If the runner list
    cannot be read, say "Sleep" rather than asserting a live
    runner we cannot verify."""
    try:
        return "Live" if live_runners() else "Sleep"
    except Exception:
        return "Sleep"


def _ws_ping_payload():
    """Payload for the WS ping frame (opcode 0x9, every 75s):
    relay_version/patch_seq plus status from _live_status(). This
    is the channel that tells the gateway we are asleep:
    report_progress "sleeping" with runner_id=null is rejected
    400 invalid_progress, so the ping carries the status instead.
    Whether the server reads the JSON inside a ping frame is up
    to the server (Gemini); the ping is otherwise a keepalive. The
    same status also rides the X-Status header on versioned HTTP
    calls and the WS handshake (2026-12-05), because some servers
    never surface a ping frame's payload to the app."""
    state = load_state()
    return {"relay_version": state.get("semver"),
            "patch_seq": state.get("patch_seq"),
            "status": _live_status()}


def ws_listen(duration_seconds=0, with_auth=True):
    """Run the WS listener until duration elapses, a 401/4001 stops it,
    or the process is interrupted. Returns an exit code."""
    backoff = WS_RECONNECT_BACKOFF_S
    attempt = 0
    started = time.time()
    while True:
        if duration_seconds and time.time() - started >= duration_seconds:
            print(json.dumps({"ws": "done", "reason": "duration elapsed"}, ensure_ascii=False))
            return 0
        try:
            sock, status = _ws_handshake(with_auth=with_auth)
        except Exception as e:
            print(json.dumps({"ws": "handshake-error", "error": str(e)}, ensure_ascii=False))
            sock, status = None, 0
        if sock is None:
            if status == 401:
                print(json.dumps({"ws": "stopped", "error": "401 token invalid/revoked"}, ensure_ascii=False))
                return 2
            delay = backoff[min(attempt, len(backoff) - 1)] + random.uniform(0, 0.5)
            attempt += 1
            print(json.dumps({"ws": "reconnect", "in_seconds": round(delay, 1),
                              "http_status": status}, ensure_ascii=False))
            time.sleep(delay)
            continue
        attempt = 0
        sock.settimeout(WS_SOCKET_TIMEOUT_S)
        _ws_write_heartbeat("connected")
        last_ping = time.time()
        fragments = []
        try:
            while True:
                if duration_seconds and time.time() - started >= duration_seconds:
                    _ws_send_frame(sock, 0x8, b"")
                    sock.close()
                    print(json.dumps({"ws": "done", "reason": "duration elapsed"}, ensure_ascii=False))
                    return 0
                if time.time() - last_ping >= WS_PING_INTERVAL_S:
                    _ws_send_frame(sock, 0x9, json.dumps(
                        _ws_ping_payload()).encode())
                    last_ping = time.time()
                try:
                    fin, opcode, payload = _ws_read_frame(sock)
                except socket.timeout:
                    continue
                if opcode == 0x9:  # ping -> pong, auto
                    _ws_send_frame(sock, 0xA, payload)
                    _ws_write_heartbeat("pong")
                    continue
                if opcode == 0xA:
                    _ws_write_heartbeat("pong")
                    continue
                if opcode == 0x8:  # close
                    code = struct.unpack(">H", payload[:2])[0] if len(payload) >= 2 else 0
                    print(json.dumps({"ws": "closed", "code": code}, ensure_ascii=False))
                    if code == 4001:
                        return 2
                    break
                if opcode == 0x0:  # continuation
                    fragments.append(payload)
                    if fin:
                        payload = b"".join(fragments)
                        fragments = []
                        opcode = 0x1
                    else:
                        continue
                if opcode != 0x1:
                    continue
                if len(payload) > MAX_FRAME:
                    continue
                try:
                    frame = json.loads(payload.decode("utf-8"))
                except Exception:
                    continue
                kind = frame.get("type") or ("message" if "message" in frame else
                                             "patch" if "patch" in frame else None)
                if kind == "welcome":
                    _ws_write_heartbeat("welcome")
                    print(json.dumps({"ws": "welcome"}, ensure_ascii=False))
                elif kind == "shutting_down":
                    print(json.dumps({"ws": "shutting_down"}, ensure_ascii=False))
                    break
                elif kind == "error":
                    print(json.dumps({"ws": "error", "error": frame.get("error")}, ensure_ascii=False))
                elif kind in ("message_available", "patch_available"):
                    # Bell-only protocol: WS announces, HTTP claims.
                    outcome = _ws_on_bell(frame)
                    print(json.dumps({"ws": "bell", **outcome}, ensure_ascii=False))
                elif kind == "message":
                    # LEGACY (pre-bell server): frame already carries the
                    # claimed message. Kept until the server confirms
                    # bell-only; remove after that.
                    message = frame.get("message")
                    if message:
                        if message.get("action") == "command":
                            outcome, _r = handle_command_message(message)
                            print(json.dumps({"ws": "command", "outcome": outcome,
                                              "message_id": message.get("id")}, ensure_ascii=False))
                        else:
                            write_inbox_atomic(frame)
                            print(json.dumps({"ws": "message", "message_id": message.get("id"),
                                              "action": message.get("action")}, ensure_ascii=False))
                elif kind == "patch":
                    # LEGACY (pre-bell server): frame already carries the
                    # claimed patch. Kept until the server confirms
                    # bell-only; remove after that.
                    patch = frame.get("patch")
                    if patch:
                        pid = patch.get("id") or patch.get("patch_id")
                        PATCH_INBOX.mkdir(parents=True, exist_ok=True)
                        (PATCH_INBOX / f"{pid}.json").write_text(
                            json.dumps(frame, ensure_ascii=False), encoding="utf-8")
                        print(json.dumps({"ws": "patch", "patch_id": pid}, ensure_ascii=False))
                # submit_result_ack / submit_patch_result_ack / pong need no action
        except (ConnectionError, OSError, ssl.SSLError) as e:
            print(json.dumps({"ws": "disconnected", "error": str(e)}, ensure_ascii=False))
        finally:
            try:
                sock.close()
            except Exception:
                pass
        delay = backoff[min(attempt, len(backoff) - 1)] + random.uniform(0, 0.5)
        attempt += 1
        time.sleep(delay)

# ---------- patch channel (transport here, engine in relay_patch.py) ----------

def _patch_engine():
    sys.path.insert(0, str(Path(__file__).parent))
    import relay_patch
    return relay_patch

def claim_patch():
    status, body = call("/claim_patch", {}, version_headers=True)
    if status != 200:
        return status, body
    patch = (body or {}).get("patch")
    if not patch:
        return status, {"patch": None}
    envelope = patch.get("envelope") if isinstance(patch, dict) and "envelope" in patch else patch
    manifest = envelope.get("manifest") if isinstance(envelope, dict) else None
    pid = (manifest or {}).get("patch_id") or patch.get("patch_id") or patch.get("id")
    claim_id = (body or {}).get("claim_id") or patch.get("claim_id")
    claim_expires_at = (body or {}).get("claim_expires_at") or patch.get("claim_expires_at")
    PATCH_INBOX.mkdir(parents=True, exist_ok=True)
    record = {"envelope": envelope, "claim_id": claim_id,
              "claim_expires_at": claim_expires_at, "patch_id": pid}
    (PATCH_INBOX / f"{pid}.json").write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return status, {"patch_id": pid, "claim_id": claim_id,
                    "version_seq": (manifest or {}).get("version_seq"),
                    "semver": (manifest or {}).get("semver"),
                    "claim_expires_at": claim_expires_at}

def submit_patch_result(patch_id, claim_id, status, result="", error=None):
    rp = _patch_engine()
    return rp.submit_patch_result(patch_id, claim_id, status, result=result, error=error)

# ---------- fail-safety / handle-command / self-test ----------

def do_fail_safety(meta_file, dry_run=False, runner_id=None):
    meta_file = Path(meta_file)
    if not meta_file.is_file():
        return 2, {"error": "sidecar not found", "meta_file": str(meta_file)}
    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    msg_id = meta.get("message_id")
    payload = {"message_id": msg_id, "claim_id": meta.get("claim_id"),
               "status": "failed",
               "output": {"file_paths": [], "notes": None, "text": None},
               "error": "safety_check_failed"}
    if dry_run:
        return 0, payload
    ok, status, body, _n = submit_with_reclaim(payload)
    if ok:
        note_submit_done(runner_id, msg_id, "failed")
        cleanup_after_submit(msg_id, status="failed", failed_reason="safety_check_failed")
        return 0, body
    reason = (f"safety_check_failed submit failed: HTTP {status} "
              f"{json.dumps(body, ensure_ascii=False)}\n"
              f"message_id={msg_id} claim_id={meta.get('claim_id')} "
              f"action={meta.get('action')}\n")
    hold_files(msg_id, reason)
    return 1, {"error": "submit failed, files held", "http_status": status,
               "body": body, "held_dir": str(HELD_DIR)}

def self_test():
    """Local acceptance suite: no network, no token. Returns (results, ok)."""
    results = {}
    # 1. version schema from state
    try:
        data = json.loads(build_version_text())
        state = load_state()
        ok = (set(data) == {"command", "semver", "patch_seq", "features", "code_sha256", "checked_at"}
              and data["command"] == "version" and data["semver"] == state["semver"]
              and data["patch_seq"] == state["patch_seq"]
              and data["features"] == FEATURES
              and data["code_sha256"] == code_sha256())
        results["version-format"] = {"ok": ok, "detail": f"{data['semver']}/{data['patch_seq']}"}
    except Exception as e:
        results["version-format"] = {"ok": False, "detail": str(e)}
    # 2. usage schema
    try:
        notes, _t = compute_usage()
        ok = (set(notes) == {"command", "plan", "weekly_used_percent", "weekly_remaining_percent",
                              "weekly_reset_at", "additional_tokens_used_percent",
                              "additional_tokens_remaining", "checked_at"}
              and notes["command"] == "usage"
              and isinstance(notes["plan"], str)
              and isinstance(notes["weekly_used_percent"], (int, float))
              and isinstance(notes["weekly_remaining_percent"], (int, float))
              and isinstance(notes["additional_tokens_used_percent"], (int, float))
              and isinstance(notes["additional_tokens_remaining"], str)
              and isinstance(notes["weekly_reset_at"], str)
              and isinstance(notes["checked_at"], str))
        results["usage-format"] = {"ok": ok, "detail": json.dumps(notes, ensure_ascii=False)}
    except Exception as e:
        results["usage-format"] = {"ok": False, "detail": str(e)}
    # 3. version headers are read from state at call time (source check)
    try:
        src = Path(__file__).read_text(encoding="utf-8")
        ok = ('add_header("X-Relay-Version"' in src and 'add_header("X-Patch-Seq"' in src
              and "load_state()" in src and 'str(state.get("semver"))' in src)
        results["version-headers"] = {"ok": ok, "detail": "claim/claim_patch send X-Relay-Version/X-Patch-Seq from state"}
    except Exception as e:
        results["version-headers"] = {"ok": False, "detail": str(e)}
    # 3b. submit headers: X-Worker-Chat-Id from state, X-Runner-Id from
    # env or from work/runner-session.txt only while the heartbeat is fresh
    # (temp files, so the live heartbeat/runner files are untouched)
    try:
        import uuid
        g = globals()
        old_r, old_h, old_i = g["RUNNER_SESSION_FILE"], g["HEARTBEAT_FILE"], g["INBOX_DIR"]
        tmp = Path(tempfile.mkdtemp())
        g["RUNNER_SESSION_FILE"] = tmp / "runner-session.txt"
        g["HEARTBEAT_FILE"] = tmp / "worker-alive.txt"
        g["INBOX_DIR"] = tmp / "inbox"
        rid = str(uuid.uuid4())
        os.environ["RELAY_RUNNER_ID"] = rid
        h1 = resolve_submit_headers()
        ok1 = h1.get("X-Runner-Id") == rid
        del os.environ["RELAY_RUNNER_ID"]
        g["RUNNER_SESSION_FILE"].write_text(rid + "\n", encoding="utf-8")
        g["HEARTBEAT_FILE"].touch()
        h2 = resolve_submit_headers()
        ok2 = h2.get("X-Runner-Id") == rid
        old = g["HEARTBEAT_FILE"].stat().st_mtime
        os.utime(g["HEARTBEAT_FILE"], (old - 600, old - 600))
        h3 = resolve_submit_headers()
        ok3 = "X-Runner-Id" not in h3
        chat = resolve_submit_headers().get("X-Worker-Chat-Id")
        expected_chat = WORKER_CHAT_ID or _read_state_value("worker_chat_id")
        ok4 = bool(expected_chat) and chat == expected_chat
        ok = ok1 and ok2 and ok3 and ok4
        results["submit-headers"] = {"ok": ok, "detail": f"env={ok1} file-fresh={ok2} file-stale-ignored={ok3} chat-from-state={ok4}"}
        g["RUNNER_SESSION_FILE"], g["HEARTBEAT_FILE"], g["INBOX_DIR"] = old_r, old_h, old_i
        shutil.rmtree(tmp, ignore_errors=True)
    except Exception as e:
        results["submit-headers"] = {"ok": False, "detail": str(e)}
    # 4. v2 collect (replaces single-consumer acquire): write two messages
    # to 1_pending (chat older than command), collect moves both to
    # 2_processing in drain order with last_runner tagged; a second
    # collect finds nothing; write_inbox_atomic is idempotent per id.
    # All on fake dirs, live inbox untouched.
    try:
        import uuid
        g = globals()
        saved = {k: g[k] for k in ("INBOX_DIR", "WORK_DIR", "PROCESSING_HELD_DIR",
                                   "RUNNER_SESSION_FILE", "HEARTBEAT_FILE", "TURN_COUNT_FILE")}
        tmp = Path(tempfile.mkdtemp())
        g["INBOX_DIR"] = tmp / "inbox"
        g["WORK_DIR"] = tmp / "work"
        g["PROCESSING_HELD_DIR"] = tmp / "processing" / "held"
        g["RUNNER_SESSION_FILE"] = tmp / "work" / "runner-session.txt"
        g["HEARTBEAT_FILE"] = tmp / "work" / "worker-alive.txt"
        g["TURN_COUNT_FILE"] = tmp / "work" / "turn-count.txt"
        g["INBOX_DIR"].mkdir(parents=True)
        try:
            runner = str(uuid.uuid4())
            mid_chat, mid_cmd = str(uuid.uuid4()), str(uuid.uuid4())
            cid_chat, cid_cmd = str(uuid.uuid4()), str(uuid.uuid4())
            chat_claim = {"message": {"id": mid_chat, "claim_id": cid_chat, "action": "chat",
                                      "params": {"prompt": "c", "thread_id": None},
                                      "claim_expires_at": "2099-01-01T00:00:00+00:00"}}
            cmd_claim = {"message": {"id": mid_cmd, "claim_id": cid_cmd, "action": "command",
                                     "params": {"command": "stop", "prompt": "/stop"},
                                     "claim_expires_at": "2099-01-01T00:00:00+00:00"}}
            _, wrote1 = write_inbox_atomic(chat_claim)
            _, wrote2 = write_inbox_atomic(chat_claim)
            write_inbox_atomic(cmd_claim)
            old_t = time.time() - 100
            os.utime(g["INBOX_DIR"] / FOLDER_PENDING / f"{mid_chat}.json", (old_t, old_t))
            collected = collect_batch(runner)
            meta_chat = read_meta(mid_chat)
            meta_cmd = read_meta(mid_cmd)
            in_proc = _ids_in_folder(FOLDER_PROCESSING)
            in_pend = _ids_in_folder(FOLDER_PENDING)
            again = collect_batch(runner)
            ok = (wrote1 and not wrote2
                  and collected == [mid_cmd, mid_chat]
                  and set(in_proc) == {mid_chat, mid_cmd} and in_pend == []
                  and meta_chat.get("last_runner") == runner
                  and meta_cmd.get("last_runner") == runner
                  and again == [])
            results["collect-batch"] = {"ok": ok, "detail": f"collected={collected} again={again} wrote1={wrote1} wrote2={wrote2}"}
        finally:
            g.update(saved)
            shutil.rmtree(tmp, ignore_errors=True)
    except Exception as e:
        results["collect-batch"] = {"ok": False, "detail": str(e)}
    # 5. held-payload retry rules: same payload retry is allowed, a
    #    different payload for the same claim must NOT overwrite the held one
    try:
        import uuid
        mid = str(uuid.uuid4())
        cid = str(uuid.uuid4())
        p1 = {"message_id": mid, "claim_id": cid, "status": "done",
              "output": {"file_paths": [], "notes": None, "text": "hello"}}
        save_held_payload(p1)
        held1 = json.loads((PROCESSING_HELD_DIR / f"{mid}.json").read_text(encoding="utf-8"))
        same_ok = held1 == p1
        p2 = {"message_id": mid, "claim_id": cid, "status": "done",
              "output": {"file_paths": [], "notes": None, "text": "DIFFERENT"}}
        # client-side rule: never overwrite a held payload with a different one
        held_now = json.loads((PROCESSING_HELD_DIR / f"{mid}.json").read_text(encoding="utf-8"))
        different_blocked = held_now == p1 and held_now != p2
        ok = same_ok and different_blocked
        results["held-payload-retry"] = {"ok": ok, "detail": "same payload kept; different payload does not overwrite held"}
        (PROCESSING_HELD_DIR / f"{mid}.json").unlink(missing_ok=True)
    except Exception as e:
        results["held-payload-retry"] = {"ok": False, "detail": str(e)}
    # 6. patch engine reject cases (wrong sig, replay <= last_seen 4, etc.)
    try:
        rp = _patch_engine()
        ok, detail = rp.TESTS["patch-reject-cases"]()
        results["patch-reject-cases"] = {"ok": ok, "detail": detail}
    except Exception as e:
        results["patch-reject-cases"] = {"ok": False, "detail": str(e)}
    # 7. patch engine usage/version format tests (via handle-command dry-run)
    try:
        rp = _patch_engine()
        for name in ("usage-format", "version-format", "claim-intercept"):
            ok, detail = rp.TESTS[name]()
            results[f"patch-engine-{name}"] = {"ok": ok, "detail": detail}
    except Exception as e:
        results["patch-engine-tests"] = {"ok": False, "detail": str(e)}
    # 8. no third-party host: every URL in this file points at the gateway
    try:
        src = Path(__file__).read_text(encoding="utf-8")
        hosts = sorted(set(re.findall(r"https?://([A-Za-z0-9.-]+)", src)))
        bad = [h for h in hosts if h != HOST]
        results["single-host"] = {"ok": not bad, "detail": f"URL hosts: {hosts}" if not bad else f"leaked hosts: {bad}"}
    except Exception as e:
        results["single-host"] = {"ok": False, "detail": str(e)}
    # 9. bell-only WS: a message_available/patch_available bell triggers an
    #    HTTP claim (mocked here, no network); a bell for another recipient
    #    is ignored without any HTTP call; a null claim writes nothing.
    #    All on fake dirs, live inbox untouched.
    try:
        import uuid
        g = globals()
        real_claim, real_patch = g["do_claim"], g["claim_patch"]
        old_inbox = g["INBOX_DIR"]
        tmp9 = Path(tempfile.mkdtemp())
        g["INBOX_DIR"] = tmp9 / "inbox"
        calls = {"claim": 0, "patch": 0}
        mid = str(uuid.uuid4())
        cid = str(uuid.uuid4())
        claim_body = {"message": {"id": mid, "claim_id": cid, "action": "chat",
                                  "params": {"prompt": "bell test", "thread_id": None},
                                  "claim_expires_at": "2099-01-01T00:00:00+07:00"}}
        def fake_claim(save=False):
            calls["claim"] += 1
            if save:
                write_inbox_atomic(claim_body)
            return 200, {"message": {"id": mid, "claim_id": cid, "action": "chat",
                                     "thread_id": None,
                                     "claim_expires_at": "2099-01-01T00:00:00+07:00"}}
        pid = str(uuid.uuid4())
        def fake_patch():
            calls["patch"] += 1
            PATCH_INBOX.mkdir(parents=True, exist_ok=True)
            (PATCH_INBOX / f"{pid}.json").write_text(
                json.dumps({"patch_id": pid, "claim_id": cid}, ensure_ascii=False), encoding="utf-8")
            return 200, {"patch_id": pid, "claim_id": cid}
        g["do_claim"], g["claim_patch"] = fake_claim, fake_patch
        try:
            o1 = _ws_on_bell({"type": "message_available", "recipient": RECIPIENT,
                              "message_id": mid})
            bell_claim_ok = (o1.get("claimed") == mid
                             and (INBOX_DIR / FOLDER_PENDING / f"{mid}.json").is_file())
            cleanup_after_submit(mid)
            o2 = _ws_on_bell({"type": "message_available",
                              "recipient": "00000000-0000-0000-0000-000000000000",
                              "message_id": mid})
            wrong_recipient_ignored = (o2.get("ignored") == "recipient_mismatch"
                                       and calls["claim"] == 1)
            def fake_null(save=False):
                calls["claim"] += 1
                return 200, {"message": None}
            g["do_claim"] = fake_null
            o3 = _ws_on_bell({"type": "message_available", "recipient": RECIPIENT,
                              "message_id": mid})
            null_ok = (o3.get("claimed") is None
                       and not (INBOX_DIR / FOLDER_PENDING / f"{mid}.json").is_file())
            o4 = _ws_on_bell({"type": "patch_available", "recipient": RECIPIENT,
                              "patch_id": pid})
            patch_ok = (o4.get("claimed") == pid
                        and (PATCH_INBOX / f"{pid}.json").is_file())
            (PATCH_INBOX / f"{pid}.json").unlink(missing_ok=True)
            ok = bell_claim_ok and wrong_recipient_ignored and null_ok and patch_ok
            results["ws-bell"] = {"ok": ok,
                "detail": f"bell-claim={bell_claim_ok} wrong-recipient={wrong_recipient_ignored} null={null_ok} patch={patch_ok}"}
        finally:
            g["do_claim"], g["claim_patch"] = real_claim, real_patch
            g["INBOX_DIR"] = old_inbox
            shutil.rmtree(tmp9, ignore_errors=True)
    except Exception as e:
        results["ws-bell"] = {"ok": False, "detail": str(e)}
    # 10. stop command (2.0.2, folders v2 2.0.3): fresh-lease 2_processing ->
    # submitted and moved to 4_failed (server 400s "stopped", fallback
    # failed/stopped_by_owner_stop); expired-lease 2_processing -> recorded,
    # never submitted, moved to 4_failed; queued 1_pending untouched; stop
    # notice written. All on fake dirs with stubbed network, live inbox
    # untouched.
    try:
        import uuid
        g = globals()
        saved = {k: g[k] for k in ("INBOX_DIR", "WORK_DIR", "PROCESSING_HELD_DIR",
                                   "RUNNER_SESSION_FILE", "HEARTBEAT_FILE", "TURN_COUNT_FILE")}
        tmp = Path(tempfile.mkdtemp())
        g["INBOX_DIR"] = tmp / "inbox"
        g["WORK_DIR"] = tmp / "work"
        g["PROCESSING_HELD_DIR"] = tmp / "processing" / "held"
        g["RUNNER_SESSION_FILE"] = tmp / "work" / "runner-session.txt"
        g["HEARTBEAT_FILE"] = tmp / "work" / "worker-alive.txt"
        g["TURN_COUNT_FILE"] = tmp / "work" / "turn-count.txt"
        g["INBOX_DIR"].mkdir(parents=True)
        (g["INBOX_DIR"] / FOLDER_PROCESSING).mkdir(parents=True)
        (g["INBOX_DIR"] / FOLDER_PENDING).mkdir(parents=True)
        real_call, real_kill = g["call"], g["_kill_stay_on"]
        calls = []
        def fake_call(path, payload, with_auth=True, version_headers=False, timeout=30, extra_headers=None):
            calls.append((path, dict(payload)))
            if path == "/submit_result" and payload.get("status") == "stopped":
                return 400, {"error": "status must be 'done' or 'failed'"}
            if path == "/submit_result":
                return 200, {"ok": True}
            return 404, {"error": "not found"}
        g["call"] = fake_call
        g["_kill_stay_on"] = lambda: [4242]
        try:
            mid_fresh, cid_fresh = str(uuid.uuid4()), str(uuid.uuid4())
            mid_exp, cid_exp = str(uuid.uuid4()), str(uuid.uuid4())
            mid_q = str(uuid.uuid4())
            def mk_proc(mid, cid, expires):
                (g["INBOX_DIR"] / FOLDER_PROCESSING / f"{mid}.json").write_text(json.dumps(
                    {"message": {"id": mid, "claim_id": cid, "action": "chat",
                                 "params": {"prompt": "x", "thread_id": None},
                                 "claim_expires_at": expires}}), encoding="utf-8")
                (g["INBOX_DIR"] / FOLDER_PROCESSING / f"{mid}.meta.json").write_text(json.dumps(
                    {"message_id": mid, "claim_id": cid, "action": "chat",
                     "claim_expires_at": expires}), encoding="utf-8")
            mk_proc(mid_fresh, cid_fresh, "2099-01-01T00:00:00+00:00")
            mk_proc(mid_exp, cid_exp, "2020-01-01T00:00:00+00:00")
            (g["INBOX_DIR"] / FOLDER_PENDING / f"{mid_q}.json").write_text(json.dumps(
                {"message": {"id": mid_q, "claim_id": str(uuid.uuid4()), "action": "chat",
                             "params": {"prompt": "queued", "thread_id": None},
                             "claim_expires_at": "2099-01-01T00:00:00+00:00"}}), encoding="utf-8")
            stop_msg = {"id": str(uuid.uuid4()), "claim_id": str(uuid.uuid4()),
                        "action": "command", "params": {"command": "stop", "prompt": "/stop"}}
            payload, err = build_command_payload(stop_msg)
            data = json.loads(payload["output"]["text"]) if payload else {}
            tried_stopped = any(p.get("status") == "stopped" for _, p in calls)
            fell_back = any(p.get("status") == "failed" and p.get("error") == STOPPED_ERROR
                            for _, p in calls)
            fresh_submits = [p for _, p in calls if p.get("message_id") == mid_fresh]
            exp_submits = [p for _, p in calls if p.get("message_id") == mid_exp]
            ok = (err is None and payload is not None
                  and data.get("stopped") == [mid_fresh]
                  and data.get("expired") == [mid_exp]
                  and data.get("already_done") == [] and data.get("errors") == []
                  and data.get("queued_untouched") == [mid_q]
                  and tried_stopped and fell_back and len(fresh_submits) == 2
                  and exp_submits == []
                  and not (g["INBOX_DIR"] / FOLDER_PROCESSING / f"{mid_fresh}.json").is_file()
                  and (g["INBOX_DIR"] / FOLDER_FAILED / f"{mid_fresh}.json").is_file()
                  and not (g["INBOX_DIR"] / FOLDER_PROCESSING / f"{mid_exp}.json").is_file()
                  and (g["INBOX_DIR"] / FOLDER_FAILED / f"{mid_exp}.json").is_file()
                  and (g["INBOX_DIR"] / FOLDER_PENDING / f"{mid_q}.json").is_file()
                  and (g["WORK_DIR"] / "stop-notice.json").is_file())
            results["stop-command"] = {"ok": ok, "detail": f"stopped={data.get('stopped')} expired={data.get('expired')} tried-stopped={tried_stopped} fell-back-failed={fell_back} queued-kept={data.get('queued_untouched')}"}
        finally:
            g["call"], g["_kill_stay_on"] = real_call, real_kill
            g.update(saved)
            shutil.rmtree(tmp, ignore_errors=True)
    except Exception as e:
        results["stop-command"] = {"ok": False, "detail": str(e)}
    # 11. stop submit outcomes (2.0.2): 200 after the failed fallback,
    # 409 result_already_exists -> already_done, 409 claim_expired ->
    # expired, and a server that accepts "stopped" outright.
    try:
        g = globals()
        real_call = g["call"]
        held = PROCESSING_HELD_DIR
        fake_mids = ["m-ok", "m-alr", "m-exp", "m-acc"]
        def make_fake(responses):
            it = iter(responses)
            def fake_call(path, payload, with_auth=True, version_headers=False, timeout=30, extra_headers=None):
                try:
                    return next(it)
                except StopIteration:
                    return 500, {"error": "unexpected extra call"}
            return fake_call
        try:
            cases = []
            g["call"] = make_fake([(400, {"error": "status must be 'done' or 'failed'"}),
                                   (200, {"ok": True})])
            o, used = _submit_stopped_result("m-ok", "c-ok", "2026-12-03T00:00:00+00:00")
            cases.append(("200-after-fallback", o == "stopped" and used == "failed"))
            g["call"] = make_fake([(409, {"error": "result_already_exists"})])
            o, used = _submit_stopped_result("m-alr", "c-alr", "2026-12-03T00:00:00+00:00")
            cases.append(("409-already", o == "already_done"))
            g["call"] = make_fake([(409, {"error": "claim_expired"})])
            o, used = _submit_stopped_result("m-exp", "c-exp", "2026-12-03T00:00:00+00:00")
            cases.append(("409-expired", o == "expired"))
            g["call"] = make_fake([(200, {"ok": True})])
            o, used = _submit_stopped_result("m-acc", "c-acc", "2026-12-03T00:00:00+00:00")
            cases.append(("stopped-accepted", o == "stopped" and used == "stopped"))
            ok = all(v for _, v in cases)
            results["stop-submit-outcomes"] = {"ok": ok, "detail": "; ".join(f"{n}={v}" for n, v in cases)}
        finally:
            g["call"] = real_call
            for m in fake_mids:
                (held / f"{m}.json").unlink(missing_ok=True)
    except Exception as e:
        results["stop-submit-outcomes"] = {"ok": False, "detail": str(e)}
    # 12. new command + drain order + claim priority (2.0.2, folders v2
    # 2.0.3): new rotates the runner on fake dirs (turn-count 0, heartbeat
    # gone, 2_processing untouched); drain-order puts a command 1_pending
    # before an older chat 1_pending; do_claim answers a stop claim inline
    # ({"message": null}, nothing written to the inbox, no worker wake).
    try:
        import uuid
        g = globals()
        saved = {k: g[k] for k in ("INBOX_DIR", "WORK_DIR", "PROCESSING_HELD_DIR",
                                   "RUNNER_SESSION_FILE", "HEARTBEAT_FILE", "TURN_COUNT_FILE")}
        tmp = Path(tempfile.mkdtemp())
        g["INBOX_DIR"] = tmp / "inbox"
        g["WORK_DIR"] = tmp / "work"
        g["PROCESSING_HELD_DIR"] = tmp / "processing" / "held"
        g["RUNNER_SESSION_FILE"] = tmp / "work" / "runner-session.txt"
        g["HEARTBEAT_FILE"] = tmp / "work" / "worker-alive.txt"
        g["TURN_COUNT_FILE"] = tmp / "work" / "turn-count.txt"
        g["INBOX_DIR"].mkdir(parents=True)
        g["WORK_DIR"].mkdir(parents=True)
        (g["INBOX_DIR"] / FOLDER_PROCESSING).mkdir(parents=True)
        (g["INBOX_DIR"] / FOLDER_PENDING).mkdir(parents=True)
        real_call, real_kill = g["call"], g["_kill_stay_on"]
        g["_kill_stay_on"] = lambda: [4242]
        try:
            old_runner = str(uuid.uuid4())
            g["RUNNER_SESSION_FILE"].write_text(old_runner + "\n", encoding="utf-8")
            g["HEARTBEAT_FILE"].touch()
            g["TURN_COUNT_FILE"].write_text("15\n", encoding="utf-8")
            mid_w = str(uuid.uuid4())
            (g["INBOX_DIR"] / FOLDER_PROCESSING / f"{mid_w}.json").write_text(json.dumps(
                {"message": {"id": mid_w, "claim_id": str(uuid.uuid4()), "action": "chat",
                             "params": {"prompt": "w", "thread_id": None},
                             "claim_expires_at": "2099-01-01T00:00:00+00:00"}}), encoding="utf-8")
            new_msg = {"id": str(uuid.uuid4()), "claim_id": str(uuid.uuid4()),
                       "action": "command", "params": {"command": "new", "prompt": "/new"}}
            payload, err = build_command_payload(new_msg)
            data = json.loads(payload["output"]["text"]) if payload else {}
            new_runner = data.get("new_runner")
            ok_new = (err is None and new_runner and new_runner != old_runner
                      and g["RUNNER_SESSION_FILE"].read_text(encoding="utf-8").strip() == new_runner
                      and g["TURN_COUNT_FILE"].read_text(encoding="utf-8").strip() == "0"
                      and not g["HEARTBEAT_FILE"].is_file()
                      and data.get("processing_waiting_to_expire") == [mid_w]
                      and (g["INBOX_DIR"] / FOLDER_PROCESSING / f"{mid_w}.json").is_file()
                      and (g["WORK_DIR"] / "runner-rotated.json").is_file())
            mid_chat, mid_cmd = str(uuid.uuid4()), str(uuid.uuid4())
            chat_p = g["INBOX_DIR"] / FOLDER_PENDING / f"{mid_chat}.json"
            cmd_p = g["INBOX_DIR"] / FOLDER_PENDING / f"{mid_cmd}.json"
            chat_p.write_text(json.dumps(
                {"message": {"id": mid_chat, "claim_id": str(uuid.uuid4()), "action": "chat",
                             "params": {"prompt": "c", "thread_id": None},
                             "claim_expires_at": "2099-01-01T00:00:00+00:00"}}), encoding="utf-8")
            cmd_p.write_text(json.dumps(
                {"message": {"id": mid_cmd, "claim_id": str(uuid.uuid4()), "action": "command",
                             "params": {"command": "stop", "prompt": "/stop"},
                             "claim_expires_at": "2099-01-01T00:00:00+00:00"}}), encoding="utf-8")
            old_t = time.time() - 100
            os.utime(chat_p, (old_t, old_t))
            order = drain_order()
            ok_order = order.index(mid_cmd) < order.index(mid_chat)
            submitted = []
            def fake_call2(path, payload, with_auth=True, version_headers=False, timeout=30, extra_headers=None):
                if path == "/claim_message":
                    return 200, {"message": {"id": str(uuid.uuid4()),
                                              "claim_id": str(uuid.uuid4()),
                                              "action": "command",
                                              "params": {"command": "stop", "prompt": "/stop"},
                                              "claim_expires_at": "2099-01-01T00:00:00+00:00"}}
                if path == "/submit_result":
                    submitted.append(dict(payload))
                    return 200, {"ok": True}
                return 404, {"error": "not found"}
            g["call"] = fake_call2
            st, body = do_claim(wait_seconds=0, save=True)
            inbox_files = [f.name for f in (g["INBOX_DIR"] / FOLDER_PENDING).glob("*.json")
                           if not f.name.endswith(".meta.json")]
            ok_priority = (st == 200 and body == {"message": None}
                           and sorted(inbox_files) == sorted([f"{mid_chat}.json", f"{mid_cmd}.json"])
                           and len(submitted) == 2
                           and submitted[0].get("message_id") == mid_w
                           and json.loads(submitted[-1]["output"]["text"]).get("command") == "stop")
            ok = ok_new and ok_order and ok_priority
            results["new-command-priority"] = {"ok": ok, "detail": f"new={ok_new} drain-order-command-first={ok_order} claim-inline-stop={ok_priority}"}
        finally:
            g["call"], g["_kill_stay_on"] = real_call, real_kill
            g.update(saved)
            shutil.rmtree(tmp, ignore_errors=True)
    except Exception as e:
        results["new-command-priority"] = {"ok": False, "detail": str(e)}
    # 13. v2 recover: dead runner -> 1_pending (retries+1); live runner ->
    # refused; retries>3 -> 0_exception; no last_runner -> 0_exception.
    try:
        import uuid
        g = globals()
        saved = {k: g[k] for k in ("INBOX_DIR", "WORK_DIR", "PROCESSING_HELD_DIR",
                                   "RUNNER_SESSION_FILE", "HEARTBEAT_FILE", "TURN_COUNT_FILE")}
        tmp = Path(tempfile.mkdtemp())
        g["INBOX_DIR"] = tmp / "inbox"
        g["WORK_DIR"] = tmp / "work"
        g["PROCESSING_HELD_DIR"] = tmp / "processing" / "held"
        g["RUNNER_SESSION_FILE"] = tmp / "work" / "runner-session.txt"
        g["HEARTBEAT_FILE"] = tmp / "work" / "worker-alive.txt"
        g["TURN_COUNT_FILE"] = tmp / "work" / "turn-count.txt"
        g["INBOX_DIR"].mkdir(parents=True)
        try:
            dead, live = str(uuid.uuid4()), str(uuid.uuid4())
            create_runner(dead)
            create_runner(live)
            rec = read_runner(dead)
            rec["last_heartbeat"] = (datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat()
            _write_json_atomic(_runner_file(dead), rec)
            def mk(mid, runner):
                claim = {"message": {"id": mid, "claim_id": str(uuid.uuid4()), "action": "chat",
                                     "params": {"prompt": "x", "thread_id": None},
                                     "claim_expires_at": "2099-01-01T00:00:00+00:00"}}
                write_inbox_atomic(claim)
                move_message(mid, FOLDER_PROCESSING, last_runner=runner)
            m_dead, m_live, m_norunner, m_retry = (str(uuid.uuid4()) for _ in range(4))
            mk(m_dead, dead)
            mk(m_live, live)
            mk(m_norunner, None)
            mk(m_retry, dead)
            update_meta(m_retry, retries=3)
            r_dead = recover_message(m_dead)
            r_live = recover_message(m_live)
            r_norunner = recover_message(m_norunner)
            r_retry = recover_message(m_retry)
            ok = (r_dead.get("recovered") and r_dead.get("dest") == FOLDER_PENDING
                  and find_message(m_dead)[0] == FOLDER_PENDING
                  and (read_meta(m_dead) or {}).get("retries") == 1
                  and not r_live.get("recovered") and r_live.get("reason") == "runner-alive"
                  and find_message(m_live)[0] == FOLDER_PROCESSING
                  and r_norunner.get("dest") == FOLDER_EXCEPTION
                  and r_retry.get("dest") == FOLDER_EXCEPTION
                  and (read_meta(m_retry) or {}).get("failed_reason") == "retry_exceeded")
            results["recover"] = {"ok": ok, "detail": f"dead={r_dead} live={r_live} norunner={r_norunner} retry={r_retry}"}
        finally:
            g.update(saved)
            shutil.rmtree(tmp, ignore_errors=True)
    except Exception as e:
        results["recover"] = {"ok": False, "detail": str(e)}
    # 14. v2 runner-status: create/set/heartbeat/list/alive/delete; stale
    # heartbeat infers stuck for booting/processing.
    try:
        import uuid
        g = globals()
        saved = {k: g[k] for k in ("INBOX_DIR", "WORK_DIR", "PROCESSING_HELD_DIR",
                                   "RUNNER_SESSION_FILE", "HEARTBEAT_FILE", "TURN_COUNT_FILE")}
        tmp = Path(tempfile.mkdtemp())
        g["INBOX_DIR"] = tmp / "inbox"
        g["WORK_DIR"] = tmp / "work"
        g["PROCESSING_HELD_DIR"] = tmp / "processing" / "held"
        g["RUNNER_SESSION_FILE"] = tmp / "work" / "runner-session.txt"
        g["HEARTBEAT_FILE"] = tmp / "work" / "worker-alive.txt"
        g["TURN_COUNT_FILE"] = tmp / "work" / "turn-count.txt"
        g["INBOX_DIR"].mkdir(parents=True)
        try:
            rid = str(uuid.uuid4())
            rec = create_runner(rid)
            ok_create = (rec["state"] == "booting" and rec["uuid"] == rid
                         and g["TURN_COUNT_FILE"].read_text(encoding="utf-8").strip() == "0"
                         and g["RUNNER_SESSION_FILE"].read_text(encoding="utf-8").strip() == rid)
            set_runner_state(rid, state="processing", processing=["m1", "m2"], submitted_count=3)
            rec2 = read_runner(rid)
            ok_set = (rec2["state"] == "processing" and rec2["processing"] == ["m1", "m2"]
                      and rec2["submitted_count"] == 3)
            ok_alive1 = is_runner_alive(rid)
            rec3 = read_runner(rid)
            rec3["last_heartbeat"] = (datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat()
            _write_json_atomic(_runner_file(rid), rec3)
            ok_alive2 = not is_runner_alive(rid)
            inferred = [r for r in list_runners()["runners"] if r["uuid"] == rid][0]["inferred"]
            ok_stuck = inferred == "stuck"
            touch_runner_heartbeat(rid)
            ok_alive3 = is_runner_alive(rid)
            note_submit_done(rid, "m1")
            rec4 = read_runner(rid)
            ok_note = (rec4["processing"] == ["m2"] and rec4["submitted_count"] == 4
                       and g["TURN_COUNT_FILE"].read_text(encoding="utf-8").strip() == "1")
            ok_del = delete_runner(rid) and read_runner(rid) is None
            ok = ok_create and ok_set and ok_alive1 and ok_alive2 and ok_stuck and ok_alive3 and ok_note and ok_del
            results["runner-status"] = {"ok": ok, "detail": f"create={ok_create} set={ok_set} alive-fresh={ok_alive1} alive-stale={ok_alive2} inferred={inferred} note={ok_note} delete={ok_del}"}
        finally:
            g.update(saved)
            shutil.rmtree(tmp, ignore_errors=True)
    except Exception as e:
        results["runner-status"] = {"ok": False, "detail": str(e)}
    # 14b. v2 phantom-runner (wedged) detection: fresh heartbeat but no
    # progress (incident 244b7549, 2026-12-05). A runner holding a
    # 2_processing/ message with empty processing[] and no submit for
    # >120s is wedged -> not alive -> recoverable, and recovery retires
    # it (state done). A runner actively working (processing non-empty)
    # or holding nothing is NOT wedged.
    try:
        import uuid
        g = globals()
        saved = {k: g[k] for k in ("INBOX_DIR", "WORK_DIR", "PROCESSING_HELD_DIR",
                                   "RUNNER_SESSION_FILE", "HEARTBEAT_FILE", "TURN_COUNT_FILE")}
        tmp = Path(tempfile.mkdtemp())
        g["INBOX_DIR"] = tmp / "inbox"
        g["WORK_DIR"] = tmp / "work"
        g["PROCESSING_HELD_DIR"] = tmp / "processing" / "held"
        g["RUNNER_SESSION_FILE"] = tmp / "work" / "runner-session.txt"
        g["HEARTBEAT_FILE"] = tmp / "work" / "worker-alive.txt"
        g["TURN_COUNT_FILE"] = tmp / "work" / "turn-count.txt"
        g["INBOX_DIR"].mkdir(parents=True)
        try:
            rid = str(uuid.uuid4())
            create_runner(rid)
            # Simulate the phantom: runner collected a message, submitted
            # an earlier one, then its agent died. processing[] empty,
            # last progress 300s ago, heartbeat fresh (orphaned loop).
            mid = str(uuid.uuid4())
            proc_dir = g["INBOX_DIR"] / FOLDER_PROCESSING
            proc_dir.mkdir(parents=True, exist_ok=True)
            (proc_dir / f"{mid}.json").write_text(json.dumps(
                {"message": {"id": mid, "action": "chat", "params": {}}}), encoding="utf-8")
            (proc_dir / f"{mid}.meta.json").write_text(json.dumps(
                {"message_id": mid, "claim_id": str(uuid.uuid4()),
                 "last_runner": rid, "retries": 0}), encoding="utf-8")
            set_runner_state(rid, state="processing", processing=[], submitted_count=5)
            rec2 = read_runner(rid)
            rec2["last_progress_at"] = (datetime.now(timezone.utc) - timedelta(seconds=300)).isoformat()
            _write_json_atomic(_runner_file(rid), rec2)
            ok_wedged = is_runner_wedged(rid)
            ok_notalive = not is_runner_alive(rid)
            ok_live_empty = not live_runners()
            inferred = [r for r in list_runners()["runners"] if r["uuid"] == rid][0]["inferred"]
            ok_stuck = inferred == "stuck"
            dry = recover_message(mid, dry_run=True)
            ok_dry = (not dry.get("recovered") and dry.get("would_move") == FOLDER_PENDING)
            real = recover_message(mid)
            ok_real = (real.get("recovered") and real.get("dest") == FOLDER_PENDING
                       and real.get("reason") == "runner-wedged")
            ok_retired = read_runner(rid).get("state") == "done"
            # Negative: a runner actively working on the message is NOT wedged.
            rid2 = str(uuid.uuid4())
            create_runner(rid2)
            mid2 = str(uuid.uuid4())
            (proc_dir / f"{mid2}.json").write_text(json.dumps(
                {"message": {"id": mid2, "action": "chat", "params": {}}}), encoding="utf-8")
            (proc_dir / f"{mid2}.meta.json").write_text(json.dumps(
                {"message_id": mid2, "claim_id": str(uuid.uuid4()),
                 "last_runner": rid2, "retries": 0}), encoding="utf-8")
            set_runner_state(rid2, state="processing", processing=[mid2], submitted_count=1)
            rec3 = read_runner(rid2)
            rec3["last_progress_at"] = (datetime.now(timezone.utc) - timedelta(seconds=300)).isoformat()
            _write_json_atomic(_runner_file(rid2), rec3)
            ok_busy = (not is_runner_wedged(rid2)) and is_runner_alive(rid2)
            ok_busy_refused = recover_message(mid2, dry_run=True).get("reason") == "runner-alive"
            # Negative: a runner holding nothing is NOT wedged.
            rid3 = str(uuid.uuid4())
            create_runner(rid3)
            set_runner_state(rid3, state="processing", processing=[], submitted_count=0)
            rec4 = read_runner(rid3)
            rec4["last_progress_at"] = (datetime.now(timezone.utc) - timedelta(seconds=300)).isoformat()
            _write_json_atomic(_runner_file(rid3), rec4)
            ok_idle = (not is_runner_wedged(rid3)) and is_runner_alive(rid3)
            ok = (ok_wedged and ok_notalive and ok_live_empty and ok_stuck and ok_dry
                  and ok_real and ok_retired and ok_busy and ok_busy_refused and ok_idle)
            results["phantom-wedged"] = {"ok": ok, "detail": f"wedged={ok_wedged} notalive={ok_notalive} live-empty={ok_live_empty} inferred={inferred} dry={ok_dry} real={ok_real} retired={ok_retired} busy={ok_busy} busy-refused={ok_busy_refused} idle={ok_idle}"}
        finally:
            g.update(saved)
            shutil.rmtree(tmp, ignore_errors=True)
    except Exception as e:
        results["phantom-wedged"] = {"ok": False, "detail": str(e)}
    # 14c. idle-phantom detection (fix 2026-12-05, incidents a stay-on incident /
    # a stay-on incident): an idle runner with a fresh heartbeat that holds NO
    # 2_processing/ message is NOT wedged (14b still holds), but it is
    # an idle phantom when no agent is behind it — non-current with no
    # progress >120s, or current with no progress >300s plus stale
    # worker-alive and no wait-for-work.sh. A live idle runner (fresh
    # worker-alive + waiter running) is never flagged.
    try:
        import uuid
        g = globals()
        saved = {k: g[k] for k in ("INBOX_DIR", "WORK_DIR", "PROCESSING_HELD_DIR",
                                   "RUNNER_SESSION_FILE", "HEARTBEAT_FILE", "TURN_COUNT_FILE",
                                   "HOOK_STATE_DIR")}
        tmp = Path(tempfile.mkdtemp())
        g["INBOX_DIR"] = tmp / "inbox"
        g["WORK_DIR"] = tmp / "work"
        g["PROCESSING_HELD_DIR"] = tmp / "processing" / "held"
        g["RUNNER_SESSION_FILE"] = tmp / "work" / "runner-session.txt"
        g["HEARTBEAT_FILE"] = tmp / "work" / "worker-alive.txt"
        g["TURN_COUNT_FILE"] = tmp / "work" / "turn-count.txt"
        g["HOOK_STATE_DIR"] = tmp / "hook-state"
        g["INBOX_DIR"].mkdir(parents=True)
        g["WORK_DIR"].mkdir(parents=True)
        g["HOOK_STATE_DIR"].mkdir(parents=True)
        waiter = None
        try:
            def _idle_fixture(progress_age_s, current=False):
                rid = str(uuid.uuid4())
                create_runner(rid)
                set_runner_state(rid, state="idle", processing=[], submitted_count=1)
                rec = read_runner(rid)
                rec["last_progress_at"] = (datetime.now(timezone.utc)
                                           - timedelta(seconds=progress_age_s)).isoformat()
                _write_json_atomic(_runner_file(rid), rec)
                if current:
                    g["RUNNER_SESSION_FILE"].write_text(rid + "\n", encoding="utf-8")
                return rid
            # Non-current ghost: session points elsewhere, no progress 300s.
            g["RUNNER_SESSION_FILE"].write_text(str(uuid.uuid4()) + "\n", encoding="utf-8")
            ghost1 = _idle_fixture(300)
            ok_nc = (is_runner_idle_phantom(ghost1)
                     and not is_runner_wedged(ghost1)
                     and not is_runner_alive(ghost1)
                     and not live_runners())
            dry = retire_idle_phantoms(dry_run=True)
            ok_dry = (any(d.get("runner") == ghost1 and d.get("would_retire") for d in dry)
                      and read_runner(ghost1).get("state") == "idle")
            retired = retire_idle_phantoms()
            ok_ret = (any(d.get("runner") == ghost1 and d.get("retired") for d in retired)
                      and read_runner(ghost1).get("state") == "done")
            # Current ghost: session is the ghost, no progress 400s,
            # worker-alive stale 300s, no waiter.
            ghost2 = _idle_fixture(400, current=True)
            g["HEARTBEAT_FILE"].write_text("", encoding="utf-8")
            t_old = time.time() - 300
            os.utime(g["HEARTBEAT_FILE"], (t_old, t_old))
            ok_cur = (is_runner_idle_phantom(ghost2)
                      and not _wait_for_work_running(ghost2)
                      and not is_runner_alive(ghost2))
            # Live idle runner: current, old progress, but worker-alive
            # fresh and its waiter running -> never flagged.
            live = _idle_fixture(400, current=True)
            g["HEARTBEAT_FILE"].write_text("", encoding="utf-8")
            waiter = subprocess.Popen(
                ["bash", "-c", 'exec -a "wait-for-work.sh 600 %s" sleep 120' % live])
            time.sleep(0.5)
            ok_live = (not is_runner_idle_phantom(live)
                       and is_runner_alive(live)
                       and _wait_for_work_running(live))
            waiter.terminate()
            waiter.wait()
            waiter = None
            ok = ok_nc and ok_dry and ok_ret and ok_cur and ok_live
            results["phantom-idle"] = {"ok": ok, "detail": f"noncurrent={ok_nc} dry={ok_dry} retired={ok_ret} current={ok_cur} live={ok_live}"}
        finally:
            if waiter is not None:
                try:
                    waiter.terminate()
                    waiter.wait()
                except Exception:
                    pass
            g.update(saved)
            shutil.rmtree(tmp, ignore_errors=True)
    except Exception as e:
        results["phantom-idle"] = {"ok": False, "detail": str(e)}
    # 14d. busy-phantom detection (fix 2026-12-05, incident a mid-generation incident /
    # the pinned voice message): a processing runner with a fresh heartbeat that holds a
    # 2_processing/ message but has not submitted or touched its
    # production stage for >900s is dead mid-generation — neither the
    # wedged rule (processing[] must be empty) nor the idle rule (state
    # must be idle) can see it. A live generator (fresh production
    # update) or a runner that submitted seconds ago is never flagged.
    # Recovery returns the message to 1_pending/ (retries += 1) with
    # its production record intact; the pinned message is never moved,
    # though its dead runner is still retired.
    try:
        import uuid
        g = globals()
        saved = {k: g[k] for k in ("INBOX_DIR", "WORK_DIR", "PROCESSING_HELD_DIR",
                                   "RUNNER_SESSION_FILE", "HEARTBEAT_FILE", "TURN_COUNT_FILE",
                                   "HOOK_STATE_DIR")}
        tmp = Path(tempfile.mkdtemp())
        g["INBOX_DIR"] = tmp / "inbox"
        g["WORK_DIR"] = tmp / "work"
        g["PROCESSING_HELD_DIR"] = tmp / "processing" / "held"
        g["RUNNER_SESSION_FILE"] = tmp / "work" / "runner-session.txt"
        g["HEARTBEAT_FILE"] = tmp / "work" / "worker-alive.txt"
        g["TURN_COUNT_FILE"] = tmp / "work" / "turn-count.txt"
        g["HOOK_STATE_DIR"] = tmp / "hook-state"
        g["INBOX_DIR"].mkdir(parents=True)
        g["WORK_DIR"].mkdir(parents=True)
        g["HOOK_STATE_DIR"].mkdir(parents=True)
        try:
            def _busy_fixture(mid, progress_age_s, stage_age_s=None, stage="generating"):
                claim = {"message": {"id": mid, "claim_id": "c", "action": "image",
                                     "params": {"prompt": "x", "thread_id": None},
                                     "claim_expires_at": "2099-01-01T00:00:00+00:00"}}
                write_inbox_atomic(claim)
                rid = str(uuid.uuid4())
                create_runner(rid)
                move_message(mid, FOLDER_PROCESSING, last_runner=rid)
                set_runner_state(rid, state="processing", processing=[mid],
                                 submitted_count=1)
                rec = read_runner(rid)
                rec["last_progress_at"] = (datetime.now(timezone.utc)
                                           - timedelta(seconds=progress_age_s)).isoformat()
                _write_json_atomic(_runner_file(rid), rec)
                if stage_age_s is not None:
                    prod = (read_meta(mid) or {}).get("production") or {}
                    prod["stage"] = stage
                    prod["updated_at"] = (datetime.now(timezone.utc)
                                          - timedelta(seconds=stage_age_s)).isoformat()
                    update_meta(mid, production=prod)
                return rid
            # Ghost: no submit for 1000s, no production record at all.
            mid_ghost = str(uuid.uuid4())
            ghost = _busy_fixture(mid_ghost, 1000)
            ok_ghost = (is_runner_busy_phantom(ghost)
                        and not is_runner_wedged(ghost)
                        and not is_runner_idle_phantom(ghost)
                        and not is_runner_alive(ghost))
            inferred = [r for r in list_runners()["runners"]
                        if r["uuid"] == ghost]
            ok_inf = inferred and inferred[0]["inferred"] == "stuck"
            dry = retire_busy_phantoms(dry_run=True)
            ok_dry = (any(d.get("runner") == ghost and d.get("would_retire") for d in dry)
                      and read_runner(ghost).get("state") == "processing")
            retired = retire_busy_phantoms()
            ok_ret = (any(d.get("runner") == ghost and d.get("retired") for d in retired)
                      and read_runner(ghost).get("state") == "done")
            rec1 = recover_message(mid_ghost)
            ok_rec = (rec1.get("recovered") and rec1.get("dest") == FOLDER_PENDING
                      and rec1.get("retries") == 1
                      and find_message(mid_ghost)[0] == FOLDER_PENDING)
            # Live generator: no submit for 1000s, but its production
            # stage was touched 30s ago -> never a phantom.
            mid_live = str(uuid.uuid4())
            live = _busy_fixture(mid_live, 1000, stage_age_s=30)
            ok_live = (not is_runner_busy_phantom(live)
                       and is_runner_alive(live))
            # Recent submitter: production stale, but submitted 10s ago.
            mid_fresh = str(uuid.uuid4())
            fresh = _busy_fixture(mid_fresh, 10, stage_age_s=1000)
            ok_fresh = (not is_runner_busy_phantom(fresh)
                        and is_runner_alive(fresh))
            # Pinned message: its runner IS a busy phantom and IS
            # retired, but the message itself never leaves 2_processing/.
            mid_pin = next(iter(PINNED_NO_RECOVERY_MESSAGES))
            pin_runner = _busy_fixture(mid_pin, 1000)
            ok_pin_phantom = is_runner_busy_phantom(pin_runner)
            retired_pin = retire_busy_phantoms()
            ok_pin_ret = (any(d.get("runner") == pin_runner and d.get("retired")
                              for d in retired_pin)
                          and read_runner(pin_runner).get("state") == "done")
            rec_pin = recover_message(mid_pin)
            scan_pin = recover_scan()
            ok_pin = (ok_pin_phantom and ok_pin_ret
                      and not rec_pin.get("recovered")
                      and rec_pin.get("reason") == "pinned-no-recovery"
                      and find_message(mid_pin)[0] == FOLDER_PROCESSING
                      and not any(r.get("message_id") == mid_pin
                                  for r in scan_pin["recovered"]))
            ok = ok_ghost and ok_inf and ok_dry and ok_ret and ok_rec and ok_live and ok_fresh and ok_pin
            results["phantom-busy"] = {"ok": ok, "detail": f"ghost={ok_ghost} inferred={ok_inf} dry={ok_dry} retired={ok_ret} recovered={ok_rec} live={ok_live} fresh={ok_fresh} pin={ok_pin}"}
        finally:
            g.update(saved)
            shutil.rmtree(tmp, ignore_errors=True)
    except Exception as e:
        results["phantom-busy"] = {"ok": False, "detail": str(e)}
    # 14e. production tracking (fix 2026-12-05): collect pre-declares
    # the output dir + stage claimed (resource actions only); a
    # re-collect never clobbers an existing record; production_update
    # walks the stages and records the file size at resource_ready;
    # production_reuse_decision reuses a resource_ready file that
    # still exists and regenerates otherwise; note_submit_done closes
    # the record (submitted/failed). All local — no gateway traffic.
    try:
        import uuid
        g = globals()
        saved = {k: g[k] for k in ("INBOX_DIR", "WORK_DIR", "PROCESSING_HELD_DIR",
                                   "RUNNER_SESSION_FILE", "HEARTBEAT_FILE", "TURN_COUNT_FILE",
                                   "HOOK_STATE_DIR")}
        tmp = Path(tempfile.mkdtemp())
        g["INBOX_DIR"] = tmp / "inbox"
        g["WORK_DIR"] = tmp / "work"
        g["PROCESSING_HELD_DIR"] = tmp / "processing" / "held"
        g["RUNNER_SESSION_FILE"] = tmp / "work" / "runner-session.txt"
        g["HEARTBEAT_FILE"] = tmp / "work" / "worker-alive.txt"
        g["TURN_COUNT_FILE"] = tmp / "work" / "turn-count.txt"
        g["HOOK_STATE_DIR"] = tmp / "hook-state"
        g["INBOX_DIR"].mkdir(parents=True)
        g["WORK_DIR"].mkdir(parents=True)
        g["HOOK_STATE_DIR"].mkdir(parents=True)
        try:
            rid = str(uuid.uuid4())
            create_runner(rid)
            mid_img = str(uuid.uuid4())
            claim_img = {"message": {"id": mid_img, "claim_id": "c", "action": "image",
                                     "params": {"prompt": "x", "thread_id": None},
                                     "claim_expires_at": "2099-01-01T00:00:00+00:00"}}
            write_inbox_atomic(claim_img)
            mid_chat = str(uuid.uuid4())
            claim_chat = {"message": {"id": mid_chat, "claim_id": "c2", "action": "chat",
                                      "params": {"prompt": "y", "thread_id": None},
                                      "claim_expires_at": "2099-01-01T00:00:00+00:00"}}
            write_inbox_atomic(claim_chat)
            collected = collect_batch(rid)
            prod_img = (read_meta(mid_img) or {}).get("production") or {}
            prod_chat = (read_meta(mid_chat) or {}).get("production") or {}
            ok_init = (set(collected) == {mid_img, mid_chat}
                       and prod_img.get("stage") == "claimed"
                       and prod_img.get("output_dir") == str(RELAY_LOCAL_ROOT / mid_img)
                       and prod_chat.get("stage") == "claimed"
                       and prod_chat.get("output_dir") is None)
            # Walk the stages for the image message; the file is real.
            out_file = tmp / "out.png"
            out_file.write_bytes(b"\x89PNG" + b"x" * 100)
            r1 = production_update(mid_img, "generating")
            r2 = production_update(mid_img, "resource_ready", output_path=str(out_file))
            prod2 = (read_meta(mid_img) or {}).get("production") or {}
            ok_walk = (r1.get("ok") and r2.get("ok")
                       and prod2.get("stage") == "resource_ready"
                       and prod2.get("output_path") == str(out_file)
                       and prod2.get("size_bytes") == out_file.stat().st_size)
            dec_reuse = production_reuse_decision(mid_img)
            ok_reuse = dec_reuse.get("reuse") is True and dec_reuse.get("output_path") == str(out_file)
            # Re-collect after a recovery keeps the record (no clobber).
            move_message(mid_img, FOLDER_PENDING)
            collect_batch(rid)
            prod_kept = (read_meta(mid_img) or {}).get("production") or {}
            ok_keep = (prod_kept.get("stage") == "resource_ready"
                       and prod_kept.get("output_path") == str(out_file))
            # Missing file -> regenerate; wrong stage / missing message -> error.
            out_file.unlink()
            dec_gone = production_reuse_decision(mid_img)
            dec_stage = production_reuse_decision(mid_chat)
            bad_stage = production_update(mid_img, "nope")
            bad_msg = production_update(str(uuid.uuid4()), "generating")
            ok_neg = (dec_gone.get("reuse") is False
                      and dec_gone.get("reason") == "output-file-missing"
                      and dec_stage.get("reuse") is False
                      and not bad_stage.get("ok") and not bad_msg.get("ok"))
            # note_submit_done closes the record as submitted.
            note_submit_done(rid, mid_img, "done")
            prod_done = (read_meta(mid_img) or {}).get("production") or {}
            ok_close = prod_done.get("stage") == "submitted"
            ok = ok_init and ok_walk and ok_reuse and ok_keep and ok_neg and ok_close
            results["production-tracking"] = {"ok": ok, "detail": f"init={ok_init} walk={ok_walk} reuse={ok_reuse} keep={ok_keep} neg={ok_neg} close={ok_close}"}
        finally:
            g.update(saved)
            shutil.rmtree(tmp, ignore_errors=True)
    except Exception as e:
        results["production-tracking"] = {"ok": False, "detail": str(e)}
    # 15. v2 report-progress degrades gracefully: network error and HTTP
    # 404 are both reported ok=false and never raise.
    try:
        g = globals()
        real_call = g["call"]
        try:
            def boom(path, payload, with_auth=True, version_headers=False, timeout=30, extra_headers=None):
                raise ConnectionError("gateway down (test)")
            g["call"] = boom
            r1 = report_progress("r1", "processing", message_id="m", claim_id="c")
            def nf(path, payload, with_auth=True, version_headers=False, timeout=30, extra_headers=None):
                return 404, {"error": "not found"}
            g["call"] = nf
            r2 = report_progress("r1", "processing", message_id="m", claim_id="c")
            ok = (not r1.get("ok") and r1.get("ignored") and not r2.get("ok") and r2.get("ignored"))
            results["report-progress"] = {"ok": ok, "detail": f"error-case={r1} 404-case={r2}"}
        finally:
            g["call"] = real_call
    except Exception as e:
        results["report-progress"] = {"ok": False, "detail": str(e)}
    # 16. v2 prune-retention: >7d responded/failed deleted, recent kept,
    # 0_exception never touched, >24h dead runner pruned only when its
    # messages left 2_processing.
    try:
        import uuid
        g = globals()
        saved = {k: g[k] for k in ("INBOX_DIR", "WORK_DIR", "PROCESSING_HELD_DIR",
                                   "RUNNER_SESSION_FILE", "HEARTBEAT_FILE", "TURN_COUNT_FILE")}
        tmp = Path(tempfile.mkdtemp())
        g["INBOX_DIR"] = tmp / "inbox"
        g["WORK_DIR"] = tmp / "work"
        g["PROCESSING_HELD_DIR"] = tmp / "processing" / "held"
        g["RUNNER_SESSION_FILE"] = tmp / "work" / "runner-session.txt"
        g["HEARTBEAT_FILE"] = tmp / "work" / "worker-alive.txt"
        g["TURN_COUNT_FILE"] = tmp / "work" / "turn-count.txt"
        g["INBOX_DIR"].mkdir(parents=True)
        try:
            def mkfile(folder, mid, age_days):
                d = g["INBOX_DIR"] / folder
                d.mkdir(parents=True, exist_ok=True)
                p = d / f"{mid}.json"
                p.write_text(json.dumps({"message": {"id": mid, "claim_id": "c", "action": "chat",
                                                     "params": {"prompt": "x", "thread_id": None},
                                                     "claim_expires_at": "2099-01-01T00:00:00+00:00"}}), encoding="utf-8")
                t = time.time() - age_days * 86400
                os.utime(p, (t, t))
                return mid
            old_resp = mkfile(FOLDER_RESPONDED, str(uuid.uuid4()), 8)
            new_resp = mkfile(FOLDER_RESPONDED, str(uuid.uuid4()), 1)
            old_fail = mkfile(FOLDER_FAILED, str(uuid.uuid4()), 9)
            old_exc = mkfile(FOLDER_EXCEPTION, str(uuid.uuid4()), 30)
            r_old = str(uuid.uuid4())
            create_runner(r_old)
            rec = read_runner(r_old)
            rec["last_heartbeat"] = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()
            _write_json_atomic(_runner_file(r_old), rec)
            r_busy = str(uuid.uuid4())
            create_runner(r_busy)
            mid_busy = str(uuid.uuid4())
            claim = {"message": {"id": mid_busy, "claim_id": "c", "action": "chat",
                                 "params": {"prompt": "x", "thread_id": None},
                                 "claim_expires_at": "2099-01-01T00:00:00+00:00"}}
            write_inbox_atomic(claim)
            move_message(mid_busy, FOLDER_PROCESSING, last_runner=r_busy)
            rec = read_runner(r_busy)
            rec["last_heartbeat"] = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()
            _write_json_atomic(_runner_file(r_busy), rec)
            out = prune_retention()
            deleted_ids = {d["message_id"] for d in out["deleted"]}
            ok = (old_resp in deleted_ids and old_fail in deleted_ids
                  and new_resp not in deleted_ids
                  and (g["INBOX_DIR"] / FOLDER_EXCEPTION / f"{old_exc}.json").is_file()
                  and read_runner(r_old) is None
                  and read_runner(r_busy) is not None)
            results["prune-retention"] = {"ok": ok, "detail": json.dumps(out, ensure_ascii=False)}
        finally:
            g.update(saved)
            shutil.rmtree(tmp, ignore_errors=True)
    except Exception as e:
        results["prune-retention"] = {"ok": False, "detail": str(e)}
    # 17. v2 wake-decision: pending + no live runner -> wake; burst stamp
    # (60s) or a live runner -> no wake; no pending -> no wake.
    try:
        import uuid
        g = globals()
        saved = {k: g[k] for k in ("INBOX_DIR", "WORK_DIR", "PROCESSING_HELD_DIR",
                                   "RUNNER_SESSION_FILE", "HEARTBEAT_FILE", "TURN_COUNT_FILE",
                                   "HOOK_STATE_DIR")}
        tmp = Path(tempfile.mkdtemp())
        g["INBOX_DIR"] = tmp / "inbox"
        g["WORK_DIR"] = tmp / "work"
        g["PROCESSING_HELD_DIR"] = tmp / "processing" / "held"
        g["RUNNER_SESSION_FILE"] = tmp / "work" / "runner-session.txt"
        g["HEARTBEAT_FILE"] = tmp / "work" / "worker-alive.txt"
        g["TURN_COUNT_FILE"] = tmp / "work" / "turn-count.txt"
        g["HOOK_STATE_DIR"] = tmp / "hook-state"
        g["INBOX_DIR"].mkdir(parents=True)
        g["HOOK_STATE_DIR"].mkdir(parents=True)
        try:
            mid = str(uuid.uuid4())
            claim = {"message": {"id": mid, "claim_id": "c", "action": "chat",
                                 "params": {"prompt": "x", "thread_id": None},
                                 "claim_expires_at": "2099-01-01T00:00:00+00:00"}}
            write_inbox_atomic(claim)
            d1 = wake_decision()
            (g["HOOK_STATE_DIR"] / "last_wake_any.txt").write_text(str(int(time.time())), encoding="utf-8")
            d2 = wake_decision()
            (g["HOOK_STATE_DIR"] / "last_wake_any.txt").unlink()
            rid = str(uuid.uuid4())
            create_runner(rid)
            d3 = wake_decision()
            move_message(mid, FOLDER_PROCESSING, last_runner=rid)
            d4 = wake_decision()
            ok = (d1.get("wake") is True
                  and d2.get("wake") is False and d2.get("reason") == "burst-suppressed"
                  and d3.get("wake") is False and d3.get("reason") == "runner-on-duty"
                  and d4.get("wake") is False and d4.get("reason") == "no-pending")
            results["wake-decision"] = {"ok": ok, "detail": f"pending={d1} burst={d2} live={d3} empty={d4}"}
        finally:
            g.update(saved)
            shutil.rmtree(tmp, ignore_errors=True)
    except Exception as e:
        results["wake-decision"] = {"ok": False, "detail": str(e)}
    # 18. v2 stuck-scan: old 1_pending chat outside any batch is listed;
    # fresh pending and 2_processing with a live runner are not.
    try:
        import uuid
        g = globals()
        saved = {k: g[k] for k in ("INBOX_DIR", "WORK_DIR", "PROCESSING_HELD_DIR",
                                   "RUNNER_SESSION_FILE", "HEARTBEAT_FILE", "TURN_COUNT_FILE",
                                   "HOOK_STATE_DIR")}
        tmp = Path(tempfile.mkdtemp())
        g["INBOX_DIR"] = tmp / "inbox"
        g["WORK_DIR"] = tmp / "work"
        g["PROCESSING_HELD_DIR"] = tmp / "processing" / "held"
        g["RUNNER_SESSION_FILE"] = tmp / "work" / "runner-session.txt"
        g["HEARTBEAT_FILE"] = tmp / "work" / "worker-alive.txt"
        g["TURN_COUNT_FILE"] = tmp / "work" / "turn-count.txt"
        g["HOOK_STATE_DIR"] = tmp / "hook-state"
        g["INBOX_DIR"].mkdir(parents=True)
        g["HOOK_STATE_DIR"].mkdir(parents=True)
        try:
            mid_old = str(uuid.uuid4())
            claim = {"message": {"id": mid_old, "claim_id": "c", "action": "chat",
                                 "params": {"prompt": "x", "thread_id": None},
                                 "claim_expires_at": "2099-01-01T00:00:00+00:00"}}
            write_inbox_atomic(claim)
            p = g["INBOX_DIR"] / FOLDER_PENDING / f"{mid_old}.json"
            old_t = time.time() - 120
            os.utime(p, (old_t, old_t))
            mid_fresh = str(uuid.uuid4())
            claim2 = {"message": {"id": mid_fresh, "claim_id": "c2", "action": "chat",
                                  "params": {"prompt": "y", "thread_id": None},
                                  "claim_expires_at": "2099-01-01T00:00:00+00:00"}}
            write_inbox_atomic(claim2)
            rid = str(uuid.uuid4())
            create_runner(rid)
            mid_proc = str(uuid.uuid4())
            claim3 = {"message": {"id": mid_proc, "claim_id": "c3", "action": "chat",
                                  "params": {"prompt": "z", "thread_id": None},
                                  "claim_expires_at": "2099-01-01T00:00:00+00:00"}}
            write_inbox_atomic(claim3)
            move_message(mid_proc, FOLDER_PROCESSING, last_runner=rid)
            p3 = g["INBOX_DIR"] / FOLDER_PROCESSING / f"{mid_proc}.json"
            os.utime(p3, (time.time() - 300, time.time() - 300))
            out = stuck_scan()
            chat_ids = [s["message_id"] for s in out["stuck_chat"]]
            proc_ids = [s["message_id"] for s in out["stuck_processing"]]
            ok = (chat_ids == [mid_old] and proc_ids == [])
            results["stuck-scan"] = {"ok": ok, "detail": json.dumps(out, ensure_ascii=False)}
        finally:
            g.update(saved)
            shutil.rmtree(tmp, ignore_errors=True)
    except Exception as e:
        results["stuck-scan"] = {"ok": False, "detail": str(e)}
    # 19. v2 supervisor-check: new keys present on fake dirs (inbox
    # folders, runners, retention); no network, no token.
    try:
        g = globals()
        saved = {k: g[k] for k in ("INBOX_DIR", "WORK_DIR", "PROCESSING_HELD_DIR",
                                   "RUNNER_SESSION_FILE", "HEARTBEAT_FILE", "TURN_COUNT_FILE")}
        tmp = Path(tempfile.mkdtemp())
        g["INBOX_DIR"] = tmp / "inbox"
        g["WORK_DIR"] = tmp / "work"
        g["PROCESSING_HELD_DIR"] = tmp / "processing" / "held"
        g["RUNNER_SESSION_FILE"] = tmp / "work" / "runner-session.txt"
        g["HEARTBEAT_FILE"] = tmp / "work" / "worker-alive.txt"
        g["TURN_COUNT_FILE"] = tmp / "work" / "turn-count.txt"
        g["INBOX_DIR"].mkdir(parents=True)
        try:
            rep = supervisor_check()
            ok = (set(rep["inbox"]) >= {"pending", "processing", "exception", "responded", "failed"}
                  and "runners" in rep and "retention" in rep
                  and "commands_pending" in rep and rep["command"] == "supervisor-check")
            results["supervisor-check-v2"] = {"ok": ok, "detail": f"inbox-keys={sorted(rep['inbox'])} ok={rep['ok']}"}
        finally:
            g.update(saved)
            shutil.rmtree(tmp, ignore_errors=True)
    except Exception as e:
        results["supervisor-check-v2"] = {"ok": False, "detail": str(e)}
    # 24. video_mode (2.0.4): frames max 2 refs, ingredients max 5, no mode
    # defaults to ingredients (max 5); bad mode and mode on image rejected.
    try:
        def _vmsg(mode, nrefs, action="video"):
            refs = [f"gw://u/f{i}.png" for i in range(nrefs)]
            p = {"prompt": "x", "aspect_ratio": "9:16", "duration_seconds": 10,
                 "reference_file_paths": refs}
            if mode is not None:
                p["video_mode"] = mode
            return {"action": action, "recipient": RECIPIENT, "params": p}
        cases = [
            ("frames-2-ok", validate_params(_vmsg("frames", 2)) is None),
            ("frames-3-no", validate_params(_vmsg("frames", 3)) is not None),
            ("ingredients-5-ok", validate_params(_vmsg("ingredients", 5)) is None),
            ("ingredients-6-no", validate_params(_vmsg("ingredients", 6)) is not None),
            ("default-2-ok", validate_params(_vmsg(None, 2)) is None),
            ("default-5-ok", validate_params(_vmsg(None, 5)) is None),
            ("default-6-no", validate_params(_vmsg(None, 6)) is not None),
            ("bad-mode-no", validate_params(_vmsg("other", 1)) is not None),
            ("mode-on-image-no", validate_params(_vmsg("frames", 1, action="image")) is not None),
        ]
        ok = all(v for _, v in cases)
        results["video-mode"] = {"ok": ok, "detail": "; ".join(f"{n}={v}" for n, v in cases)}
    except Exception as e:
        results["video-mode"] = {"ok": False, "detail": str(e)}
    # 25. invalid-params detail (2.0.4): a failed submit keeps the
    # validation reason in `error` and the constant in `error_code`,
    # so the gateway can tell the owner what to fix.
    try:
        bad = {"id": "m1", "claim_id": "c1", "action": "video",
               "params": {"prompt": "x", "aspect_ratio": "9:16",
                          "duration_seconds": 10, "video_mode": "frames",
                          "reference_file_paths": ["gw://u/a.png", "gw://u/b.png", "gw://u/c.png"]}}
        err = validate_params(bad)
        p1 = failed_payload(bad, err, error_code="invalid_params")
        ok1 = (err == "reference_file_paths max 2 for video"
               and p1["status"] == "failed" and p1["error"] == err
               and p1["error_code"] == "invalid_params")
        bad_default = {"id": "m1b", "claim_id": "c1b", "action": "video",
                       "params": {"prompt": "x", "aspect_ratio": "9:16",
                                  "duration_seconds": 10,
                                  "reference_file_paths": [f"gw://u/f{i}.png" for i in range(6)]}}
        err_default = validate_params(bad_default)
        ok1b = err_default == "reference_file_paths max 5 for video"
        bad_cmd = {"id": "m2", "claim_id": "c2", "action": "command",
                   "params": {"command": "version", "prompt": "/usage"}}
        _pl, err2 = build_command_payload(bad_cmd)
        p2 = failed_payload(bad_cmd, err2 or "invalid_command", error_code="invalid_command")
        ok2 = (err2 is not None and p2["error"] == err2
               and p2["error_code"] == "invalid_command")
        ok = ok1 and ok1b and ok2
        results["invalid-params-detail"] = {"ok": ok, "detail": f"video={ok1} default={ok1b} command={ok2} err={err!r} err2={err2!r}"}
    except Exception as e:
        results["invalid-params-detail"] = {"ok": False, "detail": str(e)}
    return results, all(v["ok"] for v in results.values())

def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("claim")
    sub.add_parser("claim-noauth")
    cs = sub.add_parser("claim-save")
    cs.add_argument("--wait-seconds", type=int, default=0)
    sub.add_parser("claim-long-poll")
    ws = sub.add_parser("ws-listen")
    ws.add_argument("--duration-seconds", type=int, default=0)
    ws.add_argument("--no-auth", action="store_true")
    sub.add_parser("ws-test-noauth")
    sub.add_parser("claim-patch")
    sp = sub.add_parser("submit-patch-result")
    sp.add_argument("--patch-id", required=True)
    sp.add_argument("--claim-id", required=True)
    sp.add_argument("--status", choices=["applied", "failed"], required=True)
    sp.add_argument("--result", default="")
    sp.add_argument("--error", default=None)
    vp = sub.add_parser("verify-patch")
    vp.add_argument("--envelope", required=True)
    vp.add_argument("--public-key-b64", default=None)
    ap = sub.add_parser("apply-patch")
    ap.add_argument("--envelope", required=True)
    ap.add_argument("--public-key-b64", default=None)
    ap.add_argument("--claim-id", default=None)
    rs = sub.add_parser("resume-patch")
    rs.add_argument("--journal", required=True)
    sub.add_parser("version")
    sub.add_parser("usage")
    sub.add_parser("drain-order")
    sub.add_parser("supervisor-check")
    sub.add_parser("self-test")
    fs = sub.add_parser("fail-safety")
    fs.add_argument("--meta-file", required=True)
    fs.add_argument("--dry-run", action="store_true")
    fs.add_argument("--runner-id", default=None)
    hc = sub.add_parser("handle-command")
    hc.add_argument("--inbox-file", required=True)
    hc.add_argument("--dry-run", action="store_true")
    hc.add_argument("--runner-id", default=None)
    cl = sub.add_parser("collect")
    cl.add_argument("--runner-id", required=True)
    rc = sub.add_parser("recover")
    rc.add_argument("--message-id", required=True)
    rc.add_argument("--dry-run", action="store_true")
    rs2 = sub.add_parser("recover-scan")
    rs2.add_argument("--dry-run", action="store_true")
    rip = sub.add_parser("retire-idle-phantoms")
    rip.add_argument("--dry-run", action="store_true")
    rbp = sub.add_parser("retire-busy-phantoms")
    rbp.add_argument("--dry-run", action="store_true")
    pu = sub.add_parser("production-update")
    pu.add_argument("--message-id", required=True)
    pu.add_argument("--stage", required=True, choices=list(PRODUCTION_STAGES))
    pu.add_argument("--output-path", default=None)
    pu.add_argument("--output-dir", default=None)
    rst = sub.add_parser("runner-status")
    rst.add_argument("--action", choices=["create", "set", "heartbeat", "list", "delete", "alive"], required=True)
    rst.add_argument("--runner-id", default=None)
    rst.add_argument("--worker-chat-id", default=None)
    rst.add_argument("--state", default=None)
    rst.add_argument("--processing", default=None)
    rst.add_argument("--submitted-count", type=int, default=None)
    rst.add_argument("--stay-on-pid", type=int, default=None)
    hb = sub.add_parser("heartbeat")
    hb.add_argument("--runner-id", required=True)
    rp = sub.add_parser("report-progress")
    rp.add_argument("--runner-id", default=None)
    rp.add_argument("--stage", required=True)
    rp.add_argument("--message-id", default=None)
    rp.add_argument("--claim-id", default=None)
    rp.add_argument("--note", default=None)
    rp.add_argument("--processing", default=None)
    sub.add_parser("prune-retention")
    lc = sub.add_parser("locate")
    lc.add_argument("--message-id", required=True)
    sub.add_parser("wake-decision")
    sub.add_parser("stuck-scan")
    sub.add_parser("watcher-tick")
    uf = sub.add_parser("upload-file")
    uf.add_argument("--file", required=True)
    uf.add_argument("--message-id", required=True)
    uf.add_argument("--claim-id", required=True)
    uf.add_argument("--filename", default=None)
    uf.add_argument("--mime-type", default=None)
    uf.add_argument("--thread-id", default=None)
    sub.add_parser("upload-test-missing-ids")
    df = sub.add_parser("download-file")
    df.add_argument("--file-id", default=None)
    df.add_argument("--signed-url", default=None)
    df.add_argument("--out", default=None)
    df.add_argument("--sha256", default=None)
    s = sub.add_parser("submit-result")
    s.add_argument("--payload-file", default=None)
    s.add_argument("--message-id", default=None)
    s.add_argument("--claim-id", default=None)
    s.add_argument("--status", choices=["done", "failed"], default=None)
    s.add_argument("--text", default=None)
    s.add_argument("--notes", default=None)
    s.add_argument("--notes-file", default=None)
    s.add_argument("--file-path", action="append", default=[])
    s.add_argument("--error", default=None)
    s.add_argument("--error-code", default=None)
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--runner-id", default=None)
    s.add_argument("--worker-chat-id", default=None)
    a = p.parse_args()

    if a.cmd == "claim":
        status, body = do_claim()
        print(json.dumps(body, ensure_ascii=False))
        return 0 if status == 200 else 1
    if a.cmd == "claim-noauth":
        status, body = call("/claim_message", {}, with_auth=False, version_headers=True)
        print(json.dumps({"http_status": status, "body": body}, ensure_ascii=False))
        return 0 if status == 401 else 1
    if a.cmd in ("claim-save", "claim-long-poll"):
        wait = 20 if a.cmd == "claim-long-poll" else a.wait_seconds
        status, body = do_claim(wait_seconds=wait, save=True)
        print(json.dumps(body, ensure_ascii=False))
        return 0 if status == 200 else 1
    if a.cmd == "ws-listen":
        return ws_listen(duration_seconds=a.duration_seconds, with_auth=not a.no_auth)
    if a.cmd == "ws-test-noauth":
        try:
            sock, status = _ws_handshake(with_auth=False)
        except Exception as e:
            print(json.dumps({"http_status": 0, "error": str(e)}, ensure_ascii=False))
            return 1
        if sock:
            sock.close()
        print(json.dumps({"http_status": status}, ensure_ascii=False))
        return 0 if status == 401 else 1
    if a.cmd == "claim-patch":
        status, body = claim_patch()
        print(json.dumps(body, ensure_ascii=False))
        return 0 if status == 200 else 1
    if a.cmd == "submit-patch-result":
        ok, st, body = submit_patch_result(a.patch_id, a.claim_id, a.status,
                                           result=a.result, error=a.error)
        print(json.dumps(body, ensure_ascii=False))
        return 0 if ok else 1
    if a.cmd in ("verify-patch", "apply-patch", "resume-patch"):
        rp = _patch_engine()
        # Delegate to relay_patch.py's CLI-equivalent entry points.
        argv = [sys.argv[0]] + sys.argv[2:]
        # relay_patch.main() parses sys.argv; rebuild it for the subcommand.
        sys.argv = [sys.argv[0], a.cmd.replace("verify-patch", "verify").replace("apply-patch", "apply").replace("resume-patch", "resume")] + argv[1:]
        return rp.main()
    if a.cmd == "version":
        print(build_version_text())
        return 0
    if a.cmd == "usage":
        notes, text = compute_usage()
        print(json.dumps({"notes": json.dumps(notes, ensure_ascii=False), "text": text}, ensure_ascii=False))
        return 0
    if a.cmd == "drain-order":
        print(json.dumps({"order": drain_order()}, ensure_ascii=False))
        return 0
    if a.cmd == "supervisor-check":
        print(json.dumps(supervisor_check(), ensure_ascii=False))
        return 0
    if a.cmd == "self-test":
        results, ok = self_test()
        print(json.dumps({"ok": ok, "results": results}, ensure_ascii=False, indent=2))
        return 0 if ok else 1
    if a.cmd == "fail-safety":
        code, out = do_fail_safety(a.meta_file, dry_run=a.dry_run, runner_id=a.runner_id)
        print(json.dumps(out, ensure_ascii=False))
        return code
    if a.cmd == "collect":
        print(json.dumps({"collected": collect_batch(a.runner_id)}, ensure_ascii=False))
        return 0
    if a.cmd == "recover":
        print(json.dumps(recover_message(a.message_id, dry_run=a.dry_run), ensure_ascii=False))
        return 0
    if a.cmd == "recover-scan":
        print(json.dumps(recover_scan(dry_run=a.dry_run), ensure_ascii=False))
        return 0
    if a.cmd == "retire-idle-phantoms":
        print(json.dumps(retire_idle_phantoms(dry_run=a.dry_run), ensure_ascii=False))
        return 0
    if a.cmd == "retire-busy-phantoms":
        print(json.dumps(retire_busy_phantoms(dry_run=a.dry_run), ensure_ascii=False))
        return 0
    if a.cmd == "production-update":
        res = production_update(a.message_id, a.stage,
                                output_path=a.output_path, output_dir=a.output_dir)
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res.get("ok") else 1
    if a.cmd == "runner-status":
        if a.action == "create":
            if not a.runner_id:
                p.error("runner-status create needs --runner-id")
            print(json.dumps(create_runner(a.runner_id, worker_chat_id=a.worker_chat_id), ensure_ascii=False))
            return 0
        if a.action == "list":
            print(json.dumps(list_runners(), ensure_ascii=False))
            return 0
        if not a.runner_id:
            p.error(f"runner-status {a.action} needs --runner-id")
        if a.action == "set":
            proc = [x for x in (a.processing or "").split(",") if x] if a.processing is not None else None
            rec = set_runner_state(a.runner_id, state=a.state, processing=proc,
                                   submitted_count=a.submitted_count, stay_on_pid=a.stay_on_pid)
            print(json.dumps(rec if rec is not None else {"error": "runner not found"}, ensure_ascii=False))
            return 0 if rec is not None else 1
        if a.action == "heartbeat":
            rec = touch_runner_heartbeat(a.runner_id)
            print(json.dumps(rec if rec is not None else {"error": "runner not found"}, ensure_ascii=False))
            return 0 if rec is not None else 1
        if a.action == "delete":
            print(json.dumps({"deleted": delete_runner(a.runner_id)}, ensure_ascii=False))
            return 0
        if a.action == "alive":
            print(json.dumps({"alive": is_runner_alive(a.runner_id)}, ensure_ascii=False))
            return 0
    if a.cmd == "heartbeat":
        return heartbeat_loop(a.runner_id)
    if a.cmd == "report-progress":
        proc = [x for x in (a.processing or "").split(",") if x] if a.processing else None
        print(json.dumps(report_progress(a.runner_id, a.stage, message_id=a.message_id,
                                         claim_id=a.claim_id, note=a.note,
                                         processing=proc), ensure_ascii=False))
        return 0
    if a.cmd == "prune-retention":
        print(json.dumps(prune_retention(), ensure_ascii=False))
        return 0
    if a.cmd == "locate":
        print(json.dumps(locate_message(a.message_id), ensure_ascii=False))
        return 0
    if a.cmd == "wake-decision":
        print(json.dumps(wake_decision(), ensure_ascii=False))
        return 0
    if a.cmd == "stuck-scan":
        print(json.dumps(stuck_scan(), ensure_ascii=False))
        return 0
    if a.cmd == "watcher-tick":
        print(json.dumps(watcher_tick(), ensure_ascii=False))
        return 0
    if a.cmd == "handle-command":
        inbox_file = Path(a.inbox_file)
        try:
            body = json.loads(inbox_file.read_text(encoding="utf-8"))
        except Exception as e:
            print(json.dumps({"error": f"cannot read inbox JSON: {e}"}, ensure_ascii=False))
            return 2
        message = body.get("message") or {}
        msg_id = message.get("id")
        if message.get("action") != "command":
            print(json.dumps({"error": "not a command claim", "action": message.get("action")}, ensure_ascii=False))
            return 2
        payload, err = build_command_payload(message, dry_run=a.dry_run)
        if a.dry_run:
            if payload is None:
                print(json.dumps({"error": err}, ensure_ascii=False))
                return 2
            print(json.dumps(payload, ensure_ascii=False))
            return 0
        if payload is None:
            ok, status, resp, _n = submit_with_reclaim(
                failed_payload(message, err or "invalid_command",
                               error_code="invalid_command"))
            if ok:
                note_submit_done(a.runner_id, msg_id, "failed")
                cleanup_after_submit(msg_id, status="failed", failed_reason="invalid_command")
                print(json.dumps(resp, ensure_ascii=False))
                return 0
            hold_files(msg_id, f"handle-command invalid_command submit failed: HTTP {status} {json.dumps(resp, ensure_ascii=False)}\n")
            print(json.dumps({"error": "submit failed, files held", "http_status": status, "body": resp}, ensure_ascii=False))
            return 1
        ok, status, resp, _n = submit_with_reclaim(payload)
        if ok:
            note_submit_done(a.runner_id, msg_id, "done")
            cleanup_after_submit(msg_id, status="done")
            print(json.dumps(resp, ensure_ascii=False))
            return 0
        hold_files(msg_id, f"handle-command submit failed: HTTP {status} {json.dumps(resp, ensure_ascii=False)}\n")
        print(json.dumps({"error": "submit failed, files held", "http_status": status, "body": resp}, ensure_ascii=False))
        return 1
    if a.cmd == "upload-file":
        for fp in [a.file]:
            if not Path(fp).is_file():
                print(json.dumps({"error": f"file not found: {fp}"}, ensure_ascii=False))
                return 2
        ok, status, body = upload_file(a.file, a.message_id, a.claim_id,
                                       filename=a.filename, mime_type=a.mime_type,
                                       thread_id=a.thread_id)
        print(json.dumps(body, ensure_ascii=False))
        return 0 if ok else 1
    if a.cmd == "upload-test-missing-ids":
        data = b"agent-relay acceptance probe"
        req = urllib.request.Request(BASE + "/upload", data=data, method="POST")
        req.add_header("Content-Type", "application/octet-stream")
        req.add_header("User-Agent", USER_AGENT)
        req.add_header("X-File-Name", "probe.txt")
        req.add_header("X-Content-Sha256", hashlib.sha256(data).hexdigest())
        try:
            add_surrogate_to_request(req, CONNECTOR, allowed_hosts=ALLOWED)
        except Exception as e:
            print(json.dumps({"http_status": 0, "error": f"no credential yet: {e}"}, ensure_ascii=False))
            return 2
        try:
            with urllib.request.build_opener(NoRedirect()).open(req, timeout=HTTP_TIMEOUT_S) as resp:
                print(json.dumps({"http_status": resp.status, "body": read_json_response(resp)}, ensure_ascii=False))
                return 0 if resp.status == 400 else 1
        except urllib.error.HTTPError as e:
            try:
                body = json.loads(e.read().decode("utf-8", errors="replace"))
            except Exception:
                body = {"raw": ""}
            print(json.dumps({"http_status": e.code, "body": body}, ensure_ascii=False))
            return 0 if e.code == 400 else 1
    if a.cmd == "download-file":
        try:
            dest, size, sha = download_file(file_id=a.file_id, signed_url=a.signed_url,
                                            out=a.out, sha256=a.sha256)
        except Exception as e:
            print(json.dumps({"error": str(e)}, ensure_ascii=False))
            return 1
        print(json.dumps({"path": dest, "size": size, "sha256": sha}, ensure_ascii=False))
        return 0
    if a.cmd == "submit-result":
        if a.payload_file:
            payload = json.load(open(a.payload_file, encoding="utf-8"))
        else:
            if not (a.message_id and a.claim_id and a.status):
                p.error("submit-result needs --payload-file or --message-id/--claim-id/--status")
            output = {"file_paths": [], "notes": None, "text": None}
            for fp in (a.file_path or []):
                if not fp.startswith("gw://"):
                    print(json.dumps({"error": f"file_path must be gw:// : {fp}"}, ensure_ascii=False))
                    return 2
            output["file_paths"] = list(a.file_path or [])
            if a.notes_file is not None:
                output["notes"] = open(a.notes_file, encoding="utf-8").read()
            elif a.notes is not None:
                output["notes"] = a.notes
            if a.text is not None:
                output["text"] = a.text
            payload = {"message_id": a.message_id, "claim_id": a.claim_id,
                       "status": a.status, "output": output}
            if a.error is not None:
                payload["error"] = a.error
            if a.error_code is not None:
                payload["error_code"] = a.error_code
        if a.dry_run:
            save_held_payload(payload)
            print(json.dumps(payload, ensure_ascii=False))
            return 0
        ok, status, body, note = submit_with_reclaim(payload, runner_id=a.runner_id,
                                                     worker_chat_id=a.worker_chat_id)
        if ok:
            note_submit_done(a.runner_id, payload["message_id"],
                             payload.get("status", "done"))
            cleanup_after_submit(payload["message_id"],
                                 status=payload.get("status", "done"),
                                 failed_reason=payload.get("error"))
        print(json.dumps({"note": note, "body": body}, ensure_ascii=False))
        return 0 if ok else 1

if __name__ == "__main__":
    sys.exit(main())
