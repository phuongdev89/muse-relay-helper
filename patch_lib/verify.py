"""Patch lib: verify. Split out of relay_patch.py in 2.1.0-dev.

No behaviour change. Cross-module calls use lazy imports inside
functions to avoid import cycles; config values are refreshed from
patch_lib.config at call time.
"""
import argparse, base64, hashlib, json, os, re, shutil, subprocess, sys, tempfile, urllib.error, urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path
from patch_lib.config import *  # noqa: F401,F403
from patch_lib.config import _DOTENV, _env, _env_int, _load_dotenv, _owner_key_b64, _owner_key_sha256, _parse_dotenv_file, _read_state_value, _state_file_path  # noqa: F401
from patch_lib import config as _cfg  # noqa: F401
__all__ = ['_reject_float', '_reject_const', 'load_strict_json', 'check_int_or_str_tree', 'canonical_json', 'verify_signature', 'sign_manifest_test', 'resolve_target_path', 'resolve_package_path', 'validate_operation', 'validate_manifest', 'verify_envelope', 'error_code_for']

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
    ALLOWED_TARGETS = _cfg.ALLOWED_TARGETS  # refresh from config at call time
    TARGET_FILES = _cfg.TARGET_FILES  # refresh from config at call time
    HOME = _cfg.HOME  # refresh from config at call time
    ALLOWED_ROOTS = _cfg.ALLOWED_ROOTS  # refresh from config at call time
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
    HOME = _cfg.HOME  # refresh from config at call time
    ALLOWED_ROOTS = _cfg.ALLOWED_ROOTS  # refresh from config at call time
    if not isinstance(rel, str) or not rel:
        raise PatchError("update_package_file needs a string path")
    p = (HOME / "workspace" / rel).resolve() if not rel.startswith("/") else Path(rel).resolve()
    if not any(str(p).startswith(str(r.resolve()) + os.sep) or p == r.resolve()
               for r in ALLOWED_ROOTS):
        raise PatchError(f"path outside allowed relay roots: {rel}")
    return p

def validate_operation(op):
    EVERY_RE = _cfg.EVERY_RE  # refresh from config at call time
    from patch_lib.tests import TESTS  # lazy: avoid import cycle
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
    RECIPIENT = _cfg.RECIPIENT  # refresh from config at call time
    MAX_EXPIRY_DAYS = _cfg.MAX_EXPIRY_DAYS  # refresh from config at call time
    SNAP_DIR = _cfg.SNAP_DIR  # refresh from config at call time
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
