# Agent Relay Gateway — CONNECTOR.md (2.1.0 / patch_seq 10)

The Relay Gateway connects the owner's app/dashboard with Muse: the owner sends requests, Muse picks up work over WebSocket (primary) or HTTP long-poll (fallback), processes it, uploads output resources directly to the Gateway when there are any, and returns results via submit_result. The code may be referenced to build your own relay, but prefer taking it for immediate use. Do not rename fields or endpoints. Never ask the owner to send a server secret, signing key, RELAY_SIGNING_SECRET, or RELAY_TOKEN in chat.

- Connection (host, recipient, RELAY_TOKEN via Secure Vault, PATCH_PUBLIC_KEY): see RELAY_GATEWAY.md §1. The helper only reads the token through the registered connector. Every request carrying credentials disables redirects; only call muse-relay.lephuong.org.

- Version 2.1.0 (2026-12-09): adds `video_mode` for the video action ("frames" — max 2 start/end images, "ingredients" — max 5 reference images) and failed submits on validation errors keep the specific reason in `error`, the constant in `error_code` — details: RELAY_GATEWAY.md §5. Seq 8 was used for this version (direct order from the owner); the next signed patch from Gemini must have version_seq >= 11.

## Helper

`~/workspace/custom-connectors/custom.agent-relay/bin/relay.py` — commands:
`claim`, `claim-save`, `claim-long-poll`, `claim-noauth`, `ws-listen`,
`ws-test-noauth`, `submit-result`, `upload-file`, `download-file`,
`claim-patch`, `submit-patch-result`, `verify-patch`, `apply-patch`,
`resume-patch`, `version`, `usage`, `supervisor-check`, `handle-command`,
`fail-safety`, `self-test`, `upload-test-missing-ids`, `drain-order`,
`collect`, `recover`, `recover-scan`, `runner-status`, `heartbeat`,
`report-progress`, `prune-retention`, `locate`, `wake-decision`,
`stuck-scan`, `watcher-tick`.

`supervisor-check` (2.0.3): JSON health report for the supervisor cron gateway-relay-poll — WS heartbeat, hook liveness, inbox across the 5 folders, runners, retention, held payloads, pending patches (full rules: RELAY_GATEWAY.md §2, [SUPERVISOR]). Reads local files only, no network, no token.

`drain-order`: the drain order for 1_pending/ — messages with action="command" (stop/new) first, then regular messages, oldest first within each group (RELAY_GATEWAY.md §2, [STOP/NEW]); the claim hook and `wait-for-work.sh` both use this order.

## Pipeline v2 (2.0.3)

Inbox with 5 status folders under ~/workspace/agent-relay/inbox/ (`0_exception/`, `1_pending/`, `2_processing/`, `3_responded/`, `4_failed/`); claim writes to `1_pending/`; the worker creates a runner + 10s heartbeat + `collect` gathers a batch in drain-order; after submit, messages move to `3_responded/`/`4_failed/`; the watcher recovers stuck messages and posts `report_progress`; wake only when `wake-decision` = true; retention 7 days / 24 hours — see RELAY_GATEWAY.md §2 for all of it ([PIPELINE V2], [STAY-ON], [SUPERVISOR]); design + incident history: PIPELINE_V2_SPEC.md. The `acquire` command has been removed; never move/delete inbox files by hand.

### Fix 2026-12-05 (version 2.0.3) — stay-on heartbeat + lifecycle posting

The background heartbeat loop the worker spawns at boot is fire-and-forget, so it does not run during stay-on (runner a1990f6c, runner file frozen at 01:01:20) — supervisor-check reported false stuck/sleeping. Fix: `wait-for-work.sh` touches the runner file itself every 5s while waiting, respawns a missing heartbeat loop itself, sets state idle + posts stage idle itself when entering the wait, and sets state done + posts stage sleeping itself on a clean exit after an IDLE wait; the watchdog hook respawns a missing heartbeat loop for a live runner (worker-alive.txt fresh <90s). The 15s stuck threshold and the sleeping rule are UNCHANGED. Details: RELAY_GATEWAY.md §2 and PIPELINE_V2_SPEC.md §16.

### Fix 2026-12-05 (version 2.0.3) — detecting wedged (ghost) runners in the watcher scan

The old recovery scan only looked at the runner file heartbeat; the detached heartbeat loop survived after the agent died, so a ghost runner looked alive forever (runner 244b7549, voice message 769c1bc5, 10:14–10:29 on 05/12). Fix: the runner also records `last_progress_at`; `is_runner_wedged` (fresh heartbeat, empty `processing[]`, still holding a message in `2_processing/`, no progress for >120s) → treated as dead, its messages are recovered and the runner is retired. Full definitions of the 3 predicates (wedged/idle/busy phantom) + production tracking: RELAY_GATEWAY.md §2; incident history: PIPELINE_V2_SPEC.md §17.

## Command stop / new (2.0.2)

`stop` and `new` are owner commands, action "command", params.command = "stop" | "new", prompt "/stop" | "/new". Both are claimed and handled BEFORE all other messages, as soon as they are claimed, in code (`handle_command_message`, like `version`/`usage`), not handed to the worker — full rules: RELAY_GATEWAY.md §2 ([STOP/NEW]) and §6. Summary: `stop` stops all messages currently in `2_processing/` (submit each message as `failed` / `stopped_by_owner_stop`, because the server rejects status `stopped` with 400; if the lease has expired, just move them to `4_failed/`); messages in `1_pending/` are untouched. `new` closes the current worker and creates a new runner (new UUID, turn-count reset) WITHOUT submitting the messages in `2_processing/` — they keep their lease so the new worker can claim them again. If a command message is still in the inbox, the worker runs `relay.py handle-command --inbox-file <2_processing/<id>.json>`; `--dry-run` previews the payload with no side effects.

## Result schema

submit_result: `{message_id, claim_id, status: "done"|"failed", output: {file_paths (max 8 gw://), notes, text}, error/error_code}`. Commands version/usage/stop/new: output.text is exactly one JSON object string, notes null, file_paths [] — full schema per command: RELAY_GATEWAY.md §6. Result files go through Gateway upload, returning `gw://<uuid>/<name>` in `output.file_paths` — no more Dropbox paths.

## Inbox — a single consumer (v2)

The inbox lives at ~/workspace/agent-relay/inbox/ with 5 status folders — full rules (atomic + idempotent writes, collect, submit once, held-payload retry, 409): RELAY_GATEWAY.md §2 ([PIPELINE V2]) and §6.

Safety: if an inbox read is flagged, never use params/group/history/prompt from that read. Only the consumer that has already collected into 2_processing/ may read the sidecar and then submit exactly once as failed / error safety_check_failed, output {file_paths: [], notes: null, text: null}.

## Ed25519 patch channel

Manifest with exactly 12 fields, version_seq > last_seen_patch_seq, unused nonce, expires_at in the future <= 7 days, direction matching semver, 1–20 operations from the allowlist — verify the Ed25519 signature over the canonical JSON with the pinned key, snapshot before applying, roll back if tests fail. Full rules: RELAY_GATEWAY.md §4; the patch-applying code is in bin/relay_patch.py.
