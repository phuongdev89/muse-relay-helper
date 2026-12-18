#!/usr/bin/env python3
"""Pipeline v2 §14 acceptance tests — FAKE messages, hooks disabled.

Runs the full local pipeline (claim -> collect -> submit -> terminal
folders, recovery, fail-safety, retention) against a stubbed gateway:
no network, no token, no real dashboard traffic. The fake gateway
records every submit so duplicate-result cases are checkable.

Usage: python3 tests/test-pipeline-v2.py
Exit 0 iff all 10 tests pass. Prints a JSON summary.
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

PASS = []


class FakeGateway:
    """Stub for relay.call: /submit_result + /claim_message + /report_progress."""

    def __init__(self):
        self.submits = []          # every submit_result payload, in order
        self.accepted = {}         # message_id -> first accepted payload
        self.expire_once = set()   # first submit -> 409 claim_expired, then ok
        self.expire_always = set()  # every submit -> 409 claim_expired
        self.fail_submit = set()   # every submit -> 500
        self.reclaim_for = {}      # message_id -> new claim_id for /claim_message
        self.claim_calls = 0

    def __call__(self, path, payload, with_auth=True, version_headers=False,
                 timeout=30, extra_headers=None):
        if path == "/submit_result":
            mid = payload.get("message_id")
            self.submits.append(dict(payload))
            if mid in self.fail_submit:
                return 500, {"error": "internal"}
            if mid in self.accepted:
                return 409, {"error": "result_already_exists"}
            if mid in self.expire_always:
                return 409, {"error": "claim_expired"}
            if mid in self.expire_once:
                self.expire_once.discard(mid)
                return 409, {"error": "claim_expired"}
            self.accepted[mid] = dict(payload)
            return 200, {"ok": True}
        if path == "/claim_message":
            self.claim_calls += 1
            for mid, cid in self.reclaim_for.items():
                return 200, {"message": {"id": mid, "claim_id": cid, "action": "chat",
                                         "params": {"prompt": "x", "thread_id": None},
                                         "claim_expires_at": "2099-01-01T00:00:00+00:00"}}
            return 200, {"message": None}
        if path == "/report_progress":
            return 404, {"error": "not found"}
        return 404, {"error": "not found"}


def fake_claim(mid=None, action="chat", thread=None, command=None, prompt="test prompt"):
    mid = mid or str(uuid.uuid4())
    if command:
        params = {"command": command, "prompt": f"/{command}"}
    else:
        params = {"prompt": prompt, "thread_id": thread}
    return {"message": {"id": mid, "claim_id": str(uuid.uuid4()), "action": action,
                        "params": params,
                        "claim_expires_at": "2099-01-01T00:00:00+00:00"}}


def new_runner():
    rid = str(uuid.uuid4())
    R.create_runner(rid)
    return rid


def kill_runner(rid):
    """Simulate a dead runner: heartbeat 60s stale (threshold 15s)."""
    rec = R.read_runner(rid)
    rec["last_heartbeat"] = (datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat()
    R._write_json_atomic(R._runner_file(rid), rec)


def check(name, ok, detail):
    PASS.append({"test": name, "ok": bool(ok), "detail": detail})
    print(f"{'PASS' if ok else 'FAIL'} {name}: {detail}")


def t1_full_path(gw):
    mid = str(uuid.uuid4())
    R.write_inbox_atomic(fake_claim(mid))
    assert R.find_message(mid)[0] == R.FOLDER_PENDING
    runner = new_runner()
    collected = R.collect_batch(runner)
    ok1 = collected == [mid] and R.find_message(mid)[0] == R.FOLDER_PROCESSING
    meta = R.read_meta(mid) or {}
    ok2 = meta.get("last_runner") == runner
    payload = {"message_id": mid, "claim_id": meta.get("claim_id"), "status": "done",
               "output": {"file_paths": [], "notes": None, "text": "hello"}}
    ok, _st, _b, note = R.submit_with_reclaim(payload, runner_id=runner)
    R.note_submit_done(runner, mid)
    R.cleanup_after_submit(mid, status="done")
    ok3 = R.find_message(mid)[0] == R.FOLDER_RESPONDED
    n = len([s for s in gw.submits if s.get("message_id") == mid])
    check("1-full-path", ok and ok1 and ok2 and ok3 and n == 1,
          f"submit-ok={ok} note={note} collected={ok1} runner-tagged={ok2} "
          f"responded={ok3} gateway-submits-for-id={n}")


def t2_kill_midflight(gw):
    mid = str(uuid.uuid4())
    R.write_inbox_atomic(fake_claim(mid))
    a = new_runner()
    R.collect_batch(a)
    kill_runner(a)
    out = R.watcher_tick()
    rec = [r for r in out.get("recovered", []) if r.get("message_id") == mid]
    ok1 = (len(rec) == 1 and rec[0].get("dest") == R.FOLDER_PENDING
           and (R.read_meta(mid) or {}).get("retries") == 1)
    b = new_runner()
    collected = R.collect_batch(b)
    meta = R.read_meta(mid) or {}
    payload = {"message_id": mid, "claim_id": meta.get("claim_id"), "status": "done",
               "output": {"file_paths": [], "notes": None, "text": "retry ok"}}
    ok, _st, _b, note = R.submit_with_reclaim(payload, runner_id=b)
    R.note_submit_done(b, mid)
    R.cleanup_after_submit(mid, status="done")
    n = len([s for s in gw.submits if s.get("message_id") == mid])
    check("2-kill-midflight", ok and ok1 and collected == [mid] and n == 1,
          f"watcher-recovered={ok1} recollected={collected == [mid]} "
          f"submit-ok={ok} gateway-submits-for-id={n} (no duplicate)")


def t3_poison_4x(gw):
    mid = str(uuid.uuid4())
    R.write_inbox_atomic(fake_claim(mid))
    folders = []
    for _ in range(4):
        r = new_runner()
        R.collect_batch(r)
        kill_runner(r)
        R.recover_scan()
        folders.append(R.find_message(mid)[0])
    ok = (folders[0] == folders[1] == folders[2] == R.FOLDER_PENDING
          and folders[3] == R.FOLDER_EXCEPTION
          and (R.read_meta(mid) or {}).get("failed_reason") == "retry_exceeded")
    before = R.find_message(mid)[0]
    R.recover_scan()
    after = R.find_message(mid)[0]
    check("3-poison-4x", ok and before == after == R.FOLDER_EXCEPTION,
          f"folders-after-each-death={folders} stays-in-exception={before == after}")


def t4_burst_3(gw):
    thread = str(uuid.uuid4())
    mids = [str(uuid.uuid4()) for _ in range(3)]
    for mid in mids:
        R.write_inbox_atomic(fake_claim(mid, thread=thread))
    d1 = R.wake_decision()
    runner = new_runner()
    collected = R.collect_batch(runner)
    again = R.collect_batch(runner)
    d2 = R.wake_decision()
    ok = (d1.get("wake") is True and set(collected) == set(mids)
          and again == [] and d2.get("reason") == "no-pending"
          and all((R.read_meta(m) or {}).get("last_runner") == runner for m in mids))
    check("4-burst-3", ok,
          f"one-wake={d1.get('wake')} one-collect={len(collected)} "
          f"second-collect-empty={again == []} all-tagged-one-runner={ok}")


def t5_command_priority(gw):
    mid_chat = str(uuid.uuid4())
    R.write_inbox_atomic(fake_claim(mid_chat))
    p = R.INBOX_DIR / R.FOLDER_PENDING / f"{mid_chat}.json"
    old_t = time.time() - 100
    os.utime(p, (old_t, old_t))
    mid_cmd = str(uuid.uuid4())
    cmd_claim = fake_claim(mid_cmd, action="command", command="stop")
    R.write_inbox_atomic(cmd_claim)
    order = R.drain_order()
    ok_order = order.index(mid_cmd) < order.index(mid_chat)
    runner = new_runner()
    collected = R.collect_batch(runner)
    ok_collect = collected == [mid_cmd, mid_chat]
    stop_msg = cmd_claim["message"]
    payload, err = R.build_command_payload(stop_msg)
    data = json.loads(payload["output"]["text"]) if payload else {}
    ok_stop = (err is None and data.get("stopped") == [mid_chat]
               and data.get("errors") == [])
    ok, _st, _b, _n = R.submit_with_reclaim(payload, runner_id=runner)
    R.note_submit_done(runner, mid_cmd)
    R.cleanup_after_submit(mid_cmd, status="done")
    ok_dest = (R.find_message(mid_chat)[0] == R.FOLDER_FAILED
               and (R.read_meta(mid_chat) or {}).get("failed_reason") == "stopped_by_owner_stop"
               and R.find_message(mid_cmd)[0] == R.FOLDER_RESPONDED)
    check("5-command-priority", ok_order and ok_collect and ok_stop and ok and ok_dest,
          f"drain-command-first={ok_order} collect-order={ok_collect} "
          f"stopped={data.get('stopped')} chat-in-4_failed={ok_dest}")


def t6_two_runners_race(gw):
    mids = [str(uuid.uuid4()) for _ in range(2)]
    for mid in mids:
        R.write_inbox_atomic(fake_claim(mid))
    a = new_runner()
    got_a = R.collect_batch(a)
    b = new_runner()
    got_b = R.collect_batch(b)
    mid3 = str(uuid.uuid4())
    R.write_inbox_atomic(fake_claim(mid3))
    got_b2 = R.collect_batch(b)
    ok = (set(got_a) == set(mids) and got_b == [] and got_b2 == [mid3]
          and all((R.read_meta(m) or {}).get("last_runner") == a for m in mids)
          and (R.read_meta(mid3) or {}).get("last_runner") == b)
    check("6-two-runners-race", ok,
          f"A-got={len(got_a)} B-got-empty={got_b == []} "
          f"B-got-late-arrival={got_b2 == [mid3]} no-split={ok}")


def t7_lease_expiry_reclaim(gw):
    mid = str(uuid.uuid4())
    R.write_inbox_atomic(fake_claim(mid))
    runner = new_runner()
    R.collect_batch(runner)
    meta = R.read_meta(mid) or {}
    new_cid = str(uuid.uuid4())
    gw.expire_once = {mid}
    gw.reclaim_for = {mid: new_cid}
    payload = {"message_id": mid, "claim_id": meta.get("claim_id"), "status": "done",
               "output": {"file_paths": [], "notes": None, "text": "after reclaim"}}
    ok, _st, _b, note = R.submit_with_reclaim(payload, runner_id=runner)
    resub = [s for s in gw.submits if s.get("message_id") == mid]
    ok1 = (ok and note == "resubmitted-after-reclaim"
           and len(resub) == 2 and resub[1].get("claim_id") == new_cid)
    mid2 = str(uuid.uuid4())
    R.write_inbox_atomic(fake_claim(mid2))
    r2 = new_runner()
    R.collect_batch(r2)
    meta2 = R.read_meta(mid2) or {}
    gw.expire_always = {mid2}
    gw.reclaim_for = {mid2: str(uuid.uuid4())}
    payload2 = {"message_id": mid2, "claim_id": meta2.get("claim_id"), "status": "done",
                "output": {"file_paths": [], "notes": None, "text": "never lands"}}
    ok2, _st2, _b2, note2 = R.submit_with_reclaim(payload2, runner_id=r2)
    R.cleanup_after_submit(mid2, status="failed", failed_reason="claim_expired")
    ok3 = (not ok2 and R.find_message(mid2)[0] == R.FOLDER_FAILED
           and (R.read_meta(mid2) or {}).get("failed_reason") == "claim_expired")
    check("7-lease-expiry-reclaim", ok1 and ok3,
          f"one-reclaim-resubmit={ok1} note={note} "
          f"double-expiry-gives-up={not ok2} -> 4_failed={ok3}")


def t8_late_submit_409(gw):
    mid = str(uuid.uuid4())
    R.write_inbox_atomic(fake_claim(mid))
    a = new_runner()
    R.collect_batch(a)
    meta = R.read_meta(mid) or {}
    payload = {"message_id": mid, "claim_id": meta.get("claim_id"), "status": "done",
               "output": {"file_paths": [], "notes": None, "text": "first"}}
    ok1, _s1, _b1, n1 = R.submit_with_reclaim(payload, runner_id=a)
    R.note_submit_done(a, mid)
    R.cleanup_after_submit(mid, status="done")
    # Old runner comes back and submits the same payload late.
    ok2, st2, _b2, n2 = R.submit_with_reclaim(payload, runner_id="old-runner-uuid")
    attempts_for_mid = len([s for s in gw.submits if s.get("message_id") == mid])
    check("8-late-submit-409", ok1 and ok2 and n2 == "result_already_exists"
          and st2 == 409 and mid in gw.accepted and attempts_for_mid == 2,
          f"first={ok1} late-note={n2} late-http={st2} attempts-for-id={attempts_for_mid} accepted-once={mid in gw.accepted}")


def t9_fail_safety(gw):
    mid = str(uuid.uuid4())
    R.write_inbox_atomic(fake_claim(mid))
    runner = new_runner()
    R.collect_batch(runner)
    meta_path = R.INBOX_DIR / R.FOLDER_PROCESSING / f"{mid}.meta.json"
    code, out = R.do_fail_safety(meta_path)
    submitted = [s for s in gw.submits if s.get("message_id") == mid]
    blob = json.dumps(submitted, ensure_ascii=False)
    ok1 = (code == 0 and len(submitted) == 1
           and submitted[0].get("status") == "failed"
           and submitted[0].get("error") == "safety_check_failed"
           and submitted[0].get("output") == {"file_paths": [], "notes": None, "text": None}
           and "test prompt" not in blob
           and R.find_message(mid)[0] == R.FOLDER_FAILED
           and (R.read_meta(mid) or {}).get("failed_reason") == "safety_check_failed")
    mid2 = str(uuid.uuid4())
    R.write_inbox_atomic(fake_claim(mid2))
    r2 = new_runner()
    R.collect_batch(r2)
    gw.fail_submit = {mid2}
    meta_path2 = R.INBOX_DIR / R.FOLDER_PROCESSING / f"{mid2}.meta.json"
    code2, out2 = R.do_fail_safety(meta_path2)
    held = (R.PROCESSING_HELD_DIR / f"{mid2}.json").is_file()
    check("9-fail-safety", ok1 and code2 == 1 and held,
          f"flagged->4_failed-no-content-leak={ok1} submit-fail-held={code2 == 1 and held}")


def t10_retention(gw):
    def mkfile(folder, mid, age_days):
        d = R.INBOX_DIR / folder
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"{mid}.json"
        p.write_text(json.dumps({"message": {"id": mid, "claim_id": "c", "action": "chat",
                                             "params": {"prompt": "x", "thread_id": None},
                                             "claim_expires_at": "2099-01-01T00:00:00+00:00"}}),
                     encoding="utf-8")
        t = time.time() - age_days * 86400
        os.utime(p, (t, t))
        return mid
    old_resp = mkfile(R.FOLDER_RESPONDED, str(uuid.uuid4()), 8)
    new_resp = mkfile(R.FOLDER_RESPONDED, str(uuid.uuid4()), 1)
    old_exc = mkfile(R.FOLDER_EXCEPTION, str(uuid.uuid4()), 30)
    out = R.prune_retention()
    deleted = {d["message_id"] for d in out["deleted"]}
    ok = (old_resp in deleted and new_resp not in deleted
          and (R.INBOX_DIR / R.FOLDER_EXCEPTION / f"{old_exc}.json").is_file())
    check("10-retention", ok,
          f"old-responded-pruned={old_resp in deleted} "
          f"recent-kept={new_resp not in deleted} "
          f"old-exception-kept={(R.INBOX_DIR / R.FOLDER_EXCEPTION / f'{old_exc}.json').is_file()}")


def t11_phantom_idle(gw):
    """Idle-phantom detection (fix 2026-12-05, incidents <incident-id> /
    <incident-id>): an agent that died in stay-on leaves state=idle with a
    fresh heartbeat (orphaned loop) and holds NO 2_processing/ message,
    so the wedged rule cannot see it. Fixtures are built from the two
    live ghosts' records (idle, fresh heartbeat, no progress for
    minutes, stale/missing worker-alive, no waiter)."""
    import subprocess

    def idle_runner(progress_age_s, current=False):
        rid = str(uuid.uuid4())
        R.create_runner(rid)
        R.set_runner_state(rid, state="idle", processing=[], submitted_count=1)
        rec = R.read_runner(rid)
        rec["last_progress_at"] = (datetime.now(timezone.utc)
                                   - timedelta(seconds=progress_age_s)).isoformat()
        R._write_json_atomic(R._runner_file(rid), rec)
        if current:
            R.RUNNER_SESSION_FILE.write_text(rid + "\n", encoding="utf-8")
        return rid

    def set_worker_alive(age_s):
        R.HEARTBEAT_FILE.parent.mkdir(parents=True, exist_ok=True)
        R.HEARTBEAT_FILE.write_text("", encoding="utf-8")
        t = time.time() - age_s
        os.utime(R.HEARTBEAT_FILE, (t, t))

    waiter = None
    try:
        # (1) Non-current idle ghost (like <incident-id>): session points at a
        # different runner, no progress for 300s, worker-alive missing.
        # Before the fix the claim hook saw it as on-duty; now it must be
        # flagged, inferred gone, and retired — after which a pending
        # message wakes a fresh runner again.
        other = str(uuid.uuid4())
        R.RUNNER_SESSION_FILE.write_text(other + "\n", encoding="utf-8")
        if R.HEARTBEAT_FILE.is_file():
            R.HEARTBEAT_FILE.unlink()
        ghost1 = idle_runner(300)
        mid = str(uuid.uuid4())
        R.write_inbox_atomic(fake_claim(mid))
        d_before = R.wake_decision()
        ok1a = (R.is_runner_idle_phantom(ghost1)
                and not R.is_runner_alive(ghost1)
                and not R.is_runner_wedged(ghost1))
        inferred1 = [r for r in R.list_runners()["runners"]
                     if r["uuid"] == ghost1][0]["inferred"]
        # The ghost no longer blocks the wake even before it is retired:
        # it does not count as live, so wake-decision already says wake.
        ok1b = inferred1 == "gone" and d_before.get("wake") is True
        # (7) Dry-run retire reports without moving.
        dry = R.retire_idle_phantoms(dry_run=True)
        ok7 = (any(d.get("runner") == ghost1 and d.get("would_retire")
                   for d in dry)
               and R.read_runner(ghost1).get("state") == "idle")
        retired = R.retire_idle_phantoms()
        ok1c = (any(d.get("runner") == ghost1 and d.get("retired")
                    for d in retired)
                and R.read_runner(ghost1).get("state") == "done")
        d_after = R.wake_decision()
        ok1d = d_after.get("wake") is True
        # (2) Current idle ghost (like <incident-id>): session is the ghost,
        # no progress for 400s, worker-alive stale 300s, no waiter.
        # watcher_tick must retire it even with an empty 2_processing/.
        ghost2 = idle_runner(400, current=True)
        set_worker_alive(300)
        ok2a = (R.is_runner_idle_phantom(ghost2)
                and not R._wait_for_work_running(ghost2)
                and not R.is_runner_alive(ghost2))
        out = R.watcher_tick()
        ok2b = (any(d.get("runner") == ghost2 and d.get("retired")
                    for d in out.get("retired_idle_phantoms", []))
                and R.read_runner(ghost2).get("state") == "done")
        # (3) Live idle runner: current, no progress for 400s (a healthy
        # standby sits idle the whole 600s stay-on), but worker-alive is
        # fresh AND its waiter is running -> must NOT be flagged.
        live = idle_runner(400, current=True)
        set_worker_alive(0)
        waiter = subprocess.Popen(
            ["bash", "-c", 'exec -a "wait-for-work.sh 600 %s" sleep 120' % live])
        time.sleep(0.5)
        ok3 = (not R.is_runner_idle_phantom(live)
               and R.is_runner_alive(live)
               and R._wait_for_work_running(live))
        waiter.terminate()
        waiter.wait()
        waiter = None
        # (4) Busy runner (processing non-empty) is NOT flagged, even with
        # old progress and a stale worker-alive.
        busy = idle_runner(400)
        R.set_runner_state(busy, state="processing", processing=["m-busy"])
        ok4 = (not R.is_runner_idle_phantom(busy)
               and R.is_runner_alive(busy))
        # (5) Non-current idle runner with recent progress (<120s grace)
        # is NOT flagged (handover grace).
        fresh = idle_runner(60)
        ok5 = (not R.is_runner_idle_phantom(fresh)
               and R.is_runner_alive(fresh))
        # (6) Wedged regression: a runner holding a 2_processing/ message
        # with empty processing[] and no progress is still wedged (not an
        # idle phantom), and recovery still retires it as runner-wedged.
        rid6 = str(uuid.uuid4())
        R.create_runner(rid6)
        mid6 = str(uuid.uuid4())
        proc_dir = R.INBOX_DIR / R.FOLDER_PROCESSING
        proc_dir.mkdir(parents=True, exist_ok=True)
        (proc_dir / f"{mid6}.json").write_text(json.dumps(
            {"message": {"id": mid6, "action": "chat", "params": {}}}), encoding="utf-8")
        (proc_dir / f"{mid6}.meta.json").write_text(json.dumps(
            {"message_id": mid6, "claim_id": str(uuid.uuid4()),
             "last_runner": rid6, "retries": 0}), encoding="utf-8")
        R.set_runner_state(rid6, state="processing", processing=[], submitted_count=5)
        rec6 = R.read_runner(rid6)
        rec6["last_progress_at"] = (datetime.now(timezone.utc)
                                    - timedelta(seconds=300)).isoformat()
        R._write_json_atomic(R._runner_file(rid6), rec6)
        # Evaluate the predicates BEFORE recovery retires the runner and
        # moves its message (afterwards it holds nothing and is done).
        wedged_before = R.is_runner_wedged(rid6)
        idle_before = R.is_runner_idle_phantom(rid6)
        real6 = R.recover_message(mid6)
        ok6 = (wedged_before
               and not idle_before
               and real6.get("recovered")
               and real6.get("reason") == "runner-wedged"
               and R.read_runner(rid6).get("state") == "done")
        ok = (ok1a and ok1b and ok1c and ok1d and ok2a and ok2b and ok3
              and ok4 and ok5 and ok6 and ok7)
        check("11-phantom-idle", ok,
              f"noncurrent-flagged={ok1a} gone+wake-unblocked={ok1b} "
              f"retired={ok1c} wake-after-retire={ok1d} "
              f"current-ghost={ok2a} watcher-retired={ok2b} "
              f"live-not-flagged={ok3} busy-not-flagged={ok4} "
              f"handover-grace={ok5} wedged-regression={ok6} dry-run={ok7}")
    finally:
        if waiter is not None:
            try:
                waiter.terminate()
                waiter.wait()
            except Exception:
                pass


def main():
    gw = FakeGateway()
    real_call = R.call
    g = R.__dict__
    saved = {k: g[k] for k in ("INBOX_DIR", "WORK_DIR", "PROCESSING_HELD_DIR",
                               "RUNNER_SESSION_FILE", "HEARTBEAT_FILE",
                               "TURN_COUNT_FILE", "HOOK_STATE_DIR")}
    tmp = Path(tempfile.mkdtemp(prefix="pipeline-v2-test-"))
    try:
        R._set_inbox_dir(tmp / "inbox")
        # Attribute assignment (not g[...] = ...) so relay's module
        # __setattr__ syncs the swap to relay_lib.config + lib modules.
        R.WORK_DIR = tmp / "work"
        R.PROCESSING_HELD_DIR = tmp / "processing" / "held"
        R.RUNNER_SESSION_FILE = tmp / "work" / "runner-session.txt"
        R.HEARTBEAT_FILE = tmp / "work" / "worker-alive.txt"
        R.TURN_COUNT_FILE = tmp / "work" / "turn-count.txt"
        R.HOOK_STATE_DIR = tmp / "hook-state"
        g["INBOX_DIR"].mkdir(parents=True)
        g["WORK_DIR"].mkdir(parents=True)
        g["HOOK_STATE_DIR"].mkdir(parents=True)
        R.call = gw
        for fn in (t1_full_path, t2_kill_midflight, t3_poison_4x, t4_burst_3,
                   t5_command_priority, t6_two_runners_race, t7_lease_expiry_reclaim,
                   t8_late_submit_409, t9_fail_safety, t10_retention,
                   t11_phantom_idle):
            # Fresh inbox per test: earlier tests' unsubmitted 2_processing/
            # messages must not leak into later ones (esp. T5's stop-all).
            shutil.rmtree(g["INBOX_DIR"], ignore_errors=True)
            g["INBOX_DIR"].mkdir(parents=True)
            try:
                fn(gw)
            except Exception as e:
                import traceback
                traceback.print_exc()
                check(fn.__name__, False, f"exception: {e}")
    finally:
        R.call = real_call
        for _k, _v in saved.items():
            setattr(R, _k, _v)
        R._set_inbox_dir(saved["INBOX_DIR"])
        shutil.rmtree(tmp, ignore_errors=True)
    ok = all(r["ok"] for r in PASS)
    print(json.dumps({"ok": ok, "results": PASS}, ensure_ascii=False, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
