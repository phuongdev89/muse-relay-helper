# Agent Relay Gateway — CONNECTOR.md (2.0.4 / patch_seq 8)

Relay Gateway kết nối app/dashboard của owner với Muse: owner gửi yêu cầu,
Muse nhận việc qua WebSocket (chính) hoặc HTTP Long-Poll (dự phòng), xử lý,
upload tài nguyên đầu ra trực tiếp lên Gateway nếu có, rồi trả kết quả qua
submit_result. Không tự dựng relay riêng, không đổi tên trường hay endpoint.
Tuyệt đối không hỏi owner gửi server secret, signing key,
RELAY_SIGNING_SECRET hoặc RELAY_TOKEN trong chat.

- Kết nối (host, recipient, RELAY_TOKEN qua Secure Vault, PATCH_PUBLIC_KEY):
  xem RELAY_GATEWAY.md §1. Helper chỉ đọc token qua connector đã đăng ký.
  Mọi request mang credential tắt redirect; chỉ gọi muse-relay.lephuong.org.

- Bản 2.0.4 (2026-12-09): thêm `video_mode` cho action video
  ("frames" tối đa 2 ảnh start/end, "ingredients" tối đa 5 ảnh tham chiếu)
  và submit failed khi validate lỗi giữ lý do cụ thể trong `error`,
  hằng số trong `error_code` — chi tiết: RELAY_GATEWAY.md §5.
  Seq 8 đã dùng cho bản này (lệnh trực tiếp của owner), patch có chữ ký
  tiếp theo từ Gemini phải có version_seq >= 9.

## Helper

`~/workspace/custom-connectors/custom.agent-relay/bin/relay.py` — các lệnh:
`claim`, `claim-save`, `claim-long-poll`, `claim-noauth`, `ws-listen`,
`ws-test-noauth`, `submit-result`, `upload-file`, `download-file`,
`claim-patch`, `submit-patch-result`, `verify-patch`, `apply-patch`,
`resume-patch`, `version`, `usage`, `supervisor-check`, `handle-command`,
`fail-safety`, `self-test`, `upload-test-missing-ids`, `drain-order`,
`collect`, `recover`, `recover-scan`, `runner-status`, `heartbeat`,
`report-progress`, `prune-retention`, `locate`, `wake-decision`,
`stuck-scan`, `watcher-tick`.

`supervisor-check` (2.0.3): báo cáo sức khỏe JSON cho cron supervisor
gateway-relay-poll — WS heartbeat, liveness hook, inbox theo 5 thư mục,
runners, retention, held payload, patch chờ (luật đầy đủ:
RELAY_GATEWAY.md §2, [SUPERVISOR]). Chỉ đọc file local, không mạng,
không token.

`drain-order`: thứ tự drain 1_pending/ — tin action="command" (stop/new)
trước, rồi tin thường, mỗi nhóm cũ trước (RELAY_GATEWAY.md §2,
[STOP/NEW]); hook claim và `wait-for-work.sh` đều dùng thứ tự này.

## Pipeline v2 (2.0.3)

Inbox 5 thư mục trạng thái trong ~/workspace/agent-relay/inbox/
(`0_exception/`, `1_pending/`, `2_processing/`, `3_responded/`,
`4_failed/`); claim ghi vào `1_pending/`; worker tạo runner +
heartbeat 10s + `collect` gom batch theo drain-order; submit xong
chuyển sang `3_responded/`/`4_failed/`; watcher recover tin kẹt và
post `report_progress`; wake chỉ khi `wake-decision` = true; retention
7 ngày / 24 giờ — toàn bộ xem RELAY_GATEWAY.md §2 ([PIPELINE V2],
[STAY-ON], [SUPERVISOR]); thiết kế + lịch sử sự cố xem
PIPELINE_V2_SPEC.md. Lệnh `acquire` đã bỏ; không bao giờ di
chuyển/xóa file inbox bằng tay.

### Fix 2026-12-05 (bản 2.0.3) — nhịp tim stay-on + lifecycle post

Vòng heartbeat nền worker spawn lúc boot là fire-and-forget nên không
chạy trong lúc stay-on (runner a1990f6c, file runner đóng băng ở
01:01:20) — supervisor-check báo stuck/sleeping giả. Sửa:
`wait-for-work.sh` tự chạm file runner mỗi 5s trong lúc chờ, tự
respawn vòng heartbeat thiếu, tự set state idle + post stage idle khi
vào chờ, tự set state done + post stage sleeping khi thoát sạch sau
chờ IDLE; watchdog hook respawn vòng heartbeat thiếu cho runner đang
sống (worker-alive.txt tươi <90s). Ngưỡng kẹt 15s và luật sleeping
KHÔNG đổi. Chi tiết: RELAY_GATEWAY.md §2 và PIPELINE_V2_SPEC.md §16.

### Fix 2026-12-05 (bản 2.0.3) — phát hiện runner ma (wedged) trong quét watcher

Quét recovery trước đây chỉ nhìn nhịp tim file runner; vòng heartbeat
tách rời sống sót sau khi agent chết nên runner ma trông như còn sống
mãi (runner 244b7549, tin voice 769c1bc5, 10:14–10:29 ngày 05/12).
Sửa: runner ghi thêm `last_progress_at`; `is_runner_wedged` (nhịp tim
tươi, `processing[]` trống, vẫn giữ tin trong `2_processing/`, không
tiến triển >120s) → coi như chết, hồi tin và retire runner. Định nghĩa
đầy đủ 3 vị ngữ (wedged/idle/busy phantom) + production tracking:
RELAY_GATEWAY.md §2; lịch sử sự cố: PIPELINE_V2_SPEC.md §17.

## Command stop / new (2.0.2)

`stop` và `new` là command của owner, action "command",
params.command = "stop" | "new", prompt "/stop" | "/new". Cả hai được
claim và xử lý TRƯỚC mọi tin khác, ngay khi claim được, trong code
(`handle_command_message`, như `version`/`usage`), không giao worker —
luật đầy đủ xem RELAY_GATEWAY.md §2 ([STOP/NEW]) và §6. Tóm tắt:
`stop` dừng toàn bộ tin đang `2_processing/` (submit từng tin dạng
`failed` / `stopped_by_owner_stop` vì server từ chối status `stopped`
với 400; lease hết hạn thì chỉ chuyển sang `4_failed/`); tin
`1_pending/` không bị đụng. `new` đóng worker hiện tại và tạo runner
mới (UUID mới, reset turn-count) mà KHÔNG submit các tin đang
`2_processing/` — chúng giữ lease để worker mới claim lại. Tin command
còn trong inbox thì worker chạy `relay.py handle-command --inbox-file
<2_processing/<id>.json>`; `--dry-run` xem trước payload không
side-effect.

## Schema kết quả

submit_result: `{message_id, claim_id, status: "done"|"failed",
output: {file_paths (tối đa 8 gw://), notes, text}, error/error_code}`.
Command version/usage/stop/new: output.text là đúng một JSON object
string, notes null, file_paths [] — schema đầy đủ từng command xem
RELAY_GATEWAY.md §6. File kết quả đi qua Gateway upload, trả về
`gw://<uuid>/<name>` trong `output.file_paths` — không còn Dropbox path.

## Inbox — một consumer duy nhất (v2)

Inbox ở ~/workspace/agent-relay/inbox/ với 5 thư mục trạng thái —
luật đầy đủ (ghi atomic + idempotent, collect, submit một lần, retry
held payload, 409) xem RELAY_GATEWAY.md §2 ([PIPELINE V2]) và §6.

Safety: nếu đọc inbox bị gắn cờ, tuyệt đối không dùng params/group/history/
prompt từ bản đọc đó. Chỉ consumer đã gom sang 2_processing/ mới đọc
sidecar rồi submit đúng một lần failed / error safety_check_failed,
output {file_paths: [], notes: null, text: null}.

## Kênh vá Ed25519

Manifest đúng 12 trường, version_seq > last_seen_patch_seq, nonce chưa
dùng, expires_at trong tương lai <= 7 ngày, direction khớp semver,
operations 1-20 mục thuộc allowlist — verify chữ ký Ed25519 trên
canonical JSON bằng key đã ghim, snapshot trước khi áp, test fail thì
rollback. Luật đầy đủ xem RELAY_GATEWAY.md §4; code áp vá trong
bin/relay_patch.py.
