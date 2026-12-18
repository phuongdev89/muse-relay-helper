# Changelog — Agent Relay Gateway helper

Change history for the relay helper (`relay.py` + docs + `config/state.json` in this repo). The current version is read from `config/state.json` (`semver` / `patch_seq`); the live build runs from `~/workspace/agent-relay/` and the connector copy lives at `~/workspace/custom-connectors/custom.agent-relay/`.
Full docs for each release: `docs/reference/RELAY_GATEWAY.md` (canonical) and `docs/reference/CONNECTOR.md`.

## [2.1.0] — 2026-12-18 (patch_seq 10)

- Split `relay.py`/`relay_patch.py` into `relay_lib/`/`patch_lib/` (thin shims).
- New `kill` / `clean` commands (cmdline-verified pids; clean dry-run by default, never touches `inbox-held/`).
- New owner command `watcher`: messages/runners/workers census by state.
- Deploy pack in `deploy/` (5 hooks, supervisor cron, WORKER_PROMPT, connector doc), all values via `.env`/config.
- `RELAY_CONNECTOR_ID` read from `.env`; User-Agent built from state semver/patch_seq (no hardcoded version).
- Async-media rescue: `generating` requires `output_dir`, `wait-output` in-turn wait, watcher rescue after `RELAY_ASYNC_OUTPUT_STALE_SECS=180`.
- Not yet included (waiting on Gemini server side): multi-submit progress, proactive submit without claim_id, `X-Muse-Id` header. Gateway unchanged still works.
- Seq 10 is used for this release; the next signed patch from Gemini must have `version_seq >= 11`.
- Self-test 30/30.

## [2.0.5] — 2026-12-17 (patch_seq 9, on `main`)

- Autonomous-flow fix released as 2.0.5/seq 9 (tag `v2.0.5-seq.9`).

## [2.0.4] — 2026-12-09 (patch_seq 8)

- Added `video_mode` for the `video` action (`validate_params`):
  - `"frames"` — reference images are start/end frames: the first image is the start frame, the second is the end frame, at most 2 images.
  - `"ingredients"` — reference images for video generation: at most 5 images, the worker may use any subset, is not required to use all of them, but must follow the prompt.
  - Without `video_mode`, the default is `"ingredients"` (changed from `"frames"` on the same day, after the first commit of this release, by the owner's order — see below).
  - Any other value, or `video_mode` on a non-video action, is rejected.
- Fixed validation-error reporting: on invalid params, a failed submit keeps the specific reason in `error` (for example `"reference_file_paths max 2 for video"`) and the constant in `error_code` (`"invalid_params"`, `"recipient_mismatch"`, `"invalid_command"`) — previously it returned only the constant, so the gateway did not know what to fix. Applied in all 3 places: `do_claim`, `handle_command_message`, `handle-command`.
- Self-test 28/28 (new: `video-mode` 9 cases, `invalid-params-detail` 3 cases).
- Commits: `d79a390` (first build: default `frames`) + the commit switching the default to `ingredients` (see `git log`). Both pushed to `main`.
- Note: seq 8 is fully used for this release (the owner's direct order, replacing the 05/12 rule of keeping seq 8 for Gemini's signed patch). The next signed patch from Gemini must have `version_seq >= 9`.

## [2.0.3] — 2026-12-05 (patch_seq 7)

- Pipeline v2: 5-folder status inbox (`0_exception/` `1_pending/` `2_processing/` `3_responded/` `4_failed/`), `collect` batches by drain-order, removed the `acquire` command.
- Fixed the stay-on heartbeat: `wait-for-work.sh` touches the runner file itself, respawns a missing heartbeat loop, and sets state idle/sleeping + posts `report_progress` itself.
- Phantom-runner detection: wedged / idle phantom / busy phantom (based on `last_progress_at`, not PPID), recovering messages and retiring runners.
- Production tracking (`claimed` → `generating` → `resource_ready` → `uploading` → `submitted`/`failed`).
- `X-Status` Live/Sleep header on the WS handshake, ping, and every HTTP call with version headers; WS ping carries `relay_version` / `patch_seq` / `status`.
- New watcher (a separate hook, poll 10s, `relay.py watcher-tick`).

## [2.0.2] — 2026-12-03 (patch_seq 6)

- Owner commands `stop` / `new` for the `command` action (claimed and handled before all other messages, never handed to the worker).
- `drain-order`: command messages first, then regular messages, oldest first in each group.

## [2.0.1] — 2026-12-02 (patch_seq 5)

- Supervisor cron `gateway-relay-poll` (5 minutes) + `supervisor-check`: diagnoses WS heartbeat, hooks, inbox, runners, retention, held payloads, and waiting patches; reports to the main chat only on incidents.

## [2.0.0] — 2026-12-02 (patch_seq 4)

- Direct cutover from 1.1.2/seq3 to the relay gateway `muse-relay.lephuong.org` (WebSocket bell-only + HTTP claim, file upload through the gateway returning `gw://<uuid>/<name>`), with no intermediate OTA. Baseline snapshot `4-2.0.0` was created at cutover.
