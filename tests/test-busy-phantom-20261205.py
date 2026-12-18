#!/usr/bin/env python3
"""Acceptance tests for Relay 2.0.3 (fix 2026-12-05) — busy-phantom +
production tracking (incident <incident-id> / <pinned-message-id>).

Runs against the REAL relay.py in-process with all state dirs swapped
to a tmp dir: no network, no token, no live files touched. The gateway
call is stubbed to 404 (the /report_progress endpoint does not exist
on the real gateway yet — exactly what production sees today).

21. busy-caught: processing runner, fresh heartbeat, holding a
    2_processing/ message, no submit and no production update for
    >900s -> busy phantom, not alive, list_runners says stuck,
    retire (dry + real) works, recover_scan returns the message to
    1_pending/ (retries += 1).
22. live-gen-safe: same shape, but the runner's production stage was
    touched 30s ago (or it submitted 10s ago) -> NEVER a phantom,
    stays alive. A false positive here would kill a live generator.
23. recovery-reuse: a recovered message whose production record says
    resource_ready with the file still on disk -> the new runner's
    reuse decision is True (upload + submit only, no regenerate);
    when the file is gone -> False (regenerate). The record survives
    the recover + re-collect round-trip.
24. pin-protected: the pinned voice message <pinned-message-id> (Phương refused
    the takeover 2026-12-05 12:04) is NEVER recovered by any automatic
    path — recover_message, recover_scan and watcher_tick all refuse
    it and it stays in 2_processing/ — while its dead runner is still
    retired (busy phantom) so the orphaned heartbeat loop exits.
25. watcher-tick-e2e: one watcher_tick() on a mixed inbox (busy ghost
    + pinned message + live generator) recovers only the ghost's
    message and retires its runner at recovery time, leaves the pin
    and the live runner untouched.

Usage: python3 tests/test-busy-phantom-20261205.py
Exit 0 iff all tests pass. Prints a JSON summary.
"""
import json
import shutil
import sys
import tempfile
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import relay as R

PASS = []
FAIL = []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}")


class Iso:
    """Swap relay.py's state-dir globals into a fresh tmp dir."""

    def __init__(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="busy-phantom-test-"))
        self.saved = {k: R.__dict__[k] for k in (
            "INBOX_DIR", "WORK_DIR", "PROCESSING_HELD_DIR",
            "RUNNER_SESSION_FILE", "HEARTBEAT_FILE", "TURN_COUNT_FILE",
            "HOOK_STATE_DIR")}
        R._set_inbox_dir(self.tmp / "inbox")
        R.WORK_DIR = self.tmp / "work"
        R.PROCESSING_HELD_DIR = self.tmp / "processing" / "held"
        R.RUNNER_SESSION_FILE = self.tmp / "work" / "runner-session.txt"
        R.HEARTBEAT_FILE = self.tmp / "work" / "worker-alive.txt"
        R.TURN_COUNT_FILE = self.tmp / "work" / "turn-count.txt"
        R.HOOK_STATE_DIR = self.tmp / "hook-state"
        R.INBOX_DIR.mkdir(parents=True)
        R.WORK_DIR.mkdir(parents=True)
        R.HOOK_STATE_DIR.mkdir(parents=True)

    def __enter__(self):
        return self.tmp

    def __exit__(self, *exc):
        for _k, _v in self.saved.items():
            setattr(R, _k, _v)
        R._set_inbox_dir(self.saved["INBOX_DIR"])
        shutil.rmtree(self.tmp, ignore_errors=True)
        return False


def _claim(mid, action="image"):
    return {"message": {"id": mid, "claim_id": "c", "action": action,
                        "params": {"prompt": "x", "thread_id": None},
                        "claim_expires_at": "2099-01-01T00:00:00+00:00"}}


def _busy_runner(mid, progress_age_s, stage_age_s=None, stage="generating",
                 action="image"):
    """Create a processing runner holding mid in 2_processing/."""
    R.write_inbox_atomic(_claim(mid, action))
    rid = str(uuid.uuid4())
    R.create_runner(rid)
    R.move_message(mid, R.FOLDER_PROCESSING, last_runner=rid)
    R.set_runner_state(rid, state="processing", processing=[mid],
                       submitted_count=1)
    rec = R.read_runner(rid)
    rec["last_progress_at"] = (datetime.now(timezone.utc)
                               - timedelta(seconds=progress_age_s)).isoformat()
    R._write_json_atomic(R._runner_file(rid), rec)
    if stage_age_s is not None:
        prod = (R.read_meta(mid) or {}).get("production") or {}
        prod["stage"] = stage
        prod["updated_at"] = (datetime.now(timezone.utc)
                              - timedelta(seconds=stage_age_s)).isoformat()
        R.update_meta(mid, production=prod)
    return rid


def main():
    # Stub the gateway: report_progress must never touch the network.
    real_call = R.call

    def _fake_call(path, payload, **kw):
        return 404, {"error": "not found"}

    R.call = _fake_call
    try:
        with Iso() as tmp:
            # --- 21. busy-caught ---
            mid_ghost = str(uuid.uuid4())
            ghost = _busy_runner(mid_ghost, 1000)
            check("21a-busy-phantom-detected",
                  R.is_runner_busy_phantom(ghost)
                  and not R.is_runner_wedged(ghost)
                  and not R.is_runner_idle_phantom(ghost)
                  and not R.is_runner_alive(ghost),
                  f"runner={ghost[:8]}")
            inferred = [r for r in R.list_runners()["runners"]
                        if r["uuid"] == ghost]
            check("21b-list-runners-stuck",
                  bool(inferred) and inferred[0]["inferred"] == "stuck",
                  f"inferred={inferred[0]['inferred'] if inferred else None}")
            dry = R.retire_busy_phantoms(dry_run=True)
            check("21c-retire-dry-run",
                  any(d.get("runner") == ghost and d.get("would_retire") for d in dry)
                  and R.read_runner(ghost).get("state") == "processing")
            retired = R.retire_busy_phantoms()
            check("21d-retire-real",
                  any(d.get("runner") == ghost and d.get("retired") for d in retired)
                  and R.read_runner(ghost).get("state") == "done")
            rec = R.recover_message(mid_ghost)
            check("21e-recover-to-pending",
                  rec.get("recovered") and rec.get("dest") == R.FOLDER_PENDING
                  and rec.get("retries") == 1
                  and R.find_message(mid_ghost)[0] == R.FOLDER_PENDING,
                  f"rec={rec}")

            # --- 22. live-gen-safe ---
            mid_live = str(uuid.uuid4())
            live = _busy_runner(mid_live, 1000, stage_age_s=30)
            check("22a-fresh-stage-not-phantom",
                  not R.is_runner_busy_phantom(live) and R.is_runner_alive(live))
            mid_fresh = str(uuid.uuid4())
            fresh = _busy_runner(mid_fresh, 10, stage_age_s=1000)
            check("22b-recent-submit-not-phantom",
                  not R.is_runner_busy_phantom(fresh) and R.is_runner_alive(fresh))
            check("22c-retire-skips-live",
                  not any(d.get("runner") in (live, fresh)
                          for d in R.retire_busy_phantoms(dry_run=True)))

            # --- 23. recovery-reuse ---
            mid_res = str(uuid.uuid4())
            res_runner = _busy_runner(mid_res, 1000)
            out_file = tmp / "voice.wav"
            out_file.write_bytes(b"RIFF" + b"\x00" * 500)
            R.production_update(mid_res, "generating")
            R.production_update(mid_res, "resource_ready",
                                output_path=str(out_file))
            dec = R.production_reuse_decision(mid_res)
            check("23a-reuse-when-file-exists",
                  dec.get("reuse") is True
                  and dec.get("output_path") == str(out_file),
                  f"dec={dec}")
            # Recover + re-collect: the record survives, reuse still True.
            # (Backdate the touches first: the agent died right after
            # writing the file, so the runner must read as a phantom.)
            prod = (R.read_meta(mid_res) or {}).get("production") or {}
            prod["updated_at"] = (datetime.now(timezone.utc)
                                  - timedelta(seconds=1000)).isoformat()
            R.update_meta(mid_res, production=prod)
            rec_r = R.read_runner(res_runner)
            rec_r["last_progress_at"] = (datetime.now(timezone.utc)
                                         - timedelta(seconds=1000)).isoformat()
            R._write_json_atomic(R._runner_file(res_runner), rec_r)
            assert R.is_runner_busy_phantom(res_runner)
            R.retire_busy_phantoms()
            rec2 = R.recover_message(mid_res)
            rid2 = str(uuid.uuid4())
            R.create_runner(rid2)
            collected = R.collect_batch(rid2)
            dec2 = R.production_reuse_decision(mid_res)
            check("23b-record-survives-recovery",
                  rec2.get("recovered") and mid_res in collected
                  and dec2.get("reuse") is True,
                  f"dec2={dec2}")
            # File gone -> regenerate.
            out_file.unlink()
            dec3 = R.production_reuse_decision(mid_res)
            check("23c-regenerate-when-file-missing",
                  dec3.get("reuse") is False
                  and dec3.get("reason") == "output-file-missing",
                  f"dec3={dec3}")

            # --- 24. pin-protected ---
            mid_pin = next(iter(R.PINNED_NO_RECOVERY_MESSAGES))
            pin_runner = _busy_runner(mid_pin, 1000, action="chat")
            check("24a-pin-runner-is-busy-phantom",
                  R.is_runner_busy_phantom(pin_runner))
            check("24b-recover-refuses-pin",
                  R.recover_message(mid_pin).get("reason") == "pinned-no-recovery"
                  and R.find_message(mid_pin)[0] == R.FOLDER_PROCESSING)
            scan = R.recover_scan()
            check("24c-scan-skips-pin",
                  not any(r.get("message_id") == mid_pin for r in scan["recovered"])
                  and R.find_message(mid_pin)[0] == R.FOLDER_PROCESSING)
            retired_pin = R.retire_busy_phantoms()
            check("24d-pin-runner-still-retired",
                  any(d.get("runner") == pin_runner and d.get("retired")
                      for d in retired_pin)
                  and R.read_runner(pin_runner).get("state") == "done"
                  and R.find_message(mid_pin)[0] == R.FOLDER_PROCESSING)

            # --- 25. watcher-tick-e2e (mixed inbox) ---
            mid_g2 = str(uuid.uuid4())
            g2 = _busy_runner(mid_g2, 1200)
            mid_live2 = str(uuid.uuid4())
            live2 = _busy_runner(mid_live2, 1200, stage_age_s=20)
            out = R.watcher_tick()
            check("25a-tick-retires-ghost-runner",
                  R.read_runner(g2).get("state") == "done"
                  and R.read_runner(live2).get("state") == "processing"
                  and R.is_runner_alive(live2),
                  f"g2={R.read_runner(g2).get('state')} "
                  f"retired_pass={out['retired_busy_phantoms']}")
            check("25b-tick-recovers-only-ghost-message",
                  any(r.get("message_id") == mid_g2 for r in out["recovered"])
                  and not any(r.get("message_id") == mid_pin for r in out["recovered"])
                  and not any(r.get("message_id") == mid_live2 for r in out["recovered"])
                  and R.find_message(mid_pin)[0] == R.FOLDER_PROCESSING
                  and R.find_message(mid_live2)[0] == R.FOLDER_PROCESSING
                  and R.is_runner_alive(live2),
                  f"recovered={[r.get('message_id', '')[:8] for r in out['recovered']]}")
    finally:
        R.call = real_call

    print(json.dumps({"pass": PASS, "fail": FAIL}, ensure_ascii=False, indent=2))
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
