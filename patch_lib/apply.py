"""Patch lib: apply. Split out of relay_patch.py in 2.1.0-dev.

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
__all__ = ['snapshot_current', 'restore_snapshot', 'apply_operation', 'rollback_journal', 'write_patch_result', 'effective_target', 'finish_apply_success', 'finish_apply_failed', 'run_apply', 'save_pause_journal']

# ---------- snapshots ----------

def snapshot_current(dest_dir):
    """Copy SNAPSHOT_FILES (+ group system_prompts) into dest_dir; write record."""
    SNAPSHOT_FILES = _cfg.SNAPSHOT_FILES  # refresh from config at call time
    RELAY_DIR = _cfg.RELAY_DIR  # refresh from config at call time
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
    SNAP_DIR = _cfg.SNAP_DIR  # refresh from config at call time
    STATE_FILE = _cfg.STATE_FILE  # refresh from config at call time
    RELAY_DIR = _cfg.RELAY_DIR  # refresh from config at call time
    RESTORE_MAP = _cfg.RESTORE_MAP  # refresh from config at call time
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

# ---------- apply / rollback ----------

def apply_operation(op, journal):
    CRON_FILE = _cfg.CRON_FILE  # refresh from config at call time
    RELAY_DIR = _cfg.RELAY_DIR  # refresh from config at call time
    from patch_lib.verify import resolve_package_path, resolve_target_path  # lazy: avoid import cycle
    from patch_lib.tests import TESTS  # lazy: avoid import cycle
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
    PATCH_DIR = _cfg.PATCH_DIR  # refresh from config at call time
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
    from patch_lib.http import submit_patch_result  # lazy: avoid import cycle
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
    from patch_lib.verify import error_code_for  # lazy: avoid import cycle
    from patch_lib.http import submit_patch_result  # lazy: avoid import cycle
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
    SNAP_DIR = _cfg.SNAP_DIR  # refresh from config at call time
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
    PATCH_DIR = _cfg.PATCH_DIR  # refresh from config at call time
    PATCH_DIR.mkdir(parents=True, exist_ok=True)
    data = {"manifest": manifest, "claim_id": claim_id,
            "next_op_index": next_index, "journal": journal,
            "envelope_path": str(envelope_path) if envelope_path else None,
            "paused_at": datetime.now(timezone.utc).isoformat()}
    f = PATCH_DIR / f"{manifest.get('patch_id')}.journal.json"
    f.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                 encoding="utf-8")
    return f
