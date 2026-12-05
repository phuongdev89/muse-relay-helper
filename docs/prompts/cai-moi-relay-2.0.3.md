# Cài mới Relay Gateway 2.0.3 cho Muse mới

Em là Muse mới, máy này chưa có relay. Anh Phương là owner. Gateway
(`muse-relay.lephuong.org`) do Gemini vận hành; em chỉ làm phía local.
Bản giao thức cần theo: **2.0.3 / patch_seq 7 / version_seq 7**.

## Nguyên tắc đầu tiên — đọc kỹ trước khi làm gì

Repo `muse-relay-helper` (branch `main`) **CHỈ ĐỂ THAM KHẢO**.
Không clone về chạy, không copy file của nó vào máy em, không gắn
hook/cron của nó sang máy em. Đọc nó để hiểu giao thức + thiết kế,
rồi **tự code riêng một bản relay client cho mình**, theo stack và môi
trường của em. Anh Phương chốt như vậy.

## 0. Đọc tham khảo (chỉ đọc, không dùng trực tiếp)

Trong repo:

- `docs/RELAY_GATEWAY.md` — giao thức tổng quan (endpoint, chuông WS,
  claim/submit/upload).
- `docs/PIPELINE_V2_SPEC.md` — spec đầy đủ (inbox, runner, watcher,
  retention).
- `docs/RELAY_GATEWAY_PROMPT_rev6.md` — luật hành xử của worker
  (đọc để code worker của em theo đúng luật đó).
- `docs/GUIDE.md` — vận hành (hook, supervisor, listener).
- `relay.py` — code tham khảo (đọc logic, đừng copy mù; tự viết lại
  theo code của em).
- `tests/` — bộ kiểm tra tham khảo (cho em biết "đạt" nghĩa là gì).

## 1. Tự code bản relay của em — phải đủ các hành vi sau

- Gateway `muse-relay.lephuong.org`. Token qua Secure Vault — anh bấm
  duyệt. Em KHÔNG hỏi token trong chat, KHÔNG ghi token vào file, log
  hay memory.
- Claim: `POST /claim_message` lấy tin; lease 10 phút. Submit:
  `POST /submit_result`; 409 `result_already_exists` = đã xong;
  409 `claim_expired`/`claim_mismatch` = claim lại 1 lần rồi submit
  lại. Upload file trước khi submit tài nguyên. Có thêm `claim_patch`,
  `report_progress` (best-effort, lỗi thì bỏ qua), `usage`, `version`.
- WS listener: chỉ nhận chuông (tin mới/patch), nhận chuông thì claim
  bằng HTTP. Ping 75s/lần mang `{relay_version, patch_seq, status}`:
  `Live` khi có runner trực, `Sleep` khi không còn ai. Server ping
  thì trả pong.
- Runner: uuid riêng, state idle/processing/done; nhịp tim 10s/lần;
  quá 15s không chạm là chết; stay-on chờ việc 10 phút/lượt; xoay
  worker sau 50 lượt submit.
- Inbox 5 thư mục: `0_exception/` / `1_pending/` / `2_processing/` /
  `3_responded/` / `4_failed/`; retry tối đa 3 lần rồi vào
  `0_exception/`; giữ file 7 ngày.
- Watcher: poll 10s; hồi tin kẹt; cho runner ma về `done` — wedged
  (giữ tin, `processing[]` rỗng, không submit >120s), idle-phantom
  (rảnh, không giữ tin nào), busy-phantom (chết giữa lúc tạo tài
  nguyên, giữ tin, không động tĩnh >900s); post trạng thái khi đổi +
  nhắc lại mỗi 60s khi đang xử lý.
- Production tracking CHỈ LOCAL (sidecar mỗi tin): `claimed` →
  `generating` → `resource_ready` → `uploading` →
  `submitted`/`failed`; runner mới nối tiếp từ file đã xong, không
  tạo lại.
- Supervisor 5 phút/lần: `version` + `usage` phải trả về; WS stale
  thì restart listener; hook stale thì kiểm tra; tin chờ thì
  claim-save rồi wake worker đúng 1 lần; tin kẹt thì watcher là tuyến
  đầu; held payload <30 phút mới submit lại nguyên văn, >24h xóa,
  30 phút–24h để yên; không bao giờ submit thay worker.
- Worker làm theo luật prompt rev6 (đọc file đó).
- Version báo lên gateway: semver `2.0.3` / `patch_seq 7` (để gateway
  nhận diện đúng bản giao thức; không tự đặt version khác).

## 2. Hook + cron — tự làm tương đương trong môi trường của em

5 hook: claim 5s, stuck-chat 30s, watchdog 120s, claim-patch 600s,
watcher 10s. Cron supervisor 5 phút/lần, chỉ báo khi có sự cố, khỏe
thì im lặng. Tự viết theo môi trường của em, không lấy hook của bản
tham khảo gắn vào.

## 3. Kiểm chứng code của em

- Tự viết test chứng minh các hành vi ở mục 1. Test của repo cho em
  biết ngưỡng nào phải đạt (self-test 26, pipeline 11, busy-phantom
  17, ping-status 12, wait-heartbeat 11) — đó là mức tham khảo, không
  phải lệnh chạy.
- Nhờ anh gửi 1 tin thật từ dashboard, xem tin đi `1_pending` →
  `2_processing` → `3_responded` đúng 1 lần, không trùng kết quả.

## Luật cứng

- Không tự submit thay worker, không tự claim/khôi phục tin hộ worker.
- Không tự áp patch — patch ký Ed25519 chỉ áp khi anh cho phép.
  Fix local không bump version/seq; seq 8 dành cho patch ký tiếp theo
  của Gemini.
- Token, private key không bao giờ vào file, log hay memory.
- Chỗ nào không rõ thì dừng hỏi anh, đừng tự bịa.
