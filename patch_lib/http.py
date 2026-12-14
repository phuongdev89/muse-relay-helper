"""Patch lib: http. Split out of relay_patch.py in 2.1.0-dev.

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
__all__ = ['NoRedirect', 'call_patch', 'submit_patch_result', 'claim_patch']

# ---------- Supabase transport (shared relay_token, version headers) ----------

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise RuntimeError("redirect refused, verify the endpoint")

def call_patch(path, payload):
    """POST a patch-channel function with the shared x-relay-token plus
    X-Relay-Version / X-Patch-Seq read from state.json AT CALL TIME."""
    BASE = _cfg.BASE  # refresh from config at call time
    ALLOWED = _cfg.ALLOWED  # refresh from config at call time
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
