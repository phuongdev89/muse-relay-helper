#!/usr/bin/env python3
"""Agent Relay Gateway maintenance patch channel, version/seq from state.json.

Patching rides on the Relay Gateway as transport (functions claim_patch /
submit_patch_result) with the SHARED relay_token
(x-relay-token) — 1.1.1 uses NO separate maintenance token. The relay_token
has no chat-side patch rights beyond claiming patches and writing patch
results; it only covers chat/image/video/command plus claim_patch /
submit_patch_result.

Every claim_patch request MUST send X-Relay-Version and X-Patch-Seq, read
from ~/workspace/agent-relay/config/state.json AT CALL TIME (never hardcoded),
exactly like claim_message in relay.py.

This helper is the Muse-side applier. Receiver commands:
  claim-patch        POST claim_patch {} with the shared token + version
                     headers. Returns {"patch": null} when no patch is
                     pending; otherwise writes the envelope to
                     patches/inbox/<patch_id>.json and prints safe metadata
                     (patch_id, claim_id, version_seq, semver,
                     claim_expires_at).
  submit-patch-result POST submit_patch_result with exactly the 5 fields
                     {patch_id, claim_id, status ("applied"|"failed"),
                     result, error}; error is required when failed.
                     409 result_already_exists counts as delivered (no
                     resubmit); 409 claim_expired/claim_mismatch means the
                     caller re-claims.
verify/apply/rollback/test/snapshot work on local envelope files.

Patch envelope (JSON file):
  {"manifest": {...}, "signature": "<base64 Ed25519 signature>"}
Manifest fields — EXACTLY these 12, every number an integer, target fields
null for upgrade/downgrade:
  patch_id, recipient_id, version_seq (int), semver, direction
  ("upgrade"|"downgrade"|"rollback"), target_patch_seq (int for rollback,
  null otherwise), target_semver (string for rollback, null otherwise),
  issued_at (ISO 8601), expires_at (ISO 8601, in the future and at most
  7 days out), nonce, operations (list), artifact_sha256 (hex).
Signature covers the canonical manifest JSON: json.dumps(manifest,
sort_keys=True, separators=(",", ":"), ensure_ascii=False) as UTF-8 bytes.
artifact_sha256 is the SHA-256 hex of the canonical JSON of operations.
Owner public key comes from .env (RELAY_OWNER_PUBLIC_KEY_B64, with
RELAY_OWNER_PUBLIC_KEY_SHA256 as its fingerprint; state.json is the
fallback for deployments that predate .env). --public-key-b64
overrides the key ONLY for local tests (fingerprint check skipped,
output flags test mode).

Anti-replay: version_seq must be > last_seen_patch_seq AND nonce unused.
version_seq is never reused, even when the previous patch failed. EVERY
terminal outcome (applied or failed, including an invalid signature)
records last_seen_patch_seq = version_seq and the used nonce.
Direction: upgrade needs semver > current semver; downgrade needs semver
< current semver; rollback needs semver == target_semver AND a snapshot
of target_patch_seq must exist AND exactly one rollback operation.
claim_patch order (server side): smallest version_seq first; pending past
expires_at -> failed; processing past lease may be reclaimed, max 3 attempts.

Allowed operations (schema validated here AND on the server):
  replace_text        {op, target, path?, old, new}
                      target in relay_hook_prompt, relay_cron_body,
                      relay_connector_doc, relay_package_file, relay_helper.
                      old must occur exactly once in the file.
  update_package_file {op, path, content} — write content to a file under
                      an allowed relay root.
  set_cron_interval   {op, every} — every matches ^\\d+\\s*[smh]$; edits the
                      watchdog cron definition file and records a
                      PENDING_CRON_SYNC note (the live schedule is re-synced
                      by the agent via cron.update).
  run_test            {op, test} — test must be in the allowlist below.
  rollback            {op, target_patch_seq} — restore that snapshot.
  apply_prompt        {op, type, prompt} — prompt is 1-20000 chars. The
                      signed prompt is executed by the AGENT (Muse), only
                      within the scope of editing this relay's own
                      relay/hook/cron/connector files. apply pauses with
                      exit code 3 and a journal file; the agent executes
                      the prompt, then `resume --journal <file>` continues
                      the remaining operations, tests and result submit.
Forbidden: arbitrary shell, reading secrets, granting permissions, creating
new connectors, deleting Dropbox, deploying Supabase from the Muse side.

Before applying: verify signature, snapshot the current state, apply
operations, run tests, roll back on failure, write the patch result.
Snapshots live in ~/workspace/agent-relay/snapshots/<patch_seq>-<semver>/
and the 1.0.0 snapshot is always kept.

Thin shim — all implementation lives in patch_lib/ (2.1.0-dev):
config (.env, constants, state) patch_lib/config.py; strict JSON /
Ed25519 verify / manifest validation patch_lib/verify.py; snapshot /
apply / rollback patch_lib/apply.py; claim_patch / submit_patch_result
transport patch_lib/http.py; acceptance tests patch_lib/tests.py;
CLI patch_lib/cli.py. This shim re-exports every public name so
`import relay_patch` keeps working (main, submit_patch_result, TESTS).
"""
import argparse, base64, hashlib, json, os, re, shutil, subprocess, sys, tempfile, urllib.error, urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path  # noqa: F401  (re-exported)
from patch_lib.config import *  # noqa: F401,F403
from patch_lib.config import (  # noqa: F401
    _DOTENV, _env, _env_int, _load_dotenv, _owner_key_b64,
    _owner_key_sha256, _parse_dotenv_file, _read_state_value,
    _state_file_path,
)
from patch_lib.verify import *  # noqa: F401,F403
from patch_lib.apply import *  # noqa: F401,F403
from patch_lib.http import *  # noqa: F401,F403
from patch_lib.tests import *  # noqa: F401,F403
from patch_lib.cli import main  # noqa: F401

if __name__ == "__main__":
    sys.exit(main())
