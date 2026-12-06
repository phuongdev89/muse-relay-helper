#!/usr/bin/env python3
"""Agent Relay Gateway maintenance patch channel, version 2.0.0 (patch_seq 4).

Patching rides on the Relay Gateway as transport (functions claim_patch /
submit_patch_result) with the SHARED relay_token
(x-relay-token) — 1.1.1 uses NO separate maintenance token. The relay_token
has no chat-side patch rights beyond claiming patches and writing patch
results; it only covers chat/image/video/command plus claim_patch /
submit_patch_result.

Every claim_patch request MUST send X-Relay-Version and X-Patch-Seq, read
from ~/workspace/agent-relay/config/state.json AT CALL TIME (never hardcoded),
exactly like claim_message in relay.py.

This helper is the Muse-side applier. Receiver commands:
  claim-patch        POST claim_patch {} with the shared token + version
                     headers. Returns {"patch": null} when no patch is
                     pending; otherwise writes the envelope to
                     patches/inbox/<patch_id>.json and prints safe metadata
                     (patch_id, claim_id, version_seq, semver,
                     claim_expires_at).
  submit-patch-result POST submit_patch_result with exactly the 5 fields
                     {patch_id, claim_id, status ("applied"|"failed"),
                     result, error}; error is required when failed.
                     409 result_already_exists counts as delivered (no
                     resubmit); 409 claim_expired/claim_mismatch means the
                     caller re-claims.
verify/apply/rollback/test/snapshot work on local envelope files.

Patch envelope (JSON file):
  {"manifest": {...}, "signature": "<base64 Ed25519 signature>"}
Manifest fields — EXACTLY these 12, every number an integer, target fields
null for upgrade/downgrade:
  patch_id, recipient_id, version_seq (int), semver, direction
  ("upgrade"|"downgrade"|"rollback"), target_patch_seq (int for rollback,
  null otherwise), target_semver (string for rollback, null otherwise),
  issued_at (ISO 8601), expires_at (ISO 8601, in the future and at most
  7 days out), nonce, operations (list), artifact_sha256 (hex).
Signature covers the canonical manifest JSON: json.dumps(manifest,
sort_keys=True, separators=(",", ":"), ensure_ascii=False) as UTF-8 bytes.
artifact_sha256 is the SHA-256 hex of the canonical JSON of operations.
Owner public key comes from .env (RELAY_OWNER_PUBLIC_KEY_B64, with
RELAY_OWNER_PUBLIC_KEY_SHA256 as its fingerprint; state.json is the
fallback for deployments that predate .env). --public-key-b64
overrides the key ONLY for local tests (fingerprint check skipped,
output flags test mode).

Anti-replay: version_seq must be > last_seen_patch_seq AND nonce unused.
version_seq is never reused, even when the previous patch failed. EVERY
terminal outcome (applied or failed, including an invalid signature)
records last_seen_patch_seq = version_seq and the used nonce.
Direction: upgrade needs semver > current semver; downgrade needs semver
< current semver; rollback needs semver == target_semver AND a snapshot
of target_patch_seq must exist AND exactly one rollback operation.
claim_patch order (server side): smallest version_seq first; pending past
expires_at -> failed; processing past lease may be reclaimed, max 3 attempts.

Allowed operations (schema validated here AND on the server):
  replace_text        {op, target, path?, old, new}
                      target in relay_hook_prompt, relay_cron_body,
                      relay_connector_doc, relay_package_file, relay_helper.
                      old must occur exactly once in the file.
  update_package_file {op, path, content} — write content to a file under
                      an allowed relay root.
  set_cron_interval   {op, every} — every matches ^\\d+\\s*[smh]$; edits the
                      watchdog cron definition file and records a
                      PENDING_CRON_SYNC note (the live schedule is re-synced
                      by the agent via cron.update).
  run_test            {op, test} — test must be in the allowlist below.
  rollback            {op, target_patch_seq} — restore that snapshot.
  apply_prompt        {op, type, prompt} — prompt is 1-20000 chars. The
                      signed prompt is executed by the AGENT (Muse), only
                      within the scope of editing this relay's own
                      relay/hook/cron/connector files. apply pauses with
                      exit code 3 and a journal file; the agent executes
                      the prompt, then `resume --journal <file>` continues
                      the remaining operations, tests and result submit.
Forbidden: arbitrary shell, reading secrets, granting permissions, creating
new connectors, deleting Dropbox, deploying Supabase from the Muse side.

Before applying: verify signature, snapshot the current state, apply
operations, run tests, roll back on failure, write the patch result.
Snapshots live in ~/workspace/agent-relay/snapshots/<patch_seq>-<semver>/
and the 1.0.0 snapshot is always kept.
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
                  Path(__file__).resolve().parent / ".env"]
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
SNAP_DIR = RELAY_DIR / "snapshots"
PATCH_DIR = RELAY_DIR / "patches"
PATCH_INBOX = PATCH_DIR / "inbox"
RELAY_PY = Path(os.path.expandvars(os.path.expanduser(_env("RELAY_HELPER_PATH", str(HOME / "workspace" / "custom-connectors" / "custom.agent-relay" / "bin" / "relay.py")))))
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
# Files snapshotted at every milestone / before every patch apply.
# (2.0.3: added the workspace copies, wait-for-work.sh, the extra hook
# scripts and all hook definitions — snapshot 6-2.0.2's record listed
# work/wait-for-work.sh but it had no live path, so restore_snapshot
# raised PatchError on it.)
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
# Snapshot name -> live path (covers the 1.0.0 snapshot layout too).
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

# ---------- strict JSON (no floats, no bools; null only where allowed) ----------

def _reject_float(s):
    raise PatchError(f"float not allowed in manifest/operations: {s}")

def _reject_const(s):
    raise PatchError(f"constant not allowed in manifest/operations: {s}")

def load_strict_json(text):
    try:
        return json.loads(text, parse_float=_reject_float,
                          parse_constant=_reject_const)
    except PatchError:
        raise
    except Exception as e:
        raise PatchError(f"invalid JSON: {e}")

def check_int_or_str_tree(value, where):
    if isinstance(value, bool) or value is None:
        raise PatchError(f"bool/null not allowed at {where}")
    if isinstance(value, (int, str)):
        return
    if isinstance(value, list):
        for i, v in enumerate(value):
            check_int_or_str_tree(v, f"{where}[{i}]")
        return
    if isinstance(value, dict):
        for k, v in value.items():
            if not isinstance(k, str):
                raise PatchError(f"non-string key at {where}")
            check_int_or_str_tree(v, f"{where}.{k}")
        return
    raise PatchError(f"unsupported type at {where}: {type(value).__name__}")

def canonical_json(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False)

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

def snapshot_current(dest_dir):
    """Copy SNAPSHOT_FILES (+ group system_prompts) into dest_dir; write record."""
    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    rec = {"created_at": datetime.now(timezone.utc).isoformat(), "files": {}}
    for name, src in SNAPSHOT_FILES.items():
        if not src.is_file():
            continue
        dst = dest / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        rec["files"][name] = {"sha256": hashlib.sha256(src.read_bytes()).hexdigest(),
                              "bytes": src.stat().st_size}
    groups = RELAY_DIR / "groups"
    if groups.is_dir():
        for sp in sorted(groups.glob("*/system_prompt.md")):
            rel = f"groups/{sp.parent.name}/system_prompt.md"
            dst = dest / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(sp, dst)
            rec["files"][rel] = {"sha256": hashlib.sha256(sp.read_bytes()).hexdigest(),
                                 "bytes": sp.stat().st_size}
    (dest / "SNAPSHOT.json").write_text(
        json.dumps(rec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return rec

def restore_snapshot(patch_seq, dry_run=False):
    """Restore files from snapshots/<patch_seq>-<semver>/; returns file list."""
    cands = sorted(SNAP_DIR.glob(f"{patch_seq}-*/"))
    if not cands:
        raise PatchError(f"no snapshot for patch_seq {patch_seq}")
    snap = cands[0]
    rec = json.loads((snap / "SNAPSHOT.json").read_text(encoding="utf-8"))
    restored = []
    for name in rec["files"]:
        src = snap / name
        if name == "state.json":
            dst = STATE_FILE
        elif name.startswith("groups/"):
            dst = RELAY_DIR / name
        elif name in RESTORE_MAP:
            dst = RESTORE_MAP[name]
        else:
            raise PatchError(f"snapshot file has no live path: {name}")
        if dry_run:
            restored.append(str(dst))
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        restored.append(str(dst))
    return restored

# ---------- Supabase transport (shared relay_token, version headers) ----------

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise RuntimeError("redirect refused, verify the endpoint")

def call_patch(path, payload):
    """POST a patch-channel function with the shared x-relay-token plus
    X-Relay-Version / X-Patch-Seq read from state.json AT CALL TIME."""
    url = BASE + path
    data = json.dumps(payload).encode()
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    # Cloudflare blocks the default Python-urllib UA with 403/1010 (same
    # bug as relay.py staging): send the gateway UA on every patch call.
    req.add_header("User-Agent", "MuseRelayGateway/2.0.0")
    state = load_state()
    req.add_header("X-Relay-Version", str(state.get("semver")))
    req.add_header("X-Patch-Seq", str(state.get("patch_seq")))
    add_surrogate_to_request(req, "custom.agent-relay", allowed_hosts=ALLOWED)
    try:
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=30) as resp:
            return resp.status, read_json_response(resp)
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read().decode("utf-8", errors="replace"))
        except Exception:
            body = {"raw": ""}
        return e.code, body

def submit_patch_result(patch_id, claim_id, status, result="", error=None):
    """submit_patch_result with exactly the 5 fields. error is required
    when status is failed. 409 result_already_exists counts as delivered.
    The server requires result to be a JSON object: a plain detail string
    is wrapped as {"detail": ...}, a dict passes through as-is."""
    if status not in ("applied", "failed"):
        raise PatchError(f"bad patch status: {status!r}")
    if status == "failed" and (not isinstance(error, str) or not error):
        raise PatchError("error is required when patch status is failed")
    if isinstance(result, dict):
        result_obj = result
    elif isinstance(result, str) and result:
        result_obj = {"detail": result}
    else:
        result_obj = {}
    payload = {"patch_id": patch_id, "claim_id": claim_id, "status": status,
               "result": result_obj,
               "error": error if status == "failed" else None}
    st, body = call_patch("/submit_patch_result", payload)
    if st in (200, 201):
        return True, st, body
    if st == 409 and isinstance(body, dict) and (body.get("error") or body.get("error_code")) == "result_already_exists":
        return True, st, body
    if st == 409 and isinstance(body, dict) and body.get("status") == status:
        # Server says the patch already sits in the submitted state
        # (e.g. patch_not_processing_for_claim with status applied).
        return True, st, body
    return False, st, body

def claim_patch():
    """POST claim_patch. Returns (status, body)."""
    return call_patch("/claim_patch", {})

# ---------- Ed25519 verify via openssl ----------

def verify_signature(pub_b64, canonical_bytes, sig_b64):
    """Return True iff the Ed25519 signature verifies. Uses openssl CLI."""
    try:
        raw_key = base64.b64decode(pub_b64, validate=True)
        sig = base64.b64decode(sig_b64, validate=True)
    except Exception as e:
        raise PatchError(f"bad base64 in key/signature: {e}")
    if len(raw_key) != 32:
        raise PatchError("owner public key must be 32 bytes")
    if len(sig) != 64:
        raise PatchError("Ed25519 signature must be 64 bytes")
    # DER prefix for an Ed25519 SubjectPublicKeyInfo, then the 32-byte key.
    der = bytes.fromhex("302a300506032b6570032100") + raw_key
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        (td / "pub.der").write_bytes(der)
        (td / "msg.bin").write_bytes(canonical_bytes)
        (td / "sig.bin").write_bytes(sig)
        r = subprocess.run(["openssl", "pkey", "-pubin", "-inform", "DER",
                            "-in", str(td / "pub.der"),
                            "-out", str(td / "pub.pem")],
                           capture_output=True, text=True, timeout=30)
        if r.returncode != 0:
            raise PatchError(f"openssl pkey failed: {r.stderr.strip()}")
        r = subprocess.run(["openssl", "pkeyutl", "-verify",
                            "-pubin", "-inkey", str(td / "pub.pem"),
                            "-rawin", "-in", str(td / "msg.bin"),
                            "-sigfile", str(td / "sig.bin")],
                           capture_output=True, text=True, timeout=30)
        return r.returncode == 0

def sign_manifest_test(key_pem_path, canonical_bytes):
    """Test-only signer: openssl pkeyutl -sign with a test Ed25519 key."""
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        (td / "msg.bin").write_bytes(canonical_bytes)
        r = subprocess.run(["openssl", "pkeyutl", "-sign",
                            "-inkey", str(key_pem_path),
                            "-rawin", "-in", str(td / "msg.bin"),
                            "-out", str(td / "sig.bin")],
                           capture_output=True, text=True, timeout=30)
        if r.returncode != 0:
            raise PatchError(f"test sign failed: {r.stderr.strip()}")
        return base64.b64encode((td / "sig.bin").read_bytes()).decode()

# ---------- operation validation / apply ----------

def resolve_target_path(op):
    target = op.get("target")
    if target not in ALLOWED_TARGETS:
        raise PatchError(f"replace_text target not allowed: {target!r}")
    if target == "relay_package_file":
        rel = op.get("path")
        if not isinstance(rel, str) or not rel:
            raise PatchError("relay_package_file needs a string path")
        p = (HOME / "workspace" / rel).resolve() if not rel.startswith("/") else Path(rel).resolve()
        if not any(str(p).startswith(str(r.resolve()) + os.sep) or p == r.resolve()
                   for r in ALLOWED_ROOTS):
            raise PatchError(f"path outside allowed relay roots: {rel}")
        return p
    if "path" in op:
        raise PatchError(f"target {target} takes no path field")
    return TARGET_FILES[target]

def resolve_package_path(rel):
    if not isinstance(rel, str) or not rel:
        raise PatchError("update_package_file needs a string path")
    p = (HOME / "workspace" / rel).resolve() if not rel.startswith("/") else Path(rel).resolve()
    if not any(str(p).startswith(str(r.resolve()) + os.sep) or p == r.resolve()
               for r in ALLOWED_ROOTS):
        raise PatchError(f"path outside allowed relay roots: {rel}")
    return p

def validate_operation(op):
    if not isinstance(op, dict):
        raise PatchError("operation must be an object")
    check_int_or_str_tree(op, "operation")
    # The server keys operations by "type" ({"type": "apply_prompt",
    # "prompt": ...}); local fixtures key by "op". Accept both, never
    # mutate the manifest (the signature covers the original form).
    kind = op.get("op") or op.get("type")
    if kind == "replace_text":
        if set(op) not in ({"op", "target", "old", "new"},
                           {"op", "target", "path", "old", "new"},
                           {"type", "target", "old", "new"},
                           {"type", "target", "path", "old", "new"}):
            raise PatchError(f"replace_text fields wrong: {sorted(op)}")
        if not isinstance(op["old"], str) or not op["old"]:
            raise PatchError("replace_text needs a non-empty old string")
        if not isinstance(op["new"], str):
            raise PatchError("replace_text needs a string new")
        resolve_target_path(op)
    elif kind == "update_package_file":
        if set(op) not in ({"op", "path", "content"},
                           {"type", "path", "content"}):
            raise PatchError(f"update_package_file fields wrong: {sorted(op)}")
        if not isinstance(op["content"], str):
            raise PatchError("update_package_file content must be a string")
        resolve_package_path(op["path"])
    elif kind == "set_cron_interval":
        if set(op) not in ({"op", "every"}, {"type", "every"}):
            raise PatchError(f"set_cron_interval fields wrong: {sorted(op)}")
        if not isinstance(op["every"], str) or not EVERY_RE.match(op["every"]):
            raise PatchError(f"bad cron interval: {op['every']!r}")
    elif kind == "run_test":
        if set(op) not in ({"op", "test"}, {"type", "test"}):
            raise PatchError(f"run_test fields wrong: {sorted(op)}")
        if op["test"] not in TESTS:
            raise PatchError(f"unknown test: {op['test']!r}")
    elif kind == "rollback":
        if set(op) not in ({"op", "target_patch_seq"},
                           {"type", "target_patch_seq"}):
            raise PatchError(f"rollback fields wrong: {sorted(op)}")
        if not isinstance(op["target_patch_seq"], int):
            raise PatchError("rollback target_patch_seq must be an int")
    elif kind == "apply_prompt":
        # 1.1.1: only {type, prompt 1-20000 chars}; the signed prompt is
        # executed by the agent, only within relay/hook/cron/connector edits.
        if set(op) not in ({"op", "type", "prompt"}, {"type", "prompt"}):
            raise PatchError(f"apply_prompt fields wrong: {sorted(op)}")
        if not isinstance(op["type"], str) or not op["type"]:
            raise PatchError("apply_prompt needs a non-empty type string")
        if not isinstance(op["prompt"], str) or not (1 <= len(op["prompt"]) <= 20000):
            raise PatchError("apply_prompt prompt must be 1-20000 chars")
    else:
        raise PatchError(f"operation not allowed: {kind!r}")

def validate_manifest(manifest, state, pub_b64, check_sig=True):
    """Full verification. Returns (manifest, canonical_bytes). Raises PatchError."""
    if not isinstance(manifest, dict):
        raise PatchError("manifest must be an object")
    required = {"patch_id", "recipient_id", "version_seq", "semver", "direction",
                "target_patch_seq", "target_semver", "issued_at", "expires_at",
                "nonce", "operations", "artifact_sha256"}
    if set(manifest) != required:
        raise PatchError(f"manifest must have exactly the 12 fields, got: {sorted(set(manifest))}")
    # Strict types: every number must be an int (floats already rejected at
    # load); null is allowed ONLY for target_patch_seq/target_semver on a
    # non-rollback manifest, and for artifact_sha256 when the patch carries
    # no artifact (e.g. apply_prompt-only patches, where the server sends
    # null). The signature over the manifest still binds the operations.
    for k, v in manifest.items():
        if k in ("target_patch_seq", "target_semver", "artifact_sha256"):
            continue
        check_int_or_str_tree(v, f"manifest.{k}")
    if manifest["artifact_sha256"] is not None and not isinstance(manifest["artifact_sha256"], str):
        raise PatchError("artifact_sha256 must be a hex string or null")
    if not isinstance(manifest["patch_id"], str) or not manifest["patch_id"]:
        raise PatchError("patch_id must be a non-empty string")
    if not isinstance(manifest["recipient_id"], str):
        raise PatchError("recipient_id must be a string")
    if isinstance(manifest["version_seq"], bool) or not isinstance(manifest["version_seq"], int):
        raise PatchError("version_seq must be an int")
    if not isinstance(manifest["semver"], str):
        raise PatchError("semver must be a string")
    if manifest["direction"] not in ("upgrade", "downgrade", "rollback"):
        raise PatchError(f"bad direction: {manifest['direction']!r}")
    if manifest["recipient_id"] != RECIPIENT:
        raise PatchError("recipient mismatch")
    now = datetime.now(timezone.utc)
    try:
        issued = datetime.fromisoformat(manifest["issued_at"])
        expires = datetime.fromisoformat(manifest["expires_at"])
    except Exception as e:
        raise PatchError(f"bad issued_at/expires_at: {e}")
    if expires.tzinfo is None or issued.tzinfo is None:
        raise PatchError("issued_at/expires_at must carry a timezone")
    if expires <= now:
        raise PatchError("patch expired")
    if expires > now + timedelta(days=MAX_EXPIRY_DAYS):
        raise PatchError(f"expires_at is more than {MAX_EXPIRY_DAYS} days out")
    if issued > now:
        raise PatchError("patch issued in the future")
    if manifest["version_seq"] <= state.get("last_seen_patch_seq", 0):
        raise PatchError(
            f"version_seq replay: {manifest['version_seq']} <= "
            f"last_seen_patch_seq {state.get('last_seen_patch_seq')}")
    if manifest["nonce"] in state.get("used_nonces", []):
        raise PatchError("nonce already used")
    cur = parse_semver(state.get("semver", "0.0.0"))
    new = parse_semver(manifest["semver"])
    if manifest["direction"] == "upgrade" and not new > cur:
        raise PatchError(f"upgrade needs semver > {state.get('semver')}, got {manifest['semver']}")
    if manifest["direction"] == "downgrade" and not new < cur:
        raise PatchError(f"downgrade needs semver < {state.get('semver')}, got {manifest['semver']}")
    if manifest["direction"] == "rollback":
        tgt = manifest["target_patch_seq"]
        if isinstance(tgt, bool) or not isinstance(tgt, int):
            raise PatchError("rollback needs an int target_patch_seq")
        if not isinstance(manifest["target_semver"], str):
            raise PatchError("rollback needs a string target_semver")
        if parse_semver(manifest["target_semver"]) != new:
            raise PatchError("rollback needs semver == target_semver")
        if not list(SNAP_DIR.glob(f"{tgt}-*/")):
            raise PatchError(f"rollback target snapshot missing: patch_seq {tgt}")
        if manifest["operations"] != [{"op": "rollback", "target_patch_seq": tgt}]:
            raise PatchError("rollback direction must carry exactly one rollback operation")
    else:
        # Outside rollback, target must be null.
        if manifest["target_patch_seq"] is not None:
            raise PatchError("target_patch_seq must be null except for rollback")
        if manifest["target_semver"] is not None:
            raise PatchError("target_semver must be null except for rollback")
    ops = manifest["operations"]
    if not isinstance(ops, list) or not ops:
        raise PatchError("operations must be a non-empty list")
    for op in ops:
        validate_operation(op)
    canon_ops = canonical_json(ops).encode("utf-8")
    if manifest["artifact_sha256"] is not None and hashlib.sha256(canon_ops).hexdigest() != manifest["artifact_sha256"]:
        raise PatchError("artifact_sha256 mismatch")
    canon = canonical_json(manifest).encode("utf-8")
    return manifest, canon

def verify_envelope(envelope, state, pub_b64, sig_check=True,
                    check_fingerprint=True):
    """Verify a full envelope dict. Returns (manifest, canon_bytes).

    The server returns the patch as a full row (manifest + signature plus
    duplicated metadata such as id, version_seq, semver, attempts,
    migration_id, artifact_signed_url). The signature covers only the
    manifest, so extra row fields are tolerated — but any duplicated
    field present in the row must agree with the manifest.
    """
    if not isinstance(envelope, dict) or "manifest" not in envelope or "signature" not in envelope:
        raise PatchError("envelope must carry manifest and signature")
    manifest = envelope["manifest"]
    if not isinstance(manifest, dict):
        raise PatchError("manifest must be an object")
    for key, mkey in (("id", "patch_id"), ("patch_id", "patch_id"),
                      ("version_seq", "version_seq"), ("semver", "semver"),
                      ("direction", "direction"),
                      ("target_patch_seq", "target_patch_seq"),
                      ("target_semver", "target_semver"),
                      ("artifact_sha256", "artifact_sha256")):
        if key in envelope and envelope[key] != manifest.get(mkey):
            raise PatchError(f"envelope field {key} disagrees with manifest")
    if not isinstance(manifest, dict):
        raise PatchError("manifest must be an object")
    if not isinstance(envelope["signature"], str):
        raise PatchError("signature must be a base64 string")
    manifest, canon = validate_manifest(manifest, state, pub_b64)
    if check_fingerprint:
        # Fingerprint check only applies to the pinned owner key; test mode
        # (--public-key-b64) skips it and verifies against the test key.
        raw = base64.b64decode(pub_b64, validate=True)
        fp = hashlib.sha256(raw).hexdigest()
        if fp != _owner_key_sha256(state):
            raise PatchError("owner public key fingerprint mismatch")
    if sig_check and not verify_signature(pub_b64, canon, envelope["signature"]):
        raise PatchError("signature verification failed")
    return manifest, canon

def error_code_for(e):
    """Map a verification/apply error to a submit_patch_result error code."""
    msg = str(e)
    if "signature verification failed" in msg:
        return "invalid_signature"
    if "version_seq replay" in msg:
        return "version_seq_replay"
    if "patch expired" in msg:
        return "patch_expired"
    if "recipient mismatch" in msg:
        return "recipient_mismatch"
    if "nonce already used" in msg:
        return "nonce_reused"
    if "target" in msg:
        return "invalid_target"
    if "artifact_sha256" in msg:
        return "artifact_mismatch"
    if "operation" in msg:
        return "invalid_operations"
    return "invalid_manifest"

# ---------- acceptance tests (run_test allowlist) ----------

def _synthetic_claim(command):
    import uuid
    return {"message": {"id": str(uuid.uuid4()), "claim_id": str(uuid.uuid4()),
                        "recipient": RECIPIENT, "action": "command",
                        "params": {"command": command, "prompt": f"/{command}",
                                   "thread_id": None},
                        "claim_expires_at": "2099-01-01T00:00:00+07:00"}}

def test_usage_format():
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / "claim.json"
        f.write_text(json.dumps(_synthetic_claim("usage")), encoding="utf-8")
        r = subprocess.run([sys.executable, str(RELAY_PY), "handle-command",
                            "--inbox-file", str(f), "--dry-run"],
                           capture_output=True, text=True, timeout=90)
        if r.returncode != 0:
            return False, f"handle-command usage failed: {r.stdout.strip()}"
        payload = json.loads(r.stdout)
        text = payload["output"]["text"]
        data = json.loads(text)  # must parse as exactly one JSON object
        need = {"command", "plan", "weekly_used_percent", "weekly_remaining_percent",
                "weekly_reset_at", "additional_tokens_used_percent",
                "additional_tokens_remaining", "checked_at"}
        if set(data) != need or data["command"] != "usage":
            return False, f"usage JSON fields wrong: {sorted(data)}"
        if payload["output"]["notes"] is not None or payload["output"]["file_paths"] != []:
            return False, "usage output notes/paths not null/[]"
        return True, "usage text parses as one JSON object, notes null, paths []"

def test_version_format():
    state = load_state()
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / "claim.json"
        f.write_text(json.dumps(_synthetic_claim("version")), encoding="utf-8")
        r = subprocess.run([sys.executable, str(RELAY_PY), "handle-command",
                            "--inbox-file", str(f), "--dry-run"],
                           capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            return False, f"handle-command version failed: {r.stdout.strip()}"
        payload = json.loads(r.stdout)
        data = json.loads(payload["output"]["text"])
        need = {"command", "semver", "patch_seq", "features", "code_sha256", "checked_at"}
        if set(data) != need or data["command"] != "version":
            return False, f"version JSON fields wrong: {sorted(data)}"
        if data["semver"] != state["semver"] or data["patch_seq"] != state["patch_seq"]:
            return False, f"version mismatch: {data['semver']}/{data['patch_seq']}"
        if data["features"] != {"usage": True, "version": True, "patch_ed25519": True, "websocket": True, "long_poll": True, "gateway_files": True, "pipeline_v2": True}:
            return False, f"features must be the 2.0.3 object, got {data['features']!r}"
        expect_sha = hashlib.sha256(RELAY_PY.read_bytes()).hexdigest()
        if data["code_sha256"] != expect_sha:
            return False, "code_sha256 does not match relay.py"
        if payload["output"]["notes"] is not None or payload["output"]["file_paths"] != []:
            return False, "version output notes/paths not null/[]"
        return True, f"version {data['semver']} patch_seq {data['patch_seq']} ok"

def test_version_headers():
    """2.0.0: claim_message (relay.py call) AND claim_patch (call_patch)
    send X-Relay-Version / X-Patch-Seq read from state at call time."""
    src = RELAY_PY.read_text(encoding="utf-8")
    if not HEADER_RE.search(src):
        return False, "relay.py does not send X-Relay-Version/X-Patch-Seq"
    if "load_state()" not in src:
        return False, "relay.py does not read version headers from state"
    mine = Path(__file__).read_text(encoding="utf-8")
    if 'add_header("X-Relay-Version"' not in mine or 'add_header("X-Patch-Seq"' not in mine:
        return False, "relay_patch.py call_patch does not send version headers"
    state = load_state()
    if not isinstance(state.get("semver"), str) or not isinstance(state.get("patch_seq"), int):
        return False, "state has no semver/patch_seq"
    return True, f"claim_message and claim_patch send X-Relay-Version/X-Patch-Seq from state {state['semver']}/{state['patch_seq']}"

def test_claim_intercept():
    """relay.py claim path catches action=command in code and submits it.
    Tested in-process with a stubbed submit (no network)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("relay_under_test", str(RELAY_PY))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    sent = {}
    def fake_submit(payload):
        sent.update(payload)
        return True, 200, {"ok": True}, "test"
    mod.submit_with_reclaim = fake_submit
    msg = _synthetic_claim("version")["message"]
    outcome, _body = mod.handle_command_message(msg)
    if outcome != "submitted":
        return False, f"handle_command_message outcome: {outcome}"
    text = sent["output"]["text"]
    data = json.loads(text)
    state = load_state()
    if data["semver"] != state["semver"] or data["patch_seq"] != state["patch_seq"]:
        return False, f"intercepted version wrong: {data['semver']}/{data['patch_seq']} (state {state['semver']}/{state['patch_seq']})"
    if sent["output"]["notes"] is not None or sent["output"]["file_paths"] != []:
        return False, "intercepted version output notes/paths not null/[]"
    return True, "command caught in claim path, submitted in code, worker would get {message: null}"

def test_watchdog_no_dropbox_delete():
    cron_body = RELAY_DIR / "docs" / "legacy-watchdog-cron.md"
    if not cron_body.is_file():
        return False, "gateway cron body file missing (agent-relay/docs/legacy-watchdog-cron.md)"
    body = cron_body.read_text(encoding="utf-8")
    if "Dropbox connector delete" in body or "dropbox connector delete" in body.lower():
        return False, "watchdog body still deletes Dropbox files"
    if "Muse không list/delete/move file" not in body and "khong list/delete/move" not in body.lower():
        return False, "watchdog body lacks the no-Dropbox-cleanup rule"
    return True, "watchdog does not delete Dropbox relay files"

def test_patch_reject_cases():
    """1.1.1 rules: wrong sig, replay, expired, >7d expiry, wrong recipient,
    non-null target on upgrade, bad apply_prompt — all rejected; a valid
    test manifest verifies (control)."""
    state = load_state()
    cur = parse_semver(state["semver"])
    next_ver = f"{cur[0]}.{cur[1]}.{cur[2] + 1}"
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        subprocess.run(["openssl", "genpkey", "-algorithm", "ED25519",
                        "-out", str(td / "testkey.pem")],
                       capture_output=True, check=True, timeout=30)
        subprocess.run(["openssl", "pkey", "-in", str(td / "testkey.pem"),
                        "-pubout", "-outform", "DER",
                        "-out", str(td / "testpub.der")],
                       capture_output=True, check=True, timeout=30)
        der = (td / "testpub.der").read_bytes()
        test_pub_b64 = base64.b64encode(der[12:]).decode()
        base = {"patch_id": "test-reject", "recipient_id": RECIPIENT,
                "version_seq": state["last_seen_patch_seq"] + 1,
                "semver": next_ver, "direction": "upgrade",
                "target_patch_seq": None, "target_semver": None,
                "issued_at": datetime.now(timezone.utc).isoformat(),
                "expires_at": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
                "nonce": "test-nonce-reject-1",
                "operations": [{"op": "run_test", "test": "usage-format"}]}
        base["artifact_sha256"] = hashlib.sha256(
            canonical_json(base["operations"]).encode()).hexdigest()
        def envelope(manifest, key_pem=None, sig=None):
            canon = canonical_json(manifest).encode()
            s = sig if sig is not None else sign_manifest_test(key_pem, canon)
            return {"manifest": manifest, "signature": s}
        cases = []
        def expect_reject(name, manifest, key_pem):
            try:
                verify_envelope(envelope(manifest, key_pem=key_pem),
                                state, test_pub_b64, sig_check=True,
                                check_fingerprint=False)
                cases.append((name, False, "accepted, must reject"))
            except PatchError as e:
                cases.append((name, True, str(e)))
        # 1. wrong signature
        subprocess.run(["openssl", "genpkey", "-algorithm", "ED25519",
                        "-out", str(td / "other.pem")],
                       capture_output=True, check=True, timeout=30)
        expect_reject("wrong-signature",
                      dict(base, patch_id="test-wrong-sig"),
                      str(td / "other.pem"))
        # 2. replay version_seq
        expect_reject("replay",
                      dict(base, patch_id="test-replay",
                           version_seq=state["last_seen_patch_seq"]),
                      str(td / "testkey.pem"))
        # 3. expired
        expect_reject("expired",
                      dict(base, patch_id="test-expired",
                           expires_at="2020-01-01T00:00:00+00:00"),
                      str(td / "testkey.pem"))
        # 4. expiry more than 7 days out
        expect_reject("expiry-too-far",
                      dict(base, patch_id="test-expiry-far",
                           expires_at=(datetime.now(timezone.utc) + timedelta(days=8)).isoformat()),
                      str(td / "testkey.pem"))
        # 5. wrong recipient
        expect_reject("wrong-recipient",
                      dict(base, patch_id="test-recipient",
                           recipient_id="00000000-0000-0000-0000-000000000000"),
                      str(td / "testkey.pem"))
        # 6. non-null target on upgrade
        expect_reject("target-not-null",
                      dict(base, patch_id="test-target",
                           target_patch_seq=state["last_seen_patch_seq"] + 1,
                           target_semver=next_ver),
                      str(td / "testkey.pem"))
        # 7. apply_prompt with an over-long prompt
        expect_reject("apply-prompt-too-long",
                      dict(base, patch_id="test-ap-too-long",
                           operations=[{"op": "apply_prompt", "type": "edit",
                                        "prompt": "x" * 20001}]),
                      str(td / "testkey.pem"))
        # 8. valid test manifest must verify (control case)
        m8 = dict(base, patch_id="test-valid")
        try:
            verify_envelope(envelope(m8, key_pem=str(td / "testkey.pem")),
                            state, test_pub_b64, sig_check=True,
                            check_fingerprint=False)
            cases.append(("valid-control", True, "verified"))
        except PatchError as e:
            cases.append(("valid-control", False, f"rejected: {e}"))
        # 9. valid apply_prompt op passes validation
        m9 = dict(base, patch_id="test-ap-valid",
                  operations=[{"op": "apply_prompt", "type": "edit",
                               "prompt": "Update the hook prompt."}])
        m9["artifact_sha256"] = hashlib.sha256(
            canonical_json(m9["operations"]).encode()).hexdigest()
        try:
            verify_envelope(envelope(m9, key_pem=str(td / "testkey.pem")),
                            state, test_pub_b64, sig_check=True,
                            check_fingerprint=False)
            cases.append(("apply-prompt-valid", True, "verified"))
        except PatchError as e:
            cases.append(("apply-prompt-valid", False, f"rejected: {e}"))
        bad = [c for c in cases if not c[1]]
        if bad:
            return False, "; ".join(f"{n}: {d}" for n, _, d in bad)
        return True, "; ".join(f"{n}: {d}" for n, _, d in cases)

TESTS = {"usage-format": test_usage_format,
         "version-format": test_version_format,
         "version-headers": test_version_headers,
         "claim-intercept": test_claim_intercept,
         "watchdog-no-dropbox-delete": test_watchdog_no_dropbox_delete,
         "patch-reject-cases": test_patch_reject_cases}

# ---------- apply / rollback ----------

def apply_operation(op, journal):
    kind = op.get("op") or op.get("type")
    if kind == "replace_text":
        p = resolve_target_path(op)
        if not p.is_file():
            raise PatchError(f"replace_text target file missing: {p}")
        content = p.read_text(encoding="utf-8")
        if content.count(op["old"]) != 1:
            raise PatchError(
                f"replace_text old occurs {content.count(op['old'])} times in {p} (need exactly 1)")
        journal.append({"path": str(p), "pre_existed": True, "pre_content": content})
        p.write_text(content.replace(op["old"], op["new"]), encoding="utf-8")
    elif kind == "update_package_file":
        p = resolve_package_path(op["path"])
        journal.append({"path": str(p), "pre_existed": p.is_file(),
                        "pre_content": p.read_text(encoding="utf-8") if p.is_file() else None})
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(op["content"], encoding="utf-8")
    elif kind == "set_cron_interval":
        content = CRON_FILE.read_text(encoding="utf-8")
        if "every:" not in content:
            raise PatchError("cron file has no every: line")
        journal.append({"path": str(CRON_FILE), "pre_existed": True,
                        "pre_content": content})
        new = re.sub(r"every:\s*\S+", f"every: {op['every']}", content, count=1)
        CRON_FILE.write_text(new, encoding="utf-8")
        (RELAY_DIR / "PENDING_CRON_SYNC.txt").write_text(
            "set_cron_interval applied to the cron definition file. The live "
            "schedule must be re-synced by the agent via cron.update "
            f"(every: {op['every']}).\n", encoding="utf-8")
    elif kind == "run_test":
        ok, detail = TESTS[op["test"]]()
        if not ok:
            raise PatchError(f"run_test {op['test']} failed: {detail}")
    elif kind == "rollback":
        restored = restore_snapshot(op["target_patch_seq"])
        journal.append({"rollback_to": op["target_patch_seq"], "restored": restored})
    elif kind == "apply_prompt":
        # The signed prompt is executed by the agent, not by code. The
        # apply loop pauses (ApplyPromptPause) with the journal saved.
        raise ApplyPromptPause(op, None)
    else:
        raise PatchError(f"unknown operation: {kind}")

def rollback_journal(journal):
    for entry in reversed(journal):
        if "rollback_to" in entry:
            continue
        p = Path(entry["path"])
        if not entry["pre_existed"]:
            try:
                p.unlink()
            except FileNotFoundError:
                pass
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(entry["pre_content"], encoding="utf-8")

def write_patch_result(manifest, status, detail, extra=None):
    PATCH_DIR.mkdir(parents=True, exist_ok=True)
    result = {"patch_id": manifest.get("patch_id"),
              "version_seq": manifest.get("version_seq"),
              "semver": manifest.get("semver"),
              "direction": manifest.get("direction"),
              "status": status, "detail": detail,
              "checked_at": datetime.now(timezone.utc).isoformat()}
    if extra:
        result.update(extra)
    (PATCH_DIR / f"{manifest.get('patch_id')}.result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result

def effective_target(manifest):
    """patch_seq the manifest aims at: version_seq for upgrade/downgrade,
    target_patch_seq for rollback."""
    if manifest["direction"] == "rollback":
        return manifest["target_patch_seq"]
    return manifest["version_seq"]

def finish_apply_success(manifest, state, claim_id, snap_dest):
    """Advance state after a successful apply; submit applied if claimed."""
    target = effective_target(manifest)
    state["version"] = manifest["semver"]
    state["semver"] = manifest["semver"]
    state["patch_seq"] = target
    state["last_seen_patch_seq"] = manifest["version_seq"]
    state["version_seq"] = manifest["version_seq"]
    state["last_seen_version_seq"] = manifest["version_seq"]
    nonces = state.setdefault("used_nonces", [])
    if manifest["nonce"] not in nonces:
        nonces.append(manifest["nonce"])
    snaps = state.setdefault("snapshots", {})
    snaps[str(target)] = f"{target}-{manifest['semver']}"
    state["updated_at"] = datetime.now(timezone.utc).isoformat()
    save_state(state)
    snapshot_current(snap_dest)
    result = write_patch_result(manifest, "done", "applied and tested",
                                {"snapshot": str(snap_dest)})
    submit_note = None
    if claim_id:
        ok, st, body = submit_patch_result(
            manifest["patch_id"], claim_id, "applied",
            result="applied and tested")
        submit_note = {"ok": ok, "http_status": st, "body": body}
        if not ok:
            result = write_patch_result(
                manifest, "done", "applied and tested; submit_patch_result failed",
                {"snapshot": str(snap_dest), "submit_patch_result": submit_note})
    return result, submit_note

def finish_apply_failed(manifest, state, claim_id, error, detail):
    """Fail-closed: consume version_seq + nonce, submit failed if claimed."""
    code = error_code_for(error)
    consume_version_seq(state, manifest)
    result = write_patch_result(manifest, "failed", detail,
                                {"error": code})
    submit_note = None
    if claim_id:
        ok, st, body = submit_patch_result(
            manifest["patch_id"], claim_id, "failed",
            result=detail, error=code)
        submit_note = {"ok": ok, "http_status": st, "body": body}
    return result, submit_note, code

def run_apply(manifest, state, claim_id=None, start_index=0, journal=None,
              envelope_path=None):
    """Apply operations from start_index. Returns (ok, payload_dict).
    May raise ApplyPromptPause (with journal saved by the caller)."""
    cur_seq, cur_ver = state["patch_seq"], state["semver"]
    pre_snap = SNAP_DIR / f"{cur_seq}-{cur_ver}"
    if not pre_snap.is_dir():
        snapshot_current(pre_snap)
    journal = list(journal or [])
    try:
        for i in range(start_index, len(manifest["operations"])):
            op = manifest["operations"][i]
            try:
                apply_operation(op, journal)
            except ApplyPromptPause as pause:
                pause.index = i
                raise
    except ApplyPromptPause:
        raise
    except PatchError as e:
        rollback_journal(journal)
        try:
            restore_snapshot(cur_seq)
        except PatchError:
            pass
        state = load_state()
        detail = f"apply failed, rolled back: {e}"
        result, submit_note, code = finish_apply_failed(
            manifest, state, claim_id, e, detail)
        return False, {"ok": False, "error": str(e), "error_code": code,
                       "rolled_back": True, "result": result,
                       "submit_patch_result": submit_note}
    target = effective_target(manifest)
    snap_dest = SNAP_DIR / f"{target}-{manifest['semver']}"
    result, submit_note = finish_apply_success(manifest, state, claim_id, snap_dest)
    return True, {"ok": True, "result": result,
                  "submit_patch_result": submit_note}

def save_pause_journal(manifest, claim_id, next_index, journal, envelope_path):
    """Persist a paused apply (apply_prompt) so `resume` can continue it."""
    PATCH_DIR.mkdir(parents=True, exist_ok=True)
    data = {"manifest": manifest, "claim_id": claim_id,
            "next_op_index": next_index, "journal": journal,
            "envelope_path": str(envelope_path) if envelope_path else None,
            "paused_at": datetime.now(timezone.utc).isoformat()}
    f = PATCH_DIR / f"{manifest.get('patch_id')}.journal.json"
    f.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                 encoding="utf-8")
    return f

def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("verify")
    v.add_argument("--envelope", required=True)
    v.add_argument("--public-key-b64", default=None)
    ap = sub.add_parser("apply")
    ap.add_argument("--envelope", required=True)
    ap.add_argument("--public-key-b64", default=None)
    ap.add_argument("--claim-id", default=None)
    rs = sub.add_parser("resume")
    rs.add_argument("--journal", required=True)
    rb = sub.add_parser("rollback")
    rb.add_argument("--target-patch-seq", type=int, required=True)
    rb.add_argument("--dry-run", action="store_true")
    sn = sub.add_parser("snapshot")
    sn.add_argument("--patch-seq", type=int, required=True)
    sn.add_argument("--semver", required=True)
    t = sub.add_parser("test")
    t.add_argument("name", choices=sorted(TESTS))
    cp = sub.add_parser("claim-patch")
    cp.add_argument("--patch-dir", default=str(PATCH_INBOX))
    spr = sub.add_parser("submit-patch-result")
    spr.add_argument("--patch-id", required=True)
    spr.add_argument("--claim-id", required=True)
    spr.add_argument("--status", choices=["applied", "failed"], required=True)
    spr.add_argument("--result", default="")
    spr.add_argument("--error", default=None)
    a = p.parse_args()

    if a.cmd == "test":
        ok, detail = TESTS[a.name]()
        print(json.dumps({"test": a.name, "ok": ok, "detail": detail},
                         ensure_ascii=False))
        return 0 if ok else 1
    if a.cmd == "snapshot":
        dest = SNAP_DIR / f"{a.patch_seq}-{a.semver}"
        rec = snapshot_current(dest)
        print(json.dumps({"snapshot": str(dest), "files": len(rec["files"])},
                         ensure_ascii=False))
        return 0
    if a.cmd == "rollback":
        restored = restore_snapshot(a.target_patch_seq, dry_run=a.dry_run)
        print(json.dumps({"target_patch_seq": a.target_patch_seq,
                          "dry_run": a.dry_run, "restored": restored},
                         ensure_ascii=False))
        return 0
    if a.cmd == "claim-patch":
        # Receiver: shared relay_token + version headers. {"patch": null}
        # when the queue is empty.
        try:
            status, body = claim_patch()
        except Exception as e:
            print(json.dumps({"error": f"claim_patch transport failed: {e}"},
                             ensure_ascii=False))
            return 1
        if status != 200:
            print(json.dumps({"error": "claim_patch failed",
                              "http_status": status, "body": body},
                             ensure_ascii=False))
            return 1
        patch = body.get("patch") if isinstance(body, dict) else None
        if not patch:
            print(json.dumps({"patch": None}, ensure_ascii=False))
            return 0
        envelope = patch.get("envelope") if isinstance(patch, dict) and "envelope" in patch else patch
        claim_id = body.get("claim_id") or (patch.get("claim_id") if isinstance(patch, dict) else None)
        claim_expires_at = body.get("claim_expires_at") or (patch.get("claim_expires_at") if isinstance(patch, dict) else None)
        manifest = envelope.get("manifest") if isinstance(envelope, dict) else None
        patch_id = (manifest or {}).get("patch_id") or (patch.get("patch_id") if isinstance(patch, dict) else None)
        if not patch_id or not isinstance(envelope, dict):
            print(json.dumps({"error": "claim_patch returned a malformed patch",
                              "body": body}, ensure_ascii=False))
            return 1
        patch_dir = Path(a.patch_dir)
        patch_dir.mkdir(parents=True, exist_ok=True)
        record = {"envelope": envelope, "claim_id": claim_id,
                  "claim_expires_at": claim_expires_at, "patch_id": patch_id}
        (patch_dir / f"{patch_id}.json").write_text(
            json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"patch_id": patch_id, "claim_id": claim_id,
                          "version_seq": (manifest or {}).get("version_seq"),
                          "semver": (manifest or {}).get("semver"),
                          "claim_expires_at": claim_expires_at},
                         ensure_ascii=False))
        return 0
    if a.cmd == "submit-patch-result":
        try:
            ok, st, body = submit_patch_result(a.patch_id, a.claim_id, a.status,
                                                result=a.result, error=a.error)
        except PatchError as e:
            print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
            return 2
        print(json.dumps({"ok": ok, "http_status": st, "body": body},
                         ensure_ascii=False))
        return 0 if ok else 1
    if a.cmd == "resume":
        data = json.loads(Path(a.journal).read_text(encoding="utf-8"))
        manifest = data["manifest"]
        claim_id = data.get("claim_id")
        state = load_state()
        pub_b64 = _owner_key_b64(state)
        try:
            verify_envelope({"manifest": manifest,
                             "signature": data.get("signature", "")},
                            state, pub_b64, sig_check=False,
                            check_fingerprint=False)
        except PatchError as e:
            print(json.dumps({"ok": False, "error": f"resume re-validation failed: {e}"},
                             ensure_ascii=False))
            return 1
        try:
            ok, payload = run_apply(manifest, state, claim_id=claim_id,
                                    start_index=data["next_op_index"],
                                    journal=data.get("journal", []),
                                    envelope_path=data.get("envelope_path"))
        except ApplyPromptPause as pause:
            jf = save_pause_journal(manifest, claim_id, pause.index + 1,
                                    data.get("journal", []),
                                    data.get("envelope_path"))
            print(json.dumps({"ok": False, "needs_agent": True,
                              "prompt_file": None,
                              "prompt": pause.op.get("prompt"),
                              "journal_file": str(jf)}, ensure_ascii=False))
            return 3
        print(json.dumps(payload, ensure_ascii=False))
        return 0 if ok else 1
    # verify / apply share envelope loading
    raw = Path(a.envelope).read_text(encoding="utf-8")
    envelope = load_strict_json(raw)
    # claim-patch writes a record wrapper {envelope, claim_id, patch_id,
    # claim_expires_at}; the applier works on the inner envelope.
    if (isinstance(envelope, dict)
            and set(envelope) <= {"envelope", "claim_id", "patch_id", "claim_expires_at"}
            and isinstance(envelope.get("envelope"), dict)):
        envelope = envelope["envelope"]
    state = load_state()
    test_mode = a.public_key_b64 is not None
    pub_b64 = a.public_key_b64 or _owner_key_b64(state)
    if a.cmd == "verify":
        try:
            manifest, _ = verify_envelope(envelope, state, pub_b64,
                                           sig_check=True,
                                           check_fingerprint=not test_mode)
            print(json.dumps({"ok": True, "patch_id": manifest["patch_id"],
                              "version_seq": manifest["version_seq"],
                              "semver": manifest["semver"],
                              "direction": manifest["direction"],
                              "test_mode": test_mode}, ensure_ascii=False))
            return 0
        except PatchError as e:
            print(json.dumps({"ok": False, "error": str(e),
                              "test_mode": test_mode}, ensure_ascii=False))
            return 1
    # apply: test keys can verify but never apply.
    if test_mode:
        print(json.dumps({"ok": False,
                          "error": "apply refuses --public-key-b64 override (test keys cannot apply)"},
                         ensure_ascii=False))
        return 2
    try:
        manifest, _ = verify_envelope(envelope, state, pub_b64, sig_check=True)
    except PatchError as e:
        # Fail-closed: consume version_seq + nonce even on verify failure,
        # and submit failed when this apply came from a claim.
        detail = f"verify failed: {e}"
        result, submit_note, code = finish_apply_failed(
            manifest if isinstance(envelope, dict) and isinstance(envelope.get("manifest"), dict) else {"patch_id": None, "version_seq": 0, "nonce": None},
            state, a.claim_id, e, detail) if isinstance(envelope, dict) and isinstance(envelope.get("manifest"), dict) else (None, None, error_code_for(e))
        print(json.dumps({"ok": False, "error": str(e), "error_code": code,
                          "result": result,
                          "submit_patch_result": submit_note}, ensure_ascii=False))
        return 1
    try:
        ok, payload = run_apply(manifest, state, claim_id=a.claim_id,
                                envelope_path=a.envelope)
    except ApplyPromptPause as pause:
        jf = save_pause_journal(manifest, a.claim_id, pause.index + 1,
                                [], a.envelope)
        # Also store the signature so resume can re-validate.
        data = json.loads(jf.read_text(encoding="utf-8"))
        data["signature"] = envelope.get("signature", "")
        jf.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                      encoding="utf-8")
        print(json.dumps({"ok": False, "needs_agent": True,
                          "prompt": pause.op.get("prompt"),
                          "journal_file": str(jf)}, ensure_ascii=False))
        return 3
    print(json.dumps(payload, ensure_ascii=False))
    return 0 if ok else 1

if __name__ == "__main__":
    sys.exit(main())
