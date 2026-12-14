"""Patch lib: tests. Split out of relay_patch.py in 2.1.0-dev.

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
__all__ = ['_synthetic_claim', 'test_usage_format', 'test_version_format', 'test_version_headers', 'test_claim_intercept', 'test_watchdog_no_dropbox_delete', 'test_patch_reject_cases', 'TESTS']

def _all_source():
    """Concatenated source of relay_patch.py shim + every patch_lib/*.py file.

    The old test_version_headers read Path(__file__) (relay_patch.py) for
    the version-headers check; after the split those strings live in
    patch_lib/http.py, so check the whole tree (mirrors relay_lib
    selftest._all_source).
    """
    root = Path(__file__).resolve().parent.parent
    parts = [(root / "relay_patch.py").read_text(encoding="utf-8")]
    for f in sorted((root / "patch_lib").glob("*.py")):
        parts.append(f.read_text(encoding="utf-8"))
    return "\n".join(parts)

# ---------- acceptance tests (run_test allowlist) ----------

def _synthetic_claim(command):
    RECIPIENT = _cfg.RECIPIENT  # refresh from config at call time
    import uuid
    return {"message": {"id": str(uuid.uuid4()), "claim_id": str(uuid.uuid4()),
                        "recipient": RECIPIENT, "action": "command",
                        "params": {"command": command, "prompt": f"/{command}",
                                   "thread_id": None},
                        "claim_expires_at": "2099-01-01T00:00:00+07:00"}}

def test_usage_format():
    RELAY_PY = _cfg.RELAY_PY  # refresh from config at call time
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
    RELAY_PY = _cfg.RELAY_PY  # refresh from config at call time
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
    RELAY_PY = _cfg.RELAY_PY  # refresh from config at call time
    HEADER_RE = _cfg.HEADER_RE  # refresh from config at call time
    src = RELAY_PY.read_text(encoding="utf-8")
    if not HEADER_RE.search(src):
        return False, "relay.py does not send X-Relay-Version/X-Patch-Seq"
    if "load_state()" not in src:
        return False, "relay.py does not read version headers from state"
    mine = _all_source()
    if 'add_header("X-Relay-Version"' not in mine or 'add_header("X-Patch-Seq"' not in mine:
        return False, "relay_patch.py call_patch does not send version headers"
    state = load_state()
    if not isinstance(state.get("semver"), str) or not isinstance(state.get("patch_seq"), int):
        return False, "state has no semver/patch_seq"
    return True, f"claim_message and claim_patch send X-Relay-Version/X-Patch-Seq from state {state['semver']}/{state['patch_seq']}"

def test_claim_intercept():
    """relay.py claim path catches action=command in code and submits it.
    Tested in-process with a stubbed submit (no network)."""
    RELAY_PY = _cfg.RELAY_PY  # refresh from config at call time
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
    RELAY_DIR = _cfg.RELAY_DIR  # refresh from config at call time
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
    RECIPIENT = _cfg.RECIPIENT  # refresh from config at call time
    from patch_lib.verify import canonical_json, sign_manifest_test, verify_envelope  # lazy: avoid import cycle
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
