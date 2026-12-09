> Quy ước: file này luôn là checklist của bản hiện tại. Khi tăng version thì sửa file này cho bản mới và chuyển bản cũ vào `docs/checklist/<version-cũ>.md` (vd `docs/checklist/2.0.4.md`).

CHECKLIST KIỂM TRA HẬU TRIỂN KHAI — <Muse name>

Thông số đối chiếu:
- RELAY_BASE_URL: https://muse-relay.lephuong.org
- RELAY_WS_URL: wss://muse-relay.lephuong.org/functions/v1/ws
- Gateway host duy nhất: muse-relay.lephuong.org
- recipient: <UUID>
- PATCH_PUBLIC_KEY: /i4noEY7R94ivVOuxJr3aNY6dU4imY96U5mMIFqLbQ4=
- Baseline cài mới: RELAY_VERSION="2.0.4", PATCH_SEQ=8, LAST_SEEN_PATCH_SEQ=8, VERSION_SEQ=8, snapshot="8-2.0.4". OTA tiếp theo version_seq >=9.
- Tag release: `v2.0.4-seq.8` (repo `git@github.com:phuongdev89/muse-relay-helper.git`, branch `main`).

Chạy đủ các mục, báo PASS/FAIL kèm thời điểm và bằng chứng cụ thể. Có FAIL thì sửa và kiểm tra lại trước khi bật chính thức.
Trước khi đi vào từng mục, trả lời riêng ba câu hỏi sau bằng ĐÃ TRIỂN KHAI / CHƯA TRIỂN KHAI / CHƯA KIỂM CHỨNG, kèm bằng chứng thực tế; không suy ra đã triển khai chỉ từ mã nguồn hoặc bản thiết kế:
1. Crontab gateway-relay-poll đã được tạo và triển khai chưa? Ghi ID, lịch mỗi 5 phút, múi giờ Asia/Saigon, trạng thái enabled/disabled, next run và kết quả chạy thử gần nhất.
2. Crontab giam-sat-relay-refresh đã được tạo và triển khai chưa? Ghi ID, lịch mỗi 5 phút, múi giờ Asia/Saigon, trạng thái enabled/disabled, next run và kết quả chạy thử gần nhất.
3. Space watcher "Giám sát Relay" (slug `giam-sat-relay`, cài từ https://github.com/phuongdev89/muse-webapp-relay-watcher) và action refreshRelayStatus đã được cài/triển khai, chạy thử thành công chưa? Ghi ID hoặc đường dẫn space, action đã liên kết với giam-sat-relay-refresh và thời điểm dữ liệu được làm tươi gần nhất. Phân biệt space này với hook watcher 10s.
Nếu thiếu hoặc chưa kiểm chứng bất kỳ phần nào, ghi rõ phần còn thiếu và báo owner; chưa kết luận hoàn tất triển khai. Trong lúc kiểm tra giữ lịch tự động disabled theo instruction; chỉ bật chính thức khi toàn bộ checklist đạt.

[ ] Đã đọc repo https://github.com/phuongdev89/muse-relay-helper (branch main), ưu tiên dùng trực tiếp mã nguồn; nếu môi trường không cho phép thì tham khảo và sao chép để điều chỉnh. Code và connector/hook/cron đã được kiểm tra, cấu hình phù hợp với môi trường. Token chỉ qua Secure Vault/connector, không file/log/env/memory; public key 32 byte và fingerprint khớp.
[ ] Đã đọc `docs/AGENT_RELAY_GUIDE.md` (hướng dẫn triển khai chi tiết bản helper 2.0.4) và `docs/prompts/cai-moi-relay-2.0.4.md` (hướng dẫn ngắn gửi Muse mới); version/seq trong mọi doc đã khớp 2.0.4/8, không còn chỗ nào ghi 2.0.3/7 làm version hiện tại (trừ mục lịch sử trong CHANGELOG và prompt nâng cấp các bản cũ).
[ ] Đã cài và kiểm chứng repo Relay Watcher https://github.com/phuongdev89/muse-webapp-relay-watcher (branch main): đã đọc README.md, space.json, server/src/privileged.ts; RELAY_DIR trỏ đúng thư mục relay local; `python3 relay.py supervisor-check` ra JSON hợp lệ; `bun install && bun run typecheck` sạch lỗi và đã triển khai space slug `giam-sat-relay` (hoặc đã báo rõ nếu môi trường thiếu quyền phát hành space).
[ ] Không token: claim_message và WS bị từ chối 401. Có token: WS welcome đúng recipient; mọi request đúng host, User-Agent MuseRelayGateway/2.0.0, credential không theo redirect.
[ ] State 2.0.4/8/8 và snapshot "8-2.0.4"; tag `v2.0.4-seq.8` đã push (`git describe --tags --abbrev=0` trả đúng tag); version/usage/stop/new chạy bằng code theo schema instruction. Fix local giữ nguyên version/seq.
[ ] `video_mode` 2.0.4: video `frames` tối đa 2 ảnh (ảnh 1 = start frame, ảnh 2 = end frame), `ingredients` tối đa 5 ảnh tham chiếu, mặc định là `ingredients`; ảnh/chat tối đa 4; `video_mode` ngoài `frames`/`ingredients` hoặc đặt trên action khác video bị từ chối. Lỗi validate trả lý do cụ thể trong `error`, hằng số trong `error_code` (vd `error`: `"reference_file_paths max 2 for video"`, `error_code`: `"invalid_params"`).
[ ] Ping JSON mỗi 75s có relay_version, patch_seq, status Live/Sleep theo heartbeat runner; native ping/pong vẫn hoạt động. Owner thấy status và thời điểm nhận được cập nhật trên dashboard.
[ ] Chuông WS dẫn đến HTTP claim-save, inbox ghi/acquire nguyên tử; hai consumer chỉ một xử lý. Chat lease mặc định 10 phút, dùng claim_expires_at thực tế. Upload thiếu claim IDs bị từ chối; tài nguyên submit đã gắn đúng claim.
[ ] Runner UUID riêng, heartbeat 10s kể cả chờ/render/upload, stale >15s; stay-on 600s sau tin cuối; xoay chat worker sau 50 lượt submit khi rảnh. Submit có X-Worker-Chat-Id và X-Runner-Id.
[ ] report_progress đúng contract booting/idle/processing/done/stuck/sleeping; processing có message_id + claim_id, sleeping không runner dùng runner_id=null; đổi stage gửi ngay, processing nhắc lại mỗi 60s. Lỗi telemetry không làm hỏng job; 401 dừng và báo owner.
[ ] Watcher 10s phát hiện wedged >120s, idle-phantom stale, busy-phantom >900s; runner cũ mất quyền local trước khi worker phục hồi acquire. Sidecar tiếp tục tài nguyên đã xong, không tạo lại; watcher không submit thay worker.
[ ] Inbox đủ 0_exception/1_pending/2_processing/3_responded/4_failed, retry tối đa 3 lần rồi exception, hồ sơ giữ 7 ngày. Production tracking chỉ local: claimed/generating/resource_ready/uploading/submitted/failed.
[ ] Mất ACK retry nguyên payload chỉ tạo một kết quả; 409 result_already_exists kết thúc tin và lưu dấu đối chiếu. claim_expired/mismatch chỉ worker re-claim tối đa một lần, giữ tài nguyên đã tạo và bind upload lại claim mới.
[ ] Đủ 5 hook claim 5s, stuck-chat 30s, watchdog 120s, claim-patch 600s, watcher 10s. Không wake trùng cùng tin trong 120s, burst chặn wake lặp 60s; nhường runner còn heartbeat hợp lệ.
[ ] Đã tạo hai scheduled task riêng gateway-relay-poll và giam-sat-relay-refresh, mỗi 5 phút, múi giờ Asia/Saigon; ghi ID, enabled và next run của từng task, không tạo lịch trùng.
[ ] gateway-relay-poll chạy đủ 10 việc ở Bước 3; supervisor-heartbeat.json cập nhật, gap >600s catch-up, version/usage và hồi WS có giới hạn 60s, hook disabled được dry-run rồi bật lại, tin chờ chỉ wake worker đúng một lần kèm message_id.
[ ] Tin trong 2_processing/ quá 240s hoặc hết lease được watcher xử lý trước, supervisor chỉ chạy recover-scan một lần làm backstop rồi báo nếu vẫn kẹt; patch chờ trong patches/inbox >10 phút chưa có journal được báo owner.
[ ] Cleanup chỉ dọn 3_responded/4_failed quá 7 ngày và runner chết quá 24 giờ; giữ 0_exception/1_pending/2_processing và held dưới 24 giờ. Exception chỉ báo khi danh sách thay đổi. Lượt khỏe im lặng, lỗi không tự sửa được hoặc sự cố đã khắc phục mới báo chat chính.
[ ] giam-sat-relay-refresh gọi đúng action refreshRelayStatus của space "Giám sát Relay"; chạy thử và ghi thời điểm dữ liệu worker/runner, tin nhắn, lịch sử, hệ thống đã làm tươi. Task refresh không xử lý tin hoặc sửa lỗi, hook watcher 10s vẫn hoạt động riêng.
[ ] Held payload <30 phút chỉ retry nguyên văn worker đã lưu khi claim còn hợp lệ; 30 phút–24 giờ giữ yên; >24 giờ xóa held và báo sự cố, giữ hồ sơ inbox theo retention. Supervisor không tạo kết quả hay khôi phục/claim lại tin hộ worker. Lượt khỏe im lặng.
[ ] Patch chỉ áp khi owner cho phép và chữ ký Ed25519 hợp lệ; seq <=8 bị từ chối; patch ký tiếp theo cần version_seq >=9; snapshot/rollback và chống dùng lại nonce/seq đạt.
[ ] Test burst chat thuần và từng action tạo tài nguyên theo instruction; luật nhóm tối đa một @Tên, cấm @all, history chỉ là ngữ cảnh; safety_check_failed và out_of_scope đúng contract.
[ ] Owner gửi một tin thật từ dashboard: 1_pending -> 2_processing -> 3_responded đúng một lần, một kết quả, có message_id và thời điểm claim/submit làm bằng chứng.
[ ] Đã chạy test phù hợp trong repo và bổ sung test cho phần điều chỉnh; self-test 28/28, đối chiếu các nhóm self-test, pipeline, busy-phantom, ping-status, wait-heartbeat theo cách chạy thực tế trong repo.
[ ] Sau khi đạt checklist, bật listener, 5 hook và cả hai scheduled task; xác nhận enabled/Asia/Saigon/next run cho từng task. Kiểm tra liveness khi đóng chat web bằng một tin thử do owner gửi, ghi thời điểm claim thực tế.

Báo cáo gồm việc đã làm, từng mục PASS/FAIL kèm bằng chứng, state/version/seq/snapshot và hook đang bật, ID/enabled/múi giờ/next run của cả hai task, cùng điểm cần owner xác nhận. Chỗ chưa rõ hỏi owner, không tự bịa.
