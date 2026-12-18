"""Relay lib: runner. Split out of relay.py in 2.1.0-dev.

No behaviour change. Cross-module calls use lazy imports inside
functions to avoid import cycles; config values are refreshed from
relay_lib.config at call time so tests swapping config paths see them.
"""
import argparse, base64, fcntl, hashlib, json, os, random, re, shutil, socket, ssl, struct, subprocess, sys, tempfile, time, urllib.error, urllib.parse, urllib.request, uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from relay_lib.config import *  # noqa: F401,F403
from relay_lib.config import _DOTENV, _env, _env_int, _env_int_list, _env_list, _load_dotenv, _parse_dotenv_file, _read_state_value, _state_file_path, _worker_chat_id, _main_chat_id  # noqa: F401
from relay_lib import config as _cfg  # noqa: F401
__all__ = ['_set_inbox_dir', 'collect_batch', '_init_production_record', 'production_update', 'wait_output', 'detect_completed_output', '_completed_output_candidate', 'production_reuse_decision', 'hold_files', 'cleanup_after_submit', 'save_held_payload', '_runner_dir', '_runner_file', '_runner_lock', 'read_runner', '_update_runner', 'create_runner', 'set_runner_state', 'touch_runner_heartbeat', 'delete_runner', '_heartbeat_age_s', '_is_wedged_rec', 'is_runner_wedged', '_runner_last_progress_s', '_worker_alive_age_s', '_current_runner_uuid', '_wait_for_work_running', '_is_idle_phantom_rec', 'is_runner_idle_phantom', '_production_update_age_s', '_is_busy_phantom_rec', 'is_runner_busy_phantom', '_is_alive_rec', 'is_runner_alive', 'live_runners', 'list_runners', 'note_submit_done', 'heartbeat_loop', '_retire_phantom_runner', '_retire_wedged_runner', '_retire_busy_phantom_runner', 'recover_message', 'recover_scan', 'retire_idle_phantoms', 'retire_busy_phantoms', 'retire_orphan_runners', 'report_progress', 'prune_retention', '_read_wake_stamp', 'wake_decision', 'stuck_scan', 'watcher_tick', 'kill_workers', 'clean_relay']

def _set_inbox_dir(path):
    """Point the inbox at a different dir (self-test / tests tmp dirs).
    Keeps relay.py's INBOX_DIR global and relay_lib.config.INBOX_DIR in
    sync: the moved inbox functions read INBOX_DIR from the config
    module, the functions still in this file read this file's global."""
    globals()["INBOX_DIR"] = path
    _cfg.INBOX_DIR = path
    _relay = sys.modules.get("relay")
    if _relay is not None:
        _relay.__dict__["INBOX_DIR"] = path

def collect_batch(runner_id):
    """Batch collect (v2, spec §6.4): move every file in 1_pending/ to
    2_processing/ in drain order, tagging each sidecar with last_runner.
    Files that vanished (another runner collected first) are skipped
    silently. Returns the list of collected message ids. When non-empty,
    the runner's state becomes processing with the collected list."""
    FOLDER_PENDING = _cfg.FOLDER_PENDING  # refresh from config at call time
    FOLDER_PROCESSING = _cfg.FOLDER_PROCESSING  # refresh from config at call time
    INBOX_DIR = _cfg.INBOX_DIR  # refresh from config at call time
    from relay_lib.inbox import drain_order
    from relay_lib.inbox import move_message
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

def _init_production_record(mid):
    """Pre-declare a claimed message's production record at collect
    time (pending -> processing). Resource actions get their output dir
    up front (RELAY_LOCAL_ROOT/<message_id>); pure chat gets None and
    sets it later via production-update when it turns out to need a
    file. Never clobbers an existing record: a re-collected message
    (recovered after a phantom death) keeps the record its first
    runner wrote, so the new runner can reuse it."""
    RELAY_LOCAL_ROOT = _cfg.RELAY_LOCAL_ROOT  # refresh from config at call time
    RESOURCE_ACTIONS = _cfg.RESOURCE_ACTIONS  # refresh from config at call time
    from relay_lib.inbox import read_meta
    from relay_lib.inbox import update_meta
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
    PRODUCTION_STAGES = _cfg.PRODUCTION_STAGES  # refresh from config at call time
    from relay_lib.inbox import find_message
    from relay_lib.inbox import read_meta
    from relay_lib.inbox import update_meta
    if stage not in PRODUCTION_STAGES:
        return {"ok": False, "error": f"unknown stage: {stage}"}
    folder, _p, _m = find_message(mid)
    if folder is None:
        return {"ok": False, "error": "message not found"}
    meta = read_meta(mid) or {}
    prod = dict(meta.get("production") or {})
    if stage == "generating":
        resolved_dir = (output_dir or prod.get("output_dir")
                        or (str(Path(output_path).parent) if output_path else None))
        if not resolved_dir:
            return {"ok": False,
                    "error": "output_dir_required_for_generating",
                    "message_id": mid}
        if prod.get("stage") != "generating" or not prod.get("generating_since"):
            prod["generating_since"] = datetime.now(timezone.utc).isoformat()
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

def _parse_iso_ts(value):
    try:
        dt = datetime.fromisoformat(str(value)) if value else None
    except Exception:
        return None
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()

def _completed_output_candidate(mid, stable_secs=None, allow_existing=False):
    """Newest complete media file in recorded output_dir for a message
    still at generating, or None. Non-empty, created no earlier than
    generating began (5s slack), untouched stable_secs. Reference/
    thumbnail artefacts ignored. (Async-media rescue 2026-12-18.)"""
    if stable_secs is None:
        stable_secs = _cfg.OUTPUT_STABLE_SECS
    from relay_lib.inbox import read_meta
    meta = read_meta(mid) or {}
    prod = meta.get("production") or {}
    if prod.get("stage") != "generating":
        return None
    output_dir = prod.get("output_dir")
    if not output_dir:
        return None
    root = Path(str(output_dir)).expanduser()
    if not root.is_dir():
        return None
    exts = _cfg.MEDIA_EXTENSIONS.get(meta.get("action"))
    if not exts:
        exts = (_cfg.MEDIA_EXTENSIONS["video"] + _cfg.MEDIA_EXTENSIONS["image"]
                + _cfg.MEDIA_EXTENSIONS["audio"])
    since = _parse_iso_ts(prod.get("generating_since") or prod.get("updated_at"))
    now = time.time()
    candidates = []
    for path in root.rglob("*"):
        try:
            if not path.is_file() or path.suffix.lower() not in exts:
                continue
            lowered = str(path).lower()
            if "thumbnail" in lowered or "reference" in path.name.lower():
                continue
            st = path.stat()
        except Exception:
            continue
        if st.st_size <= 0:
            continue
        if not allow_existing and since is not None and st.st_mtime < since - 5:
            continue
        if now - st.st_mtime < stable_secs:
            continue
        candidates.append((exts.index(path.suffix.lower()), -st.st_mtime, str(path)))
    if not candidates:
        return None
    candidates.sort()
    return candidates[0][2]

def detect_completed_output(mid, stable_secs=None, allow_existing=False):
    """Generating message with complete file on disk -> resource_ready."""
    path = _completed_output_candidate(mid, stable_secs=stable_secs,
                                       allow_existing=allow_existing)
    if not path:
        return None
    res = production_update(mid, "resource_ready", output_path=path)
    return path if res.get("ok") else None

def wait_output(mid, timeout_secs=900, poll_secs=15, stable_secs=None,
                output_dir=None):
    """Blocking in-turn wait for async media: records generating
    (output_dir required), polls, refreshes generating ~every 60s,
    records resource_ready on complete stable file. Worker runs this
    instead of ending turn for a background subagent handoff."""
    from relay_lib.inbox import read_meta
    meta = read_meta(mid) or {}
    prod = meta.get("production") or {}
    resolved_dir = output_dir or prod.get("output_dir")
    if prod.get("stage") == "resource_ready" and prod.get("output_path"):
        return {"ok": True, "message_id": mid,
                "output_path": prod["output_path"], "production": prod}
    res = production_update(mid, "generating", output_dir=resolved_dir)
    if not res.get("ok"):
        return res
    deadline = time.time() + max(0, timeout_secs)
    last_refresh = time.time()
    while True:
        path = detect_completed_output(mid, stable_secs=stable_secs,
                                       allow_existing=True)
        if path:
            meta = read_meta(mid) or {}
            return {"ok": True, "message_id": mid, "output_path": path,
                    "production": meta.get("production")}
        if time.time() >= deadline:
            return {"ok": False, "error": "wait_output_timeout",
                    "message_id": mid}
        if time.time() - last_refresh >= 60:
            production_update(mid, "generating", output_dir=resolved_dir)
            last_refresh = time.time()
        time.sleep(max(1, min(poll_secs, deadline - time.time())))

def production_reuse_decision(mid):
    """For a re-claimed message: reuse the already-produced resource
    ({"reuse": True, "output_path": ...} — the new runner only uploads
    + submits, never regenerates) when the production record says
    resource_ready AND the file still exists at output_path; otherwise
    {"reuse": False, "reason": ...} and the new runner regenerates
    from scratch. Never raises; a missing record or file means
    regenerate."""
    from relay_lib.inbox import read_meta
    meta = read_meta(mid) or {}
    prod = meta.get("production") or {}
    if prod.get("stage") == "generating":
        if detect_completed_output(mid):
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
    HELD_DIR = _cfg.HELD_DIR  # refresh from config at call time
    from relay_lib.inbox import find_message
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
    FOLDER_FAILED = _cfg.FOLDER_FAILED  # refresh from config at call time
    FOLDER_RESPONDED = _cfg.FOLDER_RESPONDED  # refresh from config at call time
    INBOX_DIR = _cfg.INBOX_DIR  # refresh from config at call time
    PROCESSING_HELD_DIR = _cfg.PROCESSING_HELD_DIR  # refresh from config at call time
    RELAY_LOCAL_ROOT = _cfg.RELAY_LOCAL_ROOT  # refresh from config at call time
    WORK_DIR = _cfg.WORK_DIR  # refresh from config at call time
    from relay_lib.inbox import move_message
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
    PROCESSING_HELD_DIR = _cfg.PROCESSING_HELD_DIR  # refresh from config at call time
    PROCESSING_HELD_DIR.mkdir(parents=True, exist_ok=True)
    held = PROCESSING_HELD_DIR / f"{payload.get('message_id')}.json"
    tmp = held.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.rename(tmp, held)
    return held

def _runner_dir():
    INBOX_DIR = _cfg.INBOX_DIR  # refresh from config at call time
    RUNNER_DIRNAME = _cfg.RUNNER_DIRNAME  # refresh from config at call time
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
    from relay_lib.inbox import _write_json_atomic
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
    RUNNER_SESSION_FILE = _cfg.RUNNER_SESSION_FILE  # refresh from config at call time
    TURN_COUNT_FILE = _cfg.TURN_COUNT_FILE  # refresh from config at call time
    WORKER_CHAT_ID = _cfg.WORKER_CHAT_ID  # refresh from config at call time
    WORK_DIR = _cfg.WORK_DIR  # refresh from config at call time
    load_state = _cfg.load_state  # refresh from config at call time
    from relay_lib.inbox import _write_json_atomic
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
                [sys.executable,
                 str(Path(__file__).resolve().parent.parent / "relay.py"),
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
    FOLDER_PROCESSING = _cfg.FOLDER_PROCESSING  # refresh from config at call time
    HEARTBEAT_STALE_SECS = _cfg.HEARTBEAT_STALE_SECS  # refresh from config at call time
    WEDGED_NO_PROGRESS_SECS = _cfg.WEDGED_NO_PROGRESS_SECS  # refresh from config at call time
    from relay_lib.inbox import _ids_in_folder
    from relay_lib.inbox import read_meta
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
    HEARTBEAT_FILE = _cfg.HEARTBEAT_FILE  # refresh from config at call time
    try:
        return time.time() - HEARTBEAT_FILE.stat().st_mtime
    except Exception:
        return None

def _current_runner_uuid():
    """Uuid in runner-session.txt, or None."""
    RUNNER_SESSION_FILE = _cfg.RUNNER_SESSION_FILE  # refresh from config at call time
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
    FOLDER_PROCESSING = _cfg.FOLDER_PROCESSING  # refresh from config at call time
    HEARTBEAT_STALE_SECS = _cfg.HEARTBEAT_STALE_SECS  # refresh from config at call time
    IDLE_PHANTOM_CURRENT_NO_PROGRESS_SECS = _cfg.IDLE_PHANTOM_CURRENT_NO_PROGRESS_SECS  # refresh from config at call time
    IDLE_PHANTOM_NONCURRENT_SECS = _cfg.IDLE_PHANTOM_NONCURRENT_SECS  # refresh from config at call time
    IDLE_PHANTOM_WORKER_ALIVE_STALE_SECS = _cfg.IDLE_PHANTOM_WORKER_ALIVE_STALE_SECS  # refresh from config at call time
    from relay_lib.inbox import _ids_in_folder
    from relay_lib.inbox import read_meta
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
    from relay_lib.inbox import read_meta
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
    BUSY_PHANTOM_NO_PROGRESS_SECS = _cfg.BUSY_PHANTOM_NO_PROGRESS_SECS  # refresh from config at call time
    FOLDER_PROCESSING = _cfg.FOLDER_PROCESSING  # refresh from config at call time
    HEARTBEAT_STALE_SECS = _cfg.HEARTBEAT_STALE_SECS  # refresh from config at call time
    from relay_lib.inbox import _ids_in_folder
    from relay_lib.inbox import read_meta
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
    HEARTBEAT_STALE_SECS = _cfg.HEARTBEAT_STALE_SECS  # refresh from config at call time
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
    BOOT_BRAKE_SECS = _cfg.BOOT_BRAKE_SECS  # refresh from config at call time
    HEARTBEAT_STALE_SECS = _cfg.HEARTBEAT_STALE_SECS  # refresh from config at call time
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
    TURN_COUNT_FILE = _cfg.TURN_COUNT_FILE  # refresh from config at call time
    from relay_lib.inbox import _write_json_atomic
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
    HEARTBEAT_INTERVAL_S = _cfg.HEARTBEAT_INTERVAL_S  # refresh from config at call time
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
    FOLDER_EXCEPTION = _cfg.FOLDER_EXCEPTION  # refresh from config at call time
    FOLDER_PENDING = _cfg.FOLDER_PENDING  # refresh from config at call time
    FOLDER_PROCESSING = _cfg.FOLDER_PROCESSING  # refresh from config at call time
    MAX_RETRIES = _cfg.MAX_RETRIES  # refresh from config at call time
    PINNED_NO_RECOVERY_MESSAGES = _cfg.PINNED_NO_RECOVERY_MESSAGES  # refresh from config at call time
    PRODUCTION_GRACE_SECS = _cfg.PRODUCTION_GRACE_SECS  # refresh from config at call time
    from relay_lib.inbox import find_message
    from relay_lib.inbox import move_message
    from relay_lib.inbox import read_meta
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
    if prod.get("stage") == "generating":
        prod_age = _production_update_age_s(mid)
        if prod_age is not None and prod_age >= _cfg.ASYNC_OUTPUT_STALE_SECS:
            detected = (_completed_output_candidate(mid) if dry_run
                        else detect_completed_output(mid))
            if detected:
                retries = int(meta.get("retries") or 0) + 1
                if dry_run:
                    return {"message_id": mid, "recovered": False,
                            "reason": "async-output-ready",
                            "would_move": FOLDER_PENDING,
                            "output_path": detected, "retries": retries}
                if retries > MAX_RETRIES:
                    move_message(mid, FOLDER_EXCEPTION, retries=retries,
                                 failed_reason="retry_exceeded")
                    dest = FOLDER_EXCEPTION
                else:
                    move_message(mid, FOLDER_PENDING, retries=retries,
                                 last_runner=None)
                    dest = FOLDER_PENDING
                if runner:
                    _retire_busy_phantom_runner(runner)
                return {"message_id": mid, "recovered": True, "dest": dest,
                        "reason": "async-output-ready",
                        "output_path": detected, "retries": retries,
                        "runner": runner}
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
    FOLDER_PROCESSING = _cfg.FOLDER_PROCESSING  # refresh from config at call time
    from relay_lib.inbox import _ids_in_folder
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
    FOLDER_PROCESSING = _cfg.FOLDER_PROCESSING  # refresh from config at call time
    WEDGED_NO_PROGRESS_SECS = _cfg.WEDGED_NO_PROGRESS_SECS  # refresh from config at call time
    from relay_lib.inbox import _ids_in_folder
    from relay_lib.inbox import read_meta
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
    from relay_lib.http import call  # lazy: avoid import cycle
    REPORT_PROGRESS_TIMEOUT_S = _cfg.REPORT_PROGRESS_TIMEOUT_S  # refresh from config at call time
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
    FOLDER_FAILED = _cfg.FOLDER_FAILED  # refresh from config at call time
    FOLDER_PROCESSING = _cfg.FOLDER_PROCESSING  # refresh from config at call time
    FOLDER_RESPONDED = _cfg.FOLDER_RESPONDED  # refresh from config at call time
    INBOX_DIR = _cfg.INBOX_DIR  # refresh from config at call time
    RETENTION_DAYS = _cfg.RETENTION_DAYS  # refresh from config at call time
    RUNNER_PRUNE_HOURS = _cfg.RUNNER_PRUNE_HOURS  # refresh from config at call time
    from relay_lib.inbox import _ids_in_folder
    from relay_lib.inbox import read_meta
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
    HOOK_STATE_DIR = _cfg.HOOK_STATE_DIR  # refresh from config at call time
    try:
        return int((HOOK_STATE_DIR / name).read_text(encoding="utf-8").strip() or 0) or None
    except Exception:
        return None

def wake_decision():
    """Should the claim hook wake a worker? Wake only when: pending
    exists AND no live runner AND no boot brake (240s, same batch still
    booting) AND no burst suppression (60s) AND at least one message not
    throttled (120s). Read-only; the hook stamps after waking."""
    BOOT_BRAKE_SECS = _cfg.BOOT_BRAKE_SECS  # refresh from config at call time
    BURST_WINDOW_SECS = _cfg.BURST_WINDOW_SECS  # refresh from config at call time
    WAKE_THROTTLE_SECS = _cfg.WAKE_THROTTLE_SECS  # refresh from config at call time
    from relay_lib.inbox import drain_order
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
    BOOT_BRAKE_SECS = _cfg.BOOT_BRAKE_SECS  # refresh from config at call time
    FOLDER_PENDING = _cfg.FOLDER_PENDING  # refresh from config at call time
    FOLDER_PROCESSING = _cfg.FOLDER_PROCESSING  # refresh from config at call time
    INBOX_DIR = _cfg.INBOX_DIR  # refresh from config at call time
    PROCESSING_HELD_DIR = _cfg.PROCESSING_HELD_DIR  # refresh from config at call time
    STUCK_CHAT_AGE_S = _cfg.STUCK_CHAT_AGE_S  # refresh from config at call time
    STUCK_PROCESSING_AGE_S = _cfg.STUCK_PROCESSING_AGE_S  # refresh from config at call time
    from relay_lib.inbox import _ids_in_folder
    from relay_lib.inbox import read_meta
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
    HOOK_STATE_DIR = _cfg.HOOK_STATE_DIR  # refresh from config at call time
    WATCHER_REPOST_SECS = _cfg.WATCHER_REPOST_SECS  # refresh from config at call time
    from relay_lib.inbox import _write_json_atomic
    from relay_lib.inbox import read_meta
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


# --- 2.1.0: kill / clean (owner request 2026-12-18) -------------------
# kill: stop worker/runner processes recorded in the runner registry.
# clean: dry-run by default; --yes deletes only retention-expired
# responded/failed files, dead runner files and stale tmp files, and
# retires orphan runners. NEVER touches inbox-held/, processing/held/,
# 0_exception/, 1_pending/ or 2_processing/ payloads.

def _pid_cmdline(pid):
    try:
        raw = Path(f"/proc/{int(pid)}/cmdline").read_bytes()
    except Exception:
        return None
    return [p.decode("utf-8", "replace") for p in raw.split(b"\0") if p]

def _verified_relay_pid(pid, kind, runner_uuid):
    """True only when /proc/<pid>/cmdline proves this pid is the relay
    process the registry claims it is — a recycled pid belonging to an
    unrelated process is never signalled."""
    if not pid or int(pid) <= 1 or int(pid) == os.getpid():
        return False
    argv = _pid_cmdline(pid)
    if not argv:
        return False
    joined = " ".join(argv)
    if kind == "heartbeat":
        return "relay.py" in joined and "heartbeat" in joined \
            and str(runner_uuid) in joined
    if kind == "stay-on":
        return "wait-for-work.sh" in joined
    return False

def kill_workers(runner_id=None, dry_run=False, force=False):
    """SIGTERM (SIGKILL with force) the heartbeat loop and stay-on wait
    loop of one runner (--runner-id) or every registered runner, then
    mark the runner done so nothing respawns it. Only pids whose
    /proc cmdline verifies as that runner's relay process are
    signalled; unverified/dead pids are reported, never killed."""
    sig = 9 if force else 15
    targets = []
    d = _runner_dir()
    if runner_id:
        rec = read_runner(runner_id)
        recs = [rec] if rec else []
        if rec is None:
            return {"ok": False, "error": "runner not found",
                    "runner": runner_id, "dry_run": dry_run}
    elif d.is_dir():
        recs = []
        for f in sorted(d.glob("*.json")):
            try:
                recs.append(json.loads(f.read_text(encoding="utf-8")))
            except Exception:
                continue
    else:
        recs = []
    for rec in recs:
        uuid_ = rec.get("uuid")
        entry = {"runner": uuid_, "state": rec.get("state"),
                 "signalled": [], "skipped": []}
        for kind, field in (("heartbeat", "heartbeat_pid"),
                            ("stay-on", "stay_on_pid")):
            pid = rec.get(field)
            if not pid:
                continue
            if not _verified_relay_pid(pid, kind, uuid_):
                entry["skipped"].append({"kind": kind, "pid": pid,
                                         "reason": "unverified-or-dead"})
                continue
            if dry_run:
                entry["signalled"].append({"kind": kind, "pid": pid,
                                           "signal": sig, "would_kill": True})
                continue
            try:
                os.kill(int(pid), sig)
                entry["signalled"].append({"kind": kind, "pid": pid,
                                           "signal": sig})
            except Exception as e:
                entry["skipped"].append({"kind": kind, "pid": pid,
                                         "reason": str(e)})
        if not dry_run and rec.get("state") != "done":
            _retire_phantom_runner(uuid_)
            entry["marked_done"] = True
        targets.append(entry)
    return {"ok": True, "dry_run": dry_run, "force": force,
            "runners": targets,
            "signalled_count": sum(len(t["signalled"]) for t in targets)}

def clean_relay(dry_run=True):
    """Clean dead/orphan runners and expired inbox files. Dry-run by
    default: reports what WOULD go; pass dry_run=False (CLI --yes) to
    delete. Scope is deliberately narrow:
      - 3_responded/ + 4_failed/ payloads older than RETENTION_DAYS
      - runner files heartbeat-stale past RUNNER_PRUNE_HOURS whose
        messages left 2_processing/
      - orphan runners (retire_orphan_runners: state -> done)
      - stale *.tmp atomic-write leftovers (>1h) in inbox folders
    NEVER touches inbox-held/, processing/held/, 0_exception/,
    1_pending/ or 2_processing/ payloads — undecided/held work is the
    owner's call, not the cleaner's."""
    FOLDER_FAILED = _cfg.FOLDER_FAILED
    FOLDER_PROCESSING = _cfg.FOLDER_PROCESSING
    FOLDER_RESPONDED = _cfg.FOLDER_RESPONDED
    INBOX_DIR = _cfg.INBOX_DIR
    RETENTION_DAYS = _cfg.RETENTION_DAYS
    RUNNER_PRUNE_HOURS = _cfg.RUNNER_PRUNE_HOURS
    STATE_FOLDERS = _cfg.STATE_FOLDERS
    from relay_lib.inbox import _ids_in_folder, read_meta
    now = time.time()
    expired, dead_runners, stale_tmp = [], [], []
    for folder in (FOLDER_RESPONDED, FOLDER_FAILED):
        d = INBOX_DIR / folder
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*.json")):
            if f.name.endswith(".meta.json"):
                continue
            age = now - f.stat().st_mtime
            if age > RETENTION_DAYS * 86400:
                expired.append({"folder": folder,
                                "message_id": f.name[:-len(".json")],
                                "age_days": round(age / 86400, 1)})
    busy = {(read_meta(mid) or {}).get("last_runner")
            for mid in _ids_in_folder(FOLDER_PROCESSING)}
    d = _runner_dir()
    if d.is_dir():
        for f in sorted(d.glob("*.json")):
            try:
                rec = json.loads(f.read_text(encoding="utf-8"))
            except Exception:
                continue
            age = _heartbeat_age_s(rec)
            if age is None or age <= RUNNER_PRUNE_HOURS * 3600:
                continue
            if rec.get("uuid") in busy:
                continue
            dead_runners.append({"runner": rec.get("uuid"),
                                 "heartbeat_age_h": round(age / 3600, 1)})
    for folder in STATE_FOLDERS:
        d = INBOX_DIR / folder
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*.tmp")):
            if now - f.stat().st_mtime > 3600:
                stale_tmp.append(str(f.relative_to(INBOX_DIR)))
    orphans = retire_orphan_runners(dry_run=dry_run)
    if not dry_run:
        for item in expired:
            for suffix in (".json", ".meta.json"):
                try:
                    (INBOX_DIR / item["folder"]
                     / f"{item['message_id']}{suffix}").unlink()
                except FileNotFoundError:
                    pass
        for item in dead_runners:
            delete_runner(item["runner"])
        for rel in stale_tmp:
            try:
                (INBOX_DIR / rel).unlink()
            except FileNotFoundError:
                pass
    return {"ok": True, "dry_run": dry_run,
            "expired_messages": expired,
            "dead_runners": dead_runners,
            "orphan_runners": orphans,
            "stale_tmp": stale_tmp,
            "counts": {"expired_messages": len(expired),
                       "dead_runners": len(dead_runners),
                       "orphan_runners": len(orphans),
                       "stale_tmp": len(stale_tmp)},
            "untouched": ["inbox-held/", "processing/held/",
                          "0_exception/", "1_pending/", "2_processing/"]}
