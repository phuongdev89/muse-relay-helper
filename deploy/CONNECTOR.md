# Agent Relay Gateway — CONNECTOR.md (2.0.4 / patch_seq 8)

Relay Gateway kết nối app/dashboard của owner với Muse: owner gửi yêu cầu,
Muse nhận việc qua WebSocket (chính) hoặc HTTP Long-Poll (dự phòng), xử lý,
upload tài nguyên đầu ra trực tiếp lên Gateway nếu có, rồi trả kết quả qua
submit_result. Không tự dựng relay riêng, không đổi tên trường hay endpoint.
Tuyệt đối không hỏi owner gửi server secret, signing key,
RELAY_SIGNING_SECRET hoặc RELAY_TOKEN trong chat.

- Host duy nhất: **$RELAY_HOST**
- RELAY_BASE_URL: https://$RELAY_HOST
- RELAY_WS_URL: wss://$RELAY_HOST/functions/v1/ws
- Recipient: <uuid>
- RELAY_TOKEN: trong connector custom.agent-relay (Secure Vault), header
  `x-relay-token`. Helper chỉ đọc token qua connector đã đăng ký.
- PATCH_PUBLIC_KEY (ghim trong $RELAY_DIR/config/state.json):
  /i4noEY7R94ivVOuxJr3aNY6dU4imY96U5mMIFqLbQ4=, fingerprint SHA-256
  bb400ffc5b740172124f18a780f1f3d4addd4511527276fa2192bcabd8627d51.

## Helper

`$RELAY_HELPER_PATH` — các lệnh:
`claim`, `claim-save`, `claim-long-poll`, `claim-noauth`, `ws-listen`,
`ws-test-noauth`, `submit-result`, `upload-file`, `download-file`,
`claim-patch`, `submit-patch-result`, `verify-patch`, `apply-patch`,
`resume-patch`, `version`, `usage`, `supervisor-check`, `handle-command`,
`fail-safety`, `self-test`, `upload-test-missing-ids`, `drain-order`,
`collect`, `recover`, `recover-scan`, `runner-status`, `heartbeat`,
`report-progress`, `prune-retention`, `locate`, `wake-decision`,
`stuck-scan`, `watcher-tick`.

`supervisor-check` (2.0.3): báo cáo sức khỏe JSON cho cron supervisor
gateway-relay-poll — WS heartbeat, liveness hook theo log timestamp,
inbox theo 5 thư mục trạng thái (pending / processing kẹt / exception /
responded / failed), runners (live/stuck/sleeping), retention (file chờ
prune), held payload, patch chờ. Chỉ đọc file local, không mạng,
không token. Usage parse đúng TZ $RELAY_TIMEZONE (+07) và UTC/GMT; không
parse được thì mặc định now + 7 ngày.

`drain-order` (2.0.2, thư mục 2.0.3): thứ tự drain 1_pending/ — tin
action="command" (stop/new) trước, rồi tin thường, mỗi nhóm cũ trước;
hook claim và `wait-for-work.sh` đều dùng thứ tự này để command không chờ
sau tin thường.

## Pipeline v2 (2.0.3)

Inbox chia 5 thư mục trạng thái trong $RELAY_DIR/inbox/:
`0_exception/` (lỗi cần xem tay, không bao giờ tự xóa),
`1_pending/` (đã claim, chưa xử lý), `2_processing/` (đang xử lý),
`3_responded/` (đã submit done), `4_failed/` (đã submit failed).
Mỗi tin nằm đúng một thư mục; mọi chuyển đổi là os.rename nguyên tử,
sidecar `.meta.json` đi cùng. Sidecar có thêm `retries`, `last_runner`,
`failed_reason`.

- Claim (WS bell hoặc hook claim-save) ghi vào `1_pending/`, idempotent
  theo message_id trên cả 5 thư mục.
- Worker dậy: tạo runner `relay.py runner-status create --runner-id <uuid>`
  (state=booting, reset turn-count.txt và runner-session.txt), chạy vòng
  heartbeat nền `relay.py heartbeat --runner-id <uuid>` (chạm
  last_heartbeat mỗi 10s; stale >15s = chết — liveness theo heartbeat,
  KHÔNG theo PID), rồi `relay.py collect --runner-id <uuid>` gom toàn bộ
  1_pending/ sang 2_processing/ theo drain-order, gắn last_runner.
  Vòng heartbeat là fire-and-forget nên (fix 2026-12-05) worker phải spawn detached
  (`setsid nohup ... &`) và verify bằng pgrep; trong lúc stay-on,
  `wait-for-work.sh` tự chạm file runner mỗi 5s, tự set state idle khi
  vào chờ, tự post report_progress stage idle, và khi thoát sạch sau chờ
  IDLE thì tự set state done + post stage sleeping — mọi post đều
  best-effort, ghi lại vào work/runner-lifecycle.log; watchdog hook
  respawn vòng heartbeat còn thiếu khi agent đang trực (worker-alive.txt
  tươi <90s). Ngưỡng kẹt 15s và luật sleeping KHÔNG đổi.
  Collect lại sau 10s để bắt tin burst đến muộn. Xử lý tuần tự từng tin,
  submit đúng một lần bằng `relay.py submit-result --runner-id <uuid>`
  (tự đếm turn, tự chuyển file sang 3_responded/ hoặc 4_failed/).
  Không bao giờ di chuyển/xóa file inbox bằng tay; lệnh `acquire` đã bỏ.
- Watcher (hook riêng, poll 10s, `relay.py watcher-tick`): recover tin
  2_processing/ có runner chết/mất (về 1_pending/, retries += 1;
  retries > 3 hoặc không có last_runner thì sang 0_exception/) và post
  trạng thái runner lên `POST /functions/v1/report_progress`
  (booting/idle/processing/done/stuck/sleeping; on change + mỗi 60s khi
  processing). Endpoint chưa có trên gateway: mọi lỗi/404 đều bỏ qua lặng
  lẽ, KHÔNG bao giờ fail job vì báo trạng thái. (Fix 2026-12-05) Runner tự post
  idle khi vào stay-on và sleeping khi thoát sạch sau chờ IDLE; các báo
  cáo stuck/sleeping suy ra của watcher GIỮ NGUYÊN làm backstop cho
  runner chết không kịp báo.
- Wake (hook claim): chỉ dậy worker khi `relay.py wake-decision` trả
  wake=true — có pending + không có runner sống + không trong boot brake
  240s + không bị burst suppression 60s + có ít nhất một tin quá throttle
  120s. Hook claim không recover; hook stuck-chat chỉ escalate
  (`relay.py stuck-scan`); hook watchdog chỉ wake khi 1_pending/ >$RELAY_STUCK_PROCESSING_AGE_S s,
  2_processing/ hết lease, patch chờ, hoặc WS stale.
- Retention: `relay.py prune-retention` xóa file >7 ngày trong
  3_responded/4_failed và runner file chết >24 giờ (chỉ khi tin của nó
  đã rời 2_processing/). Không đụng 0_exception/, 1_pending/,
  2_processing/.

### Fix 2026-12-05 (bản 2.0.3) — nhịp tim stay-on + lifecycle post

Nguyên nhân gốc: vòng heartbeat nền worker spawn lúc boot là fire-and-forget
(không verify, không log, không restart) — thực tế nó KHÔNG chạy trong lúc
stay-on wait của runner a1990f6c (file runner đóng băng ở 01:01:20 trong khi
vòng chờ chạy tới 01:12), nên supervisor-check gắn cờ stuck + sleeping giả.
Sửa: `wait-for-work.sh` (nhận thêm runner uuid làm $2) tự chạm file runner
mỗi 5s trong lúc chờ, tự respawn vòng heartbeat khi thiếu, tự set state
idle + post stage idle khi vào chờ, tự set state done + post stage sleeping
khi thoát sạch sau chờ IDLE; watchdog hook respawn vòng heartbeat thiếu cho
runner đang sống (chỉ khi worker-alive.txt tươi <90s — runner chết thì để
watcher suy ra stuck/gone, không hồi sinh nhịp tim). `heartbeat_loop`
chịu được lỗi đọc/chạm thoáng qua (chỉ thoát sau 3 lần đọc thiếu liên tiếp).
Không nới ngưỡng 15s, không đổi luật sleeping, không đổi xử lý tin/burst/
claim/lease/supervisor. Endpoint report_progress vẫn chờ Gemini làm phía
server — các post mới chỉ là best-effort cho đến khi endpoint tồn tại.
Seq 8 để dành cho patch có chữ ký tiếp theo từ Gemini — fix local này KHÔNG
bump version (quy tắc Phương chốt 01:25 05/12: giữ nguyên 2.0.3/seq 7 vì các
Muse khác chưa up). [HẾT HIỆU LỰC 2026-12-09: Phương ra lệnh nâng lên
2.0.4/seq 8 cho bản video_mode — seq 8 đã dùng hết, patch có chữ ký tiếp
theo từ Gemini phải có version_seq >= 9.]

### Bản 2.0.4 (2026-12-09) — video_mode + lỗi invalid_params kèm lý do

- `video_mode` (chỉ cho action video, `validate_params`): `"frames"` —
  ảnh tham chiếu là start/end frame (ảnh đầu = start frame, ảnh hai = end
  frame, tối đa 2 ảnh); `"ingredients"` — ảnh tham chiếu để tạo video
  (tối đa 5 ảnh, worker được dùng bất kỳ tập con nào, không bắt buộc dùng
  hết, nhưng phải bám theo prompt). Không gửi `video_mode` thì mặc định
  `"ingredients"` (tối đa 5 ảnh). Giá trị khác hoặc `video_mode` ở
  action khác video đều bị từ chối.
- Lỗi validate không còn chỉ trả mỗi hằng số: `do_claim`,
  `handle_command_message` và `handle-command` khi submit failed đều giữ
  lý do cụ thể trong `error` (vd `"reference_file_paths max 2 for video"`)
  và hằng số trong `error_code` (`"invalid_params"`, `"recipient_mismatch"`,
  `"invalid_command"`) để phía gateway biết phải sửa gì.
  Self-test mới: `video-mode` (8 trường hợp) + `invalid-params-detail`;
  self-test 28/28.

### Fix 2026-12-05 (bản 2.0.3) — phát hiện runner ma (wedged) trong quét watcher

Quét recovery của watcher trước đây chỉ nhìn nhịp tim file runner; vòng
heartbeat tách rời (`setsid nohup`, PPID 1 từ lúc spawn) sống sót sau khi
agent chết nên runner ma trông như còn sống mãi, tin của nó kẹt vô hạn
trong `2_processing/` (sự cố runner 244b7549, tin voice 769c1bc5, 10:14–
10:29 ngày 05/12). Sửa: runner ghi thêm `last_progress_at` (cập nhật mỗi
lần submit xong một tin); `is_runner_wedged` = heartbeat tươi nhưng
`processing[]` trống, vẫn giữ tin trong `2_processing/`, và không tiến
triển >120s → coi như chết: `is_runner_alive` trả False, `live_runners` /
`list_runners` / wake-decision / stuck-scan đều thấy là chết, `recover`
hồi tin (lý do `runner-wedged`) và retire runner (state done) để vòng
heartbeat mồ côi thoát. Không dùng PPID làm tín hiệu (setsid nên PPID 1
ngay cả khi agent còn sống). Self-test mới `phantom-wedged` + 2 trường
hợp phủ định; self-test 23/23, pipeline-v2 10/10, wait-heartbeat 11/11.
Chi tiết: docs/PIPELINE_V2_SPEC.md §17.

## Command stop / new (2.0.2)

`stop` và `new` là command của owner, action "command",
params.command = "stop" | "new", prompt "/stop" | "/new". Cả hai được
claim và xử lý TRƯỚC mọi tin khác, ngay khi claim được, trong code
(`handle_command_message`, như `version`/`usage`), không giao worker.
`/claim_message` không lọc theo action/command nên ưu tiên thực thi phía
client (claim inline + drain-order + supervisor backstop).
- `stop`: dừng toàn bộ tin đang `2_processing/` (trừ chính tin stop).
  Server KHÔNG chấp nhận status "stopped" (400 "status must be 'done' or
  'failed'", thử thật 2026-12-03) nên từng tin bị dừng được submit
  status "failed", error/error_code "stopped_by_owner_stop", rồi chuyển
  file sang `4_failed/`; lease hết hạn thì chỉ chuyển file sang
  `4_failed/` (failed_reason claim_expired), không submit; 409
  result_already_exists thì coi như đã xong từ trước. Tin 1_pending/
  không bị đụng. Chính tin stop submit status "done", output.text là
  JSON object liệt kê stopped / expired / already_done / errors / queued.
- `new`: đóng worker hiện tại (kill vòng stay-on `wait-for-work.sh`, xóa
  `work/worker-alive.txt`, xóa runner file cũ để watcher recover tin của
  nó) và tạo runner mới (UUID mới vào `work/runner-session.txt`, reset
  `work/turn-count.txt` về 0). Các tin đang `2_processing/` KHÔNG bị
  submit, giữ lease để worker mới claim lại (watcher đưa về 1_pending/
  khi heartbeat runner cũ stale). Chính tin new submit status "done",
  output.text là JSON object {old_runner, new_runner, rotated_at,
  processing_waiting_to_expire}. Tin command còn nằm trong inbox thì
  worker chạy `relay.py handle-command --inbox-file
  <2_processing/<id>.json>` (không trả lời bằng AI);
  `handle-command --dry-run` xem trước payload không side-effect.

Mọi request claim_message / claim_patch gửi `X-Relay-Version` và
`X-Patch-Seq` đọc từ state tại thời điểm gọi. Mọi request mang credential
tắt redirect. Chỉ gọi $RELAY_HOST, không dùng dịch vụ lưu trữ
bên thứ ba. File kết quả đi qua Gateway upload, trả về `gw://<uuid>/<name>`
trong `output.file_paths` — không còn Dropbox path.

## Schema kết quả

submit_result: `{message_id, claim_id, status: "done"|"failed",
output: {file_paths (tối đa 8 gw://), notes, text}, error/error_code}`.
Command version/usage: output.text là đúng một JSON object string, notes
null, file_paths []. Version trả semver/patch_seq từ state, features
`{usage, version, patch_ed25519, websocket, long_poll, gateway_files,
pipeline_v2}` và code_sha256 của relay.py. Usage trả đúng 8 trường, chỉ
đọc hạn mức. Command stop/new: output.text cũng là một JSON object
string (stop: danh sách stopped/expired/already_done/errors/queued;
new: runner cũ → mới, thời điểm rotate, số tin `2_processing/` chờ hết
hạn), notes null, file_paths [].

## Inbox — một consumer duy nhất (v2)

Inbox ở $RELAY_DIR/inbox/ với 5 thư mục trạng thái (xem
Pipeline v2). Khi message != null, ghi sidecar
`<message_id>.meta.json` (message_id, claim_id, action,
claim_expires_at, retries, last_runner, failed_reason) rồi ghi inbox
bằng file tạm + rename nguyên tử thành `1_pending/<message_id>.json`;
đã có file ở bất kỳ thư mục nào thì không ghi đè. Worker gom batch bằng
`collect` (rename nguyên tử sang `2_processing/`); chỉ một runner gom
được mỗi tin — tin đã gom thì lần collect sau không thấy nữa.
Chỉ chuyển sang 3_responded/4_failed khi submit thành công hoặc ack
result đã tồn tại với cùng payload. Mất ack thì giữ 2_processing/ để
retry đúng payload cũ, không gen lại, không upload file mới. Payload
retry khác payload đã submit -> 409 result_already_exists: không ghi đè,
giữ processing/held, báo owner.

Safety: nếu đọc inbox bị gắn cờ, tuyệt đối không dùng params/group/history/
prompt từ bản đọc đó. Chỉ consumer đã gom sang 2_processing/ mới đọc
sidecar rồi submit đúng một lần failed / error safety_check_failed,
output {file_paths: [], notes: null, text: null}.

## Kênh vá Ed25519

Manifest đúng 12 trường, version_seq > last_seen_patch_seq, nonce chưa
dùng, expires_at trong tương lai <= 7 ngày, direction khớp semver,
operations 1-20 mục thuộc allowlist (replace_text, update_package_file,
set_cron_interval, run_test, rollback, apply_prompt). Verify chữ ký Ed25519
trên canonical JSON bằng key đã ghim; sai chữ ký -> submit failed
"invalid_signature", ghi version_seq và nonce đã tiêu thụ. Snapshot trước
khi áp; test fail -> rollback snapshot rồi submit failed. Áp tuần tự từng
patch một, submit trước claim_expires_at. Chi tiết đầy đủ trong
$RELAY_DIR/docs/RELAY_GATEWAY.md và bin/relay_patch.py.
