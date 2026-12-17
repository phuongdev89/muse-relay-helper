# Upgrade relay 2.0.4 to 2.0.5

Please upgrade your relay build from 2.0.4 to 2.0.5 for the owner. Work only when no batch is running, snapshot first, and only count it as done when the tests are green.

The 2.0.5 code is in the repo (tag `v2.0.5-seq.9`) — prefer deploying the repo code directly. Changes vs 2.0.4: autonomous-flow fix (heartbeat spawn, production grace, upload lock + gw_path cache, orphan retire). Full list: `CHANGELOG.md` §2.0.5.

Check: `relay.py version` reports `2.0.5` / `seq 9`, self-test green. Only change version fields in state to `2.0.5` / `9`.
