"""Patch channel configuration: .env loading, constants, state.

Split out of relay_patch.py in 2.1.0-dev. No behaviour change.
"""
import argparse, base64, hashlib, json, os, re, shutil, subprocess, sys, tempfile, urllib.error, urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path


# ---------- .env (stdlib only; same loader as relay.py) ----------
# Precedence: real environment > .env file > state.json (identity only)
# > built-in default (tunables only). No UUID / public key is hardcoded
# here; identity values without .env or state.json are empty.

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
        if val.startswith("<"):
            continue
        vals[key] = os.path.expandvars(os.path.expanduser(val))
    return vals

def _load_dotenv():
    merged = {}
    home = Path.home()
    candidates = [home / "workspace" / "agent-relay" / ".env",
                  Path(__file__).resolve().parent.parent / ".env"]
    if os.environ.get("RELAY_DIR"):
        candidates.append(Path(os.path.expandvars(os.path.expanduser(os.environ["RELAY_DIR"]))) / ".env")
    if os.environ.get("RELAY_ENV_FILE"):
        candidates.append(Path(os.path.expandvars(os.path.expanduser(os.environ["RELAY_ENV_FILE"]))))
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

def _state_file_path():
    d = _env("RELAY_DIR", str(Path.home() / "workspace" / "agent-relay"))
    return Path(os.path.expandvars(os.path.expanduser(d))) / "config" / "state.json"

def _read_state_value(key):
    try:
        return json.loads(_state_file_path().read_text(encoding="utf-8")).get(key)
    except Exception:
        return None

def _owner_key_b64(state=None):
    return _env("RELAY_OWNER_PUBLIC_KEY_B64") or (state or {}).get("owner_public_key_b64") or _read_state_value("owner_public_key_b64") or ""

def _owner_key_sha256(state=None):
    return _env("RELAY_OWNER_PUBLIC_KEY_SHA256") or (state or {}).get("owner_public_key_sha256") or _read_state_value("owner_public_key_sha256") or ""

sys.path.insert(0, _env("RELAY_CREDENTIALS_BIN_DIR", "/opt/muse/skills/custom-connector-setup/bin"))

from dynamic_credentials import add_surrogate_to_request, read_json_response

HOME = Path.home()

RELAY_DIR = Path(os.path.expandvars(os.path.expanduser(_env("RELAY_DIR", str(HOME / "workspace" / "agent-relay")))))

STATE_FILE = RELAY_DIR / "config" / "state.json"

def user_agent(state=None):
    """User-Agent from current state semver/patch_seq, read at call time."""
    if state is None:
        try:
            state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            state = {}
    semver = state.get("semver") or state.get("version") or "unknown"
    seq = state.get("patch_seq")
    return f"MuseRelayGateway/{semver}" + (f" (patch_seq {seq})" if seq is not None else "")

SNAP_DIR = RELAY_DIR / "snapshots"

PATCH_DIR = RELAY_DIR / "patches"

PATCH_INBOX = PATCH_DIR / "inbox"

RELAY_PY = Path(os.path.expandvars(os.path.expanduser(_env("RELAY_HELPER_PATH", str(HOME / "workspace" / "custom-connectors" / "custom.agent-relay" / "bin" / "relay.py")))))

CONNECTOR_ID = _env("RELAY_CONNECTOR_ID", "custom.agent-relay")

CONNECTOR_DIR = Path(os.path.expandvars(os.path.expanduser(_env("RELAY_CONNECTOR_DIR", str(HOME / "workspace" / "custom-connectors" / "custom.agent-relay")))))

CONNECTOR_DOC = CONNECTOR_DIR / "CONNECTOR.md"

CANONICAL_DOC = RELAY_DIR / "docs" / "RELAY_GATEWAY.md"

HOOKS_SCRIPT_DIR = Path(os.path.expandvars(os.path.expanduser(_env("RELAY_HOOKS_SCRIPT_DIR", str(HOME / "hooks" / "scripts")))))

HOOK_SCRIPT = HOOKS_SCRIPT_DIR / "agent-relay-claim.sh"

def _find_cron_file():
    """The watchdog cron definition file is renamed by the runtime whenever
    its interval changes (agent-relay-watchdog__interval@<every>.md),
    so resolve it by glob instead of a hardcoded interval. Before
    cutover there is no live cron yet: fall back to the staged cron body
    at ~/workspace/agent-relay/docs/legacy-watchdog-cron.md."""
    d = Path(os.path.expandvars(os.path.expanduser(_env("RELAY_WATCHDOG_CRON_DIR", str(HOME / "workspace" / "goals" / "supabase-relay-nh-n-v-tr-y-u-c-u-t-dashboard" / "crons" / "minutely")))))
    matches = sorted(d.glob("agent-relay-watchdog__interval@*.md"))
    if matches:
        return matches[0]
    staged = HOME / "workspace" / "agent-relay" / "docs" / "legacy-watchdog-cron.md"
    if staged.is_file():
        return staged
    return d / "agent-relay-watchdog__interval@5m.md"

CRON_FILE = _find_cron_file()

RECIPIENT = _env("RELAY_RECIPIENT_ID") or _read_state_value("recipient_id") or ""

HOST = _env("RELAY_HOST") or _read_state_value("gateway_host") or ""

BASE = f"https://{HOST}/functions/v1" if HOST else ""

ALLOWED = [HOST] if HOST else []

MAX_EXPIRY_DAYS = _env_int("RELAY_PATCH_MAX_EXPIRY_DAYS", 7)

ALLOWED_TARGETS = ("relay_hook_prompt", "relay_cron_body", "relay_connector_doc",
                   "relay_package_file", "relay_helper")

TARGET_FILES = {
    "relay_hook_prompt": HOOK_SCRIPT,
    "relay_cron_body": CRON_FILE,
    "relay_connector_doc": CONNECTOR_DOC,
    "relay_helper": RELAY_PY,
}

ALLOWED_ROOTS = [
    RELAY_DIR,
    CONNECTOR_DIR,
    HOOKS_SCRIPT_DIR,
    Path(os.path.expandvars(os.path.expanduser(_env("RELAY_WATCHDOG_CRON_DIR", str(HOME / "workspace" / "goals" / "supabase-relay-nh-n-v-tr-y-u-c-u-t-dashboard" / "crons" / "minutely"))))).parent,
]

SNAPSHOT_FILES = {
    "relay.py": RELAY_PY,
    "relay-workspace.py": RELAY_DIR / "relay.py",
    "relay_patch.py": RELAY_DIR / "relay_patch.py",
    "CONNECTOR.md": CONNECTOR_DOC,
    "connector.yaml": CONNECTOR_DIR / "connector.yaml",
    "RELAY_GATEWAY.md": CANONICAL_DOC,
    "agent-relay-claim.sh": HOOK_SCRIPT,
    "agent-relay-stuck-chat.sh": HOOKS_SCRIPT_DIR / "agent-relay-stuck-chat.sh",
    "agent-relay-watchdog.sh": HOOKS_SCRIPT_DIR / "agent-relay-watchdog.sh",
    "agent-relay-watcher.sh": HOOKS_SCRIPT_DIR / "agent-relay-watcher.sh",
    "agent-relay-claim.json": Path(os.path.expandvars(os.path.expanduser(_env("RELAY_HOOKS_DEFINITIONS_DIR", str(HOME / "hooks" / "definitions"))))) / "agent-relay-claim.json",
    "agent-relay-stuck-chat.json": Path(os.path.expandvars(os.path.expanduser(_env("RELAY_HOOKS_DEFINITIONS_DIR", str(HOME / "hooks" / "definitions"))))) / "agent-relay-stuck-chat.json",
    "agent-relay-watchdog.json": Path(os.path.expandvars(os.path.expanduser(_env("RELAY_HOOKS_DEFINITIONS_DIR", str(HOME / "hooks" / "definitions"))))) / "agent-relay-watchdog.json",
    "agent-relay-watcher.json": Path(os.path.expandvars(os.path.expanduser(_env("RELAY_HOOKS_DEFINITIONS_DIR", str(HOME / "hooks" / "definitions"))))) / "agent-relay-watcher.json",
    "wait-for-work.sh": RELAY_DIR / "work" / "wait-for-work.sh",
    "watchdog-cron.md": CRON_FILE,  # legacy label: snapshots <=7-2.0.3 restore by this key
    "legacy-watchdog-cron.md": CRON_FILE,  # current name; new snapshots use this key
    "state.json": STATE_FILE,
}

RESTORE_MAP = dict(SNAPSHOT_FILES)

EVERY_RE = re.compile(r"^\d+\s*[smh]$")

HEADER_RE = re.compile(r"""add_header\(\s*["']X-(Relay-Version|Patch-Seq)""")

class PatchError(Exception):
    pass

class ApplyPromptPause(Exception):
    """An apply_prompt operation needs the agent to execute its signed prompt."""
    def __init__(self, op, index):
        super().__init__("apply_prompt needs agent execution")
        self.op = op
        self.index = index

# ---------- state / snapshots ----------

def load_state():
    if not STATE_FILE.is_file():
        raise PatchError(f"relay state file missing: {STATE_FILE}")
    return json.loads(STATE_FILE.read_text(encoding="utf-8"))

def save_state(state):
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n",
                          encoding="utf-8")

def consume_version_seq(state, manifest):
    """Record a terminal outcome: last_seen_patch_seq = version_seq and the
    nonce is consumed, even when the patch failed (1.1.1 fail-closed)."""
    state["last_seen_patch_seq"] = max(state.get("last_seen_patch_seq", 0),
                                       manifest.get("version_seq", 0))
    state["last_seen_version_seq"] = max(state.get("last_seen_version_seq", 0),
                                         manifest.get("version_seq", 0))
    nonces = state.setdefault("used_nonces", [])
    nonce = manifest.get("nonce")
    if nonce and nonce not in nonces:
        nonces.append(nonce)
    save_state(state)

def parse_semver(s):
    if not isinstance(s, str):
        raise PatchError(f"semver must be a string: {s!r}")
    m = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", s.strip())
    if not m:
        raise PatchError(f"bad semver: {s!r}")
    return tuple(int(x) for x in m.groups())
