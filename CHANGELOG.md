# Changelog — Agent Relay Gateway helper

Lịch sử thay đổi của helper relay (`relay.py` + docs + `config/state.json`
trong repo này). Phiên bản hiện hành đọc từ `config/state.json`
(`semver` / `patch_seq`); bản live chạy từ `~/workspace/agent-relay/`
và bản connector tại `~/workspace/custom-connectors/custom.agent-relay/`.
Tài liệu đầy đủ từng bản: `docs/reference/RELAY_GATEWAY.md` (canonical) và
`docs/reference/CONNECTOR.md`.

## [2.0.4] — 2026-12-09 (patch_seq 8)

- Thêm `video_mode` cho action `video` (`validate_params`):
  - `"frames"` — ảnh tham chiếu là start/end frame: ảnh đầu tiên là start
    frame, ảnh thứ hai là end frame, tối đa 2 ảnh.
  - `"ingredients"` — ảnh tham chiếu để tạo video: tối đa 5 ảnh, worker
    được dùng bất kỳ tập con nào, không bắt buộc dùng hết, nhưng phải bám
    theo prompt.
  - Không gửi `video_mode` thì mặc định là `"ingredients"` (đổi từ
    `"frames"` trong cùng ngày, sau commit đầu của bản này, theo lệnh của
    owner — xem dưới).
  - Giá trị khác, hoặc `video_mode` ở action khác `video`, đều bị từ chối.
- Sửa lỗi báo lỗi validate: khi params không hợp lệ, submit failed giữ lý
  do cụ thể trong `error` (vd `"reference_file_paths max 2 for video"`)
  và hằng số trong `error_code` (`"invalid_params"`,
  `"recipient_mismatch"`, `"invalid_command"`) — trước đây chỉ trả mỗi
  hằng số nên phía gateway không biết phải sửa gì. Áp dụng ở cả 3 chỗ:
  `do_claim`, `handle_command_message`, `handle-command`.
- Self-test 28/28 (mới: `video-mode` 9 trường hợp, `invalid-params-detail`
  3 trường hợp).
- Commit: `d79a390` (bản đầu: mặc định `frames`) + commit đổi mặc định sang
  `ingredients` (xem `git log`). Cả hai đã push lên `main`.
- Lưu ý: seq 8 đã dùng hết cho bản này (lệnh trực tiếp của owner, thay cho
  quy tắc 05/12 giữ seq 8 cho patch có chữ ký của Gemini). Patch có chữ ký
  tiếp theo từ Gemini phải có `version_seq >= 9`.

## [2.0.3] — 2026-12-05 (patch_seq 7)

- Pipeline v2: inbox 5 thư mục trạng thái (`0_exception/` `1_pending/`
  `2_processing/` `3_responded/` `4_failed/`), `collect` gom batch theo
  drain-order, bỏ lệnh `acquire`.
- Sửa nhịp tim stay-on: `wait-for-work.sh` tự chạm file runner, respawn
  vòng heartbeat thiếu, tự set state idle/sleeping + post `report_progress`.
- Phát hiện runner ma: wedged / idle phantom / busy phantom (dựa trên
  `last_progress_at`, không dùng PPID), hồi tin và retire runner.
- Production tracking (`claimed` → `generating` → `resource_ready` →
  `uploading` → `submitted`/`failed`).
- Header `X-Status` Live/Sleep trên WS handshake, ping và mọi HTTP call có
  version headers; WS ping mang `relay_version`/`patch_seq`/`status`.
- Watcher mới (hook riêng, poll 10s, `relay.py watcher-tick`).

## [2.0.2] — 2026-12-03 (patch_seq 6)

- Lệnh owner `stop` / `new` cho action `command` (claim và xử lý trước
  mọi tin khác, không giao worker).
- `drain-order`: tin command trước, rồi tin thường, mỗi nhóm cũ trước.

## [2.0.1] — 2026-12-02 (patch_seq 5)

- Cron supervisor `gateway-relay-poll` (5 phút) + `supervisor-check`:
  chẩn đoán WS heartbeat, hook, inbox, runner, retention, held payload,
  patch chờ; chỉ báo chat chính khi có sự cố.

## [2.0.0] — 2026-12-02 (patch_seq 4)

- Cutover thẳng từ 1.1.2/seq3 lên relay gateway `muse-relay.lephuong.org`
  (WebSocket bell-only + HTTP claim, upload file qua gateway trả về
  `gw://<uuid>/<name>`), không qua OTA trung gian. Snapshot baseline
  `4-2.0.0` tạo ở cutover.
