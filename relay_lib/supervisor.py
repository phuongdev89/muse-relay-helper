"""Relay lib: supervisor. Split out of relay.py in 2.1.0-dev.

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
__all__ = ['compute_usage', 'build_version_text', '_hook_log_age_s', 'supervisor_check', 'watcher_stats']

def compute_usage():
    TIMEZONE = _cfg.TIMEZONE  # refresh from config at call time
    USAGE_TIMEOUT_S = _cfg.USAGE_TIMEOUT_S  # refresh from config at call time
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
    FEATURES = _cfg.FEATURES  # refresh from config at call time
    TIMEZONE = _cfg.TIMEZONE  # refresh from config at call time
    code_sha256 = _cfg.code_sha256  # refresh from config at call time
    load_state = _cfg.load_state  # refresh from config at call time
    tz = ZoneInfo(TIMEZONE)
    state = load_state()
    return json.dumps({"command": "version",
                       "semver": state.get("semver"),
                       "patch_seq": state.get("patch_seq"),
                       "features": state.get("features", FEATURES),
                       "code_sha256": code_sha256(),
                       "checked_at": datetime.now(tz).isoformat()},
                      ensure_ascii=False)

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
    from relay_lib.runner import is_runner_alive, list_runners  # lazy: avoid import cycle
    FOLDER_EXCEPTION = _cfg.FOLDER_EXCEPTION  # refresh from config at call time
    FOLDER_FAILED = _cfg.FOLDER_FAILED  # refresh from config at call time
    FOLDER_PENDING = _cfg.FOLDER_PENDING  # refresh from config at call time
    FOLDER_PROCESSING = _cfg.FOLDER_PROCESSING  # refresh from config at call time
    FOLDER_RESPONDED = _cfg.FOLDER_RESPONDED  # refresh from config at call time
    INBOX_DIR = _cfg.INBOX_DIR  # refresh from config at call time
    PATCH_INBOX = _cfg.PATCH_INBOX  # refresh from config at call time
    PROCESSING_HELD_DIR = _cfg.PROCESSING_HELD_DIR  # refresh from config at call time
    RELAY_DIR = _cfg.RELAY_DIR  # refresh from config at call time
    RETENTION_DAYS = _cfg.RETENTION_DAYS  # refresh from config at call time
    RUNNER_PRUNE_HOURS = _cfg.RUNNER_PRUNE_HOURS  # refresh from config at call time
    WS_HEARTBEAT_MAX_AGE_S = _cfg.WS_HEARTBEAT_MAX_AGE_S  # refresh from config at call time
    load_state = _cfg.load_state  # refresh from config at call time
    from relay_lib.inbox import _ids_in_folder
    from relay_lib.inbox import read_meta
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
            if cmd not in ("stop", "new", "watcher"):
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



def watcher_stats():
    """Read-only relay census for the owner command "watcher" (2.1.0)
    and the `relay.py watcher` CLI. Counts are read from disk/registry
    at call time, never estimated:
      - messages: total + per state folder (0_exception/1_pending/
        2_processing/3_responded/4_failed) + inbox_held (payloads moved
        out of the folders into inbox-held/, counted in the total);
        processing_held_payloads (submit copies in processing/held/)
        are reported separately and NOT added to the total, since the
        message itself still lives in a state folder.
      - runners: total + per inferred state from list_runners()
        (booting/idle/processing/stuck/gone/done), plus sleeping.
      - workers: a worker is a distinct worker_chat_id in the runner
        registry; its state is the most active inferred state among
        its runners (processing > booting > idle > stuck > gone >
        done). Runners without a worker_chat_id group under "unknown".
    """
    from relay_lib.runner import list_runners  # lazy: avoid import cycle
    from relay_lib.inbox import _ids_in_folder
    HELD_DIR = _cfg.HELD_DIR
    PROCESSING_HELD_DIR = _cfg.PROCESSING_HELD_DIR
    STATE_FOLDERS = _cfg.STATE_FOLDERS
    TIMEZONE = _cfg.TIMEZONE
    def _held_count(d):
        if not d.is_dir():
            return 0
        return sum(1 for f in d.glob("*.json")
                   if not f.name.endswith(".meta.json"))
    by_folder = {folder: len(_ids_in_folder(folder))
                 for folder in STATE_FOLDERS}
    inbox_held = _held_count(HELD_DIR)
    messages = {"total": sum(by_folder.values()) + inbox_held,
                "by_state": {**by_folder, "inbox_held": inbox_held},
                "processing_held_payloads": _held_count(PROCESSING_HELD_DIR)}
    states = ("booting", "idle", "processing", "stuck", "gone", "done")
    info = list_runners()
    runner_by = {s: 0 for s in states}
    workers = {}
    for rec in info["runners"]:
        inferred = rec.get("inferred") or "unknown"
        runner_by[inferred] = runner_by.get(inferred, 0) + 1
        wid = rec.get("worker_chat_id") or "unknown"
        cur = workers.get(wid)
        rank = {s: i for i, s in enumerate(
            ("processing", "booting", "idle", "stuck", "gone", "done"))}
        if cur is None or rank.get(inferred, 99) < rank.get(cur, 99):
            workers[wid] = inferred
    worker_by = {s: 0 for s in states}
    for st in workers.values():
        worker_by[st] = worker_by.get(st, 0) + 1
    return {"command": "watcher",
            "checked_at": datetime.now(ZoneInfo(TIMEZONE)).isoformat(),
            "messages": messages,
            "runners": {"total": len(info["runners"]),
                        "by_state": runner_by,
                        "sleeping": info["sleeping"]},
            "workers": {"total": len(workers), "by_state": worker_by}}
