#!/usr/bin/env python3
"""Acceptance tests 11-13 for Relay 2.0.3 (fix 2026-12-05) (heartbeat during stay-on +
lifecycle posts) — FAKE gateway, hooks disabled.

Runs the REAL work/wait-for-work.sh against the REAL relay.py with a
test runner, while a sitecustomize-level fake gateway (PYTHONPATH)
intercepts ALL https://muse-relay.lephuong.org traffic in the child
processes and records it: /claim_message -> {"message": null},
/report_progress -> HTTP 404 (the endpoint does not exist on the real
gateway yet — exactly what production sees today).

11. Stay-on wait >=60s: last_heartbeat in the runner file stays <15s
    old the whole time (sampled every 5s); the background heartbeat
    loop is (re)spawned when missing.
12. Clean IDLE exit: report_progress stage `sleeping` is posted exactly
    once with the right runner_id (fake gateway log), stage `idle` once
    on entry, and the runner file ends in state done.
13. No regression: relay.py self-test passes and
    tests/test-pipeline-v2.py passes (10/10).

Usage: python3 tests/test-wait-heartbeat-20261205.py
Exit 0 iff all tests pass. Prints a JSON summary. Cleans up the test
runner file afterwards; restores work/runner-session.txt and
work/turn-count.txt (create_runner resets both).
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
RELAY = HERE / "relay.py"
WAIT = HERE / "work" / "wait-for-work.sh"


def _live_dir():
    """Live relay dir (where relay.py actually writes runner/work files).

    Was HERE/inbox + HERE/work, which do not exist in the repo — the
    runner file and lifecycle log live under RELAY_DIR
    (~/workspace/agent-relay), so 11b/12a/12e could never pass.
    """
    env_dir = os.environ.get("RELAY_DIR")
    if env_dir:
        return Path(os.path.expandvars(os.path.expanduser(env_dir)))
    dot = Path.home() / "workspace" / "agent-relay" / ".env"
    try:
        for line in dot.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("RELAY_DIR="):
                return Path(os.path.expandvars(os.path.expanduser(
                    line.strip().split("=", 1)[1].strip().strip('"').strip("'"))))
    except Exception:
        pass
    return Path.home() / "workspace" / "agent-relay"


LIVE_DIR = _live_dir()
RUNNER_DIR = LIVE_DIR / "inbox" / "runner"
WORK_DIR = LIVE_DIR / "work"
LIFECYCLE_LOG = WORK_DIR / "runner-lifecycle.log"

FAKE_GW = '''
import io, json, os, urllib.error, urllib.request

LOG = os.environ.get("FAKE_GW_LOG", "")

class _FakeResp(io.BytesIO):
    def __init__(self, status, payload):
        super().__init__(json.dumps(payload).encode())
        self.status = status
    def __enter__(self):
        return self
    def __exit__(self, *a):
        return False

_orig_open = urllib.request.OpenerDirector.open

def _open(self, full_url, data=None, timeout=None):
    url = full_url.full_url if hasattr(full_url, "full_url") else str(full_url)
    if "muse-relay.lephuong.org" in url:
        # OpenerDirector.open gets data=None when called with a Request
        # object — the payload lives on the Request itself.
        raw = data
        if raw is None and hasattr(full_url, "data"):
            raw = full_url.data
        body = {}
        try:
            body = json.loads((raw or b"").decode() or "{}")
        except Exception:
            pass
        if LOG:
            with open(LOG, "a") as f:
                f.write(json.dumps({"url": url, "body": body}) + "\\n")
        if url.endswith("/claim_message"):
            return _FakeResp(200, {"message": None})
        if url.endswith("/report_progress"):
            raise urllib.error.HTTPError(
                url, 404, "not found", {},
                io.BytesIO(b'{"error": "not found"}'))
        return _FakeResp(404, {"error": "not found"})
    return _orig_open(self, full_url, data, timeout)

urllib.request.OpenerDirector.open = _open
'''

PASS = []
FAIL = []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}")


def runner_age_s(rid):
    p = RUNNER_DIR / f"{rid}.json"
    try:
        rec = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None, None
    hb = rec.get("last_heartbeat")
    if not hb:
        return None, rec
    age = (datetime.now(timezone.utc)
           - datetime.fromisoformat(hb)).total_seconds()
    return age, rec


def hb_loop_running(rid):
    r = subprocess.run(["pgrep", "-f",
                        f"relay.py heartbeat --runner-id {rid}"],
                       capture_output=True)
    return r.returncode == 0


def main():
    rid = str(uuid.uuid4())
    tmp = Path(tempfile.mkdtemp(prefix="relay-20261205-test-"))
    fake_dir = tmp / "fakegw"
    fake_dir.mkdir()
    (fake_dir / "sitecustomize.py").write_text(FAKE_GW, encoding="utf-8")
    gw_log = tmp / "gw.jsonl"
    gw_log.write_text("", encoding="utf-8")
    env = dict(os.environ)
    env["PYTHONPATH"] = str(fake_dir) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["FAKE_GW_LOG"] = str(gw_log)

    # Save live worker state that create_runner resets (restore after).
    sess_file = WORK_DIR / "runner-session.txt"
    turns_file = WORK_DIR / "turn-count.txt"
    saved_sess = sess_file.read_text(encoding="utf-8") if sess_file.is_file() else None
    saved_turns = turns_file.read_text(encoding="utf-8") if turns_file.is_file() else None
    lifecycle_before = 0
    if LIFECYCLE_LOG.is_file():
        lifecycle_before = len(LIFECYCLE_LOG.read_text(encoding="utf-8").splitlines())

    try:
        r = subprocess.run([sys.executable, str(RELAY), "runner-status",
                            "--action", "create", "--runner-id", rid],
                           capture_output=True, text=True, env=env, timeout=30)
        assert r.returncode == 0, f"create_runner failed: {r.stdout} {r.stderr}"
        print(f"test runner: {rid}")

        # --- Test 11: 70s stay-on wait, sample heartbeat age every 5s ---
        proc = subprocess.Popen(
            ["bash", str(WAIT), "70", rid],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
        max_age = 0.0
        samples = 0
        loop_seen = False
        while True:
            try:
                proc.wait(timeout=5)
                break
            except subprocess.TimeoutExpired:
                pass
            age, _rec = runner_age_s(rid)
            if age is not None:
                max_age = max(max_age, age)
                samples += 1
            if hb_loop_running(rid):
                loop_seen = True
        out, err = proc.communicate()
        print(f"wait stdout: {out.strip()!r} stderr: {err.strip()!r}")
        check("11a-wait-prints-IDLE", out.strip() == "IDLE", f"got {out.strip()!r}")
        check("11b-heartbeat-always-fresh", samples >= 10 and max_age < 15,
              f"samples={samples} max_age={max_age:.1f}s")
        check("11c-hb-loop-respawned", loop_seen, "pgrep saw the loop during wait")
        age, rec = runner_age_s(rid)
        check("12a-runner-state-done", rec is not None and rec.get("state") == "done",
              f"state={rec.get('state') if rec else None}")

        # --- Test 12: fake gateway saw idle once + sleeping once ---
        calls = []
        for line in gw_log.read_text(encoding="utf-8").splitlines():
            try:
                calls.append(json.loads(line))
            except Exception:
                pass
        rp = [c for c in calls if c["url"].endswith("/report_progress")]
        stages = [(c["body"].get("stage"), c["body"].get("runner_id")) for c in rp]
        check("12b-post-idle-once", stages.count(("idle", rid)) == 1,
              f"report_progress stages={stages}")
        check("12c-post-sleeping-once", stages.count(("sleeping", rid)) == 1,
              f"report_progress stages={stages}")
        check("12d-no-other-stages", all(s in ("idle", "sleeping") for s, _ in stages),
              f"stages={stages}")
        new_lines = []
        if LIFECYCLE_LOG.is_file():
            new_lines = LIFECYCLE_LOG.read_text(encoding="utf-8").splitlines()[lifecycle_before:]
        mine = [l for l in new_lines if f"runner={rid}" in l]
        check("12e-lifecycle-log", any("action=post-idle" in l for l in mine)
              and any("action=post-sleeping" in l for l in mine),
              f"{len(mine)} lines for test runner")
        # In-process: report_progress payload shape (stubbed R.call).
        sys.path.insert(0, str(HERE))
        import relay as R
        seen = {}
        real_call = R.call

        def _fake_call(path, payload, **kw):
            seen["req"] = (path, payload)
            return 404, {"error": "not found"}

        R.call = _fake_call
        try:
            res = R.report_progress(rid, "sleeping")
        finally:
            R.call = real_call
        check("12f-report-progress-payload",
              seen.get("req", (None, {}))[0] == "/report_progress"
              and seen["req"][1].get("runner_id") == rid
              and seen["req"][1].get("stage") == "sleeping"
              and res.get("ok") is False and res.get("ignored") is True,
              f"req={seen.get('req')} res={res}")

        # --- Test 13: no regression (plain env — no fake gateway, so the
        # self-test's live 401 expectation still exercises the real host).
        r = subprocess.run([sys.executable, str(RELAY), "self-test"],
                           capture_output=True, text=True, timeout=120)
        try:
            d = json.loads(r.stdout)
            n_ok = sum(1 for v in d.get("results", {}).values() if v.get("ok"))
            n_all = len(d.get("results", {}))
        except Exception:
            n_ok, n_all = -1, -1
        check("13a-self-test", r.returncode == 0 and n_ok == n_all and n_all > 0,
              f"{n_ok}/{n_all}")
        r = subprocess.run([sys.executable, str(HERE / "tests" / "test-pipeline-v2.py")],
                           capture_output=True, text=True, timeout=300)
        check("13b-pipeline-v2-tests", r.returncode == 0,
              (r.stdout.strip().splitlines() or [""])[-1][:200])
    finally:
        # Cleanup: kill any leftover heartbeat loop for the test runner,
        # delete the test runner file + loop log, restore live worker state.
        subprocess.run(["pkill", "-f", f"relay.py heartbeat --runner-id {rid}"],
                       capture_output=True)
        try:
            (RUNNER_DIR / f"{rid}.json").unlink()
        except FileNotFoundError:
            pass
        try:
            (WORK_DIR / f"heartbeat-{rid}.log").unlink()
        except FileNotFoundError:
            pass
        if saved_sess is not None:
            sess_file.write_text(saved_sess, encoding="utf-8")
        if saved_turns is not None:
            turns_file.write_text(saved_turns, encoding="utf-8")

    print(json.dumps({"pass": PASS, "fail": FAIL}, ensure_ascii=False, indent=2))
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
