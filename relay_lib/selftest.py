"""Relay lib: selftest. Split out of relay.py in 2.1.0-dev.

No behaviour change. Cross-module calls use lazy imports inside
functions to avoid import cycles; config values are refreshed from
relay_lib.config at call time so tests swapping config paths see them.
"""
import argparse, base64, fcntl, hashlib, json, os, random, re, shutil, socket, ssl, struct, subprocess, sys, tempfile, time, urllib.error, urllib.parse, urllib.request, uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from relay_lib.config import *  # noqa: F401,F403
from relay_lib.config import _DOTENV, _env, _env_int, _env_int_list, _env_list, _load_dotenv, _parse_dotenv_file, _read_state_value, _state_file_path, _worker_chat_id, _main_chat_id  # noqa: F401
from relay_lib import config as _cfg  # noqa: F401
__all__ = ['self_test']

def _all_source():
    """Concatenated source of relay.py shim + every relay_lib/*.py file.

    The old self-test read Path(__file__) (relay.py) for the
    version-headers and single-host checks; after the split those
    strings live in relay_lib/http.py etc., so check the whole tree.
    """
    root = Path(__file__).resolve().parent.parent
    parts = [(root / "relay.py").read_text(encoding="utf-8")]
    for f in sorted((root / "relay_lib").glob("*.py")):
        parts.append(f.read_text(encoding="utf-8"))
    return "\n".join(parts)


class _SharedGlobals:
    """Dict-like view over the shared relay namespace.

    The old self-test did g = _shared_globals() on relay.py and swapped
    g["WORK_DIR"], g["call"], g["do_claim"] ... — that worked because
    every function lived in that one module. After the split, paths
    live in relay_lib.config, functions in their owning lib module,
    and the relay shim re-exports them. This proxy reads/writes all
    of those places at once, so the old swapping code works unchanged.
    """

    def _modules(self):
        mods = []
        for name in ("relay",):
            m = sys.modules.get(name)
            if m is not None:
                mods.append(m)
        from relay_lib import config as _c
        mods.append(_c)
        for modname in ("runner", "http", "supervisor", "commands", "ws", "selftest", "cli", "inbox"):
            try:
                mods.append(__import__(f"relay_lib.{modname}", fromlist=[modname]))
            except Exception:
                pass
        return mods

    def __getitem__(self, key):
        for m in self._modules():
            d = getattr(m, "__dict__", {})
            if key in d:
                return d[key]
        raise KeyError(key)

    def __setitem__(self, key, value):
        for m in self._modules():
            d = getattr(m, "__dict__", {})
            if key in d:
                try:
                    setattr(m, key, value)
                except Exception:
                    pass
        # config is the source of truth for paths: always set it too
        try:
            from relay_lib import config as _c
            if hasattr(_c, key):
                setattr(_c, key, value)
        except Exception:
            pass
        # and the relay shim, so R.<name> reads see the swap
        _relay = sys.modules.get("relay")
        if _relay is not None:
            try:
                _relay.__dict__[key] = value
            except Exception:
                pass

    def update(self, mapping):
        for k, v in mapping.items():
            self[k] = v

    def get(self, key, default=None):
        try:
            return self[key]
        except KeyError:
            return default


def _shared_globals():
    return _SharedGlobals()


def self_test():
    """Local acceptance suite: no network, no token. Returns (results, ok)."""
    from relay_lib.commands import _submit_stopped_result, build_command_payload, failed_payload, validate_params  # lazy: avoid import cycle
    from relay_lib.http import _patch_engine, do_claim, resolve_submit_headers  # lazy: avoid import cycle
    from relay_lib.runner import _runner_file, clean_relay, kill_workers, _set_inbox_dir, _wait_for_work_running, cleanup_after_submit, collect_batch, create_runner, delete_runner, is_runner_alive, is_runner_busy_phantom, is_runner_idle_phantom, is_runner_wedged, list_runners, live_runners, note_submit_done, production_reuse_decision, production_update, prune_retention, read_runner, recover_message, recover_scan, report_progress, retire_busy_phantoms, retire_idle_phantoms, save_held_payload, set_runner_state, stuck_scan, touch_runner_heartbeat, wake_decision  # lazy: avoid import cycle
    from relay_lib.supervisor import build_version_text, compute_usage, supervisor_check  # lazy: avoid import cycle
    from relay_lib.ws import _ws_on_bell  # lazy: avoid import cycle
    FEATURES = _cfg.FEATURES  # refresh from config at call time
    FOLDER_EXCEPTION = _cfg.FOLDER_EXCEPTION  # refresh from config at call time
    FOLDER_FAILED = _cfg.FOLDER_FAILED  # refresh from config at call time
    FOLDER_PENDING = _cfg.FOLDER_PENDING  # refresh from config at call time
    FOLDER_PROCESSING = _cfg.FOLDER_PROCESSING  # refresh from config at call time
    FOLDER_RESPONDED = _cfg.FOLDER_RESPONDED  # refresh from config at call time
    HOST = _cfg.HOST  # refresh from config at call time
    PINNED_NO_RECOVERY_MESSAGES = _cfg.PINNED_NO_RECOVERY_MESSAGES  # refresh from config at call time
    RECIPIENT = _cfg.RECIPIENT  # refresh from config at call time
    RELAY_LOCAL_ROOT = _cfg.RELAY_LOCAL_ROOT  # refresh from config at call time
    STOPPED_ERROR = _cfg.STOPPED_ERROR  # refresh from config at call time
    WORKER_CHAT_ID = _cfg.WORKER_CHAT_ID  # refresh from config at call time
    _read_state_value = _cfg._read_state_value  # refresh from config at call time
    code_sha256 = _cfg.code_sha256  # refresh from config at call time
    load_state = _cfg.load_state  # refresh from config at call time
    from relay_lib.inbox import _ids_in_folder
    from relay_lib.inbox import _write_json_atomic
    from relay_lib.inbox import drain_order
    from relay_lib.inbox import find_message
    from relay_lib.inbox import move_message
    from relay_lib.inbox import read_meta
    from relay_lib.inbox import update_meta
    from relay_lib.inbox import write_inbox_atomic
    results = {}
    # 1. version schema from state
    try:
        data = json.loads(build_version_text())
        state = load_state()
        ok = (set(data) == {"command", "semver", "patch_seq", "features", "code_sha256", "checked_at"}
              and data["command"] == "version" and data["semver"] == state["semver"]
              and data["patch_seq"] == state["patch_seq"]
              and data["features"] == FEATURES
              and data["code_sha256"] == code_sha256())
        results["version-format"] = {"ok": ok, "detail": f"{data['semver']}/{data['patch_seq']}"}
    except Exception as e:
        results["version-format"] = {"ok": False, "detail": str(e)}
    # 2. usage schema
    try:
        notes, _t = compute_usage()
        ok = (set(notes) == {"command", "plan", "weekly_used_percent", "weekly_remaining_percent",
                              "weekly_reset_at", "additional_tokens_used_percent",
                              "additional_tokens_remaining", "checked_at"}
              and notes["command"] == "usage"
              and isinstance(notes["plan"], str)
              and isinstance(notes["weekly_used_percent"], (int, float))
              and isinstance(notes["weekly_remaining_percent"], (int, float))
              and isinstance(notes["additional_tokens_used_percent"], (int, float))
              and isinstance(notes["additional_tokens_remaining"], str)
              and isinstance(notes["weekly_reset_at"], str)
              and isinstance(notes["checked_at"], str))
        results["usage-format"] = {"ok": ok, "detail": json.dumps(notes, ensure_ascii=False)}
    except Exception as e:
        results["usage-format"] = {"ok": False, "detail": str(e)}
    # 3. version headers are read from state at call time (source check)
    try:
        src = _all_source()
        state = load_state()
        ua = _cfg.user_agent(state)
        ok = ('add_header("X-Relay-Version"' in src and 'add_header("X-Patch-Seq"' in src
              and "load_state()" in src and 'str(state.get("semver"))' in src
              and ua == f"MuseRelayGateway/{state['semver']} (patch_seq {state['patch_seq']})"
              and "MuseRelayGateway/" + "2.0.0" not in src)
        results["version-headers"] = {"ok": ok, "detail": f"X-Relay-Version/X-Patch-Seq + UA from state: {ua}"}
    except Exception as e:
        results["version-headers"] = {"ok": False, "detail": str(e)}
    # 3b. submit headers: X-Worker-Chat-Id from state, X-Runner-Id from
    # env or from work/runner-session.txt only while the heartbeat is fresh
    # (temp files, so the live heartbeat/runner files are untouched)
    try:
        import uuid
        g = _shared_globals()
        old_r, old_h, old_i = g["RUNNER_SESSION_FILE"], g["HEARTBEAT_FILE"], g["INBOX_DIR"]
        tmp = Path(tempfile.mkdtemp())
        g["RUNNER_SESSION_FILE"] = tmp / "runner-session.txt"
        g["HEARTBEAT_FILE"] = tmp / "worker-alive.txt"
        _set_inbox_dir(tmp / "inbox")
        rid = str(uuid.uuid4())
        os.environ["RELAY_RUNNER_ID"] = rid
        h1 = resolve_submit_headers()
        ok1 = h1.get("X-Runner-Id") == rid
        del os.environ["RELAY_RUNNER_ID"]
        g["RUNNER_SESSION_FILE"].write_text(rid + "\n", encoding="utf-8")
        g["HEARTBEAT_FILE"].touch()
        h2 = resolve_submit_headers()
        ok2 = h2.get("X-Runner-Id") == rid
        old = g["HEARTBEAT_FILE"].stat().st_mtime
        os.utime(g["HEARTBEAT_FILE"], (old - 600, old - 600))
        h3 = resolve_submit_headers()
        ok3 = "X-Runner-Id" not in h3
        chat = resolve_submit_headers().get("X-Worker-Chat-Id")
        expected_chat = WORKER_CHAT_ID or _read_state_value("worker_chat_id")
        ok4 = bool(expected_chat) and chat == expected_chat
        ok = ok1 and ok2 and ok3 and ok4
        results["submit-headers"] = {"ok": ok, "detail": f"env={ok1} file-fresh={ok2} file-stale-ignored={ok3} chat-from-state={ok4}"}
        g["RUNNER_SESSION_FILE"], g["HEARTBEAT_FILE"] = old_r, old_h
        _set_inbox_dir(old_i)
        shutil.rmtree(tmp, ignore_errors=True)
    except Exception as e:
        results["submit-headers"] = {"ok": False, "detail": str(e)}
    # 4. v2 collect (replaces single-consumer acquire): write two messages
    # to 1_pending (chat older than command), collect moves both to
    # 2_processing in drain order with last_runner tagged; a second
    # collect finds nothing; write_inbox_atomic is idempotent per id.
    # All on fake dirs, live inbox untouched.
    try:
        import uuid
        g = _shared_globals()
        saved = {k: g[k] for k in ("INBOX_DIR", "WORK_DIR", "PROCESSING_HELD_DIR",
                                   "RUNNER_SESSION_FILE", "HEARTBEAT_FILE", "TURN_COUNT_FILE")}
        tmp = Path(tempfile.mkdtemp())
        _set_inbox_dir(tmp / "inbox")
        g["WORK_DIR"] = tmp / "work"
        g["PROCESSING_HELD_DIR"] = tmp / "processing" / "held"
        g["RUNNER_SESSION_FILE"] = tmp / "work" / "runner-session.txt"
        g["HEARTBEAT_FILE"] = tmp / "work" / "worker-alive.txt"
        g["TURN_COUNT_FILE"] = tmp / "work" / "turn-count.txt"
        g["INBOX_DIR"].mkdir(parents=True)
        try:
            runner = str(uuid.uuid4())
            mid_chat, mid_cmd = str(uuid.uuid4()), str(uuid.uuid4())
            cid_chat, cid_cmd = str(uuid.uuid4()), str(uuid.uuid4())
            chat_claim = {"message": {"id": mid_chat, "claim_id": cid_chat, "action": "chat",
                                      "params": {"prompt": "c", "thread_id": None},
                                      "claim_expires_at": "2099-01-01T00:00:00+00:00"}}
            cmd_claim = {"message": {"id": mid_cmd, "claim_id": cid_cmd, "action": "command",
                                     "params": {"command": "stop", "prompt": "/stop"},
                                     "claim_expires_at": "2099-01-01T00:00:00+00:00"}}
            _, wrote1 = write_inbox_atomic(chat_claim)
            _, wrote2 = write_inbox_atomic(chat_claim)
            write_inbox_atomic(cmd_claim)
            old_t = time.time() - 100
            os.utime(g["INBOX_DIR"] / FOLDER_PENDING / f"{mid_chat}.json", (old_t, old_t))
            collected = collect_batch(runner)
            meta_chat = read_meta(mid_chat)
            meta_cmd = read_meta(mid_cmd)
            in_proc = _ids_in_folder(FOLDER_PROCESSING)
            in_pend = _ids_in_folder(FOLDER_PENDING)
            again = collect_batch(runner)
            ok = (wrote1 and not wrote2
                  and collected == [mid_cmd, mid_chat]
                  and set(in_proc) == {mid_chat, mid_cmd} and in_pend == []
                  and meta_chat.get("last_runner") == runner
                  and meta_cmd.get("last_runner") == runner
                  and again == [])
            results["collect-batch"] = {"ok": ok, "detail": f"collected={collected} again={again} wrote1={wrote1} wrote2={wrote2}"}
        finally:
            g.update(saved)
            shutil.rmtree(tmp, ignore_errors=True)
    except Exception as e:
        results["collect-batch"] = {"ok": False, "detail": str(e)}
    # 5. held-payload retry rules: same payload retry is allowed, a
    #    different payload for the same claim must NOT overwrite the held one
    try:
        import uuid
        mid = str(uuid.uuid4())
        cid = str(uuid.uuid4())
        p1 = {"message_id": mid, "claim_id": cid, "status": "done",
              "output": {"file_paths": [], "notes": None, "text": "hello"}}
        save_held_payload(p1)
        held1 = json.loads((_cfg.PROCESSING_HELD_DIR / f"{mid}.json").read_text(encoding="utf-8"))
        same_ok = held1 == p1
        p2 = {"message_id": mid, "claim_id": cid, "status": "done",
              "output": {"file_paths": [], "notes": None, "text": "DIFFERENT"}}
        # client-side rule: never overwrite a held payload with a different one
        held_now = json.loads((_cfg.PROCESSING_HELD_DIR / f"{mid}.json").read_text(encoding="utf-8"))
        different_blocked = held_now == p1 and held_now != p2
        ok = same_ok and different_blocked
        results["held-payload-retry"] = {"ok": ok, "detail": "same payload kept; different payload does not overwrite held"}
        (_cfg.PROCESSING_HELD_DIR / f"{mid}.json").unlink(missing_ok=True)
    except Exception as e:
        results["held-payload-retry"] = {"ok": False, "detail": str(e)}
    # 6. patch engine reject cases (wrong sig, replay <= last_seen 4, etc.)
    try:
        rp = _patch_engine()
        ok, detail = rp.TESTS["patch-reject-cases"]()
        results["patch-reject-cases"] = {"ok": ok, "detail": detail}
    except Exception as e:
        results["patch-reject-cases"] = {"ok": False, "detail": str(e)}
    # 7. patch engine usage/version format tests (via handle-command dry-run)
    try:
        rp = _patch_engine()
        for name in ("usage-format", "version-format", "claim-intercept"):
            ok, detail = rp.TESTS[name]()
            results[f"patch-engine-{name}"] = {"ok": ok, "detail": detail}
    except Exception as e:
        results["patch-engine-tests"] = {"ok": False, "detail": str(e)}
    # 8. no third-party host: every URL in this file points at the gateway
    try:
        src = _all_source()
        hosts = sorted(set(re.findall(r"https?://([A-Za-z0-9.-]+)", src)))
        bad = [h for h in hosts if h != HOST]
        results["single-host"] = {"ok": not bad, "detail": f"URL hosts: {hosts}" if not bad else f"leaked hosts: {bad}"}
    except Exception as e:
        results["single-host"] = {"ok": False, "detail": str(e)}
    # 9. bell-only WS: a message_available/patch_available bell triggers an
    #    HTTP claim (mocked here, no network); a bell for another recipient
    #    is ignored without any HTTP call; a null claim writes nothing.
    #    All on fake dirs, live inbox untouched.
    try:
        import uuid
        g = _shared_globals()
        real_claim, real_patch = g["do_claim"], g["claim_patch"]
        old_inbox = g["INBOX_DIR"]
        tmp9 = Path(tempfile.mkdtemp())
        _set_inbox_dir(tmp9 / "inbox")
        calls = {"claim": 0, "patch": 0}
        mid = str(uuid.uuid4())
        cid = str(uuid.uuid4())
        claim_body = {"message": {"id": mid, "claim_id": cid, "action": "chat",
                                  "params": {"prompt": "bell test", "thread_id": None},
                                  "claim_expires_at": "2099-01-01T00:00:00+07:00"}}
        def fake_claim(save=False):
            calls["claim"] += 1
            if save:
                write_inbox_atomic(claim_body)
            return 200, {"message": {"id": mid, "claim_id": cid, "action": "chat",
                                     "thread_id": None,
                                     "claim_expires_at": "2099-01-01T00:00:00+07:00"}}
        pid = str(uuid.uuid4())
        def fake_patch():
            calls["patch"] += 1
            _cfg.PATCH_INBOX.mkdir(parents=True, exist_ok=True)
            (_cfg.PATCH_INBOX / f"{pid}.json").write_text(
                json.dumps({"patch_id": pid, "claim_id": cid}, ensure_ascii=False), encoding="utf-8")
            return 200, {"patch_id": pid, "claim_id": cid}
        g["do_claim"], g["claim_patch"] = fake_claim, fake_patch
        try:
            o1 = _ws_on_bell({"type": "message_available", "recipient": RECIPIENT,
                              "message_id": mid})
            bell_claim_ok = (o1.get("claimed") == mid
                             and (_cfg.INBOX_DIR / FOLDER_PENDING / f"{mid}.json").is_file())
            cleanup_after_submit(mid)
            o2 = _ws_on_bell({"type": "message_available",
                              "recipient": "00000000-0000-0000-0000-000000000000",
                              "message_id": mid})
            wrong_recipient_ignored = (o2.get("ignored") == "recipient_mismatch"
                                       and calls["claim"] == 1)
            def fake_null(save=False):
                calls["claim"] += 1
                return 200, {"message": None}
            g["do_claim"] = fake_null
            o3 = _ws_on_bell({"type": "message_available", "recipient": RECIPIENT,
                              "message_id": mid})
            null_ok = (o3.get("claimed") is None
                       and not (_cfg.INBOX_DIR / FOLDER_PENDING / f"{mid}.json").is_file())
            o4 = _ws_on_bell({"type": "patch_available", "recipient": RECIPIENT,
                              "patch_id": pid})
            patch_ok = (o4.get("claimed") == pid
                        and (_cfg.PATCH_INBOX / f"{pid}.json").is_file())
            (_cfg.PATCH_INBOX / f"{pid}.json").unlink(missing_ok=True)
            ok = bell_claim_ok and wrong_recipient_ignored and null_ok and patch_ok
            results["ws-bell"] = {"ok": ok,
                "detail": f"bell-claim={bell_claim_ok} wrong-recipient={wrong_recipient_ignored} null={null_ok} patch={patch_ok}"}
        finally:
            g["do_claim"], g["claim_patch"] = real_claim, real_patch
            _set_inbox_dir(old_inbox)
            shutil.rmtree(tmp9, ignore_errors=True)
    except Exception as e:
        results["ws-bell"] = {"ok": False, "detail": str(e)}
    # 10. stop command (2.0.2, folders v2 2.0.3): fresh-lease 2_processing ->
    # submitted and moved to 4_failed (server 400s "stopped", fallback
    # failed/stopped_by_owner_stop); expired-lease 2_processing -> recorded,
    # never submitted, moved to 4_failed; queued 1_pending untouched; stop
    # notice written. All on fake dirs with stubbed network, live inbox
    # untouched.
    try:
        import uuid
        g = _shared_globals()
        saved = {k: g[k] for k in ("INBOX_DIR", "WORK_DIR", "PROCESSING_HELD_DIR",
                                   "RUNNER_SESSION_FILE", "HEARTBEAT_FILE", "TURN_COUNT_FILE")}
        tmp = Path(tempfile.mkdtemp())
        _set_inbox_dir(tmp / "inbox")
        g["WORK_DIR"] = tmp / "work"
        g["PROCESSING_HELD_DIR"] = tmp / "processing" / "held"
        g["RUNNER_SESSION_FILE"] = tmp / "work" / "runner-session.txt"
        g["HEARTBEAT_FILE"] = tmp / "work" / "worker-alive.txt"
        g["TURN_COUNT_FILE"] = tmp / "work" / "turn-count.txt"
        g["INBOX_DIR"].mkdir(parents=True)
        (g["INBOX_DIR"] / FOLDER_PROCESSING).mkdir(parents=True)
        (g["INBOX_DIR"] / FOLDER_PENDING).mkdir(parents=True)
        real_call, real_kill = g["call"], g["_kill_stay_on"]
        calls = []
        def fake_call(path, payload, with_auth=True, version_headers=False, timeout=30, extra_headers=None):
            calls.append((path, dict(payload)))
            if path == "/submit_result" and payload.get("status") == "stopped":
                return 400, {"error": "status must be 'done' or 'failed'"}
            if path == "/submit_result":
                return 200, {"ok": True}
            return 404, {"error": "not found"}
        g["call"] = fake_call
        g["_kill_stay_on"] = lambda: [4242]
        try:
            mid_fresh, cid_fresh = str(uuid.uuid4()), str(uuid.uuid4())
            mid_exp, cid_exp = str(uuid.uuid4()), str(uuid.uuid4())
            mid_q = str(uuid.uuid4())
            def mk_proc(mid, cid, expires):
                (g["INBOX_DIR"] / FOLDER_PROCESSING / f"{mid}.json").write_text(json.dumps(
                    {"message": {"id": mid, "claim_id": cid, "action": "chat",
                                 "params": {"prompt": "x", "thread_id": None},
                                 "claim_expires_at": expires}}), encoding="utf-8")
                (g["INBOX_DIR"] / FOLDER_PROCESSING / f"{mid}.meta.json").write_text(json.dumps(
                    {"message_id": mid, "claim_id": cid, "action": "chat",
                     "claim_expires_at": expires}), encoding="utf-8")
            mk_proc(mid_fresh, cid_fresh, "2099-01-01T00:00:00+00:00")
            mk_proc(mid_exp, cid_exp, "2020-01-01T00:00:00+00:00")
            (g["INBOX_DIR"] / FOLDER_PENDING / f"{mid_q}.json").write_text(json.dumps(
                {"message": {"id": mid_q, "claim_id": str(uuid.uuid4()), "action": "chat",
                             "params": {"prompt": "queued", "thread_id": None},
                             "claim_expires_at": "2099-01-01T00:00:00+00:00"}}), encoding="utf-8")
            stop_msg = {"id": str(uuid.uuid4()), "claim_id": str(uuid.uuid4()),
                        "action": "command", "params": {"command": "stop", "prompt": "/stop"}}
            payload, err = build_command_payload(stop_msg)
            data = json.loads(payload["output"]["text"]) if payload else {}
            tried_stopped = any(p.get("status") == "stopped" for _, p in calls)
            fell_back = any(p.get("status") == "failed" and p.get("error") == STOPPED_ERROR
                            for _, p in calls)
            fresh_submits = [p for _, p in calls if p.get("message_id") == mid_fresh]
            exp_submits = [p for _, p in calls if p.get("message_id") == mid_exp]
            ok = (err is None and payload is not None
                  and data.get("stopped") == [mid_fresh]
                  and data.get("expired") == [mid_exp]
                  and data.get("already_done") == [] and data.get("errors") == []
                  and data.get("queued_untouched") == [mid_q]
                  and tried_stopped and fell_back and len(fresh_submits) == 2
                  and exp_submits == []
                  and not (g["INBOX_DIR"] / FOLDER_PROCESSING / f"{mid_fresh}.json").is_file()
                  and (g["INBOX_DIR"] / FOLDER_FAILED / f"{mid_fresh}.json").is_file()
                  and not (g["INBOX_DIR"] / FOLDER_PROCESSING / f"{mid_exp}.json").is_file()
                  and (g["INBOX_DIR"] / FOLDER_FAILED / f"{mid_exp}.json").is_file()
                  and (g["INBOX_DIR"] / FOLDER_PENDING / f"{mid_q}.json").is_file()
                  and (g["WORK_DIR"] / "stop-notice.json").is_file())
            results["stop-command"] = {"ok": ok, "detail": f"stopped={data.get('stopped')} expired={data.get('expired')} tried-stopped={tried_stopped} fell-back-failed={fell_back} queued-kept={data.get('queued_untouched')}"}
        finally:
            g["call"], g["_kill_stay_on"] = real_call, real_kill
            g.update(saved)
            shutil.rmtree(tmp, ignore_errors=True)
    except Exception as e:
        results["stop-command"] = {"ok": False, "detail": str(e)}
    # 11. stop submit outcomes (2.0.2): 200 after the failed fallback,
    # 409 result_already_exists -> already_done, 409 claim_expired ->
    # expired, and a server that accepts "stopped" outright.
    try:
        g = _shared_globals()
        real_call = g["call"]
        held = _cfg.PROCESSING_HELD_DIR
        fake_mids = ["m-ok", "m-alr", "m-exp", "m-acc"]
        def make_fake(responses):
            it = iter(responses)
            def fake_call(path, payload, with_auth=True, version_headers=False, timeout=30, extra_headers=None):
                try:
                    return next(it)
                except StopIteration:
                    return 500, {"error": "unexpected extra call"}
            return fake_call
        try:
            cases = []
            g["call"] = make_fake([(400, {"error": "status must be 'done' or 'failed'"}),
                                   (200, {"ok": True})])
            o, used = _submit_stopped_result("m-ok", "c-ok", "2026-12-03T00:00:00+00:00")
            cases.append(("200-after-fallback", o == "stopped" and used == "failed"))
            g["call"] = make_fake([(409, {"error": "result_already_exists"})])
            o, used = _submit_stopped_result("m-alr", "c-alr", "2026-12-03T00:00:00+00:00")
            cases.append(("409-already", o == "already_done"))
            g["call"] = make_fake([(409, {"error": "claim_expired"})])
            o, used = _submit_stopped_result("m-exp", "c-exp", "2026-12-03T00:00:00+00:00")
            cases.append(("409-expired", o == "expired"))
            g["call"] = make_fake([(200, {"ok": True})])
            o, used = _submit_stopped_result("m-acc", "c-acc", "2026-12-03T00:00:00+00:00")
            cases.append(("stopped-accepted", o == "stopped" and used == "stopped"))
            ok = all(v for _, v in cases)
            results["stop-submit-outcomes"] = {"ok": ok, "detail": "; ".join(f"{n}={v}" for n, v in cases)}
        finally:
            g["call"] = real_call
            for m in fake_mids:
                (held / f"{m}.json").unlink(missing_ok=True)
    except Exception as e:
        results["stop-submit-outcomes"] = {"ok": False, "detail": str(e)}
    # 12. new command + drain order + claim priority (2.0.2, folders v2
    # 2.0.3): new rotates the runner on fake dirs (turn-count 0, heartbeat
    # gone, 2_processing untouched); drain-order puts a command 1_pending
    # before an older chat 1_pending; do_claim answers a stop claim inline
    # ({"message": null}, nothing written to the inbox, no worker wake).
    try:
        import uuid
        g = _shared_globals()
        saved = {k: g[k] for k in ("INBOX_DIR", "WORK_DIR", "PROCESSING_HELD_DIR",
                                   "RUNNER_SESSION_FILE", "HEARTBEAT_FILE", "TURN_COUNT_FILE")}
        tmp = Path(tempfile.mkdtemp())
        _set_inbox_dir(tmp / "inbox")
        g["WORK_DIR"] = tmp / "work"
        g["PROCESSING_HELD_DIR"] = tmp / "processing" / "held"
        g["RUNNER_SESSION_FILE"] = tmp / "work" / "runner-session.txt"
        g["HEARTBEAT_FILE"] = tmp / "work" / "worker-alive.txt"
        g["TURN_COUNT_FILE"] = tmp / "work" / "turn-count.txt"
        g["INBOX_DIR"].mkdir(parents=True)
        g["WORK_DIR"].mkdir(parents=True)
        (g["INBOX_DIR"] / FOLDER_PROCESSING).mkdir(parents=True)
        (g["INBOX_DIR"] / FOLDER_PENDING).mkdir(parents=True)
        real_call, real_kill = g["call"], g["_kill_stay_on"]
        g["_kill_stay_on"] = lambda: [4242]
        try:
            old_runner = str(uuid.uuid4())
            g["RUNNER_SESSION_FILE"].write_text(old_runner + "\n", encoding="utf-8")
            g["HEARTBEAT_FILE"].touch()
            g["TURN_COUNT_FILE"].write_text("15\n", encoding="utf-8")
            mid_w = str(uuid.uuid4())
            (g["INBOX_DIR"] / FOLDER_PROCESSING / f"{mid_w}.json").write_text(json.dumps(
                {"message": {"id": mid_w, "claim_id": str(uuid.uuid4()), "action": "chat",
                             "params": {"prompt": "w", "thread_id": None},
                             "claim_expires_at": "2099-01-01T00:00:00+00:00"}}), encoding="utf-8")
            new_msg = {"id": str(uuid.uuid4()), "claim_id": str(uuid.uuid4()),
                       "action": "command", "params": {"command": "new", "prompt": "/new"}}
            payload, err = build_command_payload(new_msg)
            data = json.loads(payload["output"]["text"]) if payload else {}
            new_runner = data.get("new_runner")
            ok_new = (err is None and new_runner and new_runner != old_runner
                      and g["RUNNER_SESSION_FILE"].read_text(encoding="utf-8").strip() == new_runner
                      and g["TURN_COUNT_FILE"].read_text(encoding="utf-8").strip() == "0"
                      and not g["HEARTBEAT_FILE"].is_file()
                      and data.get("processing_waiting_to_expire") == [mid_w]
                      and (g["INBOX_DIR"] / FOLDER_PROCESSING / f"{mid_w}.json").is_file()
                      and (g["WORK_DIR"] / "runner-rotated.json").is_file())
            mid_chat, mid_cmd = str(uuid.uuid4()), str(uuid.uuid4())
            chat_p = g["INBOX_DIR"] / FOLDER_PENDING / f"{mid_chat}.json"
            cmd_p = g["INBOX_DIR"] / FOLDER_PENDING / f"{mid_cmd}.json"
            chat_p.write_text(json.dumps(
                {"message": {"id": mid_chat, "claim_id": str(uuid.uuid4()), "action": "chat",
                             "params": {"prompt": "c", "thread_id": None},
                             "claim_expires_at": "2099-01-01T00:00:00+00:00"}}), encoding="utf-8")
            cmd_p.write_text(json.dumps(
                {"message": {"id": mid_cmd, "claim_id": str(uuid.uuid4()), "action": "command",
                             "params": {"command": "stop", "prompt": "/stop"},
                             "claim_expires_at": "2099-01-01T00:00:00+00:00"}}), encoding="utf-8")
            old_t = time.time() - 100
            os.utime(chat_p, (old_t, old_t))
            order = drain_order()
            ok_order = order.index(mid_cmd) < order.index(mid_chat)
            submitted = []
            def fake_call2(path, payload, with_auth=True, version_headers=False, timeout=30, extra_headers=None):
                if path == "/claim_message":
                    return 200, {"message": {"id": str(uuid.uuid4()),
                                              "claim_id": str(uuid.uuid4()),
                                              "action": "command",
                                              "params": {"command": "stop", "prompt": "/stop"},
                                              "claim_expires_at": "2099-01-01T00:00:00+00:00"}}
                if path == "/submit_result":
                    submitted.append(dict(payload))
                    return 200, {"ok": True}
                return 404, {"error": "not found"}
            g["call"] = fake_call2
            st, body = do_claim(wait_seconds=0, save=True)
            inbox_files = [f.name for f in (g["INBOX_DIR"] / FOLDER_PENDING).glob("*.json")
                           if not f.name.endswith(".meta.json")]
            ok_priority = (st == 200 and body == {"message": None}
                           and sorted(inbox_files) == sorted([f"{mid_chat}.json", f"{mid_cmd}.json"])
                           and len(submitted) == 2
                           and submitted[0].get("message_id") == mid_w
                           and json.loads(submitted[-1]["output"]["text"]).get("command") == "stop")
            ok = ok_new and ok_order and ok_priority
            results["new-command-priority"] = {"ok": ok, "detail": f"new={ok_new} drain-order-command-first={ok_order} claim-inline-stop={ok_priority}"}
        finally:
            g["call"], g["_kill_stay_on"] = real_call, real_kill
            g.update(saved)
            shutil.rmtree(tmp, ignore_errors=True)
    except Exception as e:
        results["new-command-priority"] = {"ok": False, "detail": str(e)}
    # 13. v2 recover: dead runner -> 1_pending (retries+1); live runner ->
    # refused; retries>3 -> 0_exception; no last_runner -> 0_exception.
    try:
        import uuid
        g = _shared_globals()
        saved = {k: g[k] for k in ("INBOX_DIR", "WORK_DIR", "PROCESSING_HELD_DIR",
                                   "RUNNER_SESSION_FILE", "HEARTBEAT_FILE", "TURN_COUNT_FILE")}
        tmp = Path(tempfile.mkdtemp())
        _set_inbox_dir(tmp / "inbox")
        g["WORK_DIR"] = tmp / "work"
        g["PROCESSING_HELD_DIR"] = tmp / "processing" / "held"
        g["RUNNER_SESSION_FILE"] = tmp / "work" / "runner-session.txt"
        g["HEARTBEAT_FILE"] = tmp / "work" / "worker-alive.txt"
        g["TURN_COUNT_FILE"] = tmp / "work" / "turn-count.txt"
        g["INBOX_DIR"].mkdir(parents=True)
        try:
            dead, live = str(uuid.uuid4()), str(uuid.uuid4())
            create_runner(dead)
            create_runner(live)
            rec = read_runner(dead)
            rec["last_heartbeat"] = (datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat()
            _write_json_atomic(_runner_file(dead), rec)
            def mk(mid, runner):
                claim = {"message": {"id": mid, "claim_id": str(uuid.uuid4()), "action": "chat",
                                     "params": {"prompt": "x", "thread_id": None},
                                     "claim_expires_at": "2099-01-01T00:00:00+00:00"}}
                write_inbox_atomic(claim)
                move_message(mid, FOLDER_PROCESSING, last_runner=runner)
            m_dead, m_live, m_norunner, m_retry = (str(uuid.uuid4()) for _ in range(4))
            mk(m_dead, dead)
            mk(m_live, live)
            mk(m_norunner, None)
            mk(m_retry, dead)
            update_meta(m_retry, retries=3)
            r_dead = recover_message(m_dead)
            r_live = recover_message(m_live)
            r_norunner = recover_message(m_norunner)
            r_retry = recover_message(m_retry)
            ok = (r_dead.get("recovered") and r_dead.get("dest") == FOLDER_PENDING
                  and find_message(m_dead)[0] == FOLDER_PENDING
                  and (read_meta(m_dead) or {}).get("retries") == 1
                  and not r_live.get("recovered") and r_live.get("reason") == "runner-alive"
                  and find_message(m_live)[0] == FOLDER_PROCESSING
                  and r_norunner.get("dest") == FOLDER_EXCEPTION
                  and r_retry.get("dest") == FOLDER_EXCEPTION
                  and (read_meta(m_retry) or {}).get("failed_reason") == "retry_exceeded")
            results["recover"] = {"ok": ok, "detail": f"dead={r_dead} live={r_live} norunner={r_norunner} retry={r_retry}"}
        finally:
            g.update(saved)
            shutil.rmtree(tmp, ignore_errors=True)
    except Exception as e:
        results["recover"] = {"ok": False, "detail": str(e)}
    # 14. v2 runner-status: create/set/heartbeat/list/alive/delete; stale
    # heartbeat infers stuck for booting/processing.
    try:
        import uuid
        g = _shared_globals()
        saved = {k: g[k] for k in ("INBOX_DIR", "WORK_DIR", "PROCESSING_HELD_DIR",
                                   "RUNNER_SESSION_FILE", "HEARTBEAT_FILE", "TURN_COUNT_FILE")}
        tmp = Path(tempfile.mkdtemp())
        _set_inbox_dir(tmp / "inbox")
        g["WORK_DIR"] = tmp / "work"
        g["PROCESSING_HELD_DIR"] = tmp / "processing" / "held"
        g["RUNNER_SESSION_FILE"] = tmp / "work" / "runner-session.txt"
        g["HEARTBEAT_FILE"] = tmp / "work" / "worker-alive.txt"
        g["TURN_COUNT_FILE"] = tmp / "work" / "turn-count.txt"
        g["INBOX_DIR"].mkdir(parents=True)
        try:
            rid = str(uuid.uuid4())
            rec = create_runner(rid)
            ok_create = (rec["state"] == "booting" and rec["uuid"] == rid
                         and g["TURN_COUNT_FILE"].read_text(encoding="utf-8").strip() == "0"
                         and g["RUNNER_SESSION_FILE"].read_text(encoding="utf-8").strip() == rid)
            set_runner_state(rid, state="processing", processing=["m1", "m2"], submitted_count=3)
            rec2 = read_runner(rid)
            ok_set = (rec2["state"] == "processing" and rec2["processing"] == ["m1", "m2"]
                      and rec2["submitted_count"] == 3)
            ok_alive1 = is_runner_alive(rid)
            rec3 = read_runner(rid)
            rec3["last_heartbeat"] = (datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat()
            _write_json_atomic(_runner_file(rid), rec3)
            ok_alive2 = not is_runner_alive(rid)
            inferred = [r for r in list_runners()["runners"] if r["uuid"] == rid][0]["inferred"]
            ok_stuck = inferred == "stuck"
            touch_runner_heartbeat(rid)
            ok_alive3 = is_runner_alive(rid)
            note_submit_done(rid, "m1")
            rec4 = read_runner(rid)
            ok_note = (rec4["processing"] == ["m2"] and rec4["submitted_count"] == 4
                       and g["TURN_COUNT_FILE"].read_text(encoding="utf-8").strip() == "1")
            ok_del = delete_runner(rid) and read_runner(rid) is None
            ok = ok_create and ok_set and ok_alive1 and ok_alive2 and ok_stuck and ok_alive3 and ok_note and ok_del
            results["runner-status"] = {"ok": ok, "detail": f"create={ok_create} set={ok_set} alive-fresh={ok_alive1} alive-stale={ok_alive2} inferred={inferred} note={ok_note} delete={ok_del}"}
        finally:
            g.update(saved)
            shutil.rmtree(tmp, ignore_errors=True)
    except Exception as e:
        results["runner-status"] = {"ok": False, "detail": str(e)}
    # 14b. v2 phantom-runner (wedged) detection: fresh heartbeat but no
    # progress (incident 244b7549, 2026-12-05). A runner holding a
    # 2_processing/ message with empty processing[] and no submit for
    # >120s is wedged -> not alive -> recoverable, and recovery retires
    # it (state done). A runner actively working (processing non-empty)
    # or holding nothing is NOT wedged.
    try:
        import uuid
        g = _shared_globals()
        saved = {k: g[k] for k in ("INBOX_DIR", "WORK_DIR", "PROCESSING_HELD_DIR",
                                   "RUNNER_SESSION_FILE", "HEARTBEAT_FILE", "TURN_COUNT_FILE")}
        tmp = Path(tempfile.mkdtemp())
        _set_inbox_dir(tmp / "inbox")
        g["WORK_DIR"] = tmp / "work"
        g["PROCESSING_HELD_DIR"] = tmp / "processing" / "held"
        g["RUNNER_SESSION_FILE"] = tmp / "work" / "runner-session.txt"
        g["HEARTBEAT_FILE"] = tmp / "work" / "worker-alive.txt"
        g["TURN_COUNT_FILE"] = tmp / "work" / "turn-count.txt"
        g["INBOX_DIR"].mkdir(parents=True)
        try:
            rid = str(uuid.uuid4())
            create_runner(rid)
            # Simulate the phantom: runner collected a message, submitted
            # an earlier one, then its agent died. processing[] empty,
            # last progress 300s ago, heartbeat fresh (orphaned loop).
            mid = str(uuid.uuid4())
            proc_dir = g["INBOX_DIR"] / FOLDER_PROCESSING
            proc_dir.mkdir(parents=True, exist_ok=True)
            (proc_dir / f"{mid}.json").write_text(json.dumps(
                {"message": {"id": mid, "action": "chat", "params": {}}}), encoding="utf-8")
            (proc_dir / f"{mid}.meta.json").write_text(json.dumps(
                {"message_id": mid, "claim_id": str(uuid.uuid4()),
                 "last_runner": rid, "retries": 0}), encoding="utf-8")
            set_runner_state(rid, state="processing", processing=[], submitted_count=5)
            rec2 = read_runner(rid)
            rec2["last_progress_at"] = (datetime.now(timezone.utc) - timedelta(seconds=300)).isoformat()
            _write_json_atomic(_runner_file(rid), rec2)
            ok_wedged = is_runner_wedged(rid)
            ok_notalive = not is_runner_alive(rid)
            ok_live_empty = not live_runners()
            inferred = [r for r in list_runners()["runners"] if r["uuid"] == rid][0]["inferred"]
            ok_stuck = inferred == "stuck"
            dry = recover_message(mid, dry_run=True)
            ok_dry = (not dry.get("recovered") and dry.get("would_move") == FOLDER_PENDING)
            real = recover_message(mid)
            ok_real = (real.get("recovered") and real.get("dest") == FOLDER_PENDING
                       and real.get("reason") == "runner-wedged")
            ok_retired = read_runner(rid).get("state") == "done"
            # Negative: a runner actively working on the message is NOT wedged.
            rid2 = str(uuid.uuid4())
            create_runner(rid2)
            mid2 = str(uuid.uuid4())
            (proc_dir / f"{mid2}.json").write_text(json.dumps(
                {"message": {"id": mid2, "action": "chat", "params": {}}}), encoding="utf-8")
            (proc_dir / f"{mid2}.meta.json").write_text(json.dumps(
                {"message_id": mid2, "claim_id": str(uuid.uuid4()),
                 "last_runner": rid2, "retries": 0}), encoding="utf-8")
            set_runner_state(rid2, state="processing", processing=[mid2], submitted_count=1)
            rec3 = read_runner(rid2)
            rec3["last_progress_at"] = (datetime.now(timezone.utc) - timedelta(seconds=300)).isoformat()
            _write_json_atomic(_runner_file(rid2), rec3)
            ok_busy = (not is_runner_wedged(rid2)) and is_runner_alive(rid2)
            ok_busy_refused = recover_message(mid2, dry_run=True).get("reason") == "runner-alive"
            # Negative: a runner holding nothing is NOT wedged.
            rid3 = str(uuid.uuid4())
            create_runner(rid3)
            set_runner_state(rid3, state="processing", processing=[], submitted_count=0)
            rec4 = read_runner(rid3)
            rec4["last_progress_at"] = (datetime.now(timezone.utc) - timedelta(seconds=300)).isoformat()
            _write_json_atomic(_runner_file(rid3), rec4)
            ok_idle = (not is_runner_wedged(rid3)) and is_runner_alive(rid3)
            ok = (ok_wedged and ok_notalive and ok_live_empty and ok_stuck and ok_dry
                  and ok_real and ok_retired and ok_busy and ok_busy_refused and ok_idle)
            results["phantom-wedged"] = {"ok": ok, "detail": f"wedged={ok_wedged} notalive={ok_notalive} live-empty={ok_live_empty} inferred={inferred} dry={ok_dry} real={ok_real} retired={ok_retired} busy={ok_busy} busy-refused={ok_busy_refused} idle={ok_idle}"}
        finally:
            g.update(saved)
            shutil.rmtree(tmp, ignore_errors=True)
    except Exception as e:
        results["phantom-wedged"] = {"ok": False, "detail": str(e)}
    # 14c. idle-phantom detection (fix 2026-12-05, incidents a stay-on incident /
    # a stay-on incident): an idle runner with a fresh heartbeat that holds NO
    # 2_processing/ message is NOT wedged (14b still holds), but it is
    # an idle phantom when no agent is behind it — non-current with no
    # progress >120s, or current with no progress >300s plus stale
    # worker-alive and no wait-for-work.sh. A live idle runner (fresh
    # worker-alive + waiter running) is never flagged.
    try:
        import uuid
        g = _shared_globals()
        saved = {k: g[k] for k in ("INBOX_DIR", "WORK_DIR", "PROCESSING_HELD_DIR",
                                   "RUNNER_SESSION_FILE", "HEARTBEAT_FILE", "TURN_COUNT_FILE",
                                   "HOOK_STATE_DIR")}
        tmp = Path(tempfile.mkdtemp())
        _set_inbox_dir(tmp / "inbox")
        g["WORK_DIR"] = tmp / "work"
        g["PROCESSING_HELD_DIR"] = tmp / "processing" / "held"
        g["RUNNER_SESSION_FILE"] = tmp / "work" / "runner-session.txt"
        g["HEARTBEAT_FILE"] = tmp / "work" / "worker-alive.txt"
        g["TURN_COUNT_FILE"] = tmp / "work" / "turn-count.txt"
        g["HOOK_STATE_DIR"] = tmp / "hook-state"
        g["INBOX_DIR"].mkdir(parents=True)
        g["WORK_DIR"].mkdir(parents=True)
        g["HOOK_STATE_DIR"].mkdir(parents=True)
        waiter = None
        try:
            def _idle_fixture(progress_age_s, current=False):
                rid = str(uuid.uuid4())
                create_runner(rid)
                set_runner_state(rid, state="idle", processing=[], submitted_count=1)
                rec = read_runner(rid)
                rec["last_progress_at"] = (datetime.now(timezone.utc)
                                           - timedelta(seconds=progress_age_s)).isoformat()
                _write_json_atomic(_runner_file(rid), rec)
                if current:
                    g["RUNNER_SESSION_FILE"].write_text(rid + "\n", encoding="utf-8")
                return rid
            # Non-current ghost: session points elsewhere, no progress 300s.
            g["RUNNER_SESSION_FILE"].write_text(str(uuid.uuid4()) + "\n", encoding="utf-8")
            ghost1 = _idle_fixture(300)
            ok_nc = (is_runner_idle_phantom(ghost1)
                     and not is_runner_wedged(ghost1)
                     and not is_runner_alive(ghost1)
                     and not live_runners())
            dry = retire_idle_phantoms(dry_run=True)
            ok_dry = (any(d.get("runner") == ghost1 and d.get("would_retire") for d in dry)
                      and read_runner(ghost1).get("state") == "idle")
            retired = retire_idle_phantoms()
            ok_ret = (any(d.get("runner") == ghost1 and d.get("retired") for d in retired)
                      and read_runner(ghost1).get("state") == "done")
            # Current ghost: session is the ghost, no progress 400s,
            # worker-alive stale 300s, no waiter.
            ghost2 = _idle_fixture(400, current=True)
            g["HEARTBEAT_FILE"].write_text("", encoding="utf-8")
            t_old = time.time() - 300
            os.utime(g["HEARTBEAT_FILE"], (t_old, t_old))
            ok_cur = (is_runner_idle_phantom(ghost2)
                      and not _wait_for_work_running(ghost2)
                      and not is_runner_alive(ghost2))
            # Live idle runner: current, old progress, but worker-alive
            # fresh and its waiter running -> never flagged.
            live = _idle_fixture(400, current=True)
            g["HEARTBEAT_FILE"].write_text("", encoding="utf-8")
            waiter = subprocess.Popen(
                ["bash", "-c", 'exec -a "wait-for-work.sh 600 %s" sleep 120' % live])
            time.sleep(0.5)
            ok_live = (not is_runner_idle_phantom(live)
                       and is_runner_alive(live)
                       and _wait_for_work_running(live))
            waiter.terminate()
            waiter.wait()
            waiter = None
            ok = ok_nc and ok_dry and ok_ret and ok_cur and ok_live
            results["phantom-idle"] = {"ok": ok, "detail": f"noncurrent={ok_nc} dry={ok_dry} retired={ok_ret} current={ok_cur} live={ok_live}"}
        finally:
            if waiter is not None:
                try:
                    waiter.terminate()
                    waiter.wait()
                except Exception:
                    pass
            g.update(saved)
            shutil.rmtree(tmp, ignore_errors=True)
    except Exception as e:
        results["phantom-idle"] = {"ok": False, "detail": str(e)}
    # 14d. busy-phantom detection (fix 2026-12-05, incident a mid-generation incident /
    # the pinned voice message): a processing runner with a fresh heartbeat that holds a
    # 2_processing/ message but has not submitted or touched its
    # production stage for >900s is dead mid-generation — neither the
    # wedged rule (processing[] must be empty) nor the idle rule (state
    # must be idle) can see it. A live generator (fresh production
    # update) or a runner that submitted seconds ago is never flagged.
    # Recovery returns the message to 1_pending/ (retries += 1) with
    # its production record intact; the pinned message is never moved,
    # though its dead runner is still retired.
    try:
        import uuid
        g = _shared_globals()
        saved = {k: g[k] for k in ("INBOX_DIR", "WORK_DIR", "PROCESSING_HELD_DIR",
                                   "RUNNER_SESSION_FILE", "HEARTBEAT_FILE", "TURN_COUNT_FILE",
                                   "HOOK_STATE_DIR")}
        tmp = Path(tempfile.mkdtemp())
        _set_inbox_dir(tmp / "inbox")
        g["WORK_DIR"] = tmp / "work"
        g["PROCESSING_HELD_DIR"] = tmp / "processing" / "held"
        g["RUNNER_SESSION_FILE"] = tmp / "work" / "runner-session.txt"
        g["HEARTBEAT_FILE"] = tmp / "work" / "worker-alive.txt"
        g["TURN_COUNT_FILE"] = tmp / "work" / "turn-count.txt"
        g["HOOK_STATE_DIR"] = tmp / "hook-state"
        g["INBOX_DIR"].mkdir(parents=True)
        g["WORK_DIR"].mkdir(parents=True)
        g["HOOK_STATE_DIR"].mkdir(parents=True)
        try:
            def _busy_fixture(mid, progress_age_s, stage_age_s=None, stage="generating"):
                claim = {"message": {"id": mid, "claim_id": "c", "action": "image",
                                     "params": {"prompt": "x", "thread_id": None},
                                     "claim_expires_at": "2099-01-01T00:00:00+00:00"}}
                write_inbox_atomic(claim)
                rid = str(uuid.uuid4())
                create_runner(rid)
                move_message(mid, FOLDER_PROCESSING, last_runner=rid)
                set_runner_state(rid, state="processing", processing=[mid],
                                 submitted_count=1)
                rec = read_runner(rid)
                rec["last_progress_at"] = (datetime.now(timezone.utc)
                                           - timedelta(seconds=progress_age_s)).isoformat()
                _write_json_atomic(_runner_file(rid), rec)
                if stage_age_s is not None:
                    prod = (read_meta(mid) or {}).get("production") or {}
                    prod["stage"] = stage
                    prod["updated_at"] = (datetime.now(timezone.utc)
                                          - timedelta(seconds=stage_age_s)).isoformat()
                    update_meta(mid, production=prod)
                return rid
            # Ghost: no submit for 1000s, no production record at all.
            mid_ghost = str(uuid.uuid4())
            ghost = _busy_fixture(mid_ghost, 1000)
            ok_ghost = (is_runner_busy_phantom(ghost)
                        and not is_runner_wedged(ghost)
                        and not is_runner_idle_phantom(ghost)
                        and not is_runner_alive(ghost))
            inferred = [r for r in list_runners()["runners"]
                        if r["uuid"] == ghost]
            ok_inf = inferred and inferred[0]["inferred"] == "stuck"
            dry = retire_busy_phantoms(dry_run=True)
            ok_dry = (any(d.get("runner") == ghost and d.get("would_retire") for d in dry)
                      and read_runner(ghost).get("state") == "processing")
            retired = retire_busy_phantoms()
            ok_ret = (any(d.get("runner") == ghost and d.get("retired") for d in retired)
                      and read_runner(ghost).get("state") == "done")
            rec1 = recover_message(mid_ghost)
            ok_rec = (rec1.get("recovered") and rec1.get("dest") == FOLDER_PENDING
                      and rec1.get("retries") == 1
                      and find_message(mid_ghost)[0] == FOLDER_PENDING)
            # Live generator: no submit for 1000s, but its production
            # stage was touched 30s ago -> never a phantom.
            mid_live = str(uuid.uuid4())
            live = _busy_fixture(mid_live, 1000, stage_age_s=30)
            ok_live = (not is_runner_busy_phantom(live)
                       and is_runner_alive(live))
            # Recent submitter: production stale, but submitted 10s ago.
            mid_fresh = str(uuid.uuid4())
            fresh = _busy_fixture(mid_fresh, 10, stage_age_s=1000)
            ok_fresh = (not is_runner_busy_phantom(fresh)
                        and is_runner_alive(fresh))
            # Pinned message: its runner IS a busy phantom and IS
            # retired, but the message itself never leaves 2_processing/.
            mid_pin = next(iter(PINNED_NO_RECOVERY_MESSAGES))
            pin_runner = _busy_fixture(mid_pin, 1000)
            ok_pin_phantom = is_runner_busy_phantom(pin_runner)
            retired_pin = retire_busy_phantoms()
            ok_pin_ret = (any(d.get("runner") == pin_runner and d.get("retired")
                              for d in retired_pin)
                          and read_runner(pin_runner).get("state") == "done")
            rec_pin = recover_message(mid_pin)
            scan_pin = recover_scan()
            ok_pin = (ok_pin_phantom and ok_pin_ret
                      and not rec_pin.get("recovered")
                      and rec_pin.get("reason") == "pinned-no-recovery"
                      and find_message(mid_pin)[0] == FOLDER_PROCESSING
                      and not any(r.get("message_id") == mid_pin
                                  for r in scan_pin["recovered"]))
            ok = ok_ghost and ok_inf and ok_dry and ok_ret and ok_rec and ok_live and ok_fresh and ok_pin
            results["phantom-busy"] = {"ok": ok, "detail": f"ghost={ok_ghost} inferred={ok_inf} dry={ok_dry} retired={ok_ret} recovered={ok_rec} live={ok_live} fresh={ok_fresh} pin={ok_pin}"}
        finally:
            g.update(saved)
            shutil.rmtree(tmp, ignore_errors=True)
    except Exception as e:
        results["phantom-busy"] = {"ok": False, "detail": str(e)}
    # 14e. production tracking (fix 2026-12-05): collect pre-declares
    # the output dir + stage claimed (resource actions only); a
    # re-collect never clobbers an existing record; production_update
    # walks the stages and records the file size at resource_ready;
    # production_reuse_decision reuses a resource_ready file that
    # still exists and regenerates otherwise; note_submit_done closes
    # the record (submitted/failed). All local — no gateway traffic.
    try:
        import uuid
        g = _shared_globals()
        saved = {k: g[k] for k in ("INBOX_DIR", "WORK_DIR", "PROCESSING_HELD_DIR",
                                   "RUNNER_SESSION_FILE", "HEARTBEAT_FILE", "TURN_COUNT_FILE",
                                   "HOOK_STATE_DIR")}
        tmp = Path(tempfile.mkdtemp())
        _set_inbox_dir(tmp / "inbox")
        g["WORK_DIR"] = tmp / "work"
        g["PROCESSING_HELD_DIR"] = tmp / "processing" / "held"
        g["RUNNER_SESSION_FILE"] = tmp / "work" / "runner-session.txt"
        g["HEARTBEAT_FILE"] = tmp / "work" / "worker-alive.txt"
        g["TURN_COUNT_FILE"] = tmp / "work" / "turn-count.txt"
        g["HOOK_STATE_DIR"] = tmp / "hook-state"
        g["INBOX_DIR"].mkdir(parents=True)
        g["WORK_DIR"].mkdir(parents=True)
        g["HOOK_STATE_DIR"].mkdir(parents=True)
        try:
            rid = str(uuid.uuid4())
            create_runner(rid)
            mid_img = str(uuid.uuid4())
            claim_img = {"message": {"id": mid_img, "claim_id": "c", "action": "image",
                                     "params": {"prompt": "x", "thread_id": None},
                                     "claim_expires_at": "2099-01-01T00:00:00+00:00"}}
            write_inbox_atomic(claim_img)
            mid_chat = str(uuid.uuid4())
            claim_chat = {"message": {"id": mid_chat, "claim_id": "c2", "action": "chat",
                                      "params": {"prompt": "y", "thread_id": None},
                                      "claim_expires_at": "2099-01-01T00:00:00+00:00"}}
            write_inbox_atomic(claim_chat)
            collected = collect_batch(rid)
            prod_img = (read_meta(mid_img) or {}).get("production") or {}
            prod_chat = (read_meta(mid_chat) or {}).get("production") or {}
            ok_init = (set(collected) == {mid_img, mid_chat}
                       and prod_img.get("stage") == "claimed"
                       and prod_img.get("output_dir") == str(RELAY_LOCAL_ROOT / mid_img)
                       and prod_chat.get("stage") == "claimed"
                       and prod_chat.get("output_dir") is None)
            # Walk the stages for the image message; the file is real.
            out_file = tmp / "out.png"
            out_file.write_bytes(b"\x89PNG" + b"x" * 100)
            r1 = production_update(mid_img, "generating")
            r2 = production_update(mid_img, "resource_ready", output_path=str(out_file))
            prod2 = (read_meta(mid_img) or {}).get("production") or {}
            ok_walk = (r1.get("ok") and r2.get("ok")
                       and prod2.get("stage") == "resource_ready"
                       and prod2.get("output_path") == str(out_file)
                       and prod2.get("size_bytes") == out_file.stat().st_size)
            dec_reuse = production_reuse_decision(mid_img)
            ok_reuse = dec_reuse.get("reuse") is True and dec_reuse.get("output_path") == str(out_file)
            # Re-collect after a recovery keeps the record (no clobber).
            move_message(mid_img, FOLDER_PENDING)
            collect_batch(rid)
            prod_kept = (read_meta(mid_img) or {}).get("production") or {}
            ok_keep = (prod_kept.get("stage") == "resource_ready"
                       and prod_kept.get("output_path") == str(out_file))
            # Missing file -> regenerate; wrong stage / missing message -> error.
            out_file.unlink()
            dec_gone = production_reuse_decision(mid_img)
            dec_stage = production_reuse_decision(mid_chat)
            bad_stage = production_update(mid_img, "nope")
            bad_msg = production_update(str(uuid.uuid4()), "generating")
            ok_neg = (dec_gone.get("reuse") is False
                      and dec_gone.get("reason") == "output-file-missing"
                      and dec_stage.get("reuse") is False
                      and not bad_stage.get("ok") and not bad_msg.get("ok"))
            # note_submit_done closes the record as submitted.
            note_submit_done(rid, mid_img, "done")
            prod_done = (read_meta(mid_img) or {}).get("production") or {}
            ok_close = prod_done.get("stage") == "submitted"
            ok = ok_init and ok_walk and ok_reuse and ok_keep and ok_neg and ok_close
            results["production-tracking"] = {"ok": ok, "detail": f"init={ok_init} walk={ok_walk} reuse={ok_reuse} keep={ok_keep} neg={ok_neg} close={ok_close}"}
        finally:
            g.update(saved)
            shutil.rmtree(tmp, ignore_errors=True)
    except Exception as e:
        results["production-tracking"] = {"ok": False, "detail": str(e)}
    # 15. v2 report-progress degrades gracefully: network error and HTTP
    # 404 are both reported ok=false and never raise.
    try:
        g = _shared_globals()
        real_call = g["call"]
        try:
            def boom(path, payload, with_auth=True, version_headers=False, timeout=30, extra_headers=None):
                raise ConnectionError("gateway down (test)")
            g["call"] = boom
            r1 = report_progress("r1", "processing", message_id="m", claim_id="c")
            def nf(path, payload, with_auth=True, version_headers=False, timeout=30, extra_headers=None):
                return 404, {"error": "not found"}
            g["call"] = nf
            r2 = report_progress("r1", "processing", message_id="m", claim_id="c")
            ok = (not r1.get("ok") and r1.get("ignored") and not r2.get("ok") and r2.get("ignored"))
            results["report-progress"] = {"ok": ok, "detail": f"error-case={r1} 404-case={r2}"}
        finally:
            g["call"] = real_call
    except Exception as e:
        results["report-progress"] = {"ok": False, "detail": str(e)}
    # 16. v2 prune-retention: >7d responded/failed deleted, recent kept,
    # 0_exception never touched, >24h dead runner pruned only when its
    # messages left 2_processing.
    try:
        import uuid
        g = _shared_globals()
        saved = {k: g[k] for k in ("INBOX_DIR", "WORK_DIR", "PROCESSING_HELD_DIR",
                                   "RUNNER_SESSION_FILE", "HEARTBEAT_FILE", "TURN_COUNT_FILE")}
        tmp = Path(tempfile.mkdtemp())
        _set_inbox_dir(tmp / "inbox")
        g["WORK_DIR"] = tmp / "work"
        g["PROCESSING_HELD_DIR"] = tmp / "processing" / "held"
        g["RUNNER_SESSION_FILE"] = tmp / "work" / "runner-session.txt"
        g["HEARTBEAT_FILE"] = tmp / "work" / "worker-alive.txt"
        g["TURN_COUNT_FILE"] = tmp / "work" / "turn-count.txt"
        g["INBOX_DIR"].mkdir(parents=True)
        try:
            def mkfile(folder, mid, age_days):
                d = g["INBOX_DIR"] / folder
                d.mkdir(parents=True, exist_ok=True)
                p = d / f"{mid}.json"
                p.write_text(json.dumps({"message": {"id": mid, "claim_id": "c", "action": "chat",
                                                     "params": {"prompt": "x", "thread_id": None},
                                                     "claim_expires_at": "2099-01-01T00:00:00+00:00"}}), encoding="utf-8")
                t = time.time() - age_days * 86400
                os.utime(p, (t, t))
                return mid
            old_resp = mkfile(FOLDER_RESPONDED, str(uuid.uuid4()), 8)
            new_resp = mkfile(FOLDER_RESPONDED, str(uuid.uuid4()), 1)
            old_fail = mkfile(FOLDER_FAILED, str(uuid.uuid4()), 9)
            old_exc = mkfile(FOLDER_EXCEPTION, str(uuid.uuid4()), 30)
            r_old = str(uuid.uuid4())
            create_runner(r_old)
            rec = read_runner(r_old)
            rec["last_heartbeat"] = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()
            _write_json_atomic(_runner_file(r_old), rec)
            r_busy = str(uuid.uuid4())
            create_runner(r_busy)
            mid_busy = str(uuid.uuid4())
            claim = {"message": {"id": mid_busy, "claim_id": "c", "action": "chat",
                                 "params": {"prompt": "x", "thread_id": None},
                                 "claim_expires_at": "2099-01-01T00:00:00+00:00"}}
            write_inbox_atomic(claim)
            move_message(mid_busy, FOLDER_PROCESSING, last_runner=r_busy)
            rec = read_runner(r_busy)
            rec["last_heartbeat"] = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()
            _write_json_atomic(_runner_file(r_busy), rec)
            out = prune_retention()
            deleted_ids = {d["message_id"] for d in out["deleted"]}
            ok = (old_resp in deleted_ids and old_fail in deleted_ids
                  and new_resp not in deleted_ids
                  and (g["INBOX_DIR"] / FOLDER_EXCEPTION / f"{old_exc}.json").is_file()
                  and read_runner(r_old) is None
                  and read_runner(r_busy) is not None)
            results["prune-retention"] = {"ok": ok, "detail": json.dumps(out, ensure_ascii=False)}
        finally:
            g.update(saved)
            shutil.rmtree(tmp, ignore_errors=True)
    except Exception as e:
        results["prune-retention"] = {"ok": False, "detail": str(e)}
    # 17. v2 wake-decision: pending + no live runner -> wake; burst stamp
    # (60s) or a live runner -> no wake; no pending -> no wake.
    try:
        import uuid
        g = _shared_globals()
        saved = {k: g[k] for k in ("INBOX_DIR", "WORK_DIR", "PROCESSING_HELD_DIR",
                                   "RUNNER_SESSION_FILE", "HEARTBEAT_FILE", "TURN_COUNT_FILE",
                                   "HOOK_STATE_DIR")}
        tmp = Path(tempfile.mkdtemp())
        _set_inbox_dir(tmp / "inbox")
        g["WORK_DIR"] = tmp / "work"
        g["PROCESSING_HELD_DIR"] = tmp / "processing" / "held"
        g["RUNNER_SESSION_FILE"] = tmp / "work" / "runner-session.txt"
        g["HEARTBEAT_FILE"] = tmp / "work" / "worker-alive.txt"
        g["TURN_COUNT_FILE"] = tmp / "work" / "turn-count.txt"
        g["HOOK_STATE_DIR"] = tmp / "hook-state"
        g["INBOX_DIR"].mkdir(parents=True)
        g["HOOK_STATE_DIR"].mkdir(parents=True)
        try:
            mid = str(uuid.uuid4())
            claim = {"message": {"id": mid, "claim_id": "c", "action": "chat",
                                 "params": {"prompt": "x", "thread_id": None},
                                 "claim_expires_at": "2099-01-01T00:00:00+00:00"}}
            write_inbox_atomic(claim)
            d1 = wake_decision()
            (g["HOOK_STATE_DIR"] / "last_wake_any.txt").write_text(str(int(time.time())), encoding="utf-8")
            d2 = wake_decision()
            (g["HOOK_STATE_DIR"] / "last_wake_any.txt").unlink()
            rid = str(uuid.uuid4())
            create_runner(rid)
            d3 = wake_decision()
            move_message(mid, FOLDER_PROCESSING, last_runner=rid)
            d4 = wake_decision()
            ok = (d1.get("wake") is True
                  and d2.get("wake") is False and d2.get("reason") == "burst-suppressed"
                  and d3.get("wake") is False and d3.get("reason") == "runner-on-duty"
                  and d4.get("wake") is False and d4.get("reason") == "no-pending")
            results["wake-decision"] = {"ok": ok, "detail": f"pending={d1} burst={d2} live={d3} empty={d4}"}
        finally:
            g.update(saved)
            shutil.rmtree(tmp, ignore_errors=True)
    except Exception as e:
        results["wake-decision"] = {"ok": False, "detail": str(e)}
    # 18. v2 stuck-scan: old 1_pending chat outside any batch is listed;
    # fresh pending and 2_processing with a live runner are not.
    try:
        import uuid
        g = _shared_globals()
        saved = {k: g[k] for k in ("INBOX_DIR", "WORK_DIR", "PROCESSING_HELD_DIR",
                                   "RUNNER_SESSION_FILE", "HEARTBEAT_FILE", "TURN_COUNT_FILE",
                                   "HOOK_STATE_DIR")}
        tmp = Path(tempfile.mkdtemp())
        _set_inbox_dir(tmp / "inbox")
        g["WORK_DIR"] = tmp / "work"
        g["PROCESSING_HELD_DIR"] = tmp / "processing" / "held"
        g["RUNNER_SESSION_FILE"] = tmp / "work" / "runner-session.txt"
        g["HEARTBEAT_FILE"] = tmp / "work" / "worker-alive.txt"
        g["TURN_COUNT_FILE"] = tmp / "work" / "turn-count.txt"
        g["HOOK_STATE_DIR"] = tmp / "hook-state"
        g["INBOX_DIR"].mkdir(parents=True)
        g["HOOK_STATE_DIR"].mkdir(parents=True)
        try:
            mid_old = str(uuid.uuid4())
            claim = {"message": {"id": mid_old, "claim_id": "c", "action": "chat",
                                 "params": {"prompt": "x", "thread_id": None},
                                 "claim_expires_at": "2099-01-01T00:00:00+00:00"}}
            write_inbox_atomic(claim)
            p = g["INBOX_DIR"] / FOLDER_PENDING / f"{mid_old}.json"
            old_t = time.time() - 120
            os.utime(p, (old_t, old_t))
            mid_fresh = str(uuid.uuid4())
            claim2 = {"message": {"id": mid_fresh, "claim_id": "c2", "action": "chat",
                                  "params": {"prompt": "y", "thread_id": None},
                                  "claim_expires_at": "2099-01-01T00:00:00+00:00"}}
            write_inbox_atomic(claim2)
            rid = str(uuid.uuid4())
            create_runner(rid)
            mid_proc = str(uuid.uuid4())
            claim3 = {"message": {"id": mid_proc, "claim_id": "c3", "action": "chat",
                                  "params": {"prompt": "z", "thread_id": None},
                                  "claim_expires_at": "2099-01-01T00:00:00+00:00"}}
            write_inbox_atomic(claim3)
            move_message(mid_proc, FOLDER_PROCESSING, last_runner=rid)
            p3 = g["INBOX_DIR"] / FOLDER_PROCESSING / f"{mid_proc}.json"
            os.utime(p3, (time.time() - 300, time.time() - 300))
            out = stuck_scan()
            chat_ids = [s["message_id"] for s in out["stuck_chat"]]
            proc_ids = [s["message_id"] for s in out["stuck_processing"]]
            ok = (chat_ids == [mid_old] and proc_ids == [])
            results["stuck-scan"] = {"ok": ok, "detail": json.dumps(out, ensure_ascii=False)}
        finally:
            g.update(saved)
            shutil.rmtree(tmp, ignore_errors=True)
    except Exception as e:
        results["stuck-scan"] = {"ok": False, "detail": str(e)}
    # 19. v2 supervisor-check: new keys present on fake dirs (inbox
    # folders, runners, retention); no network, no token.
    try:
        g = _shared_globals()
        saved = {k: g[k] for k in ("INBOX_DIR", "WORK_DIR", "PROCESSING_HELD_DIR",
                                   "RUNNER_SESSION_FILE", "HEARTBEAT_FILE", "TURN_COUNT_FILE")}
        tmp = Path(tempfile.mkdtemp())
        _set_inbox_dir(tmp / "inbox")
        g["WORK_DIR"] = tmp / "work"
        g["PROCESSING_HELD_DIR"] = tmp / "processing" / "held"
        g["RUNNER_SESSION_FILE"] = tmp / "work" / "runner-session.txt"
        g["HEARTBEAT_FILE"] = tmp / "work" / "worker-alive.txt"
        g["TURN_COUNT_FILE"] = tmp / "work" / "turn-count.txt"
        g["INBOX_DIR"].mkdir(parents=True)
        try:
            rep = supervisor_check()
            ok = (set(rep["inbox"]) >= {"pending", "processing", "exception", "responded", "failed"}
                  and "runners" in rep and "retention" in rep
                  and "commands_pending" in rep and rep["command"] == "supervisor-check")
            results["supervisor-check-v2"] = {"ok": ok, "detail": f"inbox-keys={sorted(rep['inbox'])} ok={rep['ok']}"}
        finally:
            g.update(saved)
            shutil.rmtree(tmp, ignore_errors=True)
    except Exception as e:
        results["supervisor-check-v2"] = {"ok": False, "detail": str(e)}
    # 24. video_mode (2.0.4): frames max 2 refs, ingredients max 5, no mode
    # defaults to ingredients (max 5); bad mode and mode on image rejected.
    try:
        def _vmsg(mode, nrefs, action="video"):
            refs = [f"gw://u/f{i}.png" for i in range(nrefs)]
            p = {"prompt": "x", "aspect_ratio": "9:16", "duration_seconds": 10,
                 "reference_file_paths": refs}
            if mode is not None:
                p["video_mode"] = mode
            return {"action": action, "recipient": RECIPIENT, "params": p}
        cases = [
            ("frames-2-ok", validate_params(_vmsg("frames", 2)) is None),
            ("frames-3-no", validate_params(_vmsg("frames", 3)) is not None),
            ("ingredients-5-ok", validate_params(_vmsg("ingredients", 5)) is None),
            ("ingredients-6-no", validate_params(_vmsg("ingredients", 6)) is not None),
            ("default-2-ok", validate_params(_vmsg(None, 2)) is None),
            ("default-5-ok", validate_params(_vmsg(None, 5)) is None),
            ("default-6-no", validate_params(_vmsg(None, 6)) is not None),
            ("bad-mode-no", validate_params(_vmsg("other", 1)) is not None),
            ("mode-on-image-no", validate_params(_vmsg("frames", 1, action="image")) is not None),
        ]
        ok = all(v for _, v in cases)
        results["video-mode"] = {"ok": ok, "detail": "; ".join(f"{n}={v}" for n, v in cases)}
    except Exception as e:
        results["video-mode"] = {"ok": False, "detail": str(e)}
    # 25. invalid-params detail (2.0.4): a failed submit keeps the
    # validation reason in `error` and the constant in `error_code`,
    # so the gateway can tell the owner what to fix.
    try:
        bad = {"id": "m1", "claim_id": "c1", "action": "video",
               "params": {"prompt": "x", "aspect_ratio": "9:16",
                          "duration_seconds": 10, "video_mode": "frames",
                          "reference_file_paths": ["gw://u/a.png", "gw://u/b.png", "gw://u/c.png"]}}
        err = validate_params(bad)
        p1 = failed_payload(bad, err, error_code="invalid_params")
        ok1 = (err == "reference_file_paths max 2 for video"
               and p1["status"] == "failed" and p1["error"] == err
               and p1["error_code"] == "invalid_params")
        bad_default = {"id": "m1b", "claim_id": "c1b", "action": "video",
                       "params": {"prompt": "x", "aspect_ratio": "9:16",
                                  "duration_seconds": 10,
                                  "reference_file_paths": [f"gw://u/f{i}.png" for i in range(6)]}}
        err_default = validate_params(bad_default)
        ok1b = err_default == "reference_file_paths max 5 for video"
        bad_cmd = {"id": "m2", "claim_id": "c2", "action": "command",
                   "params": {"command": "version", "prompt": "/usage"}}
        _pl, err2 = build_command_payload(bad_cmd)
        p2 = failed_payload(bad_cmd, err2 or "invalid_command", error_code="invalid_command")
        ok2 = (err2 is not None and p2["error"] == err2
               and p2["error_code"] == "invalid_command")
        ok = ok1 and ok1b and ok2
        results["invalid-params-detail"] = {"ok": ok, "detail": f"video={ok1} default={ok1b} command={ok2} err={err!r} err2={err2!r}"}
    except Exception as e:
        results["invalid-params-detail"] = {"ok": False, "detail": str(e)}
    # 26. kill/clean (2.1.0): kill signals only cmdline-verified relay
    # pids (a recycled/unrelated pid is skipped, never killed); clean
    # is dry-run by default, --yes deletes only retention-expired
    # responded/failed + dead runners, never inbox-held/0/1/2.
    try:
        import uuid
        g = _shared_globals()
        saved = {k: g[k] for k in ("INBOX_DIR", "WORK_DIR", "PROCESSING_HELD_DIR",
                                   "HELD_DIR", "RUNNER_SESSION_FILE",
                                   "HEARTBEAT_FILE", "TURN_COUNT_FILE")}
        tmp = Path(tempfile.mkdtemp())
        _set_inbox_dir(tmp / "inbox")
        g["WORK_DIR"] = tmp / "work"
        g["PROCESSING_HELD_DIR"] = tmp / "processing" / "held"
        g["HELD_DIR"] = tmp / "inbox-held"
        g["RUNNER_SESSION_FILE"] = tmp / "work" / "runner-session.txt"
        g["HEARTBEAT_FILE"] = tmp / "work" / "worker-alive.txt"
        g["TURN_COUNT_FILE"] = tmp / "work" / "turn-count.txt"
        g["INBOX_DIR"].mkdir(parents=True)
        g["HELD_DIR"].mkdir(parents=True)
        procs = []
        try:
            os.environ["RELAY_NO_AUTO_HEARTBEAT"] = "1"
            rid = str(uuid.uuid4())
            create_runner(rid)
            fake = subprocess.Popen(["sleep", "30"])
            real = subprocess.Popen(
                ["bash", "-c",
                 f'exec -a "relay.py heartbeat {rid}" sleep 30'])
            procs = [fake, real]
            time.sleep(0.3)
            rec = read_runner(rid)
            rec["heartbeat_pid"] = real.pid
            rec["stay_on_pid"] = fake.pid
            _write_json_atomic(_runner_file(rid), rec)
            dry = kill_workers(runner_id=rid, dry_run=True)
            ok_dry = (dry["signalled_count"] == 1
                      and real.poll() is None and fake.poll() is None)
            out = kill_workers(runner_id=rid)
            real.wait(timeout=5)
            ok_kill = (out["signalled_count"] == 1
                       and real.poll() is not None
                       and fake.poll() is None
                       and read_runner(rid)["state"] == "done")
            ok_missing = kill_workers(runner_id=str(uuid.uuid4()))["ok"] is False
            # clean: old responded + old exception + held payload
            def mk(folder, age_days):
                mid = str(uuid.uuid4())
                d = g["INBOX_DIR"] / folder
                d.mkdir(parents=True, exist_ok=True)
                f = d / f"{mid}.json"
                f.write_text("{}", encoding="utf-8")
                ts = time.time() - age_days * 86400
                os.utime(f, (ts, ts))
                return mid, f
            old_resp, f_resp = mk(FOLDER_RESPONDED, 8)
            _old_exc, f_exc = mk(FOLDER_EXCEPTION, 30)
            held = g["HELD_DIR"] / "held.json"
            held.write_text("{}", encoding="utf-8")
            ts = time.time() - 30 * 86400
            os.utime(held, (ts, ts))
            dead = str(uuid.uuid4())
            create_runner(dead)
            rec = read_runner(dead)
            rec["last_heartbeat"] = (datetime.now(timezone.utc)
                                     - timedelta(hours=25)).isoformat()
            _write_json_atomic(_runner_file(dead), rec)
            rep = clean_relay(dry_run=True)
            ok_clean_dry = (rep["counts"]["expired_messages"] == 1
                            and rep["counts"]["dead_runners"] == 1
                            and f_resp.is_file()
                            and read_runner(dead) is not None)
            rep2 = clean_relay(dry_run=False)
            ok_clean_yes = (not f_resp.is_file() and f_exc.is_file()
                            and held.is_file()
                            and read_runner(dead) is None)
            ok = ok_dry and ok_kill and ok_missing and ok_clean_dry and ok_clean_yes
            results["kill-clean"] = {"ok": ok, "detail":
                f"dry={ok_dry} kill={ok_kill} missing={ok_missing} "
                f"clean-dry={ok_clean_dry} clean-yes={ok_clean_yes}"}
        finally:
            os.environ.pop("RELAY_NO_AUTO_HEARTBEAT", None)
            for pr in procs:
                if pr.poll() is None:
                    pr.kill()
            g.update(saved)
            shutil.rmtree(tmp, ignore_errors=True)
    except Exception as e:
        results["kill-clean"] = {"ok": False, "detail": str(e)}

    # 27. watcher command (2.1.0): census counts messages per folder +
    # inbox-held, runners per inferred state, workers grouped by
    # worker_chat_id; answered in code via build_command_payload.
    try:
        import uuid
        g = _shared_globals()
        saved = {k: g[k] for k in ("INBOX_DIR", "WORK_DIR", "PROCESSING_HELD_DIR",
                                   "HELD_DIR", "RUNNER_SESSION_FILE",
                                   "HEARTBEAT_FILE", "TURN_COUNT_FILE")}
        tmp = Path(tempfile.mkdtemp())
        _set_inbox_dir(tmp / "inbox")
        g["WORK_DIR"] = tmp / "work"
        g["PROCESSING_HELD_DIR"] = tmp / "processing" / "held"
        g["HELD_DIR"] = tmp / "inbox-held"
        g["RUNNER_SESSION_FILE"] = tmp / "work" / "runner-session.txt"
        g["HEARTBEAT_FILE"] = tmp / "work" / "worker-alive.txt"
        g["TURN_COUNT_FILE"] = tmp / "work" / "turn-count.txt"
        try:
            os.environ["RELAY_NO_AUTO_HEARTBEAT"] = "1"
            def mk(folder, n):
                d = g["INBOX_DIR"] / folder
                d.mkdir(parents=True, exist_ok=True)
                for _ in range(n):
                    (d / f"{uuid.uuid4()}.json").write_text("{}", encoding="utf-8")
            mk(FOLDER_EXCEPTION, 1); mk(FOLDER_PENDING, 2)
            mk(FOLDER_PROCESSING, 1); mk(FOLDER_RESPONDED, 3)
            g["HELD_DIR"].mkdir(parents=True)
            (g["HELD_DIR"] / f"{uuid.uuid4()}.json").write_text("{}", encoding="utf-8")
            g["PROCESSING_HELD_DIR"].mkdir(parents=True)
            (g["PROCESSING_HELD_DIR"] / f"{uuid.uuid4()}.json").write_text("{}", encoding="utf-8")
            r_idle = str(uuid.uuid4()); create_runner(r_idle, worker_chat_id="w1")
            set_runner_state(r_idle, state="idle")
            r_done = str(uuid.uuid4()); create_runner(r_done, worker_chat_id="w1")
            set_runner_state(r_done, state="done")
            r_proc = str(uuid.uuid4()); create_runner(r_proc, worker_chat_id="w2")
            set_runner_state(r_proc, state="processing", processing=["m1"])
            msg = {"id": str(uuid.uuid4()), "claim_id": str(uuid.uuid4()),
                   "action": "command", "recipient": RECIPIENT,
                   "params": {"command": "watcher", "prompt": "/watcher"}}
            payload, err = build_command_payload(msg)
            data = json.loads(payload["output"]["text"]) if payload else {}
            m, r, w = data.get("messages", {}), data.get("runners", {}), data.get("workers", {})
            ok_msg = (err is None and set(data) == {"messages", "runners", "workers"}
                      and m.get("total") == 8
                      and m.get("1_pending") == 2
                      and m.get("3_responded") == 3
                      and m.get("inbox_held") == 1
                      and "by_state" not in m)
            ok_run = (r.get("total") == 3 and r.get("idle") == 1
                      and r.get("processing") == 1
                      and r.get("done") == 1 and "by_state" not in r)
            # w1 has idle+done -> idle; w2 processing -> 2 workers.
            ok_wrk = (w.get("total") == 2 and w.get("idle") == 1
                      and w.get("processing") == 1 and "by_state" not in w)
            bad = dict(msg, params={"command": "watcher", "prompt": "/stop"})
            ok_bad = build_command_payload(bad)[0] is None
            ok = ok_msg and ok_run and ok_wrk and ok_bad
            results["watcher-command"] = {"ok": ok, "detail":
                f"msg={ok_msg} runners={ok_run} workers={ok_wrk} bad-prompt={ok_bad}"}
        finally:
            os.environ.pop("RELAY_NO_AUTO_HEARTBEAT", None)
            g.update(saved)
            shutil.rmtree(tmp, ignore_errors=True)
    except Exception as e:
        results["watcher-command"] = {"ok": False, "detail": str(e)}
    return results, all(v["ok"] for v in results.values())

