#!/usr/bin/env python3
"""Async-media orphan rescue tests (incident 2026-12-18).

A hook worker ended its turn while a background video subagent was
still running; the file finished but production stayed "generating"
and nothing submitted until the 900s busy-phantom threshold. These
tests cover the code-level rescue: generating requires output_dir,
wait-output blocks in-turn and records resource_ready, and the
watcher recovers a stale generating message whose complete output
file already exists instead of regenerating it.

Usage: python3 tests/test-async-media-output.py
"""
import json
import os
import shutil
import sys
import tempfile
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import relay as R
from relay_lib import config as _cfg

PASS = []


def check(name, ok, detail):
    PASS.append({"test": name, "ok": bool(ok), "detail": detail})
    print(f"{'PASS' if ok else 'FAIL'} {name}: {detail}")


def fake_claim(mid, action="chat"):
    return {"message": {"id": mid, "claim_id": str(uuid.uuid4()),
                        "action": action,
                        "params": {"prompt": "make a video",
                                   "thread_id": None},
                        "claim_expires_at": "2099-01-01T00:00:00+00:00"}}


def age_production(mid, seconds):
    meta = R.read_meta(mid) or {}
    prod = dict(meta.get("production") or {})
    old = datetime.now(timezone.utc) - timedelta(seconds=seconds)
    prod["updated_at"] = old.isoformat()
    prod["generating_since"] = old.isoformat()
    R.update_meta(mid, production=prod)


def main():
    g = _cfg.__dict__
    saved = {k: g[k] for k in ("INBOX_DIR", "WORK_DIR",
                               "PROCESSING_HELD_DIR", "HOOK_STATE_DIR",
                               "RELAY_LOCAL_ROOT")}
    tmp = Path(tempfile.mkdtemp(prefix="async-media-test-"))
    try:
        R._set_inbox_dir(tmp / "inbox")
        g["WORK_DIR"] = tmp / "work"
        g["PROCESSING_HELD_DIR"] = tmp / "processing" / "held"
        g["HOOK_STATE_DIR"] = tmp / "hook-state"
        g["RELAY_LOCAL_ROOT"] = tmp / "uploads"
        for d in (g["INBOX_DIR"], g["WORK_DIR"], g["HOOK_STATE_DIR"]):
            d.mkdir(parents=True, exist_ok=True)

        # 1. generating without a recorded output_dir is refused.
        mid1 = str(uuid.uuid4())
        R.write_inbox_atomic(fake_claim(mid1))
        rid1 = str(uuid.uuid4())
        R.create_runner(rid1)
        R.collect_batch(rid1)
        refused = R.production_update(mid1, "generating")
        check("1-generating-requires-output-dir",
              not refused.get("ok")
              and refused.get("error") == "output_dir_required_for_generating",
              f"refused={refused}")

        # 2. wait-output blocks in-turn, finds the stable file, and
        # records resource_ready with its size.
        out_dir = tmp / "project1"
        out_dir.mkdir()
        video = out_dir / "media-generation-cat-0.mp4"
        video.write_bytes(b"\x00" * 4096)
        old = time.time() - 60
        os.utime(video, (old, old))
        waited = R.wait_output(mid1, timeout_secs=5, poll_secs=1,
                               stable_secs=10, output_dir=str(out_dir))
        prod1 = (R.read_meta(mid1) or {}).get("production") or {}
        check("2-wait-output-resource-ready",
              waited.get("ok") and waited.get("output_path") == str(video)
              and prod1.get("stage") == "resource_ready"
              and prod1.get("size_bytes") == 4096,
              f"waited={waited} prod={prod1}")

        # 3. Orphan rescue: stale generating + complete file on disk +
        # fresh heartbeat runner -> recovered to pending as
        # async-output-ready, production resource_ready, runner retired.
        shutil.rmtree(g["INBOX_DIR"], ignore_errors=True)
        g["INBOX_DIR"].mkdir(parents=True)
        R._set_inbox_dir(g["INBOX_DIR"])
        mid2 = str(uuid.uuid4())
        R.write_inbox_atomic(fake_claim(mid2))
        rid2 = str(uuid.uuid4())
        R.create_runner(rid2)
        R.collect_batch(rid2)
        out_dir2 = tmp / "project2"
        out_dir2.mkdir()
        ref = out_dir2 / "media-generation-character-reference-sheet.webp"
        ref.write_bytes(b"\x00" * 1024)
        video2 = out_dir2 / "media-generation-cat-sunbathing-0.mp4"
        video2.write_bytes(b"\x00" * 8192)
        started = R.production_update(mid2, "generating",
                                      output_dir=str(out_dir2))
        age_production(mid2, R.ASYNC_OUTPUT_STALE_SECS + 60)
        # File finished after generation began, stable for >10s.
        mtime = time.time() - 30
        os.utime(video2, (mtime, mtime))
        os.utime(ref, (mtime, mtime))
        dry = R.recover_message(mid2, dry_run=True)
        real = R.recover_message(mid2)
        prod2 = (R.read_meta(mid2) or {}).get("production") or {}
        reuse = R.production_reuse_decision(mid2)
        check("3-orphan-async-output-rescue",
              started.get("ok")
              and dry.get("reason") == "async-output-ready"
              and real.get("recovered")
              and real.get("reason") == "async-output-ready"
              and R.find_message(mid2)[0] == R.FOLDER_PENDING
              and prod2.get("stage") == "resource_ready"
              and prod2.get("output_path") == str(video2)
              and reuse.get("reuse") is True
              and (R.read_runner(rid2) or {}).get("state") == "done",
              f"dry={dry} real={real} prod={prod2} reuse={reuse}")

        # 4. A live worker that keeps refreshing generating is NOT
        # stolen, even with a complete file already on disk.
        shutil.rmtree(g["INBOX_DIR"], ignore_errors=True)
        g["INBOX_DIR"].mkdir(parents=True)
        R._set_inbox_dir(g["INBOX_DIR"])
        mid3 = str(uuid.uuid4())
        R.write_inbox_atomic(fake_claim(mid3))
        rid3 = str(uuid.uuid4())
        R.create_runner(rid3)
        R.collect_batch(rid3)
        out_dir3 = tmp / "project3"
        out_dir3.mkdir()
        video3 = out_dir3 / "clip.mp4"
        video3.write_bytes(b"\x00" * 2048)
        mtime = time.time() - 30
        os.utime(video3, (mtime, mtime))
        R.production_update(mid3, "generating", output_dir=str(out_dir3))
        kept = R.recover_message(mid3)
        check("4-live-worker-not-stolen",
              not kept.get("recovered")
              and R.find_message(mid3)[0] == R.FOLDER_PROCESSING,
              f"kept={kept}")
    finally:
        R._set_inbox_dir(saved["INBOX_DIR"])
        g.update(saved)
        shutil.rmtree(tmp, ignore_errors=True)
    ok = all(r["ok"] for r in PASS)
    print(json.dumps({"ok": ok, "results": PASS}, ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
