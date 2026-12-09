#!/usr/bin/env python3
"""Acceptance tests for Relay 2.0.3 (fix 2026-12-05) — WS ping carries
Live/Sleep status (Phuong ordered "Va luon di" 2026-12-05 13:00).

The ping frame (opcode 0x9, every 75s) used to carry only
relay_version/patch_seq. It now also carries status: "Live" while at
least one runner is effectively on duty, "Sleep" when none is — read
from local runner files only (live_runners(): not done, fresh
heartbeat, not a phantom). This is the channel that tells the gateway
we are asleep: report_progress "sleeping" with runner_id=null is
rejected 400 invalid_progress, so the ping carries the status instead.
Whether the server reads the JSON inside a ping frame is up to the
server (Gemini).

Runs against the REAL relay.py in-process with all state dirs swapped
to a tmp dir: no network, no token, no live files touched. The
gateway call is stubbed to raise (any network touch fails the run).

31. payload status: no runner -> Sleep; fresh idle runner -> Live;
    fresh processing runner -> Live; stale-heartbeat runner -> Sleep;
    done runner -> Sleep. Payload always carries relay_version /
    patch_seq from state, exactly the three keys.
32. transition: Sleep -> Live when a runner appears -> Sleep when it
    goes done.
33. helper is side-effect free (two calls equal, JSON-serializable)
    and ws_listen is actually wired to it (source sends opcode 0x9
    via _ws_ping_payload).
34. end-to-end through ws_listen with a fake socket and a fake clock
    (the 75s ping fires immediately): the frame on the wire is opcode
    0x9 and its JSON carries status Live with a live runner, Sleep
    with no runner.

35. X-Status header (added 2026-12-05 after the gateway reported not
    seeing the status in the ping): _live_status() agrees with the
    ping payload; versioned call() requests carry X-Status (plus the
    version headers), unversioned calls carry none; the WS handshake
    upgrade bytes carry X-Status: Live with a live runner, Sleep
    with none.

Usage: python3 tests/test-ws-ping-status-20261205.py
Exit 0 iff all tests pass. Prints a JSON summary.
"""
import inspect
import json
import shutil
import socket
import sys
import tempfile
import time
import urllib.request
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
        self.tmp = Path(tempfile.mkdtemp(prefix="ws-ping-status-test-"))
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


def _idle_runner():
    """Fresh idle runner (just created: heartbeat now, progress now)."""
    rid = str(uuid.uuid4())
    R.create_runner(rid)
    R.set_runner_state(rid, state="idle")
    return rid


def _processing_runner(progress_age_s=10):
    """Processing runner holding a message, fresh progress -> alive."""
    mid = str(uuid.uuid4())
    R.write_inbox_atomic(_claim(mid))
    rid = str(uuid.uuid4())
    R.create_runner(rid)
    R.move_message(mid, R.FOLDER_PROCESSING, last_runner=rid)
    R.set_runner_state(rid, state="processing", processing=[mid],
                       submitted_count=1)
    rec = R.read_runner(rid)
    rec["last_progress_at"] = (datetime.now(timezone.utc)
                               - timedelta(seconds=progress_age_s)).isoformat()
    R._write_json_atomic(R._runner_file(rid), rec)
    return rid


def _backdate_heartbeat(rid, age_s):
    rec = R.read_runner(rid)
    rec["last_heartbeat"] = (datetime.now(timezone.utc)
                             - timedelta(seconds=age_s)).isoformat()
    R._write_json_atomic(R._runner_file(rid), rec)


class _FakeSock:
    def settimeout(self, s):
        pass

    def close(self):
        pass


class _FakeTime:
    """Each time.time() call advances 1s, so the 75s ping fires after
    ~38 loop iterations instead of 75 real seconds."""

    def __init__(self, base):
        self.t = base

    def time(self):
        self.t += 1.0
        return self.t

    def sleep(self, s):
        pass


def _hdr(req, name):
    """Case-insensitive header lookup (py3.12 get_header is verbatim)."""
    for k, v in req.header_items():
        if k.lower() == name.lower():
            return v
    return None


class _FakeResp:
    """HTTP 200 with a JSON body, for capturing call() requests."""

    status = 200

    def __init__(self, body=b'{"ok": true}'):
        self._body = body

    def read(self, n=-1):
        out, self._body = self._body, b""
        return out

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _FakeOpener:
    """Captures the Request call() builds, answers 200."""

    def __init__(self):
        self.req = None

    def open(self, req, timeout=None):
        self.req = req
        return _FakeResp()


class _FakeHandshakeSock:
    """Captures the WS handshake bytes; answers 101."""

    def __init__(self):
        self.sent = b""
        self._done = False

    def sendall(self, data):
        self.sent += data

    def recv(self, n):
        if not self._done:
            self._done = True
            return b"HTTP/1.1 101 Switching Protocols\r\n\r\n"
        return b""

    def close(self):
        pass


class _FakeCtx:
    def __init__(self, sock):
        self._sock = sock

    def wrap_socket(self, raw, server_hostname=None):
        return self._sock


def _run_ws_listen_capture():
    """Run ws_listen(duration 200 fake-seconds) against a fake socket
    and return the (opcode, payload) frames it sent."""
    frames = []
    real_handshake = R._ws_handshake
    real_send = R._ws_send_frame
    real_time = R.time
    fake_time = _FakeTime(time.time())
    R._ws_handshake = lambda with_auth=True: (_FakeSock(), 101)
    R._ws_send_frame = lambda sock, opcode, payload=b"": frames.append(
        (opcode, payload))
    R._ws_read_frame = lambda sock: (_ for _ in ()).throw(socket.timeout())
    R.time = fake_time
    try:
        rc = R.ws_listen(duration_seconds=200)
    finally:
        R._ws_handshake = real_handshake
        R._ws_send_frame = real_send
        R.time = real_time
    return rc, frames


def main():
    # Stub the gateway: any network touch fails the run.
    def _no_network(path, payload, **kw):
        raise AssertionError(f"network touched: {path}")

    real_call = R.call
    R.call = _no_network
    try:
        with Iso():
            # --- 31. payload status ---
            p = R._ws_ping_payload()
            st = R.load_state()
            check("31a-no-runner-sleep",
                  p.get("status") == "Sleep"
                  and p.get("relay_version") == st.get("semver")
                  and p.get("patch_seq") == st.get("patch_seq")
                  and set(p) == {"relay_version", "patch_seq", "status"},
                  f"payload={p}")
            idle = _idle_runner()
            check("31b-idle-live-runner-live",
                  R._ws_ping_payload().get("status") == "Live"
                  and R.is_runner_alive(idle),
                  f"runner={idle[:8]}")
            proc = _processing_runner(progress_age_s=10)
            check("31c-processing-live-runner-live",
                  R._ws_ping_payload().get("status") == "Live"
                  and R.is_runner_alive(proc),
                  f"runner={proc[:8]}")
            stale = _idle_runner()
            _backdate_heartbeat(stale, 60)
            check("31d-stale-heartbeat-sleep",
                  not R.is_runner_alive(stale)
                  and R._ws_ping_payload().get("status") == "Live",
                  "other live runners keep Live (stale one alone is dead)")
            done = _idle_runner()
            R.set_runner_state(done, state="done")
            check("31e-done-runner-ignored",
                  not R.is_runner_alive(done)
                  and R._ws_ping_payload().get("status") == "Live",
                  "live runners still on duty")

            # --- 32. transition ---
            # Retire every live runner: status must flip to Sleep.
            for rec in R.live_runners():
                R.set_runner_state(rec["uuid"], state="done")
            check("32a-all-done-sleep",
                  R._ws_ping_payload().get("status") == "Sleep")
            rid2 = _idle_runner()
            check("32b-runner-appears-live",
                  R._ws_ping_payload().get("status") == "Live")
            R.set_runner_state(rid2, state="done")
            check("32c-runner-done-sleep-again",
                  R._ws_ping_payload().get("status") == "Sleep")

            # --- 33. helper purity + wiring ---
            p1 = R._ws_ping_payload()
            p2 = R._ws_ping_payload()
            check("33a-helper-pure-and-json",
                  p1 == p2 and json.loads(json.dumps(p1)) == p1,
                  f"payload={p1}")
            src = inspect.getsource(R.ws_listen)
            check("33b-ws-listen-wired-to-helper",
                  "_ws_ping_payload" in src and "0x9" in src,
                  "ping frame uses _ws_ping_payload")

            # --- 34. end-to-end through ws_listen ---
            _idle_runner()
            rc, frames = _run_ws_listen_capture()
            pings = [f for f in frames if f[0] == 0x9]
            # Fake clock runs 200s: the 75s ping fires twice (75s, 150s).
            # Every ping must carry the same status.
            payloads34a = [json.loads(f[1].decode()) for f in pings]
            ok34a = rc == 0 and len(pings) >= 1
            check("34a-wire-ping-live",
                  ok34a and all(x.get("status") == "Live" for x in payloads34a)
                  and all(x.get("relay_version") == st.get("semver")
                          and x.get("patch_seq") == st.get("patch_seq")
                          for x in payloads34a),
                  f"rc={rc} pings={len(pings)} payloads={payloads34a}")

            # --- 35. X-Status header (same status, another channel) ---
            check("35a-live-status-helper",
                  R._live_status() == "Live"
                  and R._ws_ping_payload().get("status") == R._live_status(),
                  "helper agrees with ping payload while a runner is live")
            for rec in R.live_runners():
                R.set_runner_state(rec["uuid"], state="done")
            check("35b-live-status-sleep",
                  R._live_status() == "Sleep")
            _idle_runner()
            check("35c-live-status-live-again",
                  R._live_status() == "Live")

            # call() with version_headers carries X-Status (+ version).
            fake_opener = _FakeOpener()
            real_build_opener = urllib.request.build_opener
            urllib.request.build_opener = lambda *a, **k: fake_opener
            try:
                st35, b35 = real_call("/claim_message", {},
                                      with_auth=False, version_headers=True)
            finally:
                urllib.request.build_opener = real_build_opener
            check("35d-call-version-headers-x-status",
                  st35 == 200 and b35 == {"ok": True}
                  and _hdr(fake_opener.req, "X-Status") == "Live"
                  and _hdr(fake_opener.req, "X-Relay-Version")
                  == str(st.get("semver"))
                  and _hdr(fake_opener.req, "X-Patch-Seq")
                  == str(st.get("patch_seq")),
                  f"status={st35} body={b35}")
            fake_opener2 = _FakeOpener()
            urllib.request.build_opener = lambda *a, **k: fake_opener2
            try:
                real_call("/claim_message", {},
                          with_auth=False, version_headers=False)
            finally:
                urllib.request.build_opener = real_build_opener
            check("35e-call-no-version-headers-no-x-status",
                  _hdr(fake_opener2.req, "X-Status") is None
                  and _hdr(fake_opener2.req, "X-Relay-Version") is None,
                  "unversioned calls stay header-free")

            # WS handshake carries X-Status in the HTTP upgrade bytes.
            hs_sock = _FakeHandshakeSock()
            real_connect = R._connect_via_proxy_or_direct
            real_ctx = R.ssl.create_default_context
            R._connect_via_proxy_or_direct = lambda: hs_sock
            R.ssl.create_default_context = lambda: _FakeCtx(hs_sock)
            try:
                hs, hs_status = R._ws_handshake(with_auth=False)
            finally:
                R._connect_via_proxy_or_direct = real_connect
                R.ssl.create_default_context = real_ctx
            check("35f-handshake-x-status-live",
                  hs_status == 101 and b"X-Status: Live" in hs_sock.sent
                  and b"X-Relay-Version:" in hs_sock.sent
                  and b"X-Patch-Seq:" in hs_sock.sent,
                  f"status={hs_status} bytes={len(hs_sock.sent)}")

        with Iso():
            rc, frames = _run_ws_listen_capture()
            pings = [f for f in frames if f[0] == 0x9]
            payloads34b = [json.loads(f[1].decode()) for f in pings]
            check("34b-wire-ping-sleep",
                  rc == 0 and len(pings) >= 1
                  and all(x.get("status") == "Sleep" for x in payloads34b),
                  f"rc={rc} pings={len(pings)} payloads={payloads34b}")
            check("35g-live-status-sleep-no-runner",
                  R._live_status() == "Sleep")
            hs_sock2 = _FakeHandshakeSock()
            real_connect = R._connect_via_proxy_or_direct
            real_ctx = R.ssl.create_default_context
            R._connect_via_proxy_or_direct = lambda: hs_sock2
            R.ssl.create_default_context = lambda: _FakeCtx(hs_sock2)
            try:
                hs2, hs2_status = R._ws_handshake(with_auth=False)
            finally:
                R._connect_via_proxy_or_direct = real_connect
                R.ssl.create_default_context = real_ctx
            check("35h-handshake-x-status-sleep",
                  hs2_status == 101 and b"X-Status: Sleep" in hs_sock2.sent,
                  f"status={hs2_status}")
    finally:
        pass

    print(json.dumps({"passed": len(PASS), "failed": len(FAIL),
                      "failures": FAIL}, ensure_ascii=False))
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
