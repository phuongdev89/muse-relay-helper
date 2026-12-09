# Relay Pipeline v2 (semver 2.0.3, patch_seq 7) — Design Spec

- **Date:** 2026-12-04
- **Status:** Direction approved 23:31 on 4 Dec — Phương asked for a patch prompt + an endpoint prompt (both prompts were written and already used; the current prompt lives in `../prompts/`).
- **Design authors:** Phương (proposed on the evening of 2026-12-04) + Phú (reviewed, fixed 5 points)
- **Scope:** only the message flow of Relay Gateway 2.0.2. The patch queue
  (`patches/inbox`, hook `agent-relay-claim-patch` polling every 600s) stays unchanged, untouched.
- **Related docs:** `RELAY_GATEWAY_PROMPT_rev6.md` (current rules),
  report_progress spec of 2 Dec (dropped, no longer in the repo),
  `~/hooks/definitions/agent-relay-claim.json` (current worker prompt),
  `~/hooks/scripts/agent-relay-claim.sh` (claim hook, 5s poll).

---

## 1. Background — why a rebuild was needed

Incident on the evening of 2026-12-04 (message "alo em" `c29f066c`, 20:34):
the message was stuck for 14+ minutes with no reply. Investigation found
3 root causes:

1. **A lock with no expiry.** `acquire_processing` (`relay.py` ~line 253)
   only checked whether the `.processing.json` file existed — it did not
   check its age, nor whether its owner was still alive or already dead.
   The first runner acquired it and then vanished (unclear why, no log),
   the `.processing.json` file locked forever, and every later runner got
   `acquired=false` and stopped silently.
2. **Race at boot.** A runner takes 2–4 minutes to boot before running
   its first `acquire` command. Meanwhile the file is still `1.json`, so
   the hook still sees a pending message; the 120-second throttle expired
   before the first runner could acquire → the hook woke a second runner
   for the same message.
3. **Silent runner + escalation that never reached the owner.** When the
   worker stopped at `acquire=false` it stopped silently without
   reporting. The stuck report at 20:40:47 sat in the main chat as a
   hidden handoff, and Phương never saw it.

Measurements from that evening (used for every threshold in this spec):

- The actual claim lease for a chat message is only **~6 minutes** (3
  messages measured: `7ab0ff15` 20:27:46 → expired 20:33:14;
  `c29f066c` 20:34:30 → expired 20:40:58; `70559708` 20:52:16 →
  expired 20:59:15). Note: the old report_progress spec (dropped)
  recorded a 30-minute lease — that number does not match the actual
  measurements, and needs to be confirmed with Gemini during
  implementation.
- Worker cold-start **2–3 minutes**; hook wakes spaced ~2 minutes apart
  (120s throttle + 60s burst block).

## 2. Design goals

- Every message has a **visible state** (folder = state), with no more
  state hidden in file suffixes or inside the worker's head.
- When a runner dies, its message **recovers by itself** back to pending,
  with a retry limit, no infinite loops, no human intervention needed.
- The worker only takes work **once it is ready**, collecting the whole
  batch at once — no more race at boot.
- Keep the hook thin: only poll + wake + read state. Every state
  transition lives in `relay.py` (new subcommands), so it can be tested.

**Unchanged, kept as-is:** burst-merge rule rev.3 (only pure chat
messages merge into one shared reply, older ones get 1 emoji;
resource-creating messages and image/video/command messages are handled
separately with their own message_id + claim_id); routing by @mention
only; `submit_with_reclaim` (409 `claim_expired` → re-claim once, then
submit again; 409 `result_already_exists` → do not submit again); the
`fail-safety` path (if an inbox read gets flagged, use the sidecar, not
the content already read); 10-minute stay-on after each burst; runner
rotation after 50 submitted turns; `X-Worker-Chat-Id` /
`X-Runner-Id` headers on every submit.

## 3. State machine — 5 folders in the inbox

Root folder: `~/workspace/agent-relay/inbox/` (location unchanged). Inside:

| Folder | Meaning | Who writes into it | Who moves out of it |
|---|---|---|---|
| `0_exception/` | Stuck message with unclear cause, needs a human to look at it | Hook (recovery) | Human (manually), after reviewing |
| `1_pending/` | Claimed message, waiting for the worker | WS listener, claim hook | Worker (when collecting a batch) |
| `2_processing/` | Message being processed by 1 runner | Worker (when collecting a batch) | Worker (done → 3/4); hook (runner dead → 1_pending) |
| `3_responded/` | Submitted successfully (done) | Worker after a successful submit | Supervisor cleans up after 7 days |
| `4_failed/` | Submitted failed, or a known error (safety/timeout/lease) | Worker after a failed submit | Supervisor cleans up after 7 days |

General rules (full rules: RELAY_GATEWAY.md §2, [PIPELINE V2]): a message
lives in exactly 1 folder at a time; every transition is an atomic
`os.rename` within the same filesystem, with the `.meta.json` sidecar
moving along; new file writes are atomic + idempotent (if it already
exists in any folder, do not overwrite); `retries` in the sidecar
increments each time the message recovers to `1_pending/`;
`retries > 3` → `0_exception/` (guards against a poison message
killing runners in an infinite loop).

### State transition diagram

```
gateway ──claim──> 1_pending ──worker collects batch──> 2_processing
                                              ├─ submit done ──> 3_responded
                                              ├─ submit failed / known error ──> 4_failed
                                              └─ runner dead (hook detects) ──> 1_pending (retries+1)
                                                                                 └─ retries > 3 ──> 0_exception
0_exception ──human reviewed──> 1_pending (retry) or delete manually
3_responded / 4_failed ──supervisor, after 7 days──> delete
```

## 4. File formats

### 4.1 Message file — `<message_uuid>.json`

Keep the current claim JSON content as-is (the full claim returned by
the gateway). It lives in the matching state folder, with no more
`.processing.json` suffix.

### 4.2 Sidecar — `<message_uuid>.meta.json`

Travels with the message file through every folder. Keep the current
fields (`message_id`, `claim_id`, `action`, `thread_id`,
`claim_expires_at`), plus:

- `retries`: number of times it has recovered to `1_pending` (default 0).
- `last_runner`: uuid of the most recent runner that processed this message (for tracing).
- `failed_reason`: reason for entering `4_failed` (`safety` / `timeout` /
  `claim_expired` / `submit_failed` / ...).

### 4.3 Runner state file — `runner/<uuid>.json`

New folder: `~/workspace/agent-relay/inbox/runner/` (placed next to the 5
state folders so the hook scans one place). **Created by the runner
itself once it has finished booting; the hook only reads.**

```json
{
  "uuid": "<runner uuid>",
  "state": "booting | idle | processing | done",
  "worker_chat_id": "<worker-chat-id>",
  "started_at": "<ISO 8601>",
  "stay_on_pid": "<pid of the wait-for-work.sh process, if any>",
  "last_heartbeat": "<ISO 8601, touched again every 10s>",
  "processing": ["<message_id being processed>", "..."],
  "submitted_count": 0
}
```

- `last_heartbeat` is the **only liveness source** the hook uses to
  decide whether a runner is still alive or dead. `stay_on_pid` is only
  extra information, never used as a kill condition (see §8.3).
- The runner deletes its own file when it exits for good (after stay-on
  IDLE or ROTATE). If a runner dies unexpectedly, its file remains with
  a stale `last_heartbeat` — the hook uses that to recover the message.

### 4.4 Runner states — 4 self-reported + 2 inferred by the watcher

The runner writes `state` into `runner/<uuid>.json` itself whenever it
changes stage (only on stage change; the 10s heartbeat loop only
touches `last_heartbeat`, never `state`):

| State | Meaning | Who writes/infers it |
|---|---|---|
| `booting` | Just woken, loading context, not yet collecting messages | Runner (writes as soon as the session is up) |
| `idle` | Ready, on duty (stay-on), no message being processed | Runner |
| `processing` | Processing messages, with the `message_id` list in the state file | Runner |
| `done` | Finished (10 minutes on duty elapsed or 50 turns reached), about to exit; the watcher cleans up the file afterwards | Runner |
| `stuck` | Heartbeat not updated for over 15s while `booting`/`processing` | Watcher infers it (a stuck runner cannot report itself) |
| `sleeping` | No files in `runner/` **and** no wake record in the last 4 minutes — the system is sleeping, not dead | Watcher infers it |

Cold-start note: during the 2–4 minute boot, the runner has not yet
written its state file. The watcher infers `booting` from the hook's
wake record: if it woke under 4 minutes ago and no file is seen yet,
treat it as `booting` and do not wake again; if over 4 minutes have
passed and still no file, treat that wake as failed and wake again. If
`1_pending` has messages while the system is `sleeping`, that is
exactly the signal for the hook to wake a runner.

## 5. Claim flow — both WS and hook write to `1_pending/`

### 5.1 WS listener (bell)

No change in principle, only the write destination changes:
`_ws_on_bell` receives the `message_available` bell → HTTP
`claim_message` (`do_claim(save=True)`) → writes `<id>.json` + sidecar
into **`1_pending/`**. Dedup across all 5 folders; if it already
exists anywhere, skip it, do not overwrite. The WS **does not** wake
the worker — that is the hook's job (§8). (RELAY_GATEWAY.md §2.)

### 5.2 Claim hook (5s poll)

`agent-relay-claim.sh` keeps its 5s poll rhythm and claim-save of at
most 10 messages per round (burst), writing to `1_pending/`, with
dedup across all 5 folders. After claiming, the hook does **not** wake
immediately if a live runner already exists (wake rules §8.1). The
current brakes stay unchanged: 60s burst block after any wake, 120s
throttle per message. (RELAY_GATEWAY.md §2.)

### 5.3 Simultaneous claim race (WS vs hook)

The WS and the hook can claim at the same time. The gateway is the
referee: the second claim for the same message will receive a
different message or null (queue exhausted). Locally, file writes are
atomic + idempotent (§3), so both sides writing the same message_id
cannot create a duplicate.

## 6. Worker flow — collect the batch once ready

This is the core change from the current behaviour (current: acquire
one message at a time as soon as it wakes; v2.1: collect the whole
batch after booting). Full rules: RELAY_GATEWAY.md §2 ([PIPELINE V2],
[STAY-ON], [BATCHING]).

1. **Wake:** the hook wakes the worker chat, with the `message_ids`
   list. The worker boots for 2–4 minutes as before — during this time
   the hook does **not** wake another runner: a 240s boot brake from
   the first wake for the same batch (§8.1), recorded in
   `~/hooks/state/agent-relay/` like the other brakes.
2. **Create runner:** once booted, the runner creates a new UUID,
   writes `runner/<uuid>.json` (initialising `last_heartbeat` =
   creation time), and resets `work/turn-count.txt` to 0.
3. **Start the background heartbeat:** the runner spawns a background
   loop that touches `last_heartbeat` every **10 seconds**. **Do not
   rely on the agent remembering to touch it by hand** — an agent in
   the middle of a long step will not touch anything.
4. **Collect the batch:** the runner lists every file in `1_pending/`,
   sorts by `drain-order` (`stop`/`new` commands first, the rest oldest
   first), then **moves each file to `2_processing/`** by rename
   (sidecar included). A file that has already vanished is silently
   skipped, no error. After this step the hook no longer sees pending
   messages in `1_pending/`, so it wakes no more runners — the boot
   race is gone.
5. **Process one by one:** for each message in `2_processing/`: update
   `processing` in `runner/<uuid>.json`; work by the current rules
   (read `group.system_prompt`, burst-merge, @mention routing, upload
   files via `relay.py upload-file`, name them
   `yyyy-mm-dd_hh-mm-ss_<slug>`). Submit exactly once with
   `submit-result` before `claim_expires_at`; 409 `claim_expired` →
   re-claim once, then submit again; 409 `result_already_exists` → do
   not submit again, treat as done.
6. **Outcome per message:** submit `done` → `3_responded/`; submit
   `failed` or a known error → write `failed_reason` into the sidecar,
   `4_failed/`; runner dies mid-way → the message stays in
   `2_processing/`, and the hook recovers it per §8.2.
7. **Stay-on (unchanged from rev.5, only the scan target changes):**
   after finishing a burst, the runner runs `wait-for-work.sh 600` —
   scanning **`1_pending/`** every 5s, touching the heartbeat each
   loop, handling a new burst and then going straight into another
   600s round; on IDLE it reports one line and exits (deleting its own
   `runner/<uuid>.json`); on ROTATE (50 submitted turns reached) it
   reports and exits. Do not delete `worker-alive.txt` on exit.

## 7. Heartbeat & liveness — 10s / 15s

- **Beat:** the background loop touches `last_heartbeat` every **10 seconds** (§6.3).
- **Death threshold:** `now - last_heartbeat > 15 seconds` (10s cycle + 5s tolerance) means the runner is dead/stuck. The hook polls every 5s, so detection takes at most ~20 seconds after the runner dies.
- **Why 15s is safe:** the heartbeat is touched by the background loop, independent of the agent. A runner doing a long render still touches it steadily, so over 15s without a touch means the background process died with the runner — the runner is really dead, not just slow.
- **Why not PID:** a runner is an agent session, not an ordinary process; the hook cannot `kill` it by PID, and the PID changes after every VM replacement. The PID is only recorded as extra tracing info.
- **(Fix 2026-12-05) The background loop is not the only heartbeat source:** see §16 — during stay-on, `wait-for-work.sh` touches the runner file itself every 5s and respawns a missing loop; the watchdog hook respawns a missing loop for a live runner (only when worker-alive.txt is fresh <90s). The 15s threshold does NOT change.

## 8. Hook — keep it thin, 3 jobs

The hook (`agent-relay-claim.sh`, 5s poll) does only 3 things. Every
state transition calls a new `relay.py` subcommand (so it can be
tested); no long logic written in bash.

### 8.1 Wake — when to wake the worker

Wake when **all 3** conditions hold: (1) there are files in
`1_pending/`; (2) no live runner exists — no `runner/<uuid>.json` with
a fresh `last_heartbeat` (< 15s), **and** not within 240s of the most
recent wake for the same batch (boot brake, §6.1); (3) not burst-blocked
(60s) and the message is not throttled (120s). (RELAY_GATEWAY.md §2.)

### 8.2 Recovery — recovering stuck messages

Each poll round, the hook scans `2_processing/`: read `last_runner`
from the sidecar → if the runner is alive (fresh heartbeat, not stuck),
skip it; if the runner is dead (heartbeat over 15s) or the runner file
is gone → call `relay.py recover --message-id <id>` (back to
`1_pending/`, `retries += 1`, clear `last_runner`); a phantom-stuck
runner (wedged — heartbeat still fresh because the orphaned heartbeat
loop keeps running, but the agent is dead: see §17) → recover it like
a dead runner, and retire that runner (state done); `retries > 3` →
`0_exception/` (`failed_reason: retry_exceeded`). A message in
`2_processing/` with no `last_runner` in its sidecar → `0_exception/`
for a human to look at, no automatic retry. (RELAY_GATEWAY.md §2.)

### 8.3 Do not kill runners

Phương's original design had a step "alive but PID does not match →
kill the runner". **Drop this step**, and reclaim the lock instead:

- Reason: there is no way to `kill` an agent session by PID; killing
  the wrong runner mid-work would cause duplicates and lost results.
- Replacement: when the old runner is dead (heartbeat over 15s), the
  hook only moves its message back to `1_pending/` (reclaiming the
  lock). If the old runner is actually still alive and submits later,
  the gateway returns 409 `result_already_exists` (already handled in
  `submit_with_reclaim`) — no risk of duplicate results. Any message
  the old runner already submitted successfully has its file in
  `3_responded/`, and the hook no longer touches it.

## 9. Error classification → `4_failed` or `0_exception`

| Situation | Destination | Notes |
|---|---|---|
| Submit `done` | `3_responded/` | |
| Submit `failed` (known error: safety, timeout, lease expired after 1 re-claim) | `4_failed/` | `failed_reason` in the sidecar |
| Inbox read flagged by safety → `fail-safety` path | `4_failed/` | Rule unchanged: use nothing from the flagged read |
| Runner dead, `retries ≤ 3` | `1_pending/` (recover) | `retries += 1` |
| Runner dead, `retries > 3` | `0_exception/` | Poison message, needs a human |
| Message in `2_processing/` with no `last_runner` | `0_exception/` | Stuck for unclear reason |
| Message in `0_exception/` already reviewed | `1_pending/` (retry) or delete manually | Only a human does this; the hook never moves it itself |

Full rules: RELAY_GATEWAY.md §2 ([PIPELINE V2]).

## 10. Posting runner status — decided: build an endpoint (23:31 on 4 Dec)

Phương decided to build the endpoint `POST /functions/v1/report_progress`
on Gemini's side (the report_progress spec of 2 Dec, dropped then
reopened because of delay concerns; the file is no longer in the repo).
The prompt for Gemini is already written (prompt 2, old file moved out
of the repo): the watcher posts runner status every 10s (with
`runner_id`, `stage`, `last_heartbeat`, and the list of messages being
processed); the gateway displays exactly the status it was given, and
does NOT release the claim as soon as it sees stuck — it only releases
the claim after 5 minutes with no report at all, in case the watcher is
dead too. Recovery (§8.2) still works using only local files, so it
does not depend on this endpoint — the endpoint only serves display and
early claim release.

Before the endpoint exists: `runner/<uuid>.json` is itself the status
record; the hook and supervisor read it to decide wake/recovery. The
dashboard cannot see local files, so Phương only sees the final result
via submit.

## 11. Retention & cleanup

- `3_responded/` and `4_failed/`: the supervisor (cron
  `gateway-relay-poll`, every 5 minutes) deletes files older than
  **7 days**. (Currently the supervisor deletes held files older than
  24h; the new rule extends this to 7 days so traces remain available.)
- `0_exception/`: **never auto-deleted**; only a human reviews and cleans it manually.
- `runner/`: a runner that has exited for good deletes its own file; a
  dead runner's file is deleted by the supervisor after 24h (after all
  its messages have been recovered).
- `1_pending/` / `2_processing/`: never auto-deleted (the messages have no outcome yet).

(RELAY_GATEWAY.md §2, [SUPERVISOR] and [PIPELINE V2].)

## 12. Open questions — verify BEFORE building

1. **Recovering a message does NOT re-claim — but what if the lease expires at submit time?**
   To be clear: moving a message from `2_processing` back to
   `1_pending` is only a local file move, keeping the same claim_id —
   recovery re-claims nothing. Death detection only takes ~15–20s, so
   for a chat message (lease ~6 minutes) there is still plenty of time
   to submit with the old claim_id. The remaining question is only:
   what if the lease has already expired at submit time — the server
   returns 409 `claim_expired`, then `submit_with_reclaim` re-claims
   (it claims the head of the queue, which may be a different message)
   and submits again with the new claim_id — does that match? Incident
   `d15735fa` (2 Dec) suggests the re-claim returns null. **Test:**
   create 1 test message, claim it, let the lease expire, try
   submitting with the old claim_id, and record the server's response.
2. **Is the actual chat lease 6 minutes or 30 minutes?** The 3
   messages measured on the evening of 4 Dec were all ~6 minutes; the
   2 Dec spec says 30 minutes. Gemini needs to confirm the correct
   number — it decides whether a long job can be redone within one
   lease.
3. **Status-posting destination** (§10) — waiting for Phương to decide.

## 13. Migration & rollout

1. **Snapshot** all of `~/workspace/agent-relay/` (code + inbox + work)
   and `~/hooks/scripts/agent-relay-claim.sh` +
   `~/hooks/definitions/agent-relay-claim.json` before touching
   anything. (Rule: never change the live relay path without a
   snapshot and without Phương's order.)
2. **Implement in `relay.py`:** new subcommands `collect` (collect batch
   `1_pending` → `2_processing`), `recover` (recover stuck messages),
   `runner-status` (read/write `runner/<uuid>.json`), `heartbeat` (10s
   background loop). Change `claim-save` / `do_claim` to write into
   `1_pending/`; change `submit-result` to move files to
   `3_responded/`/`4_failed/` instead of deleting; change
   `drain-order` to scan `1_pending/`; change `supervisor-check` per
   the retention rules in §11. Gradually remove the old
   `.processing.json` code (function `acquire_processing` replaced by
   `collect`).
3. **Hook:** add a recovery branch (§8.2) + new wake rules (§8.1) +
   240s boot brake to `agent-relay-claim.sh`; call `relay.py`
   subcommands instead of handling files in bash.
4. **Worker prompt** (`agent-relay-claim.json`): replace step 1
   "acquire one message at a time" with "collect the batch" (§6); add a
   step to create `runner/<uuid>.json` + start the background
   heartbeat; `wait-for-work.sh` changes its scan target to
   `1_pending/`.
5. **Test locally** per the §14 checklist, on fake messages, with the
   real hooks switched off (rule for testing hooks with fake files:
   switch off all inbox-scanning hooks first).
6. **Cutover:** pick a moment when the inbox is empty (late at night,
   no jobs running), move the remaining files from the flat inbox into
   `1_pending/` (sidecars included), and switch on the new hook.
   **Rollback:** restore the snapshot and move the files back to the
   flat inbox.

## 14. Acceptance tests (run locally before cutover)

1. Send 1 chat message: it goes `1_pending` → `2_processing` →
   `3_responded` correctly, and the dashboard receives the result
   exactly once.
2. Kill a runner mid-way (no submit): within ~20s the hook detects it,
   the message returns to `1_pending`, a new runner redoes it and
   submits OK; no duplicate results.
3. A poison message kills the runner 4 times in a row: after the 3rd
   time it goes to `0_exception/`, no more retries, no more worker
   wakes.
4. Send 3 chat messages in the same thread within ~10s: only 1 wake,
   1 runner collects all 3, burst-merge follows the rules (newest
   message gets the full reply, each older message gets 1 emoji).
5. Send `stop`/`new` commands mixed into a batch of ordinary messages:
   the commands are processed first (drain-order).
6. Two runners collect the same batch: each message enters
   `2_processing/` for exactly 1 runner; the other runner sees an
   empty `1_pending/` and exits quietly, no error.
7. A message whose lease expires during the redo: submit gets 409
   `claim_expired` → re-claim once → submit again OK; past 1 re-claim
   it goes to `4_failed/`.
8. An old runner comes back to life and submits after the new runner:
   it gets 409 `result_already_exists`, no duplicate result is created.
9. A message flagged by safety: goes to `4_failed/` via the
   `fail-safety` path, without exposing the content already read.
10. A file in `3_responded/` older than 7 days: the supervisor deletes
    it; a file in `0_exception/` older than 7 days: the supervisor
    does **not** delete it.

## 15. Out of scope (not done in v2.1)

- The patch queue (`patches/inbox`, `claim_patch`,
  `submit_patch_result`) stays unchanged.
- WS listener, bell mechanism, auth/token: unchanged.
- File upload (`upload-file`, `gw://`) and submit: unchanged, only the
  file-move step after submit changes (delete → move to
  `3_responded/`/`4_failed/`).
- The `report_progress` endpoint is built in parallel on the gateway
  side per prompt 2 of the prompts sent to Gemini (not part of this
  client patch).

## 16. Fix 2026-12-05 (version 2.0.3) — stay-on heartbeat + lifecycle posts

Root cause: the background heartbeat loop the worker spawns at boot is
fire-and-forget (`nohup ... &`, no verification, no log, no restart) —
in practice it did NOT run during runner a1990f6c's stay-on wait, so
supervisor-check flagged stuck + sleeping falsely (01:04 and 01:08 on
2026-12-05, both verified as false alarms). Fix: `wait-for-work.sh`
takes an extra runner uuid ($2, falling back to runner-session.txt but
ONLY when a runner file exists for that uuid — the `new` command writes
a new uuid there before any runner file exists), touches the runner
file itself every 5s while waiting, respawns a missing heartbeat loop
(setsid nohup, checked every ~30s), sets state idle + posts
report_progress stage idle when entering the wait, and sets state done
+ posts stage sleeping when exiting cleanly after an IDLE wait (ROTATE
only sets done; NEW changes nothing — collect sets processing).
`heartbeat_loop` tolerates transient read/touch errors (it only exits
after 3 consecutive failed reads). The watchdog hook respawns a missing
heartbeat loop for a live runner (only when worker-alive.txt is fresh
<90s). All lifecycle posts are logged to work/runner-lifecycle.log.
The 15s stuck threshold and the sleeping rules do NOT change; the
watcher still reports inferred stuck/sleeping as a backstop. The
report_progress endpoint still waits on Gemini server-side — the new
posts are best-effort only until the endpoint exists.

New acceptance tests (tests/test-wait-heartbeat-20261205.py, hooks OFF during the test):

11. Simulated stay-on wait of ≥60s with a test runner: the
    last_heartbeat age in the runner file stays <15s throughout the
    wait (measured every 5s); the background heartbeat loop is
    respawned when missing.
12. Clean exit after an IDLE wait: report_progress stage `sleeping` is
    called exactly once with the correct runner_id (recorded by the
    simulated gateway), the runner file is in state done; entering the
    wait posted stage `idle` once.
13. No regression in message handling: self-test +
    test-pipeline-v2.py 10/10 pass after the change;
    collect/submit/drain-order unchanged.

## 17. Fix 2026-12-05 (version 2.0.3) — detecting phantom runners (wedged) in the watcher scan

Root cause: the watcher's recovery scan relied on a single signal — the
heartbeat in the runner file. The heartbeat loop is a detached process
(`setsid nohup`, PPID 1 from the moment it spawns), so when the agent
dies it keeps living and keeps touching the runner file every 10s —
the phantom runner looks alive forever, the watcher skips its messages,
and the message stays stuck in `2_processing/` indefinitely. A real
incident: runner 244b7549 collected 2 messages at 10:14, delivered the
image at 10:19:44, then vanished; voice message 769c1bc5 sat still
until 10:29, its lease expiring at 10:24:24. (The voice message was
ultimately saved by the watchdog relay-processing-expired path, after
the orphaned heartbeat loop died by itself at ~10:29 and let the
heartbeat go stale — not by the watcher. Had that loop not died by
itself, the message would still be stuck. This was the second phantom
of the same kind, after ec56bd5f that morning.)

Fix (keeping 2.0.3/seq 7, no version bump):
- The runner also records `last_progress_at` (initialised when the
  runner is created, updated each time a message is submitted in
  `note_submit_done`).
- New function `is_runner_wedged(uuid)`: heartbeat fresh BUT
  `processing[]` empty, the runner still holds ≥1 message in
  `2_processing/`, and no progress for >120s
  (`WEDGED_NO_PROGRESS_SECS`). A runner genuinely working never
  satisfies all three (while generating, the message is in
  `processing[]`; the gap between two messages is only a few seconds).
- `is_runner_alive` returns False when wedged (plus a done-state
  guard); `live_runners` and `list_runners` (inferred stuck) share one
  predicate, so the wake decision, stuck scan, supervisor-check, and
  the Space all see a phantom runner as dead. `recover_message`
  recovers a phantom runner's messages like a dead runner's (reason
  `runner-wedged`) and retires that runner (state done) so the
  orphaned heartbeat loop exits.
- Do not use PPID as a signal: the heartbeat loop is spawned with
  `setsid`, so its PPID is 1 even while the agent is still alive.

New acceptance tests (self-test, `phantom-wedged` section): a simulated
phantom runner (fresh heartbeat, empty processing, holding 1 message,
last progress 300s ago) → wedged, not alive, not in live_runners,
inferred stuck, dry-run recover proposes a move to `1_pending`, real
recover moves the message + retires the runner to done. Two negative
cases: a runner actually working (processing holds a message) and a
runner holding no messages are both NOT wedged and still alive.
Results: self-test 23/23, test-pipeline-v2.py 10/10,
test-wait-heartbeat-20261205.py 11/11.

Still open (not done in this fix): if the agent dies DURING generation
(the message still sits in `processing[]`, never submitted), the
empty-processing condition cannot catch it — a separate long time
threshold is needed for that case.


---

*This spec is a draft for Phương to approve. All numbers (10s heartbeat, 15s death threshold, 240s boot brake, max 3 retries, cleanup after 7 days) come from the actual measurements on the evening of 4 Dec and from Phương's proposals that evening — adjustable at approval time.*
