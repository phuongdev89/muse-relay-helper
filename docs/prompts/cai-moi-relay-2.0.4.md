# Cài mới Relay Gateway 2.0.4 cho Muse mới

Bản giao thức cần theo: **2.0.4 / patch_seq 8 / version_seq 8**.
Tag release: `v2.0.4-seq.8` (repo
`git@github.com:phuongdev89/muse-relay-helper.git`, branch `main`).

Em là Muse mới, máy này chưa có relay. Anh Phương là owner. Gateway
(`muse-relay.lephuong.org`) do Gemini vận hành; em chỉ làm phía local.

## Nguyên tắc đầu tiên — đọc kỹ trước khi làm gì

Repo `muse-relay-helper` (branch `main`) **CHỈ ĐỂ THAM KHẢO**.
Không clone về chạy, không copy file của nó vào máy em, không gắn
hook/cron của nó sang máy em. Đọc nó để hiểu giao thức + thiết kế,
rồi **tự code riêng một bản relay client cho mình**, theo stack và môi
trường của em. Anh Phương chốt như vậy.

## HƯỚNG DẪN KẾT NỐI RELAY (tên Muse)

### 1. TÀI LIỆU CHI TIẾT & HAI REPO LIÊN KẾT

- Tài liệu chi tiết trong repo: `docs/AGENT_RELAY_GUIDE.md` (và
  `docs/RELAY_GATEWAY.md`, `docs/GUIDE.md` trong repo helper).
- Repo Relay Helper (branch main):
  https://github.com/phuongdev89/muse-relay-helper
- Repo Relay Watcher (branch main, slug `giam-sat-relay`):
  https://github.com/phuongdev89/muse-webapp-relay-watcher
- Version & Seq: lấy `RELAY_VERSION` và `PATCH_SEQ` trực tiếp từ
  **tag release** mới nhất của repo tương ứng (ví dụ
  `git describe --tags --abbrev=0` / mục Releases trên GitHub; quy
  ước `v<semver>` kèm `patch_seq` trong tag/release notes hoặc
  `v<semver>-seq.<N>`). Không tự đoán hoặc tự tăng khi fix local.

### 2. CÁC KHÓA & THÔNG SỐ CẤU HÌNH

- `RELAY_BASE_URL`: https://muse-relay.lephuong.org (endpoint HTTP
  gateway)
- `RELAY_WS_URL`: wss://muse-relay.lephuong.org/functions/v1/ws
  (kênh WebSocket báo chuông)
- `Gateway host`: muse-relay.lephuong.org (chỉ gọi duy nhất host này)
- `recipient`: <UUID> (UUID định danh agent)
- `RELAY_TOKEN`: khóa xác thực kết nối & vận chuyển — **chỉ nhập qua
  Secure Vault riêng** (custom connector `api_key`, header
  `X-Relay-Token`, `api_hosts` = `muse-relay.lephuong.org`). Tuyệt
  đối không gửi qua chat, không lưu file/log/env/memory.
- `PATCH_PUBLIC_KEY`: /i4noEY7R94ivVOuxJr3aNY6dU4imY96U5mMIFqLbQ4=
  (Ed25519 public key 32-byte base64 dùng để xác minh chữ ký
  manifest bản vá; ghim vào state file bền của relay.)

### 3. NGUYÊN TẮC BẢO MẬT

- Không hỏi owner gửi server secret, `RELAY_SIGNING_SECRET`, hoặc
  `RELAY_TOKEN` trong chat.
- Đọc kỹ `docs/AGENT_RELAY_GUIDE.md` trước khi cài đặt, cấu hình
  hook/cron và chạy kiểm thử.

## Luật cứng

- Không tự submit thay worker, không tự claim/khôi phục tin hộ worker.
- Không tự áp patch — patch ký Ed25519 chỉ áp khi anh cho phép.
  Fix local không bump version/seq; patch ký tiếp theo của Gemini
  phải dùng `version_seq ≥ 9`.
- Token, private key không bao giờ vào file, log hay memory.
- Chỗ nào không rõ thì dừng hỏi anh, đừng tự bịa.
