# Upgrade relay 2.0.3 to 2.0.4

Please upgrade your relay build from 2.0.3 to 2.0.4 for the owner. Work only when no batch is running, snapshot first, and only count it as done when the tests are green.

## 1. Pull the helper code for comparison

```bash
git clone https://github.com/phuongdev89/muse-relay-helper.git
# (if the repo already exists, run git pull origin main)
```

The 2.0.4 code is in the repo (commit `d4678fc`) — **prefer taking it for use right away**: deploy the code from the repo directly (fastest, 100% matching). The code may also be used as a reference to build a separate relay — read it and diff it against your code, then change your code to match section 2 if you keep a separate build. Full list of changes: `CHANGELOG.md` §2.0.4.

## 2. What is different in 2.0.4 vs 2.0.3

- `video_mode` for the `video` action: `"frames"` allows at most 2 images (image 1 = start frame, image 2 = end frame); `"ingredients"` allows at most 5 images, the worker may use any subset as long as it follows the prompt; without it, the default is `"ingredients"`. Any other value, or `video_mode` on a non-video action, is rejected.
- Validation errors carry a reason: a failed submit keeps the specific reason in `error` (for example `"reference_file_paths max 2 for video"`), with the constant in `error_code` (`invalid_params` / `recipient_mismatch` / `invalid_command`). Fixed in `do_claim`, `handle_command_message`, and `handle-command`.
- The self-test adds 2 cases (`video-mode`, `invalid-params-detail`).

## 3. Steps

1. Snapshot your code + state first (including the manifest SHA-256).
2. Wait for the running batch to finish (`2_processing/` empty) before changing anything.
3. Deploy the repo code directly (preferred). If you keep a separate build, change your code to match section 2 and add the 2 new self-test cases. Only change the version fields in state to `2.0.4` / `8`.
4. Check: `relay.py version` reports `2.0.4` / `seq 8`, and the self-test is **28/28**.
5. Restart the WS listener (the old listener is still holding the old code), check the heartbeat is fresh again within 60s, and confirm no message was lost in the inbox before/after.
6. Ask the owner to send one real message from the dashboard for an end-to-end check.

## 4. If it fails

Stop, restore code + state from the snapshot, stay on 2.0.3 / seq 7, and report the exact failing point to the owner. Do not hand-edit state to "make it match".
