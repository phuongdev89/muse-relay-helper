"""Relay lib: cli. Split out of relay.py in 2.1.0-dev.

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
from relay_lib.runner import *  # noqa: F401,F403
from relay_lib.http import *  # noqa: F401,F403
from relay_lib.supervisor import *  # noqa: F401,F403
from relay_lib.commands import *  # noqa: F401,F403
from relay_lib.ws import *  # noqa: F401,F403
from relay_lib.selftest import *  # noqa: F401,F403
from relay_lib.inbox import *  # noqa: F401,F403
__all__ = ['main']

def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("claim")
    sub.add_parser("claim-noauth")
    cs = sub.add_parser("claim-save")
    cs.add_argument("--wait-seconds", type=int, default=0)
    sub.add_parser("claim-long-poll")
    ws = sub.add_parser("ws-listen")
    ws.add_argument("--duration-seconds", type=int, default=0)
    ws.add_argument("--no-auth", action="store_true")
    sub.add_parser("ws-test-noauth")
    sub.add_parser("claim-patch")
    sp = sub.add_parser("submit-patch-result")
    sp.add_argument("--patch-id", required=True)
    sp.add_argument("--claim-id", required=True)
    sp.add_argument("--status", choices=["applied", "failed"], required=True)
    sp.add_argument("--result", default="")
    sp.add_argument("--error", default=None)
    vp = sub.add_parser("verify-patch")
    vp.add_argument("--envelope", required=True)
    vp.add_argument("--public-key-b64", default=None)
    ap = sub.add_parser("apply-patch")
    ap.add_argument("--envelope", required=True)
    ap.add_argument("--public-key-b64", default=None)
    ap.add_argument("--claim-id", default=None)
    rs = sub.add_parser("resume-patch")
    rs.add_argument("--journal", required=True)
    sub.add_parser("version")
    sub.add_parser("usage")
    sub.add_parser("drain-order")
    sub.add_parser("supervisor-check")
    sub.add_parser("self-test")
    fs = sub.add_parser("fail-safety")
    fs.add_argument("--meta-file", required=True)
    fs.add_argument("--dry-run", action="store_true")
    fs.add_argument("--runner-id", default=None)
    hc = sub.add_parser("handle-command")
    hc.add_argument("--inbox-file", required=True)
    hc.add_argument("--dry-run", action="store_true")
    hc.add_argument("--runner-id", default=None)
    cl = sub.add_parser("collect")
    cl.add_argument("--runner-id", required=True)
    rc = sub.add_parser("recover")
    rc.add_argument("--message-id", required=True)
    rc.add_argument("--dry-run", action="store_true")
    rs2 = sub.add_parser("recover-scan")
    rs2.add_argument("--dry-run", action="store_true")
    rip = sub.add_parser("retire-idle-phantoms")
    rip.add_argument("--dry-run", action="store_true")
    rbp = sub.add_parser("retire-busy-phantoms")
    rbp.add_argument("--dry-run", action="store_true")
    pu = sub.add_parser("production-update")
    pu.add_argument("--message-id", required=True)
    pu.add_argument("--stage", required=True, choices=list(PRODUCTION_STAGES))
    pu.add_argument("--output-path", default=None)
    pu.add_argument("--output-dir", default=None)
    wo = sub.add_parser("wait-output")
    wo.add_argument("--message-id", required=True)
    wo.add_argument("--output-dir", default=None)
    wo.add_argument("--timeout-seconds", type=int, default=900)
    wo.add_argument("--poll-seconds", type=int, default=15)
    wo.add_argument("--stable-seconds", type=int, default=None)
    rst = sub.add_parser("runner-status")
    rst.add_argument("--action", choices=["create", "set", "heartbeat", "list", "delete", "alive"], required=True)
    rst.add_argument("--runner-id", default=None)
    rst.add_argument("--worker-chat-id", default=None)
    rst.add_argument("--state", default=None)
    rst.add_argument("--processing", default=None)
    rst.add_argument("--submitted-count", type=int, default=None)
    rst.add_argument("--stay-on-pid", type=int, default=None)
    hb = sub.add_parser("heartbeat")
    hb.add_argument("--runner-id", required=True)
    rp = sub.add_parser("report-progress")
    rp.add_argument("--runner-id", default=None)
    rp.add_argument("--stage", required=True)
    rp.add_argument("--message-id", default=None)
    rp.add_argument("--claim-id", default=None)
    rp.add_argument("--note", default=None)
    rp.add_argument("--processing", default=None)
    sub.add_parser("prune-retention")
    kl = sub.add_parser("kill")
    kl.add_argument("--runner-id", default=None)
    kl.add_argument("--dry-run", action="store_true")
    kl.add_argument("--force", action="store_true")
    cn = sub.add_parser("clean")
    cn.add_argument("--yes", action="store_true")
    lc = sub.add_parser("locate")
    lc.add_argument("--message-id", required=True)
    sub.add_parser("wake-decision")
    sub.add_parser("stuck-scan")
    sub.add_parser("watcher-tick")
    sub.add_parser("watcher")
    uf = sub.add_parser("upload-file")
    uf.add_argument("--file", required=True)
    uf.add_argument("--message-id", required=True)
    uf.add_argument("--claim-id", required=True)
    uf.add_argument("--filename", default=None)
    uf.add_argument("--mime-type", default=None)
    uf.add_argument("--thread-id", default=None)
    sub.add_parser("upload-test-missing-ids")
    df = sub.add_parser("download-file")
    df.add_argument("--file-id", default=None)
    df.add_argument("--signed-url", default=None)
    df.add_argument("--out", default=None)
    df.add_argument("--sha256", default=None)
    s = sub.add_parser("submit-result")
    s.add_argument("--payload-file", default=None)
    s.add_argument("--message-id", default=None)
    s.add_argument("--claim-id", default=None)
    s.add_argument("--status", choices=["done", "failed"], default=None)
    s.add_argument("--text", default=None)
    s.add_argument("--notes", default=None)
    s.add_argument("--notes-file", default=None)
    s.add_argument("--file-path", action="append", default=[])
    s.add_argument("--error", default=None)
    s.add_argument("--error-code", default=None)
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--runner-id", default=None)
    s.add_argument("--worker-chat-id", default=None)
    a = p.parse_args()

    if a.cmd == "claim":
        status, body = do_claim()
        print(json.dumps(body, ensure_ascii=False))
        return 0 if status == 200 else 1
    if a.cmd == "claim-noauth":
        status, body = call("/claim_message", {}, with_auth=False, version_headers=True)
        print(json.dumps({"http_status": status, "body": body}, ensure_ascii=False))
        return 0 if status == 401 else 1
    if a.cmd in ("claim-save", "claim-long-poll"):
        wait = 20 if a.cmd == "claim-long-poll" else a.wait_seconds
        status, body = do_claim(wait_seconds=wait, save=True)
        print(json.dumps(body, ensure_ascii=False))
        return 0 if status == 200 else 1
    if a.cmd == "ws-listen":
        return ws_listen(duration_seconds=a.duration_seconds, with_auth=not a.no_auth)
    if a.cmd == "ws-test-noauth":
        try:
            sock, status = _ws_handshake(with_auth=False)
        except Exception as e:
            print(json.dumps({"http_status": 0, "error": str(e)}, ensure_ascii=False))
            return 1
        if sock:
            sock.close()
        print(json.dumps({"http_status": status}, ensure_ascii=False))
        return 0 if status == 401 else 1
    if a.cmd == "claim-patch":
        status, body = claim_patch()
        print(json.dumps(body, ensure_ascii=False))
        return 0 if status == 200 else 1
    if a.cmd == "submit-patch-result":
        ok, st, body = submit_patch_result(a.patch_id, a.claim_id, a.status,
                                           result=a.result, error=a.error)
        print(json.dumps(body, ensure_ascii=False))
        return 0 if ok else 1
    if a.cmd in ("verify-patch", "apply-patch", "resume-patch"):
        rp = _patch_engine()
        # Delegate to relay_patch.py's CLI-equivalent entry points.
        argv = [sys.argv[0]] + sys.argv[2:]
        # relay_patch.main() parses sys.argv; rebuild it for the subcommand.
        sys.argv = [sys.argv[0], a.cmd.replace("verify-patch", "verify").replace("apply-patch", "apply").replace("resume-patch", "resume")] + argv[1:]
        return rp.main()
    if a.cmd == "version":
        print(build_version_text())
        return 0
    if a.cmd == "usage":
        notes, text = compute_usage()
        print(json.dumps({"notes": json.dumps(notes, ensure_ascii=False), "text": text}, ensure_ascii=False))
        return 0
    if a.cmd == "drain-order":
        print(json.dumps({"order": drain_order()}, ensure_ascii=False))
        return 0
    if a.cmd == "supervisor-check":
        print(json.dumps(supervisor_check(), ensure_ascii=False))
        return 0
    if a.cmd == "self-test":
        results, ok = self_test()
        print(json.dumps({"ok": ok, "results": results}, ensure_ascii=False, indent=2))
        return 0 if ok else 1
    if a.cmd == "fail-safety":
        code, out = do_fail_safety(a.meta_file, dry_run=a.dry_run, runner_id=a.runner_id)
        print(json.dumps(out, ensure_ascii=False))
        return code
    if a.cmd == "collect":
        print(json.dumps({"collected": collect_batch(a.runner_id)}, ensure_ascii=False))
        return 0
    if a.cmd == "recover":
        print(json.dumps(recover_message(a.message_id, dry_run=a.dry_run), ensure_ascii=False))
        return 0
    if a.cmd == "recover-scan":
        print(json.dumps(recover_scan(dry_run=a.dry_run), ensure_ascii=False))
        return 0
    if a.cmd == "retire-idle-phantoms":
        print(json.dumps(retire_idle_phantoms(dry_run=a.dry_run), ensure_ascii=False))
        return 0
    if a.cmd == "retire-busy-phantoms":
        print(json.dumps(retire_busy_phantoms(dry_run=a.dry_run), ensure_ascii=False))
        return 0
    if a.cmd == "production-update":
        res = production_update(a.message_id, a.stage,
                                output_path=a.output_path, output_dir=a.output_dir)
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res.get("ok") else 1
    if a.cmd == "wait-output":
        from relay_lib.runner import wait_output
        res = wait_output(a.message_id, timeout_secs=a.timeout_seconds,
                          poll_secs=a.poll_seconds,
                          stable_secs=a.stable_seconds,
                          output_dir=a.output_dir)
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res.get("ok") else 1
    if a.cmd == "runner-status":
        if a.action == "create":
            if not a.runner_id:
                p.error("runner-status create needs --runner-id")
            print(json.dumps(create_runner(a.runner_id, worker_chat_id=a.worker_chat_id), ensure_ascii=False))
            return 0
        if a.action == "list":
            print(json.dumps(list_runners(), ensure_ascii=False))
            return 0
        if not a.runner_id:
            p.error(f"runner-status {a.action} needs --runner-id")
        if a.action == "set":
            proc = [x for x in (a.processing or "").split(",") if x] if a.processing is not None else None
            rec = set_runner_state(a.runner_id, state=a.state, processing=proc,
                                   submitted_count=a.submitted_count, stay_on_pid=a.stay_on_pid)
            print(json.dumps(rec if rec is not None else {"error": "runner not found"}, ensure_ascii=False))
            return 0 if rec is not None else 1
        if a.action == "heartbeat":
            rec = touch_runner_heartbeat(a.runner_id)
            print(json.dumps(rec if rec is not None else {"error": "runner not found"}, ensure_ascii=False))
            return 0 if rec is not None else 1
        if a.action == "delete":
            print(json.dumps({"deleted": delete_runner(a.runner_id)}, ensure_ascii=False))
            return 0
        if a.action == "alive":
            print(json.dumps({"alive": is_runner_alive(a.runner_id)}, ensure_ascii=False))
            return 0
    if a.cmd == "heartbeat":
        return heartbeat_loop(a.runner_id)
    if a.cmd == "report-progress":
        proc = [x for x in (a.processing or "").split(",") if x] if a.processing else None
        print(json.dumps(report_progress(a.runner_id, a.stage, message_id=a.message_id,
                                         claim_id=a.claim_id, note=a.note,
                                         processing=proc), ensure_ascii=False))
        return 0
    if a.cmd == "prune-retention":
        print(json.dumps(prune_retention(), ensure_ascii=False))
        return 0
    if a.cmd == "kill":
        out = kill_workers(runner_id=a.runner_id, dry_run=a.dry_run,
                           force=a.force)
        print(json.dumps(out, ensure_ascii=False))
        return 0 if out.get("ok") else 1
    if a.cmd == "clean":
        print(json.dumps(clean_relay(dry_run=not a.yes),
                         ensure_ascii=False))
        return 0
    if a.cmd == "locate":
        print(json.dumps(locate_message(a.message_id), ensure_ascii=False))
        return 0
    if a.cmd == "wake-decision":
        print(json.dumps(wake_decision(), ensure_ascii=False))
        return 0
    if a.cmd == "stuck-scan":
        print(json.dumps(stuck_scan(), ensure_ascii=False))
        return 0
    if a.cmd == "watcher-tick":
        print(json.dumps(watcher_tick(), ensure_ascii=False))
        return 0
    if a.cmd == "watcher":
        print(json.dumps(watcher_stats(), ensure_ascii=False))
        return 0
    if a.cmd == "handle-command":
        inbox_file = Path(a.inbox_file)
        try:
            body = json.loads(inbox_file.read_text(encoding="utf-8"))
        except Exception as e:
            print(json.dumps({"error": f"cannot read inbox JSON: {e}"}, ensure_ascii=False))
            return 2
        message = body.get("message") or {}
        msg_id = message.get("id")
        if message.get("action") != "command":
            print(json.dumps({"error": "not a command claim", "action": message.get("action")}, ensure_ascii=False))
            return 2
        payload, err = build_command_payload(message, dry_run=a.dry_run)
        if a.dry_run:
            if payload is None:
                print(json.dumps({"error": err}, ensure_ascii=False))
                return 2
            print(json.dumps(payload, ensure_ascii=False))
            return 0
        if payload is None:
            ok, status, resp, _n = submit_with_reclaim(
                failed_payload(message, err or "invalid_command",
                               error_code="invalid_command"))
            if ok:
                note_submit_done(a.runner_id, msg_id, "failed")
                cleanup_after_submit(msg_id, status="failed", failed_reason="invalid_command")
                print(json.dumps(resp, ensure_ascii=False))
                return 0
            hold_files(msg_id, f"handle-command invalid_command submit failed: HTTP {status} {json.dumps(resp, ensure_ascii=False)}\n")
            print(json.dumps({"error": "submit failed, files held", "http_status": status, "body": resp}, ensure_ascii=False))
            return 1
        ok, status, resp, _n = submit_with_reclaim(payload)
        if ok:
            note_submit_done(a.runner_id, msg_id, "done")
            cleanup_after_submit(msg_id, status="done")
            print(json.dumps(resp, ensure_ascii=False))
            return 0
        hold_files(msg_id, f"handle-command submit failed: HTTP {status} {json.dumps(resp, ensure_ascii=False)}\n")
        print(json.dumps({"error": "submit failed, files held", "http_status": status, "body": resp}, ensure_ascii=False))
        return 1
    if a.cmd == "upload-file":
        for fp in [a.file]:
            if not Path(fp).is_file():
                print(json.dumps({"error": f"file not found: {fp}"}, ensure_ascii=False))
                return 2
        ok, status, body = upload_file(a.file, a.message_id, a.claim_id,
                                       filename=a.filename, mime_type=a.mime_type,
                                       thread_id=a.thread_id)
        print(json.dumps(body, ensure_ascii=False))
        return 0 if ok else 1
    if a.cmd == "upload-test-missing-ids":
        data = b"agent-relay acceptance probe"
        req = urllib.request.Request(BASE + "/upload", data=data, method="POST")
        req.add_header("Content-Type", "application/octet-stream")
        req.add_header("User-Agent", user_agent())
        req.add_header("X-File-Name", "probe.txt")
        req.add_header("X-Content-Sha256", hashlib.sha256(data).hexdigest())
        try:
            add_surrogate_to_request(req, CONNECTOR, allowed_hosts=ALLOWED)
        except Exception as e:
            print(json.dumps({"http_status": 0, "error": f"no credential yet: {e}"}, ensure_ascii=False))
            return 2
        try:
            with urllib.request.build_opener(NoRedirect()).open(req, timeout=HTTP_TIMEOUT_S) as resp:
                print(json.dumps({"http_status": resp.status, "body": read_json_response(resp)}, ensure_ascii=False))
                return 0 if resp.status == 400 else 1
        except urllib.error.HTTPError as e:
            try:
                body = json.loads(e.read().decode("utf-8", errors="replace"))
            except Exception:
                body = {"raw": ""}
            print(json.dumps({"http_status": e.code, "body": body}, ensure_ascii=False))
            return 0 if e.code == 400 else 1
    if a.cmd == "download-file":
        try:
            dest, size, sha = download_file(file_id=a.file_id, signed_url=a.signed_url,
                                            out=a.out, sha256=a.sha256)
        except Exception as e:
            print(json.dumps({"error": str(e)}, ensure_ascii=False))
            return 1
        print(json.dumps({"path": dest, "size": size, "sha256": sha}, ensure_ascii=False))
        return 0
    if a.cmd == "submit-result":
        if a.payload_file:
            payload = json.load(open(a.payload_file, encoding="utf-8"))
        else:
            if not (a.message_id and a.claim_id and a.status):
                p.error("submit-result needs --payload-file or --message-id/--claim-id/--status")
            output = {"file_paths": [], "notes": None, "text": None}
            for fp in (a.file_path or []):
                if not fp.startswith("gw://"):
                    print(json.dumps({"error": f"file_path must be gw:// : {fp}"}, ensure_ascii=False))
                    return 2
            output["file_paths"] = list(a.file_path or [])
            if a.notes_file is not None:
                output["notes"] = open(a.notes_file, encoding="utf-8").read()
            elif a.notes is not None:
                output["notes"] = a.notes
            if a.text is not None:
                output["text"] = a.text
            payload = {"message_id": a.message_id, "claim_id": a.claim_id,
                       "status": a.status, "output": output}
            if a.error is not None:
                payload["error"] = a.error
            if a.error_code is not None:
                payload["error_code"] = a.error_code
        if a.dry_run:
            save_held_payload(payload)
            print(json.dumps(payload, ensure_ascii=False))
            return 0
        ok, status, body, note = submit_with_reclaim(payload, runner_id=a.runner_id,
                                                     worker_chat_id=a.worker_chat_id)
        if ok:
            note_submit_done(a.runner_id, payload["message_id"],
                             payload.get("status", "done"))
            cleanup_after_submit(payload["message_id"],
                                 status=payload.get("status", "done"),
                                 failed_reason=payload.get("error"))
        print(json.dumps({"note": note, "body": body}, ensure_ascii=False))
        return 0 if ok else 1

