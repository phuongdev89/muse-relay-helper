# Relay Gateway — Operator Guide

> Vietnamese version: [GUIDE.vi.md](GUIDE.vi.md) ·
> Short version: [../README.md](../README.md)

This guide describes the local side of the Muse Relay Gateway as it
ships in version **2.0.3 / patch_seq 7 / version_seq 7**. The gateway
itself (`muse-relay.lephuong.org`) is run by Gemini ("Gehihi"); this
repo is the owner-side code: claiming, running, submitting, watching.

## 1. Architecture

```
Owner dashboard / phone
        │  message, image, video, command, patch
        ▼
muse-relay.lephuong.org  ── WebSocket bell ──▶ local WS listener
        │  (message_available / patch_available, id only)
        │  HTTP claim_message / claim_patch (30-min lease)
        ▼
local inbox (pipeline v2) ──▶ worker (one runner per wake)
        │  submit_result / submit_patch_result
        ▼
gateway ──▶ owner sees the result
```

Principles that shape everything here:

- **Bell-only WebSocket.** The WS connection never carries message
  content. A bell only says "something is available"; the client
  claims it over HTTP. (Legacy pushed-message frames are still
  accepted until the server confirms bell-only.)
- **Single host, ever.** All traffic goes to
  `muse-relay.lephuong.org`. Redirects are refused on credentialed
  requests.
- **One consumer.** One worker chat (`Relay Gateway — worker`) owns
  the inbox. Claim/save is idempotent per message id, and the first
  submit wins server-side (`409 result_already_exists` = delivered).
- **The inbox is the source of truth.** Every message lives in
  exactly one of five folders, moved by atomic `os.rename`, sidecar
  (`.meta.json`) moving with it:

  | Folder | Meaning |
  | --- | --- |
  | `0_exception/` | Unrecoverable (retries > 3, no runner, fail-safety) — needs review, never auto-deleted |
  | `1_pending/` | Claimed, not yet collected |
  | `2_processing/` | Collected by a runner (sidecar: `last_runner`, `retries`) |
  | `3_responded/` | Submitted done |
  | `4_failed/` | Submitted failed (sidecar: `failed_reason`) |

## 2. Runner lifecycle

A **runner** is one wake of the worker: a UUID, a state file in
`inbox/runner/<uuid>.json`, and a detached heartbeat loop.

```
booting → processing → idle (stay-on) → done (→ sleeping)
```

- **Boot.** The worker creates the runner (`runner-status create`),
  resets `work/turn-count.txt` to 0, writes its uuid to
  `work/runner-session.txt`, and spawns `relay.py heartbeat`
  (touches `last_heartbeat` every 10 s; stale > 15 s = dead).
- **Collect.** `collect` moves every `1_pending/` file to
  `2_processing/` in drain order (commands first, then oldest
  first), tagging each sidecar with `last_runner`. A second collect
  10 s later catches late burst arrivals.
- **Submit.** `submit_with_reclaim` saves the exact payload to
  `processing/held/<id>.json` **before** submitting, so a lost ack
  retries the *same* payload. `409 claim_expired` triggers one
  re-claim and resubmit with the new claim id; a second expiry gives
  up to `4_failed/` (`claim_expired`).
- **Stay-on.** After a batch the worker runs
  `wait-for-work.sh 600 <runner-uuid>`: every 5 s it runs
  `claim-save`, scans `1_pending/`, touches the runner file and
  `work/worker-alive.txt`, and respawns the heartbeat loop if
  missing. New work → `NEW <ids>` and another batch. 10 quiet
  minutes → sets state `done`, posts `sleeping`, exits `IDLE`.
- **Rotation.** After 50 submitted turns the waiter prints `ROTATE`;
  the worker reports and exits so the next message wakes a fresh
  worker with a clean context.

Burst merging (rev.3): pure chat messages in one thread are answered
together — the newest gets the full reply, each older one gets a
single random positive emoji (`✅ 👍 👌 🙏 ✨ 😊`). Chat that creates
resources, image/video messages, and commands are processed and
submitted separately under their own message id + claim id.

Owner commands (`stop` / `new`) are answered **in code**, never by
the worker: they are caught in the claim path and handled inline.
`stop` submits every in-flight job as `failed` /
`stopped_by_owner_stop` (the server rejects status `stopped` with
400) and kills the stay-on wait. `new` kills the wait, deletes the
old runner file, and starts a fresh runner.

## 3. Hooks

All hooks live in `~/hooks/` (`definitions/`, `scripts/`,
`state/agent-relay/`, `logs/`).

| Hook | Poll | Job |
| --- | --- | --- |
| `agent-relay-claim` | 5 s | `claim-save` (pull the server queue, up to 10/pass) + `wake-decision`: wake only when pending exists, no live runner, no 240 s boot brake, no 60 s burst suppression, and a message past its 120 s throttle |
| `agent-relay-stuck-chat` | 30 s | Wake the main chat for simple chat sitting >60 s in `1_pending/` (or `2_processing/` >240 s with a dead runner). Does **not** check whether a runner looks live — that is how a message stuck behind a ghost runner still gets answered |
| `agent-relay-watcher` | 10 s | `watcher-tick`: recover stuck `2_processing/` messages, retire idle-phantom runners, post runner stage changes to `report_progress` |
| `agent-relay-watchdog` | 120 s | Silent unless something is wrong: work older than 240 s with nobody on it, expired processing leases, a waiting patch, or WS heartbeat stale >180 s (restarts the listener) |
| `agent-relay-claim-patch` | 600 s | Claim patch envelopes |
| supervisor cron (`gateway-relay-poll`) | 5 min | `supervisor-check`; reports to the main chat only on problems. Resubmits held payloads <30 min old; deletes held payloads >24 h old |

`report_progress` failures (404 / network errors) are ignored
silently and never fail a job. Idle posts have started answering
HTTP 200; the watcher posts stages regardless, so the dashboard hears
lifecycle changes as the endpoint rolls out.

## 4. CLI reference (`relay.py`)

Run from the relay root. Full help is in the module docstring
(`relay.py`, top).

| Command | Purpose |
| --- | --- |
| `claim` / `claim-save` | Claim one message (save writes it to `1_pending/`) |
| `collect --runner-id <uuid>` | Batch-collect pending into `2_processing/` |
| `submit-result` | Submit a result (payload file or flags) |
| `recover --message-id <id>` / `recover-scan` | Recover stuck `2_processing/` messages (`--dry-run` reports only) |
| `retire-idle-phantoms` | Retire idle-phantom runners to done (`--dry-run` reports only) |
| `retire-busy-phantoms` | Retire busy-phantom runners to done (`--dry-run` reports only) |
| `production-update --message-id <id> --stage <stage>` | Record a production stage transition in the message sidecar (local only) |
| `runner-status --action create\|set\|heartbeat\|list\|delete\|alive` | Manage runner files |
| `heartbeat --runner-id <uuid>` | Background heartbeat loop (10 s) |
| `wake-decision` / `stuck-scan` / `watcher-tick` | Hook entry points (read-only except `watcher-tick`) |
| `supervisor-check` | JSON health report (read-only) |
| `prune-retention` | Delete >7 d responded/failed and >24 h dead runner files |
| `handle-command` | Handle a claimed `stop`/`new` message in code |
| `version` / `usage` | Local version JSON; subscription usage |
| `self-test` | Built-in acceptance suite (26 cases, no network) |

## 5. The watcher: wedged vs idle phantom vs busy phantom

A runner whose agent died can look alive because its detached
heartbeat loop (spawned with `setsid`, parent PID 1) keeps touching
`last_heartbeat`. Heartbeat freshness alone is **not** proof of life.
The watcher uses three separate predicates; all retire the runner to
`done`, which makes the orphan loop exit on its next tick.

**Wedged** (`_is_wedged_rec`, fix 2026-12-05, incident `244b7549`):
heartbeat fresh **and** `processing[]` empty **and** the runner still
holds ≥1 message in `2_processing/` **and** no submit for >120 s.
Recovery moves its messages back to `1_pending/` (retries += 1) and
retires it.

**Idle phantom** (`_is_idle_phantom_rec`, fix 2026-12-05, incidents
`925a37bc` / `2804c8f4`): the runner holds **nothing**, so the wedged
rule cannot see it. Flagged only when **all** of these hold:

- state `idle`, heartbeat fresh (<15 s), `processing[]` empty, holds
  nothing in `2_processing/`;
- **plus, one of:**
  - *non-current runner* (uuid ≠ `runner-session.txt`): no submit
    for >120 s. It can never be the on-duty waiter, so a stale
    non-current idle file is a leftover. The 120 s grace covers a
    handover (an old worker finishing a submit still counts).
  - *current runner*: no submit for >300 s **and**
    `worker-alive.txt` stale >60 s (the waiter touches it every 5 s)
    **and** no `wait-for-work.sh` process for it (the worker always
    passes its uuid as `$2`, so the waiter is attributable).

**Never flagged:** a live idle runner. While it waits, its waiter
keeps `worker-alive.txt` fresh; while it generates, the message is in
`processing[]`. A healthy standby sits idle the whole 600 s stay-on
with old `last_progress_at`, so progress age alone never condemns the
current runner. `worker-alive.txt` is global, so it is only used as
supporting evidence that *no* waiter is running, never to blame one
specific runner.

Integration: idle phantoms count as **not alive** (`_is_alive_rec`),
so `live_runners()` / `wake_decision()` stop reporting
`runner-on-duty` for them and the claim hook can wake a fresh runner;
`list_runners()` infers them as `gone`; `watcher_tick()` runs a
retire pass over runner files even when `2_processing/` is empty
(`recover_scan` alone cannot see them — it only iterates messages).

**Busy phantom** (`_is_busy_phantom_rec`, fix 2026-12-05, incident
`e5c050bf` / `a2b495ca`): the agent died **mid-generation** while
holding a message in `processing[]`, so neither the wedged rule
(`processing[]` must be empty) nor the idle rule (state must be
`idle`) can see it. Flagged only when **all** of these hold:

- state `processing`, heartbeat fresh (<15 s), `processing[]`
  non-empty, still holds ≥1 message in `2_processing/`;
- **no activity for >900 s**, where activity is a submit
  (`last_progress_at`, falling back to `started_at`) **or** a
  production-stage update on any held message (see below).

The 900 s threshold deliberately exceeds the 10-minute claim lease:
a live runner generating a long resource touches its production stage
before every long step (worker spec), so its signal stays fresh
inside the lease; only a dead agent goes quiet past the lease. A
false positive costs one recovery (retries += 1) and a re-claim —
the new runner reuses a `resource_ready` file instead of
regenerating — never data loss. `list_runners()` infers a busy
phantom as `stuck`; `recover_message()` retires it at recovery time
(like the wedged rule — once the messages leave `2_processing/` the
predicate can no longer see the runner) and reports reason
`runner-busy-phantom`; the watcher's retire pass covers runners
whose messages are all pinned and so never move.

**Production tracking** (same fix): every message carries a
`production` record in its sidecar —
`{output_dir, stage, updated_at, output_path, size_bytes}` —
**local only, never posted to the gateway**. `collect` pre-declares
it (`output_dir` = `~/workspace/your_files/uploads/Relay/<message_id>/`
for image/video/audio/voice, `null` for pure chat; stage `claimed`).
The worker calls `relay.py production-update --message-id <id>
--stage <stage> [--output-path <file>] [--output-dir <dir>]` at every
step and before every long step; stages are `claimed` → `generating`
→ `resource_ready` (file size recorded) → `uploading` →
`submitted`/`failed` (the last two are set automatically on submit).
A re-claimed message is resumed, not restarted, from this record:
stage `resource_ready` with the file still at `output_path` means
upload + submit only (`production_reuse_decision`); anything else
means regenerate. Messages claimed before this fix have no record
and fall back to the runner's last submit / started_at.

**Pinned message.** `a2b495ca-9576-4eac-9fc4-13ea7dc6a38c` (voice,
2026-12-05) is pinned by an explicit owner decision (takeover
refused 12:04 +07): `recover_message()` — the single choke point
every automatic recovery flows through — always refuses it
(`pinned-no-recovery`), so it never leaves `2_processing/` by any
automatic path. The pin does **not** block retiring its dead runner.
Removal needs an explicit human decision, never a watcher pass.

Signals that an agent is really dead (useful when reading the
dashboard by hand): no `wait-for-work.sh` process, `worker-alive.txt`
older than 90 s, no `runner-lifecycle.log` entries. PPID 1 alone
means nothing — heartbeat loops are detached by design even while
the agent is alive.

## 6. Operations

**Deploy.** Copy `relay.py` to the live tree
(`~/workspace/agent-relay/relay.py`) **and** to the connector copy
(`~/workspace/custom-connectors/custom.agent-relay/bin/relay.py`) —
the heartbeat loops run from the connector copy; keep the two
identical (check with `diff`). Copy `work/wait-for-work.sh` to
`~/workspace/agent-relay/work/`. Docs and tests do not need
deploying. Live deploy is a deliberate step: never deploy while a
batch is in flight, and confirm the version line afterwards
(`relay.py version`).

**Daily.** Watch the supervisor heartbeat
(`work/supervisor-heartbeat.json`): WS fresh, all 5 hooks fresh, no
pending/processing, no stuck runners. `0_exception/` must stay empty;
`inbox-held/` holds fail-safety payloads awaiting review.

**Retention.** `prune-retention` deletes >7-day files in
`3_responded/` / `4_failed/` and >24-hour dead runner files (only
when their messages have left `2_processing/`). It never touches
`0_exception/`, `1_pending/`, or `2_processing/`.

## 7. Troubleshooting

| Symptom | Likely cause | What to do |
| --- | --- | --- |
| Dashboard shows a runner "on duty" but nothing happens | Idle phantom (or wedged) runner | `relay.py retire-idle-phantoms --dry-run` to confirm, then run it for real; or let the watcher do it on its next tick. Next message wakes a fresh runner |
| Message stuck in `1_pending/` for minutes | Ghost runner blocking the claim hook (`runner-on-duty`) | Wait for the stuck-chat hook (>60 s) or fix the phantom; check `wake-decision` |
| Message stuck in `2_processing/` | Runner died mid-job (or lease expired) | Watcher recovers it to `1_pending/` (retries += 1); after 3 retries it goes to `0_exception/` |
| `409 claim_expired` on submit | Lease (~6 min for chat) ran out while the worker was cold-starting or generating | Automatic: one re-claim + resubmit with the new claim id |
| `409 result_already_exists` | A retry or a late duplicate submit | Counts as delivered; do nothing |
| Held payloads piling up | A submit failed and the payload was kept for retry | Supervisor resubmits held payloads <30 min old; >24 h old ones are deleted. `inbox-held/` (fail-safety) needs manual review |
| WS heartbeat stale >180 s | Listener died / server-side issue | Watchdog restarts the listener; check `work/ws-heartbeat.json` |
| `supervisor-check` reports `stuck runner(s)` | A `booting`/`processing` runner with a stale heartbeat | Watcher recovers its messages; the runner file is pruned after 24 h |
| Version mismatch between dashboard and code | A local fix was deployed but the gateway still reports the old seq | Expected: local fixes do not bump the version (see §8) |

## 8. Versioning policy

- **Local fixes never bump the version.** This tree stays at
  2.0.3 / patch_seq 7 / version_seq 7 until a signed patch says
  otherwise — other Muse instances have not upgraded yet.
- **Seq 8 is reserved** for the next Gemini-signed patch. Signed
  patches arrive as Ed25519 envelopes, are verified by
  `relay_patch.py` against the owner public key in
  `config/state.json`, and are applied with a snapshot + tests.
- The `self-test` and `tests/` suites must pass before any commit
  that touches `relay.py`.

## 9. Testing

```bash
python3 relay.py self-test                    # 26 cases, no network
python3 tests/test-pipeline-v2.py             # 11 acceptance tests, fake gateway
python3 tests/test-wait-heartbeat-20261205.py # 11 tests, real wait-for-work.sh
```

`test-pipeline-v2.py` and the `self-test` run entirely on `/tmp`
fixtures. `test-wait-heartbeat-20261205.py` is written for the live
tree: it locates the relay root from its own path and uses the live
`work/` and `inbox/` directories. In this repo, run it with a `HOME`
shim so every write lands inside the repo instead of the live tree:

```bash
rm -rf /tmp/wh-home
mkdir -p /tmp/wh-home/workspace/custom-connectors/custom.agent-relay/bin
ln -s "$PWD" /tmp/wh-home/workspace/agent-relay
ln -s "$PWD/relay.py" /tmp/wh-home/workspace/custom-connectors/custom.agent-relay/bin/relay.py
HOME=/tmp/wh-home python3 tests/test-wait-heartbeat-20261205.py
rm -rf inbox work/runner-lifecycle.log work/runner-session.txt \
  work/turn-count.txt work/worker-alive.txt processing inbox-held
```

(The test itself restores `runner-session.txt` / `turn-count.txt`
and deletes its test runner; the last line removes the remaining
runtime files it leaves behind. Only `work/wait-for-work.sh` is
meant to be tracked.)

## 10. Security

- `RELAY_TOKEN` lives in the Secure Vault (connector
  `custom.agent-relay`). Never in this repo, in a file, in a log, or
  in memory. `config/state.json` records this in its own note.
- Patch envelopes are verified against the owner Ed25519 public key
  before any apply. A bad signature, a reused nonce, an expired
  envelope, or a wrong direction is rejected, no state changed.
- `fail-safety` submits metadata only: a flagged message's content
  is never read, logged, or sent anywhere.
- Never commit a token, a private key, or a credential.
