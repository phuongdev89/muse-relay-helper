# Deploy pack — operating pieces around relay.py

Everything a fresh Muse needs besides `relay.py` itself, copied from the
reference deployment and sanitised (all ids are `<...>` placeholders; fill in
your own from `.env` / state, never commit real values).

- `hooks/definitions/` + `hooks/scripts/` — the 5 hooks: claim (5s),
  stuck-chat (30s), watchdog (120s), claim-patch (600s), watcher (10s).
  Install definitions into `~/hooks/definitions/`, scripts into
  `~/hooks/scripts/`, replace `<worker-chat-id>` with your worker chat id,
  then enable each hook and dry-run it.
- `cron/gateway-relay-poll.md` — supervisor cron body, every 5 minutes.
  Create it as a scheduled task with this body; it stays silent when healthy.
- `WORKER_PROMPT.md` — the worker wake checklist (same text as the claim
  hook prompt). Full rules: `docs/reference/RELAY_GATEWAY.md`.
- `CONNECTOR.md` + `connector.yaml` — connector registration doc; place
  under `~/workspace/custom-connectors/custom.agent-relay/` with `bin/`
  pointing at this repo's `relay.py` / `relay_patch.py`.
- `wait-for-work.sh` — stay-on waiter the worker runs after each batch;
  place in `~/workspace/agent-relay/work/`.

Paths in these files assume the reference layout
(`~/workspace/agent-relay/`, `~/workspace/custom-connectors/custom.agent-relay/bin/relay.py`);
adjust if your deployment differs. `RELAY_TOKEN` lives only in the Secure
Vault / `.env`, never in these files.

## Environment variables (all values from `.env`, see `.env.example`)

No deploy piece hardcodes a deployment value; scripts load `.env` first
(real environment wins, defaults after `:-` are only fallbacks):

| Variable | Used by |
|---|---|
| `RELAY_HOST` | CONNECTOR.md, connector.yaml (gateway host) |
| `RELAY_RECIPIENT_ID`, `RELAY_OWNER_PUBLIC_KEY_*` | relay.py via CONNECTOR.md |
| `RELAY_WORKER_CHAT_ID` | hook definitions `delivery.to` (`<worker-chat-id>`) |
| `RELAY_MAIN_CHAT_ID` | cron supervisor reporting |
| `RELAY_DIR` | hooks, cron, WORKER_PROMPT, wait-for-work.sh (inbox/work/patches) |
| `RELAY_HELPER_PATH` | hooks, cron, WORKER_PROMPT, wait-for-work.sh |
| `RELAY_CONNECTOR_ID` | relay.py + relay_patch.py credential connector (fallback `custom.agent-relay`; set `custom.muse-relay` if that is your connector) |
| `RELAY_CONNECTOR_DIR` | CONNECTOR.md, connector.yaml placement |
| `RELAY_LOCAL_ROOT` | WORKER_PROMPT (local copies of uploads) |
| `RELAY_HOOK_STATE_DIR` | hook scripts state files |
| `RELAY_TIMEZONE` | WORKER_PROMPT file naming, CONNECTOR.md |
| `RELAY_STUCK_PROCESSING_AGE_S` | watchdog hook, cron |
| `RELAY_401_WAKE_THROTTLE_S` | claim hook 401 wake throttle |
| `RELAY_MAX_TURNS`, `RELAY_STAY_ON_MAX_S`, `RELAY_SCAN_INTERVAL_S` | WORKER_PROMPT, wait-for-work.sh |
