"""Relay inbox: state folders, sidecars, claim-save / claim handling.

Split out of relay.py in 2.1.0-dev (step 2). No behaviour change.

Path resolution: the folder constants and INBOX_DIR / GROUPS_DIR are
read from relay_lib.config at CALL time (_cfg.INBOX_DIR), not copied
at import time. That keeps one source of truth: the self-test and the
tests/ suites swap the inbox into a tmp dir through
relay._set_inbox_dir(), which sets both relay.py's global and
relay_lib.config.INBOX_DIR -- the moved functions see the swap
because they read it here.
"""
import json, os
from pathlib import Path

from relay_lib import config as _cfg

__all__ = [
    "_ids_in_folder", "_write_json_atomic", "drain_order", "find_message",
    "locate_message", "message_meta", "move_message", "read_meta",
    "save_group_system_prompt", "update_meta", "write_inbox_atomic",
    "write_sidecar",
]

def message_meta(message):
    return {"message_id": message.get("id"),
            "claim_id": message.get("claim_id"),
            "action": message.get("action"),
            "claim_expires_at": message.get("claim_expires_at"),
            "retries": 0,
            "last_runner": None,
            "failed_reason": None}

def write_sidecar(inbox_dir, message):
    if not message.get("id"):
        raise ValueError("claim message has no id, cannot write sidecar")
    inbox_dir = Path(inbox_dir)
    inbox_dir.mkdir(parents=True, exist_ok=True)
    meta = message_meta(message)
    meta_path = inbox_dir / f"{message['id']}.meta.json"
    if not meta_path.is_file():
        tmp = meta_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.rename(tmp, meta_path)
    return meta_path, meta

def _write_json_atomic(path, obj):
    """Write JSON via tmp file + rename (atomic, same filesystem)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.rename(tmp, path)
    return path

def _ids_in_folder(folder):
    """Message ids in one state folder (oldest first)."""
    d = _cfg.INBOX_DIR / folder
    if not d.is_dir():
        return []
    out = []
    for f in sorted(d.glob("*.json"), key=lambda p: p.stat().st_mtime):
        if f.name.endswith(".meta.json"):
            continue
        out.append(f.name[:-len(".json")])
    return out

def find_message(mid):
    """(folder, message_path, meta_path) for a message id, or
    (None, None, None). Searches all 5 state folders; a message lives in
    exactly one. Paths are computed from relay_lib.config.INBOX_DIR at
    call time, so the self-test's tmp-dir swapping (via
    relay._set_inbox_dir) keeps working."""
    for folder in _cfg.STATE_FOLDERS:
        p = _cfg.INBOX_DIR / folder / f"{mid}.json"
        if p.is_file():
            return folder, p, _cfg.INBOX_DIR / folder / f"{mid}.meta.json"
    return None, None, None

def read_meta(mid):
    """Sidecar dict for a message id, or None (missing/unreadable)."""
    _folder, _p, meta_path = find_message(mid)
    if meta_path is None or not meta_path.is_file():
        return None
    try:
        return json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception:
        return None

def update_meta(mid, **fields):
    """Update sidecar fields in place (atomic). Returns the updated meta,
    or None when the message/sidecar does not exist."""
    _folder, _p, meta_path = find_message(mid)
    if meta_path is None:
        return None
    meta = {}
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            meta = {}
    meta.update(fields)
    _write_json_atomic(meta_path, meta)
    return meta

def move_message(mid, dest_folder, **meta_updates):
    """Move a message + sidecar to another state folder (atomic renames).
    Returns the destination folder, or None if the message is not found.
    A missing sidecar is rebuilt from the claim JSON so the message keeps
    its claim_id/expires wherever it goes."""
    folder, msg_path, meta_path = find_message(mid)
    if folder is None:
        return None
    if folder == dest_folder:
        if meta_updates:
            update_meta(mid, **meta_updates)
        return dest_folder
    dest_dir = _cfg.INBOX_DIR / dest_folder
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_msg = dest_dir / f"{mid}.json"
    try:
        os.rename(msg_path, dest_msg)
    except FileNotFoundError:
        return None
    if meta_path.is_file():
        try:
            os.rename(meta_path, dest_dir / f"{mid}.meta.json")
        except FileNotFoundError:
            pass
    else:
        try:
            body = json.loads(dest_msg.read_text(encoding="utf-8"))
            write_sidecar(dest_dir, body.get("message") or {})
        except Exception:
            pass
    if meta_updates:
        update_meta(mid, **meta_updates)
    return dest_folder

def locate_message(mid):
    folder, msg_path, meta_path = find_message(mid)
    if folder is None:
        return {"message_id": mid, "folder": None,
                "message_file": None, "meta_file": None}
    return {"message_id": mid, "folder": folder,
            "message_file": str(msg_path),
            "meta_file": str(meta_path) if meta_path.is_file() else None}

def save_group_system_prompt(claim):
    group = claim.get("group") or {}
    prompt = group.get("system_prompt")
    if not prompt:
        return None
    msg = claim.get("message") or {}
    params = msg.get("params") or {}
    # Persist by thread_id first (spec 11): the worker chat keys group
    # state on thread_id so a fresh worker never loses it.
    gid = params.get("thread_id") or group.get("thread_id") or group.get("id") or msg.get("id")
    if not gid:
        return None
    dest = _cfg.GROUPS_DIR / str(gid) / "system_prompt.md"
    if dest.is_file():
        return str(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(prompt, encoding="utf-8")
    return str(dest)

def write_inbox_atomic(claim):
    """Write sidecar + inbox JSON atomically into 1_pending/, idempotent
    per message_id. Returns (inbox_path, wrote_new_bool). Never overwrites
    an existing file for the same message in ANY of the 5 folders."""
    message = claim.get("message") or {}
    msg_id = message.get("id")
    if not msg_id:
        raise ValueError("claim has no message id")
    folder, _p, _m = find_message(msg_id)
    if folder is not None:
        return _cfg.INBOX_DIR / folder / f"{msg_id}.json", False
    pending = _cfg.INBOX_DIR / _cfg.FOLDER_PENDING
    write_sidecar(pending, message)
    save_group_system_prompt(claim)
    tmp = pending / f".{msg_id}.tmp"
    tmp.write_text(json.dumps(claim, ensure_ascii=False), encoding="utf-8")
    os.rename(tmp, pending / f"{msg_id}.json")
    return pending / f"{msg_id}.json", True


def drain_order():
    """1_pending/ drain order: action="command" messages first (stop/new
    before ordinary work), then the rest, each group oldest first.
    Returns a list of message ids. /claim_message has no action/command
    filter (body is only {} or {"wait_seconds": N}), so priority is
    enforced client-side: commands are answered inline in the claim
    path, and when one does land in the inbox this order (used by
    wait-for-work.sh and the claim hook) drains it first."""
    items = []
    pending = _cfg.INBOX_DIR / _cfg.FOLDER_PENDING
    if pending.is_dir():
        for f in sorted(pending.glob("*.json")):
            if f.name.endswith(".meta.json"):
                continue
            mid = f.name[:-len(".json")]
            is_cmd = False
            try:
                body = json.loads(f.read_text(encoding="utf-8"))
                is_cmd = (body.get("message") or {}).get("action") == "command"
            except Exception:
                is_cmd = False
            items.append((0 if is_cmd else 1, f.stat().st_mtime, mid))
    items.sort(key=lambda t: (t[0], t[1]))
    return [mid for _c, _t, mid in items]
