"""Relay lib: commands. Split out of relay.py in 2.1.0-dev.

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
__all__ = ['validate_params', 'build_command_payload', 'failed_payload', '_now_iso', '_lease_expired', '_read_processing_claim', '_list_processing_ids', '_list_queued_ids', '_kill_stay_on', '_write_runner_notice', '_submit_stopped_result', 'handle_stop_command', 'handle_new_command', 'handle_command_message', 'do_fail_safety']

def validate_params(message):
    """Validate a claim's params against the gateway schema.
    Returns an error string or None."""
    ASPECTS = _cfg.ASPECTS  # refresh from config at call time
    COMMANDS = _cfg.COMMANDS  # refresh from config at call time
    RECIPIENT = _cfg.RECIPIENT  # refresh from config at call time
    THREAD_RE = _cfg.THREAD_RE  # refresh from config at call time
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
    from relay_lib.supervisor import build_version_text, compute_usage, watcher_stats  # lazy: avoid import cycle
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
    elif command == "watcher":
        text = json.dumps(watcher_stats(), ensure_ascii=False)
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
    from relay_lib.inbox import find_message
    from relay_lib.inbox import read_meta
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
    FOLDER_PROCESSING = _cfg.FOLDER_PROCESSING  # refresh from config at call time
    from relay_lib.inbox import _ids_in_folder
    return [mid for mid in _ids_in_folder(FOLDER_PROCESSING) if mid != exclude]

def _list_queued_ids():
    """1_pending/ ids (claimed, not yet collected by any runner)."""
    FOLDER_PENDING = _cfg.FOLDER_PENDING  # refresh from config at call time
    from relay_lib.inbox import _ids_in_folder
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
    WORK_DIR = _cfg.WORK_DIR  # refresh from config at call time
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
    from relay_lib.http import _err, call  # lazy: avoid import cycle
    from relay_lib.runner import save_held_payload  # lazy: avoid import cycle
    STOPPED_ERROR = _cfg.STOPPED_ERROR  # refresh from config at call time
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
    from relay_lib.runner import cleanup_after_submit  # lazy: avoid import cycle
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
    from relay_lib.runner import delete_runner  # lazy: avoid import cycle
    HEARTBEAT_FILE = _cfg.HEARTBEAT_FILE  # refresh from config at call time
    RUNNER_SESSION_FILE = _cfg.RUNNER_SESSION_FILE  # refresh from config at call time
    TURN_COUNT_FILE = _cfg.TURN_COUNT_FILE  # refresh from config at call time
    WORK_DIR = _cfg.WORK_DIR  # refresh from config at call time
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

def handle_command_message(message):
    """Answer a command message in code. Returns (outcome, body) where
    outcome is 'submitted' or 'needs-worker'."""
    from relay_lib.http import submit_with_reclaim  # lazy: avoid import cycle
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

def do_fail_safety(meta_file, dry_run=False, runner_id=None):
    from relay_lib.http import submit_with_reclaim  # lazy: avoid import cycle
    from relay_lib.runner import cleanup_after_submit, hold_files, note_submit_done  # lazy: avoid import cycle
    HELD_DIR = _cfg.HELD_DIR  # refresh from config at call time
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

