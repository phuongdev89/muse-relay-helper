"""Relay helper configuration: .env loading, constants, state.

Split out of relay.py in 2.1.0-dev (step 1). No behaviour change except
code_sha256(), which now hashes the relay.py shim plus every file under
the relay_lib/ package (sorted), instead of hashing a single relay.py file.
"""
import hashlib, json, os, re, sys
from pathlib import Path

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
                  Path(__file__).resolve().parent.parent / ".env"]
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
# Async-media rescue (incident 2026-12-18, ported to 2.1.0-dev): worker
# ended turn while background video subagent ran; file finished but
# production stayed generating until 900s busy-phantom. If untouched
# this long AND complete stable file exists in output_dir, watcher
# marks resource_ready and recovers (never regenerate).
ASYNC_OUTPUT_STALE_SECS = _env_int("RELAY_ASYNC_OUTPUT_STALE_SECS", 180)
OUTPUT_STABLE_SECS = _env_int("RELAY_OUTPUT_STABLE_SECS", 10)
MEDIA_EXTENSIONS = {
    "video": (".mp4", ".mov", ".webm", ".m4v"),
    "image": (".png", ".jpg", ".jpeg", ".webp"),
    "audio": (".mp3", ".wav", ".m4a", ".ogg"),
    "voice": (".mp3", ".wav", ".m4a", ".ogg"),
}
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
def user_agent(state=None):
    """User-Agent from current state semver/patch_seq, read at call time.

    Never hardcode a version here (it was pinned to an old version while state
    moved on); RELAY_USER_AGENT in .env is likewise ignored for the
    version so a stale .env cannot pin an old UA.
    """
    if state is None:
        try:
            state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            state = {}
    semver = state.get("semver") or state.get("version") or "unknown"
    seq = state.get("patch_seq")
    return f"MuseRelayGateway/{semver}" + (f" (patch_seq {seq})" if seq is not None else "")
FEATURES = {"usage": True, "version": True, "patch_ed25519": True,
            "websocket": True, "long_poll": True, "gateway_files": True,
            "pipeline_v2": True}
SIDECAR_KEYS = ("message_id", "claim_id", "action", "claim_expires_at")
COMMANDS = ("usage", "version", "stop", "new", "watcher")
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
    """Hash of the relay.py shim plus every .py file under relay_lib/, sorted.

    Defined here (not in relay.py) so the version command reports the
    whole lib, not just the shim.
    """
    root = Path(__file__).resolve().parent.parent
    h = hashlib.sha256()
    files = [root / "relay.py"] + sorted((root / "relay_lib").rglob("*.py"))
    for f in files:
        h.update(str(f.relative_to(root)).encode())
        h.update(b"\0")
        h.update(f.read_bytes())
        h.update(b"\0")
    return h.hexdigest()

