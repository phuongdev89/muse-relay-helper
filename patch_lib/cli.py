"""Patch lib: cli. Split out of relay_patch.py in 2.1.0-dev.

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
__all__ = ['main']

def main():
    SNAP_DIR = _cfg.SNAP_DIR  # refresh from config at call time
    PATCH_INBOX = _cfg.PATCH_INBOX  # refresh from config at call time
    from patch_lib.tests import TESTS  # lazy: avoid import cycle
    from patch_lib.apply import finish_apply_failed, restore_snapshot, run_apply, save_pause_journal, snapshot_current  # lazy: avoid import cycle
    from patch_lib.http import claim_patch, submit_patch_result  # lazy: avoid import cycle
    from patch_lib.verify import error_code_for, load_strict_json, verify_envelope  # lazy: avoid import cycle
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
