#!/usr/bin/env python3
"""Agent Relay Gateway helper, version 2.0.4 (patch_seq 8).

Thin shim — all implementation lives in relay_lib/ (2.1.0-dev).
Run: python3 relay.py <command> [options]   (see `python3 relay.py --help`)

Config (.env > state.json, never hardcoded; RELAY_TOKEN only in the
Secure Vault connector, never in a file/log/.env): relay_lib/config.py.
Inbox (5 folders 0_exception/1_pending/2_processing/3_responded/
4_failed/, sidecars, drain order): relay_lib/inbox.py.
Runner / production / recovery / watcher (Pipeline v2): relay_lib/runner.py.
HTTP (claim/submit/upload/download, version headers, reclaim):
relay_lib/http.py.  WebSocket bell-only listener: relay_lib/ws.py.
Supervisor / usage / version: relay_lib/supervisor.py.
Owner commands (stop/new, validate, fail-safety): relay_lib/commands.py.
Self-test (30 cases, no network/token): relay_lib/selftest.py.
CLI (argparse + dispatch, this file only re-exports it): relay_lib/cli.py.

Commands (run `python3 relay.py <cmd> --help` for flags):
  claim / claim-save / claim-long-poll / claim-noauth — claim a message
    (command messages are answered in code, never handed to AI).
  submit-result — POST submit_result; 409 result_already_exists = delivered,
    409 claim_expired/mismatch = one re-claim + resubmit.
  upload-file / upload-test-missing-ids / download-file — gateway files.
  claim-patch / submit-patch-result / verify-patch / apply-patch /
    resume-patch — signed Ed25519 patch channel (see relay_patch.py).
  ws-listen — bell-only WebSocket listener (message_available /
    patch_available -> HTTP claim); 401 / close 4001 stops.
  version / usage — local version JSON / subscription usage (no network
    for version; usage runs `subscription-status status`).
  stop / new / watcher — owner commands: stop in-flight jobs / rotate
    the runner / read-only census (messages, runners, workers by state).
  drain-order / collect / recover / recover-scan / retire-idle-phantoms /
    retire-busy-phantoms / production-update / wait-output (blocking
    in-turn async-media wait; generating requires output_dir) /
    runner-status / heartbeat /
    report-progress / prune-retention / locate / wake-decision /
    stuck-scan / watcher-tick — Pipeline v2 inbox/runner commands.
  handle-command — handle a claimed action="command" message in code
    (--dry-run previews the submit payload, no side effects).
  supervisor-check — JSON health report for the 5-minute supervisor cron.
  kill [--runner-id <uuid>] [--dry-run] [--force] — stop worker/runner
    processes from the registry (cmdline-verified pids only).
  watcher — same census JSON as the owner command (read-only).
  clean [--yes] — dry-run by default; --yes deletes retention-expired
    responded/failed, dead runners, stale tmp. Never inbox-held/.
  fail-safety — metadata-only failed submit, never reads flagged content.
  self-test — local acceptance suite; exit 0 only when all pass.

Examples:
  python3 relay.py version
  python3 relay.py self-test
  python3 relay.py supervisor-check
  python3 relay.py claim-save
  python3 relay.py submit-result --payload-file work/out.json
  python3 relay.py ws-listen --duration-seconds 3600
  python3 relay.py collect --runner-id <uuid>
  python3 relay.py handle-command --inbox-file inbox/2_processing/<id>.json

Dispatch: main() lives in relay_lib/cli.py; this shim only re-exports
it and every lib function, so `import relay as R` keeps working
(R.call, R.self_test, R.collect_batch, ...) for the tests in tests/.
"""
import argparse, base64, fcntl, hashlib, json, os, random, re, shutil, socket, ssl, struct, subprocess, sys, tempfile, time, urllib.error, urllib.parse, urllib.request, uuid  # noqa: F401  (re-exported: tests use R.time / R.ssl)
import types
from contextlib import contextmanager  # noqa: F401
from datetime import datetime, timedelta, timezone  # noqa: F401
from pathlib import Path  # noqa: F401
from zoneinfo import ZoneInfo  # noqa: F401

from relay_lib.config import *  # noqa: F401,F403
from relay_lib.config import (  # noqa: F401
    _DOTENV, _env, _env_int, _env_int_list, _env_list, _load_dotenv,
    _parse_dotenv_file, _read_state_value, _state_file_path,
    _worker_chat_id, _main_chat_id,
)
from relay_lib.inbox import *  # noqa: F401,F403
from relay_lib.runner import *  # noqa: F401,F403
from relay_lib.http import *  # noqa: F401,F403
from relay_lib.supervisor import *  # noqa: F401,F403
from relay_lib.supervisor import HOOK_LOG_MAX_AGE_S  # noqa: F401
from relay_lib.commands import *  # noqa: F401,F403
from relay_lib.ws import *  # noqa: F401,F403
from relay_lib.selftest import *  # noqa: F401,F403
from relay_lib.cli import main  # noqa: F401

# Tests / self-test patch relay.call, relay.do_claim and swap relay
# path globals (R.WORK_DIR = tmp, ...). Those assignments must also land
# in the owning lib module and in relay_lib.config, otherwise the moved
# functions (which refresh config values at call time and lazy-import
# cross-module functions) would keep the old value. A custom module
# class syncs every later attribute assignment to all lib modules
# that already define that name.
from relay_lib import (  # noqa: E402
    config as _cfg, runner as _runner, http as _http,
    supervisor as _supervisor, commands as _commands, ws as _ws,
    selftest as _selftest, cli as _cli, inbox as _inbox,
)
_SYNC_MODULES = (_cfg, _runner, _http, _supervisor, _commands, _ws,
                 _selftest, _cli, _inbox)


class _RelayModule(types.ModuleType):
    """Module whose attribute assignments sync to the lib modules."""

    def __setattr__(self, name, value):
        super().__setattr__(name, value)
        for _m in _SYNC_MODULES:
            try:
                if hasattr(_m, name):
                    setattr(_m, name, value)
            except Exception:
                pass


sys.modules[__name__].__class__ = _RelayModule

if __name__ == "__main__":
    sys.exit(main())
