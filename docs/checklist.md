# Post-deployment checklist — <Muse name>

> Convention: this file is always the checklist for the current release. When the version increases, update this file for the new release and move the old one to `docs/checklist/<old-version>.md` (for example `docs/checklist/2.1.0.md`).

## Reference parameters

- `RELAY_BASE_URL`: https://muse-relay.lephuong.org
- `RELAY_WS_URL`: wss://muse-relay.lephuong.org/functions/v1/ws
- Gateway host (only one): muse-relay.lephuong.org
- Recipient: `<recipient-id>`
- `PATCH_PUBLIC_KEY`: `<owner-public-key-b64>` (provided in the install prompt)
- Fresh-install baseline: `RELAY_VERSION="2.1.0"`, `PATCH_SEQ=10`, `LAST_SEEN_PATCH_SEQ=10`, `VERSION_SEQ=10`, snapshot `"10-2.1.0"`. The next signed patch needs `version_seq >= 11`.
- Release tag: `v2.1.0-seq.10` (repo `git@github.com:phuongdev89/muse-relay-helper.git`, branch `main`).

## How to use this checklist

Run every item and report PASS/FAIL with a timestamp and concrete evidence. If anything FAILs, fix it and re-check before going live.

Before the items below, answer these three questions separately with DEPLOYED / NOT DEPLOYED / NOT VERIFIED, with real evidence. Do not infer deployment from source code or design alone:

1. Has the `gateway-relay-poll` cron been created and deployed? Record its ID, 5-minute schedule, Asia/Saigon timezone, enabled/disabled status, next run, and the most recent test run result.
2. Has the `giam-sat-relay-refresh` cron been created and deployed? Record its ID, 5-minute schedule, Asia/Saigon timezone, enabled/disabled status, next run, and the most recent test run result.
3. Has the Relay Watcher space (slug `giam-sat-relay`, installed from https://github.com/phuongdev89/muse-webapp-relay-watcher) and its `refreshRelayStatus` action been installed, deployed, and tested successfully? Record its ID or space path, the action linked to `giam-sat-relay-refresh`, and the most recent data-refresh time. This space is different from the 10-second watcher hook.

If any part is missing or unverified, state exactly what is missing and report it to the owner; do not conclude the deployment is complete. While checking, keep automatic schedules disabled as instructed; enable them for production only when the whole checklist passes.

## Checklist

- [ ] Read the repo https://github.com/phuongdev89/muse-relay-helper (branch `main`) and use its code directly where possible; if the environment does not allow that, use it as a reference and copy it with adjustments. Code, connectors, hooks, and crons have been checked and fit the environment. Tokens go only through the Secure Vault / connector, never in files, logs, env, or memory; the 32-byte public key and fingerprint match.
- [ ] Read `docs/AGENT_RELAY_GUIDE.md` (the detailed deployment guide for helper 2.1.0) and `docs/prompts/cai-moi-relay-2.1.0.md` (the short guide sent to a new Muse); version/seq in every doc matches 2.1.0/10, with no place still showing 2.0.3/7 as the current version (except history entries in CHANGELOG and upgrade prompts for old releases).
- [ ] Installed and verified the Relay Watcher repo https://github.com/phuongdev89/muse-webapp-relay-watcher (branch `main`): read README.md, space.json, and server/src/privileged.ts; `RELAY_DIR` points to the correct local relay directory; `python3 relay.py supervisor-check` returns valid JSON; `bun install && bun run typecheck` is clean; and the space with slug `giam-sat-relay` has been deployed (or it has been clearly reported that the environment lacks permission to publish a space).
- [ ] Without a token: `claim_message` and WS are rejected with 401. With a token: WS welcome shows the correct recipient; every request uses the correct host, User-Agent `MuseRelayGateway/<semver> (patch_seq <seq>) from state.json`, and credentials are not sent on redirect.
- [ ] State is 2.1.0/10/8 with snapshot `"10-2.1.0"`; tag `v2.1.0-seq.10` has been pushed (`git describe --tags --abbrev=0` returns the correct tag); version / usage / stop / new run in code following the command schema. Local fixes keep version/seq unchanged.
- [ ] `video_mode` 2.1.0: video `frames` allows at most 2 images (image 1 = start frame, image 2 = end frame), `ingredients` allows at most 5 reference images, the default is `ingredients`; image/chat allows at most 4; `video_mode` other than `frames` / `ingredients`, or set on a non-video action, is rejected. Validation errors return the specific reason in `error` and the constant in `error_code` (for example `error`: `"reference_file_paths max 2 for video"`, `error_code`: `"invalid_params"`).
- [ ] Ping JSON every 75s includes `relay_version`, `patch_seq`, and status Live/Sleep from the runner heartbeat; native ping/pong still works. The owner sees the status and the last received time updated on the dashboard.
- [ ] A WS bell leads to an HTTP claim-save, with atomic inbox write/acquire; of two consumers, only one handles a message. The chat lease defaults to 10 minutes; use the real `claim_expires_at`. Uploads missing claim IDs are rejected; submitted resources are bound to the correct claim.
- [ ] Each runner has its own UUID, with a 10s heartbeat including while waiting / rendering / uploading, and stale after 15s; stay-on lasts 600s after the last message; the worker chat rotates after 50 submits when idle. Submits carry `X-Worker-Chat-Id` and `X-Runner-Id`.
- [ ] `report_progress` follows the booting / idle / processing / done / stuck / sleeping contract; processing includes `message_id` + `claim_id`, sleeping with no runner uses `runner_id=null`; stage changes are sent immediately, processing repeats every 60s. Telemetry errors do not break a job; 401 stops and reports to the owner.
- [ ] The 10s watcher detects wedged runners over 120s, stale idle phantoms, and busy phantoms over 900s; the old runner loses its local lock before the worker recovers and re-acquires. The sidecar resumes already-finished resources without recreating them; the watcher does not submit on behalf of the worker.
- [ ] The inbox has all of 0_exception / 1_pending / 2_processing / 3_responded / 4_failed, retries at most 3 times before going to exception, and records are kept for 7 days. Production tracking is local only: claimed / generating / resource_ready / uploading / submitted / failed.
- [ ] Async media generation does not orphan a message: when image/video creation delegates to a background subagent, the worker stays in the same execution polling every 15–30s (refreshing `generating` about every 120s), then records `resource_ready`, uploads, and submits before stay-on/exit; it never ends the turn to wait for a subagent handoff. `production-update --stage generating` without `output_dir` is refused; `wait-output` blocks in-turn and records `resource_ready`; a stale `generating` message (default 180s) with a complete stable file in `output_dir` is rescued by the watcher as `async-output-ready` and reuses that file instead of regenerating, while a live worker refreshing `generating` is never stolen. Regression: `tests/test-async-media-output.py` 4/4.
- [ ] A lost ACK retries the exact same payload and creates only one result; 409 `result_already_exists` ends the message and keeps a cross-check mark. On `claim_expired` / `mismatch`, only the worker re-claims at most once, keeping the resources already created and re-binding the upload to the new claim.
- [ ] All 5 hooks are present: claim 5s, stuck-chat 30s, watchdog 120s, claim-patch 600s, watcher 10s. No duplicate wake for the same message within 120s, burst blocking stops repeated wakes for 60s; a runner with a valid heartbeat is not pre-empted.
- [ ] Two separate scheduled tasks, `gateway-relay-poll` and `giam-sat-relay-refresh`, each every 5 minutes in the Asia/Saigon timezone; record the ID, enabled state, and next run of each, with no duplicate schedule.
- [ ] `gateway-relay-poll` runs all 10 jobs from Step 3; `supervisor-heartbeat.json` is updated, gaps over 600s are caught up, version / usage and WS recovery have a 60s limit, disabled hooks are dry-run and then re-enabled, and waiting messages wake the worker exactly once with the `message_id`.
- [ ] Messages in `2_processing/` over 240s or past their lease are handled by the watcher first; the supervisor only runs `recover-scan` once as a backstop and reports if they are still stuck; a patch waiting in `patches/inbox` for over 10 minutes without a journal is reported to the owner.
- [ ] Cleanup only removes `3_responded` / `4_failed` older than 7 days and dead runners older than 24 hours; it keeps 0_exception / 1_pending / 2_processing and held payloads under 24 hours. Exceptions are only reported when the list changes. Healthy runs stay silent; only errors that cannot be fixed automatically, or incidents already fixed, are reported to the main chat.
- [ ] `giam-sat-relay-refresh` calls the correct `refreshRelayStatus` action of the "Giám sát Relay" space; test it and record when worker/runner, message, history, and system data were last refreshed. The refresh task does not process messages or fix errors; the 10s watcher hook still runs separately.
- [ ] Held payloads under 30 minutes are only retried verbatim from what the worker saved, while the claim is still valid; 30 minutes to 24 hours are left alone; over 24 hours they are deleted and the incident is reported, keeping inbox records per retention. The supervisor does not create results or recover / re-claim messages on behalf of the worker. Healthy runs stay silent.
- [ ] Patches apply only when the owner allows it and the Ed25519 signature is valid; seq <= 10 is rejected; the next signed patch needs `version_seq >= 11`; snapshot / rollback and nonce / seq anti-reuse pass.
- [ ] Burst tests for plain chat and for each resource-creating action follow the instructions; group rules allow at most one @Name, forbid @all, and history is context only; `safety_check_failed` and `out_of_scope` follow the contract.
- [ ] The owner sends one real message from the dashboard: 1_pending -> 2_processing -> 3_responded happens exactly once, with one result, with the `message_id` and the real claim/submit times as evidence.
- [ ] The appropriate tests in the repo have been run, and tests have been added for the adjusted parts; self-test is 30/30, with the self-test, pipeline, busy-phantom, ping-status, and wait-heartbeat groups checked as actually run in the repo.
- [ ] After the checklist passes, enable the listener, the 5 hooks, and both scheduled tasks; confirm enabled / Asia/Saigon / next run for each task. Check liveness while the web chat is closed with a test message sent by the owner, recording the real claim time.

- [ ] Deploy pack from `deploy/` installed: 5 hooks, supervisor cron body, `WORKER_PROMPT.md`, connector doc; every value via `.env`/config, no hard-coded ids/paths; `RELAY_CONNECTOR_ID` read from `.env`; User-Agent is `MuseRelayGateway/<semver> (patch_seq <seq>)` from state.
- [ ] `relay.py kill --dry-run` and `relay.py clean` (dry-run) report correctly and delete nothing; clean never touches `inbox-held/`. Command `/watcher` returns exactly `messages`/`runners`/`workers`, each with `total` plus per-state attributes.

## Report

The report includes what was done, each item PASS/FAIL with evidence, state / version / seq / snapshot and the enabled hooks, the ID / enabled state / timezone / next run of both tasks, and the points needing owner confirmation. Ask the owner about anything unclear; do not invent it.
