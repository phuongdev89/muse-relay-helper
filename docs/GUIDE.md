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

Full rules for the five folders, the claim flow, and the watcher live
in RELAY_GATEWAY.md §2 ([PIPELINE V2], [SUPERVISOR]); this guide keeps
the operator view.

## 2. Runner lifecycle

A **runner** is one wake of the worker: a UUID, a state file in
`inbox/runner/<uuid>.json`, and a detached heartbeat loop.

```
booting → processing → idle (stay-on) → done (→ sleeping)
```

Full rules live in RELAY_GATEWAY.md §2 ([PIPELINE V2], [STAY-ON],
[HEADERS]) and §6 (retry):

- **Boot.** `runner-status create` writes the runner file, resets
  `work/turn-count.txt` to 0, records the uuid in
  `work/runner-session.txt`, and spawns `relay.py heartbeat`
  (10 s touch; stale > 15 s = dead).
- **Collect.** `collect` moves `1_pending/` to `2_processing/` in
  drain order (commands first, then oldest first); a second collect
  10 s later catches late burst arrivals.
- **Submit.** The payload is saved to `processing/held/` before
  submitting, so a lost ack retries the *same* payload; one
  re-claim on `409 claim_expired`, then `4_failed/`.
- **Stay-on / rotation.** After a batch the worker waits up to
  10 quiet minutes (`wait-for-work.sh 600`), then exits `IDLE`;
  after 50 submitted turns the waiter prints `ROTATE` and the
  worker exits so the next message wakes a fresh worker.

Burst merging (rev.3) and owner commands (`stop` / `new`) follow
RELAY_GATEWAY.md §2: pure chat in one thread is answered together
(newest gets the full reply, older ones get one random emoji);
resource-creating chat, image/video, and commands are submitted
separately; `stop` / `new` are answered in code, never by the
worker.

## 3. Hooks

All hooks live in `~/hooks/` (`definitions/`, `scripts/`,
`state/agent-relay/`, `logs/`).

| Hook | Poll | Job |
| --- | --- | --- |
| `agent-relay-claim` | 5 s | `claim-save` (up to 10/pass) + `wake-decision` — wake only when pending exists and no live runner (RELAY_GATEWAY.md §2) |
| `agent-relay-stuck-chat` | 30 s | Wake the main chat for simple chat >60 s in `1_pending/` (or `2_processing/` >240 s, dead runner). Does **not** check whether a runner looks live — that is how a message stuck behind a ghost runner still gets answered |
| `agent-relay-watcher` | 10 s | `watcher-tick`: recover stuck `2_processing/` messages, retire phantom runners, post runner stage changes to `report_progress` (RELAY_GATEWAY.md §2) |
| `agent-relay-watchdog` | 120 s | Silent unless something is wrong (RELAY_GATEWAY.md §2, [SUPERVISOR], and §9) |
| `agent-relay-claim-patch` | 600 s | Claim patch envelopes (RELAY_GATEWAY.md §4) |
| supervisor cron (`gateway-relay-poll`) | 5 min | `supervisor-check`; reports only on problems; held-payload rules in RELAY_GATEWAY.md §2 |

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
The watcher uses three predicates — full definitions in
RELAY_GATEWAY.md §2 ([PHANTOM RUNNERS + PRODUCTION TRACKING]);
design rationale and incident history in PIPELINE_V2_SPEC.md §17:

- **Wedged**: heartbeat fresh, `processing[]` empty, still holds
  ≥1 message in `2_processing/`, no submit for >120 s.
- **Idle phantom**: state `idle`, holds nothing, heartbeat fresh,
  `processing[]` empty — plus no submit for >120 s (non-current
  runner) or >300 s with stale `worker-alive.txt` and no waiter
  (current runner). A healthy standby is never flagged: its waiter
  keeps `worker-alive.txt` fresh, and progress age alone never
  condemns the current runner.
- **Busy phantom**: state `processing`, `processing[]` non-empty,
  still holds a message, but no submit and no production-stage
  touch for >900 s. A false positive costs one recovery
  (retries += 1); the new runner reuses a `resource_ready` file
  instead of regenerating.

All three retire the runner to `done`, which makes the orphan loop
exit on its next tick. Idle phantoms count as **not alive**, so
`live_runners()` / `wake_decision()` stop reporting `runner-on-duty`
and the claim hook can wake a fresh runner; `watcher_tick()` runs a
retire pass over runner files even when `2_processing/` is empty.

**Production tracking** (same fix; full rules in RELAY_GATEWAY.md
§2): every message carries a local-only `production` record in its
sidecar — `{output_dir, stage, updated_at, output_path, size_bytes}`
— stages `claimed` → `generating` → `resource_ready` → `uploading`
→ `submitted`/`failed`. The worker calls `production-update` at
every step and before every long step; a re-claimed message at
`resource_ready` with the file still at `output_path` is resumed
(upload + submit only), not regenerated.

**Pinned message.** `<pinned-message-id>` (voice,
2026-12-05) is pinned by an explicit owner decision (takeover
refused 12:04 +07): `recover_message()` always refuses it
(`pinned-no-recovery`), so it never leaves `2_processing/` by any
automatic path. The pin does **not** block retiring its dead runner.
Removal needs an explicit human decision.

Signals that an agent is really dead (useful when reading the
dashboard by hand): no `wait-for-work.sh` process, `worker-alive.txt`
older than 90 s, no `runner-lifecycle.log` entries. PPID 1 alone
means nothing — heartbeat loops are detached by design even while
the agent is alive.

## 6. Operations

**Configure (.env).** Before deploying, copy `.env.example` to
`.env` (repo root for tests, `~/workspace/agent-relay/.env` for the
live tree) and fill in your own values. Only `.env.example` is
committed; `.env` is gitignored. Precedence: real environment >
`.env` > `config/state.json` (identity fallback only) > built-in
default (tunables only). Never put `RELAY_TOKEN` in `.env`.

**Deploy.** Copy `relay.py` to the live tree
(`~/workspace/agent-relay/relay.py`) **and** to the connector copy
(`~/workspace/custom-connectors/custom.agent-relay/bin/relay.py`) —
the heartbeat loops run from the connector copy; keep the two
identical (check with `diff`). Copy `work/wait-for-work.sh` to
`~/workspace/agent-relay/work/`. Docs and tests do not need
deploying. Live deploy is a deliberate step: never deploy while a
batch is in flight, and confirm the version line afterwards
(`relay.py version`).

**Monitoring space.** The live dashboard ("Giám sát Relay") lives in a
separate repo, https://github.com/phuongdev89/muse-webapp-relay-watcher
— this helper only links to it. Deploy that repo, then enable the
scheduled task **Relay watcher** (cron id `giam-sat-relay-refresh`,
every 5 minutes, action `giam-sat-relay.refreshRelayStatus`) so the
space refreshes.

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
  `relay_patch.py` against the owner public key from `.env`
  (`RELAY_OWNER_PUBLIC_KEY_B64`, fallback `config/state.json`;
  full channel rules: RELAY_GATEWAY.md §4),
  and are applied with a snapshot + tests.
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
