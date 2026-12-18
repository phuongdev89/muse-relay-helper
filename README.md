# Muse Relay Gateway — local helper

Local sidecar for the **Muse Relay Gateway** (`muse-relay.lephuong.org`).
It bridges the gateway and a local Muse worker: the gateway announces
new messages over a bell-only WebSocket, this code claims them over
HTTP, runs them through a five-folder pipeline, and submits results
back. A set of hooks (claim, stuck-chat, watcher, watchdog, supervisor)
keeps the worker awake, recovers stuck work, and reports health.

> Full guide: [docs/reference/GUIDE.md](docs/reference/GUIDE.md)

**Version: see the latest release tag** (`git describe --tags --abbrev=0`
after cloning, or the Releases page on GitHub). This README carries no
version number on purpose — the tag is the single source of truth.
Local fixes do **not** bump the version (see *Versioning* below).

## Reading flow — deploy in this order

Read in this order. The install/upgrade prompts are sent to a new Muse
directly by the owner, so they are not part of this flow.

1. **README.md** (this file) — overview, layout, and this flow.
2. **`docs/AGENT_RELAY_GUIDE.md`** — deployment guide: architecture,
   `.env`/state, the three `relay.py` copies, runner lifecycle,
   hooks/crons, watcher, verification, incidents, security. Read
   before deploying.
3. **`docs/checklist.md`** — post-deploy verification checklist.
   Report PASS/FAIL with evidence before going live. This file is
   always the current version's checklist; when the version bumps,
   the old one moves to `docs/checklist/<old-version>.md`.
4. **Reference when needed:** `docs/reference/RELAY_GATEWAY.md` (canonical
   spec), `docs/reference/RELAY_GATEWAY_PROMPT_rev6.md` (worker prompt),
   `docs/reference/CONNECTOR.md` (connector reference),
   `docs/reference/PIPELINE_V2_SPEC.md` (pipeline v2 design),
   `docs/reference/GUIDE.md` (operator guide for day-to-day runs).
5. **Deploy the watcher webapp** (separate repo):
   https://github.com/phuongdev89/muse-webapp-relay-watcher —
   follow its README, then enable the scheduled task **Relay watcher**
   (cron id `giam-sat-relay-refresh`, every 5 minutes).
6. **Verify**: run the tests (§ Tests below) and send one real message
   from the dashboard to confirm the full loop.

## Layout

| Path | What it is |
| --- | --- |
| `relay.py` | The gateway helper: claim/submit, pipeline v2, runner status, heartbeat, recovery, watcher, supervisor-check, self-test |
| `relay_patch.py` | Ed25519-signed patch engine (verify / snapshot / apply / resume) |
| `work/wait-for-work.sh` | Stay-on waiter: the on-duty worker's 10-minute wait loop |
| `config/state.json` | Version, patch sequence, recipient, owner public key (no token — see *Security*) |
| `config/connector.yaml` | Connector manifest |
| `deploy/` | Operating pack: 5 hooks, supervisor cron, WORKER_PROMPT, connector doc — all values from `.env` (see `deploy/README.md`) |
| `docs/` | Spec, worker prompt (rev6), connector notes, deployment guide, checklist, prompts |
| `tests/` | Pipeline v2 acceptance tests + stay-on heartbeat tests |

Runtime directories (`inbox/`, `work/` state files, `patches/`,
`snapshots/`, `releases/`, `groups/`) are **not** in this repo; see
`.gitignore`. Only `work/wait-for-work.sh` is tracked.

## How a message flows

1. The gateway sends a **bell** (`message_available`) over WebSocket.
   The bell carries no content — only an id.
2. The claim hook (`agent-relay-claim`, every 5 s) or the WS listener
   claims it over HTTP (`claim_message`, 30-minute lease) and writes it
   to `inbox/1_pending/` with a metadata sidecar.
3. The worker wakes, creates a runner (`runner-status create`), and
   collects the whole pending batch into `inbox/2_processing/`.
4. After each submit the message moves to `inbox/3_responded/` (done)
   or `inbox/4_failed/` (failed). A message that cannot be recovered
   goes to `inbox/0_exception/`.
5. After a batch the worker stays on for 10 minutes
   (`wait-for-work.sh 600`), then reports and sleeps. It rotates after
   50 submitted turns.

Full details: [docs/reference/GUIDE.md](docs/reference/GUIDE.md).

## Quickstart

```bash
git clone git@github.com:phuongdev89/muse-relay-helper.git
cd muse-relay-helper
# 1. Configure: copy .env.example to .env and fill in YOUR OWN values
#    (host, <recipient-id>, <worker-chat-id>, <owner-public-key-b64>,
#    pinned message ids, paths, thresholds). Commit ONLY .env.example —
#    .env is gitignored and never pushed. NEVER put RELAY_TOKEN in .env;
#    it stays in the Secure Vault (connector custom.agent-relay).
#    The live tree needs its own copy at ~/workspace/agent-relay/.env.
cp .env.example .env
# 2. Deploy to the live paths (see docs/reference/GUIDE.md — the live tree lives at
# ~/workspace/agent-relay and the connector copy at
# ~/workspace/custom-connectors/custom.agent-relay/bin/relay.py).
# Wire the hooks (~/hooks/definitions/agent-relay-*.json) and the
# 5-minute supervisor cron (cron id gateway-relay-poll).
```

## Configuration (.env)

No deployment value is hardcoded in the code or the docs: host,
recipient, chat ids, owner public key, pinned message ids, paths and
every timeout/threshold are read from `.env` (precedence: real
environment > `.env` > `config/state.json` for identity only >
built-in default for tunables only). Identity values have no
built-in default — without `.env` (or the old `state.json` fallback)
the calls that need them fail with a clear message instead of
silently using someone else's ids. Docs and config examples use
only `<...>` placeholders (`<recipient-id>`, `<worker-chat-id>`,
`<owner-public-key-b64>`, `<pinned-message-id>`, `<runner-uuid>`),
never a real id or key.

## Monitoring space

The live dashboard ("Giám sát Relay") is a separate space in its own
repo — it is **not** part of this helper repo:

- Repo: https://github.com/phuongdev89/muse-webapp-relay-watcher
- After deploying it, enable the scheduled task **Relay watcher**
  (cron id `giam-sat-relay-refresh`, every 5 minutes), which calls the
  action `giam-sat-relay.refreshRelayStatus` to refresh the space.

This helper only links to the watcher repo; a complete deployment is
two steps: this helper, then the watcher space + its scheduled task.

## Tests

```bash
python3 relay.py self-test                 # built-in suite
python3 tests/test-pipeline-v2.py          # pipeline v2 acceptance (11 tests)
python3 tests/test-wait-heartbeat-20261205.py  # stay-on heartbeat (11 tests)
```

The wait-heartbeat test is written for the live tree layout; in this
repo run it with a `HOME` shim so all of its writes land inside the
repo (see `docs/reference/GUIDE.md` — *Testing*).

## Ghost runners: wedged vs idle phantom

A runner whose agent died mid-work can look alive because its detached
heartbeat loop keeps `last_heartbeat` fresh. The watcher knows two
kinds:

- **Wedged** — the runner still holds ≥1 message in `2_processing/`,
  `processing[]` is empty, and nothing was submitted for >120 s.
  Its messages are recovered and the runner is retired.
- **Idle phantom** (fix 2026-12-05, incidents `<incident-id>`)
  — the runner holds **no** message, so the wedged rule cannot see
  it. It is flagged when it is idle with a fresh heartbeat and no
  agent is behind it: a non-current runner with no submit for >120 s,
  or the current runner with no submit for >300 s **and**
  `worker-alive.txt` stale >60 s **and** no `wait-for-work.sh`
  running for it. A healthy standby runner (waiter running,
  `worker-alive.txt` fresh) is never flagged. Detected idle phantoms
  are retired to `done` by the watcher, which lets the orphan
  heartbeat loop exit — and the claim hook can wake a fresh runner
  instead of reporting `runner-on-duty` forever.

## Versioning

- **The release tag is the version.** Check the latest tag
  (`git describe --tags --abbrev=0`) — this README never states a
  version number.
- **Local fixes never bump the version.** The tree stays at the
  tagged version until a signed patch says otherwise.
- The next patch's sequence number comes from the signed patch
  (Ed25519-signed, verified by `relay_patch.py`).

## Security

- `RELAY_TOKEN` lives in the Secure Vault (connector
  `custom.agent-relay`). It is **never** in this repo, in a file, in
  a log, or in memory. `config/state.json` says so in its own note.
- The owner's Ed25519 public key is in `config/state.json`; patch
  envelopes are verified against it before anything is applied.
- Never commit a token, a private key, or a credential. The secret
  scan in CI (and the pre-commit check below) must stay clean:

```bash
grep -rniE "RELAY_TOKEN\s*=|-----BEGIN.*PRIVATE KEY-----|ghp_|github_pat_|sk-[A-Za-z0-9]{20,}" \
  relay.py relay_patch.py docs config tests work
```
