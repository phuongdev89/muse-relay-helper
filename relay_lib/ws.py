"""Relay lib: ws. Split out of relay.py in 2.1.0-dev.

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
__all__ = ['_ws_recv_exact', '_ws_read_frame', '_ws_send_frame', '_ws_handshake', '_connect_via_proxy_or_direct', '_ws_write_heartbeat', '_ws_on_bell', '_live_status', '_ws_ping_payload', 'ws_listen']

def _ws_recv_exact(sock, n):
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("websocket closed while reading")
        buf += chunk
    return buf

def _ws_read_frame(sock):
    MAX_FRAME = _cfg.MAX_FRAME  # refresh from config at call time
    h = _ws_recv_exact(sock, 2)
    fin = h[0] & 0x80
    opcode = h[0] & 0x0F
    masked = h[1] & 0x80
    length = h[1] & 0x7F
    if length == 126:
        length = struct.unpack(">H", _ws_recv_exact(sock, 2))[0]
    elif length == 127:
        length = struct.unpack(">Q", _ws_recv_exact(sock, 8))[0]
    if length > MAX_FRAME:
        raise ValueError(f"websocket frame too large: {length}")
    mask = _ws_recv_exact(sock, 4) if masked else None
    payload = _ws_recv_exact(sock, length) if length else b""
    if mask:
        payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    return fin, opcode, payload

def _ws_send_frame(sock, opcode, payload=b""):
    mask = os.urandom(4)
    header = bytearray([0x80 | opcode])
    n = len(payload)
    if n < 126:
        header.append(0x80 | n)
    elif n < 65536:
        header.append(0x80 | 126)
        header += struct.pack(">H", n)
    else:
        header.append(0x80 | 127)
        header += struct.pack(">Q", n)
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    sock.sendall(bytes(header) + mask + masked)

def _ws_handshake(with_auth=True):
    """Open the WS connection. Returns (sock, http_status). Raises on
    network errors. A non-101 status is returned, not raised, so the
    caller can report 401 / 503 exactly."""
    ALLOWED = _cfg.ALLOWED  # refresh from config at call time
    CONNECTOR = _cfg.CONNECTOR  # refresh from config at call time
    HOST = _cfg.HOST  # refresh from config at call time
    USER_AGENT = _cfg.USER_AGENT  # refresh from config at call time
    load_state = _cfg.load_state  # refresh from config at call time
    state = load_state()
    key = base64.b64encode(os.urandom(16)).decode()
    headers = [
        "GET /functions/v1/ws HTTP/1.1",
        f"Host: {HOST}",
        "Upgrade: websocket",
        "Connection: Upgrade",
        f"Sec-WebSocket-Key: {key}",
        "Sec-WebSocket-Version: 13",
        f"X-Relay-Version: {state.get('semver')}",
        f"X-Patch-Seq: {state.get('patch_seq')}",
        f"X-Status: {_live_status()}",
        f"User-Agent: {USER_AGENT}",
    ]
    if with_auth:
        # Surrogate header: Sentinel replaces it with the real token on
        # egress, the same mechanism urllib requests use.
        entry_req = urllib.request.Request(f"https://{HOST}/functions/v1/ws")
        add_surrogate_to_request(entry_req, CONNECTOR, allowed_hosts=ALLOWED)
        token = entry_req.get_header("X-Relay-Token") or entry_req.get_header("X-relay-token")
        if token:
            headers.append(f"x-relay-token: {token}")
    raw = _connect_via_proxy_or_direct()
    ctx = ssl.create_default_context()
    sock = ctx.wrap_socket(raw, server_hostname=HOST)
    sock.sendall(("\r\n".join(headers) + "\r\n\r\n").encode())
    resp = b""
    while b"\r\n\r\n" not in resp:
        chunk = sock.recv(4096)
        if not chunk:
            break
        resp += chunk
    head = resp.split(b"\r\n", 1)[0].decode("iso-8859-1", errors="replace")
    try:
        status = int(head.split()[1])
    except Exception:
        status = 0
    if status != 101:
        sock.close()
        return None, status
    return sock, 101

def _connect_via_proxy_or_direct():
    """Connect to the gateway host. The RELAY_TOKEN only reaches the
    server as a real token when the request goes through the egress
    proxy (Sentinel swaps the hsurr: surrogate there); a direct TLS
    connection carries the literal surrogate and the server answers 401.
    So: CONNECT through https_proxy when one is configured, else direct."""
    HOST = _cfg.HOST  # refresh from config at call time
    WS_CONNECT_TIMEOUT_S = _cfg.WS_CONNECT_TIMEOUT_S  # refresh from config at call time
    proxy_url = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY") \
        or os.environ.get("http_proxy") or os.environ.get("HTTP_PROXY")
    if not proxy_url:
        return socket.create_connection((HOST, 443), timeout=WS_CONNECT_TIMEOUT_S)
    u = urllib.parse.urlparse(proxy_url)
    if not u.hostname or not u.port:
        return socket.create_connection((HOST, 443), timeout=WS_CONNECT_TIMEOUT_S)
    sock = socket.create_connection((u.hostname, u.port), timeout=WS_CONNECT_TIMEOUT_S)
    headers = [f"CONNECT {HOST}:443 HTTP/1.1", f"Host: {HOST}:443"]
    if u.username:
        creds = urllib.parse.unquote(u.username or "")
        if u.password:
            creds += ":" + urllib.parse.unquote(u.password)
        headers.append("Proxy-Authorization: Basic " +
                       base64.b64encode(creds.encode()).decode())
    sock.sendall(("\r\n".join(headers) + "\r\n\r\n").encode())
    resp = b""
    while b"\r\n\r\n" not in resp:
        chunk = sock.recv(4096)
        if not chunk:
            raise ConnectionError("proxy CONNECT closed")
        resp += chunk
    status_line = resp.split(b"\r\n", 1)[0].decode("iso-8859-1", errors="replace")
    try:
        code = int(status_line.split()[1])
    except Exception:
        code = 0
    if code != 200:
        sock.close()
        raise ConnectionError(f"proxy CONNECT failed: {status_line}")
    return sock

def _ws_write_heartbeat(note):
    WORK_DIR = _cfg.WORK_DIR  # refresh from config at call time
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    (WORK_DIR / "ws-heartbeat.json").write_text(
        json.dumps({"checked_at": datetime.now(timezone.utc).isoformat(),
                    "note": note}, ensure_ascii=False) + "\n", encoding="utf-8")

def _ws_on_bell(frame):
    """Handle a pure-bell WS frame (bell-only protocol): WS only announces,
    HTTP does the claiming. Returns a dict describing the outcome.
    - message_available: HTTP claim_message via do_claim(save=True); a
      command claim is answered inline in code; a null claim (already
      claimed elsewhere, e.g. by the 5s poll hook) is harmless.
    - patch_available: HTTP claim_patch via claim_patch().
    The bell carries no params/prompt and no claim; the HTTP claim returns
    the queue head, which may differ from the bell's message_id/patch_id.
    Bells for another recipient are ignored."""
    from relay_lib.http import claim_patch, do_claim  # lazy: avoid import cycle
    RECIPIENT = _cfg.RECIPIENT  # refresh from config at call time
    kind = frame.get("type")
    if RECIPIENT and frame.get("recipient") not in (None, RECIPIENT):
        return {"bell": kind, "ignored": "recipient_mismatch"}
    if kind == "message_available":
        mid = frame.get("message_id")
        if not mid:
            return {"bell": kind, "ignored": "no message_id"}
        status, body = do_claim(save=True)
        if status != 200:
            return {"bell": kind, "message_id": mid, "http_status": status,
                    "error": body}
        msg = (body or {}).get("message")
        if msg:
            return {"bell": kind, "message_id": mid, "claimed": msg.get("id"),
                    "action": msg.get("action")}
        return {"bell": kind, "message_id": mid, "claimed": None}
    if kind == "patch_available":
        pid = frame.get("patch_id")
        if not pid:
            return {"bell": kind, "ignored": "no patch_id"}
        status, body = claim_patch()
        if status != 200:
            return {"bell": kind, "patch_id": pid, "http_status": status,
                    "error": body}
        return {"bell": kind, "patch_id": pid, "claimed": (body or {}).get("patch_id")}
    return {"bell": kind, "ignored": "unknown bell type"}

def _live_status():
    """"Live" while at least one runner is effectively on duty,
    "Sleep" when none is. From local runner files only
    (live_runners(): not done, fresh heartbeat, not a
    wedged/idle-phantom/busy phantom) — NOT from the "sleeping"
    rule (which also requires no recent wake and a boot-brake
    window); the status must reflect exactly "is a runner on duty
    or not". No agent call, no gateway call. If the runner list
    cannot be read, say "Sleep" rather than asserting a live
    runner we cannot verify."""
    from relay_lib.runner import live_runners  # lazy: avoid import cycle
    try:
        return "Live" if live_runners() else "Sleep"
    except Exception:
        return "Sleep"

def _ws_ping_payload():
    """Payload for the WS ping frame (opcode 0x9, every 75s):
    relay_version/patch_seq plus status from _live_status(). This
    is the channel that tells the gateway we are asleep:
    report_progress "sleeping" with runner_id=null is rejected
    400 invalid_progress, so the ping carries the status instead.
    Whether the server reads the JSON inside a ping frame is up
    to the server (Gemini); the ping is otherwise a keepalive. The
    same status also rides the X-Status header on versioned HTTP
    calls and the WS handshake (2026-12-05), because some servers
    never surface a ping frame's payload to the app."""
    load_state = _cfg.load_state  # refresh from config at call time
    state = load_state()
    return {"relay_version": state.get("semver"),
            "patch_seq": state.get("patch_seq"),
            "status": _live_status()}

def ws_listen(duration_seconds=0, with_auth=True):
    """Run the WS listener until duration elapses, a 401/4001 stops it,
    or the process is interrupted. Returns an exit code."""
    from relay_lib.commands import handle_command_message  # lazy: avoid import cycle
    MAX_FRAME = _cfg.MAX_FRAME  # refresh from config at call time
    PATCH_INBOX = _cfg.PATCH_INBOX  # refresh from config at call time
    WS_PING_INTERVAL_S = _cfg.WS_PING_INTERVAL_S  # refresh from config at call time
    WS_RECONNECT_BACKOFF_S = _cfg.WS_RECONNECT_BACKOFF_S  # refresh from config at call time
    WS_SOCKET_TIMEOUT_S = _cfg.WS_SOCKET_TIMEOUT_S  # refresh from config at call time
    from relay_lib.inbox import write_inbox_atomic
    backoff = WS_RECONNECT_BACKOFF_S
    attempt = 0
    started = time.time()
    while True:
        if duration_seconds and time.time() - started >= duration_seconds:
            print(json.dumps({"ws": "done", "reason": "duration elapsed"}, ensure_ascii=False))
            return 0
        try:
            sock, status = _ws_handshake(with_auth=with_auth)
        except Exception as e:
            print(json.dumps({"ws": "handshake-error", "error": str(e)}, ensure_ascii=False))
            sock, status = None, 0
        if sock is None:
            if status == 401:
                print(json.dumps({"ws": "stopped", "error": "401 token invalid/revoked"}, ensure_ascii=False))
                return 2
            delay = backoff[min(attempt, len(backoff) - 1)] + random.uniform(0, 0.5)
            attempt += 1
            print(json.dumps({"ws": "reconnect", "in_seconds": round(delay, 1),
                              "http_status": status}, ensure_ascii=False))
            time.sleep(delay)
            continue
        attempt = 0
        sock.settimeout(WS_SOCKET_TIMEOUT_S)
        _ws_write_heartbeat("connected")
        last_ping = time.time()
        fragments = []
        try:
            while True:
                if duration_seconds and time.time() - started >= duration_seconds:
                    _ws_send_frame(sock, 0x8, b"")
                    sock.close()
                    print(json.dumps({"ws": "done", "reason": "duration elapsed"}, ensure_ascii=False))
                    return 0
                if time.time() - last_ping >= WS_PING_INTERVAL_S:
                    _ws_send_frame(sock, 0x9, json.dumps(
                        _ws_ping_payload()).encode())
                    last_ping = time.time()
                try:
                    fin, opcode, payload = _ws_read_frame(sock)
                except socket.timeout:
                    continue
                if opcode == 0x9:  # ping -> pong, auto
                    _ws_send_frame(sock, 0xA, payload)
                    _ws_write_heartbeat("pong")
                    continue
                if opcode == 0xA:
                    _ws_write_heartbeat("pong")
                    continue
                if opcode == 0x8:  # close
                    code = struct.unpack(">H", payload[:2])[0] if len(payload) >= 2 else 0
                    print(json.dumps({"ws": "closed", "code": code}, ensure_ascii=False))
                    if code == 4001:
                        return 2
                    break
                if opcode == 0x0:  # continuation
                    fragments.append(payload)
                    if fin:
                        payload = b"".join(fragments)
                        fragments = []
                        opcode = 0x1
                    else:
                        continue
                if opcode != 0x1:
                    continue
                if len(payload) > MAX_FRAME:
                    continue
                try:
                    frame = json.loads(payload.decode("utf-8"))
                except Exception:
                    continue
                kind = frame.get("type") or ("message" if "message" in frame else
                                             "patch" if "patch" in frame else None)
                if kind == "welcome":
                    _ws_write_heartbeat("welcome")
                    print(json.dumps({"ws": "welcome"}, ensure_ascii=False))
                elif kind == "shutting_down":
                    print(json.dumps({"ws": "shutting_down"}, ensure_ascii=False))
                    break
                elif kind == "error":
                    print(json.dumps({"ws": "error", "error": frame.get("error")}, ensure_ascii=False))
                elif kind in ("message_available", "patch_available"):
                    # Bell-only protocol: WS announces, HTTP claims.
                    outcome = _ws_on_bell(frame)
                    print(json.dumps({"ws": "bell", **outcome}, ensure_ascii=False))
                elif kind == "message":
                    # LEGACY (pre-bell server): frame already carries the
                    # claimed message. Kept until the server confirms
                    # bell-only; remove after that.
                    message = frame.get("message")
                    if message:
                        if message.get("action") == "command":
                            outcome, _r = handle_command_message(message)
                            print(json.dumps({"ws": "command", "outcome": outcome,
                                              "message_id": message.get("id")}, ensure_ascii=False))
                        else:
                            write_inbox_atomic(frame)
                            print(json.dumps({"ws": "message", "message_id": message.get("id"),
                                              "action": message.get("action")}, ensure_ascii=False))
                elif kind == "patch":
                    # LEGACY (pre-bell server): frame already carries the
                    # claimed patch. Kept until the server confirms
                    # bell-only; remove after that.
                    patch = frame.get("patch")
                    if patch:
                        pid = patch.get("id") or patch.get("patch_id")
                        PATCH_INBOX.mkdir(parents=True, exist_ok=True)
                        (PATCH_INBOX / f"{pid}.json").write_text(
                            json.dumps(frame, ensure_ascii=False), encoding="utf-8")
                        print(json.dumps({"ws": "patch", "patch_id": pid}, ensure_ascii=False))
                # submit_result_ack / submit_patch_result_ack / pong need no action
        except (ConnectionError, OSError, ssl.SSLError) as e:
            print(json.dumps({"ws": "disconnected", "error": str(e)}, ensure_ascii=False))
        finally:
            try:
                sock.close()
            except Exception:
                pass
        delay = backoff[min(attempt, len(backoff) - 1)] + random.uniform(0, 0.5)
        attempt += 1
        time.sleep(delay)

