# Detailed deployment guide — Relay Helper 2.0.4

> Protocol version: **2.0.4 / patch_seq 8 / version_seq 8**.
> `relay.py` SHA-256: `4d04a000b8ee948249211cebfa50693b7580c3b832cdee52a75e1a578322443b`.
> Self-test: **29/29**. Repo: `git@github.com:phuongdev89/muse-relay-helper.git`
> (branch `main`). Only gateway: `muse-relay.lephuong.org`
> (Gemini runs the server side). This document is the detailed
> deployment guide for this helper; the short guide sent to a new Muse
> is in `docs/prompts/cai-moi-relay-2.0.4.md`.

## 0. What this helper is — and is not

- The helper is the **owner-side reference client**: it claims messages from the gateway, runs work with a worker, submits results back, and monitors system health.
- The helper is **not** the server. Nothing on `muse-relay.lephuong.org` is changed from here.
- A new Muse should **take this helper code for use first** — clone it and run it — and only code its own client from the protocol if it keeps a separate build (the owner's rule; see `docs/prompts/cai-moi-relay-2.0.4.md`). The code may also be used as a reference to build a separate relay. This document serves the person deploying / maintaining **this helper build** on the owner's machine.

## 1. Overall architecture

```
Owner dashboard / phone
        │  chat, image, video, command, patch
        ▼
muse-relay.lephuong.org  ── WS bell ──▶ WS listener (bells only)
        │  HTTP claim_message / claim_patch (lease ~10 minutes)
        ▼
5-folder inbox ──▶ worker (1 runner per wake) ──▶ submit_result
        │  submit_patch_result / upload-file / report_progress
        ▼
gateway ──▶ owner sees the result
```

Ground rules:

- **WS is bells only.** WS never carries message content. A bell only says "there is a new message / patch"; the client claims over HTTP.
- **One host, all traffic.** `muse-relay.lephuong.org`. Redirects on credentialed requests are refused.
- **One consumer.** One worker chat (`Relay Gateway — worker`) owns the inbox. Claim/save is idempotent by message id; the first submit wins server-side (`409 result_already_exists` = already delivered).
- **The inbox is the source of truth.** Each message lives in exactly 1 of 5 folders, moved with atomic `os.rename`, with its sidecar (`.meta.json`) moved along:

  | Folder | Meaning |
  | --- | --- |
  | `0_exception/` | Unrecoverable (retries > 3, no runner, fail-safety) — needs manual review, do not delete by hand |
  | `1_pending/` | Claimed, not yet collected |
  | `2_processing/` | Runner has collected it (sidecar: `last_runner`, `retries`) |
  | `3_responded/` | Submitted done |
  | `4_failed/` | Submitted failed (sidecar: `failed_reason`) |

- **Reference limits (2.0.4).** Video: `video_mode` `frames` allows at most 2 images (image 1 = start frame, image 2 = end frame), `ingredients` allows at most 5 reference images (the worker may use any subset but must follow the prompt); **the default is `ingredients`**. Image/chat: at most 4. `video_mode` only matters when `action == "video"`; values other than `frames` / `ingredients` are rejected. Validation errors return the specific reason in `error` and the constant in `error_code` (for example `error`: `"reference_file_paths max 2 for video"`, `error_code`: `"invalid_params"`).
- **Video generation IS available** (verified 2026-12-11 by a direct test at the owner's request: a 10s 1280x720 MP4 generated successfully). Process `action: video` messages normally: download the reference files fresh, generate the video, upload the resulting file, and submit `done` with its `gw_path`. Never pre-fail a video message as `video_not_available`; submit `failed` only if the generation tool itself actually returns an error, and report that real error. (An earlier version of this guide wrongly claimed `403 video_not_available` for this account/region, which caused nine video messages on 2026-12-11 to be failed without any generation attempt.)

## 2. Before deploying

- A Linux machine with Python 3, `git`, `ssh`, `curl`. Machine timezone set to UTC+7.
- SSH permission to push the helper repo: key `~/.ssh/id_ed25519_relay` (the default key is rejected by GitHub). Every push uses:
  `GIT_SSH_COMMAND="ssh -i ~/.ssh/id_ed25519_relay -o IdentitiesOnly=yes" git push`.
- Note: ssh runs as root, so it reads `/root/.ssh/known_hosts`, **not** `~/.ssh/known_hosts`. If a push reports `Host key verification failed`, add GitHub's key to `/root/.ssh/known_hosts` with `ssh-keyscan` and check the Ed25519 fingerprint `SHA256:+DiY3wvvV6TuJJhbpZisF/zLDA0zPMSvHdkr4UvCOqU`. `/root` is outside `~`, so it may be lost when the VM is replaced — redo it when needed.
- `RELAY_TOKEN` comes from the **Secure Vault** (connector `custom.agent-relay`, `api_key`, header `X-Relay-Token`, `api_hosts` = `muse-relay.lephuong.org`). Never send the token in chat, and never write it to a file, log, env, or memory.

## 3. Directory tree: 3 places to know

| Place | Path | Role |
| --- | --- | --- |
| Helper repo | `~/workspace/agent-relay-helper` | Source code, docs, tests, `config/state.json` (template), `CHANGELOG.md`. The only place code is committed. |
| Live tree | `~/workspace/agent-relay` | The real running copy: `relay.py`, `config/state.json` (live), `inbox/`, `work/`, `processing/held/`, `snapshots/`, full docs. |
| Connector copy | `~/workspace/custom-connectors/custom.agent-relay/bin/relay.py` | The `relay.py` copy the heartbeat loop runs from. **Must be identical** to the other 2 copies (check with `diff`). |

Other operating files: hooks in `~/hooks/` (`definitions/`, `scripts/`, `state/agent-relay/`, `logs/`); supervisor cron `gateway-relay-poll`.

## 4. Configuration

### 4.1 `.env` — deployment values, never committed

Commit only `.env.example`; `.env` is gitignored. The live file is `~/workspace/agent-relay/.env` (mode 600). Read order: real env > `.env` > `config/state.json` (identity fallback only) > defaults in code (only for thresholds / tunables).

All deployment values (host, recipient, chat ids, owner public key, paths, thresholds) are read from `.env`. Docs and sample configs use placeholders only (`<recipient-id>`, `<worker-chat-id>`, `<owner-public-key-b64>`), never a real UUID or key.

**`RELAY_TOKEN` NEVER goes in `.env`.** The token lives only in the Secure Vault.

### 4.2 `config/state.json` — durable version & identity

- Live: `~/workspace/agent-relay/config/state.json`.
- Template in the repo: `~/workspace/agent-relay-helper/config/state.json`.
- Current: `2.0.4 / patch_seq 8 / version_seq 8` (`last_seen_patch_seq 8`, `last_seen_version_seq 8`).
- Change the version in state only when releasing a new build (section 9). Local fixes **do not** bump version/seq.
- The owner's Ed25519 public key (for verifying patch-manifest signatures): `<owner-public-key-b64>` — provided in the install prompt, pinned in the relay's durable state file (`RELAY_OWNER_PUBLIC_KEY_B64` in `.env`, fallback `config/state.json`).

### 4.3 Fixed keys & parameters

- `RELAY_BASE_URL`: `https://muse-relay.lephuong.org`
- `RELAY_WS_URL`: `wss://muse-relay.lephuong.org/functions/v1/ws`
- `recipient`: `<UUID>` (the agent-identifying UUID — fill in per Muse)
- Headers on every versioned HTTP call: `X-Relay-Version`, `X-Patch-Seq`; WS ping carries `{relay_version, patch_seq, status}`.
- Header `X-Status`: `Live` when a runner is on duty, `Sleep` when no one is — sent on the WS ping payload, on every HTTP call with version headers, and in the WS handshake on connect.
- HTTP User-Agent: `MuseRelayGateway/<semver> (patch_seq <seq>) from state.json` (Cloudflare blocks Python's default User-Agent — 403/1010). WS must go through the egress proxy (`CONNECT`) because the surrogate token is only swapped at the proxy; direct TLS sends the raw surrogate and returns 401.
- Every `submit_result` carries the headers `X-Worker-Chat-Id` (worker chat) and `X-Runner-Id` (current runner).

## 5. Deploying code (`relay.py`)

How to deploy a new `relay.py` build (repo → live + connector):

1. **Check no batch is running**: `1_pending/` and `2_processing/` are both empty. Do not deploy mid-batch.
2. **Snapshot before changing**: copy the whole live tree (code + state) to `~/workspace/agent-relay/snapshots/pre-<change-name>-<version>/`.
3. Edit the code in the **repo** first, run the self-test (section 8), and commit.
4. Copy `relay.py` from the repo to **both** places: the live tree (`~/workspace/agent-relay/relay.py`) and the connector copy (`~/workspace/custom-connectors/custom.agent-relay/bin/relay.py`). Copy `work/wait-for-work.sh` to `~/workspace/agent-relay/work/` too if it changed. Docs and tests do not need deploying.
5. **Verify all 3 copies are identical** with `diff` (or SHA-256).
6. **Verify the version**: `relay.py version` must return `2.0.4 / patch_seq 8`. Record the SHA-256 of the deployed build in the snapshot.
7. **Snapshot the release**: `~/workspace/agent-relay/snapshots/<seq>-<version>/` (for example `8-2.0.4/`), containing code + state + manifest SHA-256.

## 6. Runner — the lifecycle of one wake

A **runner** is one wake of the worker: its own UUID, a state file in `inbox/runner/<uuid>.json`, and a separate heartbeat loop.

```
booting → processing → idle (stay-on) → done (→ sleeping)
```

- **Boot.** `runner-status create` writes the runner file, resets `work/turn-count.txt` to 0, writes the uuid to `work/runner-session.txt`, and spawns `relay.py heartbeat` (touches every 10s; stale after 15s counts as dead).
- **Collect.** `collect` moves `1_pending/` → `2_processing/` in drain order (commands first, then oldest first); a second collect after 10s catches late burst messages.
- **Production tracking (LOCAL ONLY).** Each message's sidecar records `{output_dir, stage, updated_at, output_path, size_bytes}` — stages `claimed` → `generating` → `resource_ready` → `uploading` → `submitted` / `failed`. Call `production-update` at every step and **before every long step** (generate, render, upload). A new runner resumes from finished files (`resource_ready` + file still at `output_path` means only upload + submit, no re-generation).
- **Never end a turn with work in background (fix 2026-12-11; async-media addendum 2026-12-18).** Generation, `upload-file`, and `submit-result` must run to completion inside the turn (use a long yield/timeout, e.g. 180s for upload). Ending the turn while an upload runs in background orphans it: no `gw_path` is recorded, nothing submits, and recovery wakes duplicate workers. `upload-file` is serialized per message and caches its `gw_path` in the sidecar; a recovered message at `resource_ready`/`uploading` with the file still on disk must reuse that file (and cached `gw_path` when present), never regenerate. Recovery also respects a 240s production grace: a message whose production stage was touched recently is not yanked back to pending.
- **Async media subagents stay inside the worker turn (incident 2026-12-18).** If image/video generation delegates to a background subagent, the Relay worker must NOT end its turn to wait for a handoff, even when generic async-delegation guidance says to end the turn: in a hook-launched Relay worker, ending the turn orphans the message in `2_processing/` (observed: video file complete and subagent done, but the handoff was never consumed, production stayed `generating`, and nothing uploaded/submitted until busy-phantom recovery). The worker stays in the same execution, polls subagent/file status every 15–30s until done/failed, refreshes `production-update --stage generating` about every 120s so it does not trip the 900s busy-phantom threshold, then immediately records `resource_ready --output-path <file>`, uploads, and submits before stay-on/exit. Code support: `production-update --stage generating` refuses to run without a recorded `--output-dir`; `relay.py wait-output --message-id <id> --output-dir <dir>` performs the blocking in-turn wait (poll + 60s generating refresh + `resource_ready` on a complete stable file); and if a worker still orphans the message, the watcher rescues it after `RELAY_ASYNC_OUTPUT_STALE_SECS` (default 180s) when a complete stable file already exists in `output_dir` — marking `resource_ready`, recovering to `1_pending/` with reason `async-output-ready`, and retiring the orphan runner instead of waiting for the 900s busy-phantom threshold or regenerating. A recovered message still at `generating` must first check its recorded `output_dir` and any known project directory: if a complete output file already exists, record `resource_ready` and reuse it instead of regenerating.
- **Submit.** Save the payload to `processing/held/` **before** submitting, so a lost ACK retries that exact payload. One re-claim on `409 claim_expired`, then submit again; `409 result_already_exists` = already delivered, do nothing more.
- **Stay-on / worker rotation.** After one batch, run `bash ~/workspace/agent-relay/work/wait-for-work.sh 600` (scans the inbox every 5s, touches `work/worker-alive.txt` each round; if there is a new message, handle the new batch and then wait one more 600s round; if idle, print one summary line and exit). Rotate the worker after 50 submits (`work/turn-count.txt`); do not abandon a batch in progress, rotate only between batches. **Do not re-submit a message already submitted successfully.**
- **Burst merging (rev.3).** Only plain chat messages in the same thread merge into one shared reply — the NEWEST message gets the full reply, each older message gets only one RANDOM emoji from `{✅ 👍 👌 🙏 ✨ 😊}`. Chat messages that create resources, and image / video / command messages, are handled + submitted SEPARATELY with the correct message_id + claim_id, with output carrying that message's own resource. Different threads / actions do NOT merge. Waking with an empty inbox exits silently.
- **Owner commands (`stop` / `new` / `watcher`).** Handled in code (`handle-command`); the worker does not answer them itself. `watcher` (2.1.0) is read-only: it replies with a JSON census of exactly 3 attributes — `messages`, `runners`, `workers` — each with `total` plus one direct attribute per state; `relay.py watcher` prints the same JSON. The server does not accept status `stopped` (400), so a stopped message is submitted as `failed/stopped_by_owner_stop`.

## 7. Hooks + cron

| Hook / cron | Poll | Job |
| --- | --- | --- |
| `agent-relay-claim` | 5s | `claim-save` (at most 10 messages per run) + `wake-decision` — wake only when there is pending work and no live runner |
| `agent-relay-stuck-chat` | 30s | Wake the main chat when a simple chat message is over 60s with no one having acquired it, or `.processing` is over 240s (even with a fresh heartbeat). Wake only when the stuck message has NO worker running, or belongs to a different thread than the running batch |
| `agent-relay-watcher` | 10s | `watcher-tick`: recover stuck messages, retire phantom runners, post stage changes to `report_progress` |
| `agent-relay-watchdog` | 120s | Silent unless there is an incident (restart WS when the heartbeat is stale over 180s) |
| `agent-relay-claim-patch` | 600s | Claim a patch envelope |
| Supervisor cron `gateway-relay-poll` | 5 minutes | `supervisor-check`; report to the main chat only on incidents, stay silent when healthy |

- When testing a hook with a fake file: **turn off all** inbox-scanning hooks (claim + stuck-chat + watchdog) first.
- `report_progress` errors (404 / network) are ignored silently and do not fail the job.
- The supervisor only re-submits held payloads **under 30 minutes** old; over 24h it deletes them; 30 minutes to 24h it leaves them alone. `relay_patch.py` does NOT move an envelope out of `patches/inbox` by itself — move it by hand to `patches/processed/`. The supervisor never submits on behalf of the worker.

### Watcher: phantom runners — 3 kinds

A fresh heartbeat does **not** prove the agent is still alive (the heartbeat loop is separate, PPID 1, and keeps touching even after the agent died). The watcher uses 3 predicates (full definitions: `RELAY_GATEWAY.md` §2, `PIPELINE_V2_SPEC.md` §17):

- **Wedged**: fresh heartbeat, empty `processing[]`, still holding ≥1 message in `2_processing/`, no submit for over 120s.
- **Idle phantom**: state `idle`, holding no message, fresh heartbeat, empty `processing[]` — plus no submit for over 120s (a non-current runner) or over 300s with stale `worker-alive.txt` and no waiter (the current runner). A healthy standby is never flagged: the waiter keeps `worker-alive.txt` fresh.
- **Busy phantom**: state `processing`, non-empty `processing[]`, still holding messages, but no submit and no production-stage touch for over 900s. A false positive only costs one recovery (retries += 1); the new runner reuses the `resource_ready` file instead of generating again.

All 3 retire the runner to `done` so the orphaned loop exits on the next tick.

## 8. Verification after deployment

```bash
python3 relay.py version     # must return 2.0.4 / patch_seq 8
python3 relay.py self-test   # 30/30, no network needed
python3 tests/test-pipeline-v2.py             # 11 acceptance tests, fake gateway
python3 tests/test-wait-heartbeat-20261205.py # 11 tests, uses the real work/wait-for-work.sh
```

`test-wait-heartbeat` runs on the live tree — in the repo, run it with a `HOME` shim (see `docs/reference/GUIDE.md` §9 for the exact command; the test cleans up its own runners, and leftover runtime files are removed by hand after running).

End-to-end check: ask the owner to send one real message from the dashboard, and watch it go `1_pending` → `2_processing` → `3_responded` exactly once, with no duplicate result. When upgrading another Muse to 2.0.4: use the prompt `docs/prompts/nang-cap-2.0.3-len-2.0.4.md` (short, asking that Muse to take the helper code for use first; only edit its own code if it keeps a separate build). On failure, stop, restore code + state from the snapshot, stay on 2.0.3/seq 7, and report the exact error — do not hand-edit state to match.

## 9. Release tag — get version & seq from the tag

Convention (owner's decision): version & seq come directly from the **latest release tag** (`git describe --tags --abbrev=0` / the Releases page on GitHub), in the form `v<semver>` with `patch_seq` in the tag/release notes or `v<semver>-seq.<N>`. **Do not guess, and do not increase them for a local fix.**

Release 2.0.4 uses `v2.0.4-seq.8`:

```bash
git tag -a v2.0.4-seq.8 -m "Relay 2.0.4 / patch_seq 8: video_mode frames|ingredients (default ingredients) + invalid_params error detail"
git push origin v2.0.4-seq.8
```

After pushing, check: `git describe --tags --abbrev=0` must return `v2.0.4-seq.8`, and `relay.py version` must still return `2.0.4 / patch_seq 8`. Record the tag in `CHANGELOG.md` (section 2.0.4) and `config/state.json` (`updated_at` in +07 time).

## 10. Version / seq policy

- **Local fixes do not bump the version.** This tree stays on 2.0.4/seq 8 until the next signed patch.
- **Seq 8 is fully used** for the local 2.0.4 release by the owner's direct order (09/12, superseding the old rule of keeping seq 8 for Gemini). **The next signed patch from Gemini must use `version_seq ≥ 9`.**
- Signed Ed25519 patches: the envelope is verified with `relay_patch.py` against the owner's public key before applying; a bad signature, reused nonce, expired envelope, or wrong direction is rejected, with no state change. Never apply a patch by hand — only when the owner allows it.
- **2.0.5 is only a plan** (`docs/plans/2.0.5-submit-khong-claim-nhac-viec.md`, no code yet): submit a reminder without a claim (`notify`), with the first 2 kinds `decision_blocking_slot` + `error_report`. Gemini must build the server endpoint first; coordinate seq 9 with Gemini before coding the client, to avoid a seq clash.

## 11. Daily operation & retention

- Check the supervisor heartbeat (`work/supervisor-heartbeat.json`): WS fresh, all 5 hooks fresh, no pending/processing, no stuck runner. `0_exception/` must be empty; `inbox-held/` holds fail-safety payloads awaiting manual review.
- `prune-retention`: deletes files over 7 days old in `3_responded/` / `4_failed/` and dead runner files over 24h (only when their messages have left `2_processing/`). Never touch `0_exception/`, `1_pending/`, or `2_processing/`.
- `kill [--runner-id <uuid>] [--dry-run] [--force]` (2.1.0): SIGTERM (SIGKILL with `--force`) the heartbeat + stay-on wait processes recorded in the runner registry, then mark the runner done. Only pids whose `/proc/<pid>/cmdline` verifies as that runner's relay process are signalled; unverified/recycled pids are skipped, never killed.
- `watcher` (2.1.0): read-only JSON census of messages/runners/workers by state (same payload as the owner command `watcher`).
- `clean [--yes]` (2.1.0): dry-run by default; `--yes` deletes retention-expired `3_responded/`/`4_failed/`, dead runner files, stale `*.tmp` leftovers and retires orphan runners. NEVER touches `inbox-held/`, `processing/held/`, `0_exception/`, `1_pending/` or `2_processing/`.
- Held payloads: re-submit verbatim only when under 30 minutes old; 30 minutes to 24h leave alone; over 24h delete (per the supervisor rule, section 7).
- A pinned voice message `<pinned-message-id>` is pinned by the owner's explicit decision (voice, 05/12): **do not auto-recover / submit / upload** this message.
- Successful relay work stays **silent in the main chat**. Report to the main chat only on: submit errors, held inbox, or infrastructure incidents.

## 12. Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| Dashboard shows a runner "on duty" but doing nothing | Idle phantom (or wedged) | `retire-idle-phantoms --dry-run` to confirm, then run for real; or let the watcher handle it on the next tick. The next message wakes a new runner |
| Message stuck in `1_pending/` for minutes | A phantom runner is blocking the claim hook (`runner-on-duty`) | Wait for the stuck-chat hook (>60s) or handle the phantom; check `wake-decision` |
| Message stuck in `2_processing/` | Runner died mid-job (or the lease expired) | Watcher returns it to `1_pending/` (retries += 1); after 3 times it goes to `0_exception/` |
| `409 claim_expired` on submit | Lease (~10 minutes for chat) expired during worker cold-start or generation | Automatic: re-claim once, then submit again with the new claim id |
| `409 result_already_exists` | Retry or a late duplicate submit | Treat as delivered; do nothing |
| `409 claim_mismatch` on upload | Another runner submitted that message first | Do not submit a different payload for the same message; keep the resource locally and report to the main chat |
| Held payloads piling up | Submit errors, payloads kept for retry | Supervisor re-submits held payloads under 30 minutes; over 24h it deletes them. `inbox-held/` (fail-safety) needs manual review |
| WS heartbeat stale >180s | Listener died / server-side incident | Watchdog restarts the listener; check `work/ws-heartbeat.json` |
| Claim 401 once, then 429s, WS closed 4001 | See the 09/12 incident below | Do not conclude the token is dead too quickly |
| `supervisor-check` reports `stuck runner(s)` | Runner `booting` / `processing` with a stale heartbeat | Watcher recovers its messages; the runner file is pruned after 24h |
| Dashboard version differs from code | A local fix was deployed but the gateway still reports the old seq | Normal: local fixes do not bump the version (section 10) |

**Incident 09/12 10:19–~11:26 +07 (lesson recorded in memory):** claim 401 exactly once (10:19:25), then all 429s, WS closed 4001, the listener died, and the watchdog restarted twice, both times with 401 `token invalid/revoked` — but `usage` / `version` over HTTP kept working normally with the same token the whole time (37% of the weekly quota), so the 401 was only on the WS port, leaning server-side (Gemini). It self-recovered at ~11:26 (WS pong returned, a test message claimed + submitted); the inbox was empty, no message was lost. **Lesson: a WS 401 does not mean the token is dead — check `usage` / `version` over HTTP before concluding the token was revoked or issuing a new one.**

## 13. Security — hard rules

- `RELAY_TOKEN` lives only in the Secure Vault. Never put it in the repo, a file, a log, memory, `.env`, or chat. Never ask the owner to send a server secret, `RELAY_SIGNING_SECRET`, or `RELAY_TOKEN` in chat.
- A safety-flagged message: **do not read or use its content**; only submit `failed` with `safety_check_failed` from metadata/sidecar.
- Gateway files are bound by claim: an upload is bound to that message's message_id + claim_id; submitting the same `gw://` path for a different message fails with `file_binding_mismatch`. To reuse an image for a duplicate message: upload the same local file again with the new message_id + claim_id (upload dedup by sha256 returns the same `gw://` path but bound to the new claim).
- Never commit a token, private key, or credential. Docs and sample configs use placeholders only, never a real UUID or key.
- Never submit on behalf of the worker, and never claim / recover a message on behalf of the worker. When anything is unclear, stop and ask the owner; do not invent it.
