"""Relay lib: http. Split out of relay.py in 2.1.0-dev.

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
__all__ = ['NoRedirect', 'resolve_submit_headers', 'call', '_err', 'submit_with_reclaim', 'do_claim', 'upload_file', 'download_file', '_patch_engine', 'claim_patch', 'submit_patch_result']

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
    from relay_lib.runner import live_runners  # lazy: avoid import cycle
    HEARTBEAT_FILE = _cfg.HEARTBEAT_FILE  # refresh from config at call time
    HEARTBEAT_FRESH_SECS = _cfg.HEARTBEAT_FRESH_SECS  # refresh from config at call time
    RUNNER_SESSION_FILE = _cfg.RUNNER_SESSION_FILE  # refresh from config at call time
    WORKER_CHAT_ID = _cfg.WORKER_CHAT_ID  # refresh from config at call time
    _env = _cfg._env  # refresh from config at call time
    load_state = _cfg.load_state  # refresh from config at call time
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
    from relay_lib.ws import _live_status  # lazy: avoid import cycle
    ALLOWED = _cfg.ALLOWED  # refresh from config at call time
    BASE = _cfg.BASE  # refresh from config at call time
    CONNECTOR = _cfg.CONNECTOR  # refresh from config at call time
    HTTP_TIMEOUT_S = _cfg.HTTP_TIMEOUT_S  # refresh from config at call time
    USER_AGENT = _cfg.USER_AGENT  # refresh from config at call time
    load_state = _cfg.load_state  # refresh from config at call time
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
    from relay_lib.runner import save_held_payload  # lazy: avoid import cycle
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

def do_claim(wait_seconds=0, save=False):
    """Claim one message. Returns (status, body). When save=True, a
    non-command claim is written durably and only safe metadata is returned;
    a command claim is answered inline and returns {"message": null}."""
    from relay_lib.commands import failed_payload, handle_command_message, validate_params  # lazy: avoid import cycle
    HTTP_TIMEOUT_S = _cfg.HTTP_TIMEOUT_S  # refresh from config at call time
    from relay_lib.inbox import write_inbox_atomic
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
    PROCESSING_HELD_DIR = _cfg.PROCESSING_HELD_DIR  # refresh from config at call time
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
    ALLOWED = _cfg.ALLOWED  # refresh from config at call time
    BASE = _cfg.BASE  # refresh from config at call time
    CONNECTOR = _cfg.CONNECTOR  # refresh from config at call time
    USER_AGENT = _cfg.USER_AGENT  # refresh from config at call time
    from relay_lib.inbox import read_meta
    from relay_lib.inbox import update_meta
    from relay_lib.runner import production_update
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
    ALLOWED = _cfg.ALLOWED  # refresh from config at call time
    BASE = _cfg.BASE  # refresh from config at call time
    CONNECTOR = _cfg.CONNECTOR  # refresh from config at call time
    USER_AGENT = _cfg.USER_AGENT  # refresh from config at call time
    WORK_DIR = _cfg.WORK_DIR  # refresh from config at call time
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

def _patch_engine():
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import relay_patch
    return relay_patch

def claim_patch():
    PATCH_INBOX = _cfg.PATCH_INBOX  # refresh from config at call time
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

