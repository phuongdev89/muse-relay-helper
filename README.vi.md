# Muse Relay Gateway — helper phía local

Helper local cho **Muse Relay Gateway** (`muse-relay.lephuong.org`).
Nó nối gateway với một worker Muse chạy local: gateway báo tin mới
qua WebSocket chỉ-chuông, code này claim tin qua HTTP, đưa tin qua
pipeline 5 thư mục rồi submit kết quả về. Một bộ hook (claim,
stuck-chat, watcher, watchdog, supervisor) giữ worker thức, thu hồi
việc kẹt và báo cáo sức khỏe.

> Bản tiếng Anh: [README.md](README.md) ·
> Hướng dẫn đầy đủ: [docs/GUIDE.vi.md](docs/GUIDE.vi.md) · [docs/GUIDE.md](docs/GUIDE.md)

**Phiên bản hiện tại: 2.0.3 / patch_seq 7 / version_seq 7.**
Fix local **không** tăng version (xem *Quy tắc version* bên dưới).

## Luồng đọc — triển khai theo thứ tự này

Đọc theo thứ tự dưới đây. Mỗi bước ứng với một bước triển khai;
đừng nhảy vào code trước khi đọc spec.

1. **README.vi.md** (file này) — tổng quan, bố cục và luồng đọc này.
2. **`docs/RELAY_GATEWAY.md`** — spec canonical: kết nối, chuông,
   claim, upload/download, kênh vá Ed25519, schema. Hiểu giao thức trước.
3. **`docs/PIPELINE_V2_SPEC.md`** — thiết kế v2: pipeline 5 thư mục,
   vòng đời runner, watcher. Hiểu pipeline hoạt động thế nào.
4. **`docs/GUIDE.vi.md`** — hướng dẫn vận hành: triển khai, hook,
   CLI, vận hành, troubleshooting. Đọc trước khi triển khai.
5. **`docs/CONNECTOR.md`** — tham chiếu connector: token Secure Vault,
   lệnh helper. Đọc khi gắn connector.
6. **Triển khai helper** (GUIDE.vi.md §6 + Cài đặt nhanh bên dưới):
   copy `relay.py` ra cây live và bản copy connector, gắn các hook,
   và lập cron supervisor 5 phút (`gateway-relay-poll`, "Relay supervisor").
7. **Triển khai webapp watcher** (repo riêng):
   https://github.com/phuongdev89/muse-webapp-relay-watcher —
   làm theo README của repo đó, rồi bật scheduled task **Relay watcher**
   (cron id `giam-sat-relay-refresh`, mỗi 5 phút).
8. **`docs/RELAY_GATEWAY_PROMPT_rev6.md`** — prompt worker: hướng dẫn
   theo phase mà worker làm theo. Đọc trước khi chạy worker.
9. **Kiểm chứng**: chạy test (mục Test bên dưới) và gửi 1 tin thật
   từ dashboard để xác nhận vòng lặp đầy đủ.

Cài đặt bằng Muse: `docs/prompts/cai-moi-relay-2.0.3.md` (cài mới)
hoặc `docs/prompts/nang-cap-2.0.2-len-2.0.3.md` (nâng cấp từ 2.0.2) —
prompt tham khảo; tự code riêng.

## Bố cục

| Đường dẫn | Nội dung |
| --- | --- |
| `relay.py` | Helper gateway: claim/submit, pipeline v2, trạng thái runner, heartbeat, thu hồi, watcher, supervisor-check, self-test |
| `relay_patch.py` | Engine patch ký Ed25519 (verify / snapshot / apply / resume) |
| `work/wait-for-work.sh` | Vòng chờ stay-on: worker đang trực chờ thêm 10 phút |
| `config/state.json` | Version, patch seq, recipient, public key của owner (không có token — xem *Bảo mật*) |
| `config/connector.yaml` | Manifest connector |
| `docs/` | Spec, prompt worker (rev6), ghi chú connector, nội dung cron, archive |
| `tests/` | Acceptance test pipeline v2 + test heartbeat stay-on |

Các thư mục runtime (`inbox/`, file trạng thái trong `work/`,
`patches/`, `snapshots/`, `releases/`, `groups/`) **không** nằm trong
repo này; xem `.gitignore`. Chỉ `work/wait-for-work.sh` được track.

## Một tin đi qua hệ thống như thế nào

1. Gateway gửi **chuông** (`message_available`) qua WebSocket.
   Chuông không mang nội dung, chỉ có id.
2. Hook claim (`agent-relay-claim`, mỗi 5 giây) hoặc WS listener
   claim tin qua HTTP (`claim_message`, lease 30 phút) rồi ghi vào
   `inbox/1_pending/` kèm file sidecar metadata.
3. Worker dậy, tạo runner (`runner-status create`), gom toàn bộ
   chùm đang chờ sang `inbox/2_processing/`.
4. Sau mỗi lần submit, tin chuyển sang `inbox/3_responded/` (xong)
   hoặc `inbox/4_failed/` (lỗi). Tin không thu hồi được thì sang
   `inbox/0_exception/`.
5. Xong một chùm, worker trực thêm 10 phút
   (`wait-for-work.sh 600`) rồi báo cáo và ngủ. Đủ 50 lượt submit
   thì xoay worker mới.

Chi tiết đầy đủ: [docs/GUIDE.vi.md](docs/GUIDE.vi.md).

## Cài đặt nhanh

```bash
git clone git@github.com:phuongdev89/muse-relay-helper.git
cd muse-relay-helper
# 1. Cấu hình: copy .env.example thành .env rồi điền giá trị CỦA MÌNH
#    (host, <recipient-id>, <worker-chat-id>, <owner-public-key-b64>,
#    id tin bị ghim, đường dẫn, ngưỡng). Chỉ commit .env.example —
#    .env bị gitignore, không bao giờ push. KHÔNG ghi RELAY_TOKEN vào
#    .env; token ở Secure Vault (connector custom.agent-relay).
#    Cây live cũng cần 1 bản ở ~/workspace/agent-relay/.env.
cp .env.example .env
# 2. Deploy lên đường dẫn live (xem docs/GUIDE.vi.md — cây live ở
# ~/workspace/agent-relay, bản copy connector ở
# ~/workspace/custom-connectors/custom.agent-relay/bin/relay.py).
# Gắn các hook (~/hooks/definitions/agent-relay-*.json) và cron
# supervisor 5 phút (docs/legacy-watchdog-cron.md).
```

## Cấu hình (.env)

Không giá trị triển khai nào fix cứng trong code hay tài liệu: host,
recipient, id chat, public key của owner, id tin bị ghim, đường dẫn và
mọi timeout/ngưỡng đều đọc từ `.env` (ưu tiên: biến môi trường thật >
`.env` > `config/state.json` chỉ cho identity > mặc định trong code
chỉ cho ngưỡng). Identity không có mặc định trong code — thiếu `.env`
(hoặc fallback `state.json` cũ) thì lệnh cần nó sẽ báo lỗi rõ ràng
chứ không lặng lẽ dùng id của người khác. Tài liệu và config mẫu chỉ
dùng placeholder `<...>` (`<recipient-id>`, `<worker-chat-id>`,
`<owner-public-key-b64>`, `<pinned-message-id>`, `<uuid-của-runner>`),
không bao giờ ghi id/key thật.

## Không gian giám sát

Bảng điều khiển trực tiếp ("Giám sát Relay") là một space riêng trong
repo riêng — nó **không** thuộc repo helper này:

- Repo: https://github.com/phuongdev89/muse-webapp-relay-watcher
- Sau khi triển khai repo đó, bật scheduled task **Relay watcher**
  (cron id `giam-sat-relay-refresh`, mỗi 5 phút), nó gọi action
  `giam-sat-relay.refreshRelayStatus` để làm tươi space.

Helper này chỉ dẫn link tới repo watcher; một lượt triển khai đầy đủ
gồm 2 bước: helper này, rồi space watcher + scheduled task của nó.

## Test

```bash
python3 relay.py self-test                 # suite tích hợp (24 case)
python3 tests/test-pipeline-v2.py          # acceptance pipeline v2 (11 test)
python3 tests/test-wait-heartbeat-20261205.py  # heartbeat stay-on (11 test)
```

Test wait-heartbeat viết cho cây live; trong repo này chạy nó với
shim `HOME` để mọi ghi chép rơi vào trong repo (xem `docs/GUIDE.vi.md`,
mục *Testing*).

## Runner ma: wedged và idle phantom

Runner mà agent chết giữa chừng có thể trông vẫn sống, vì vòng
heartbeat tách ra vẫn giữ `last_heartbeat` tươi. Watcher biết 2 loại:

- **Wedged** — runner còn giữ ít nhất 1 tin trong `2_processing/`,
  `processing[]` trống, và không submit gì quá 120 giây. Tin của nó
  được thu hồi, runner bị cho về done.
- **Idle phantom** (fix 2026-12-05, vụ `<incident-id>`) —
  runner **không giữ** tin nào nên luật wedged không nhìn thấy. Nó bị
  gắn cờ khi đang idle mà nhịp tim tươi nhưng không còn agent đứng
  sau: runner không phải runner hiện tại mà không submit quá 120 giây,
  hoặc runner hiện tại mà không submit quá 300 giây **và**
  `worker-alive.txt` cũ quá 60 giây **và** không còn `wait-for-work.sh`
  nào chạy cho nó. Runner thật đang trực (waiter đang chạy,
  `worker-alive.txt` tươi) không bao giờ bị gắn cờ nhầm. Idle phantom
  bị watcher cho về `done`, vòng heartbeat mồ côi tự thoát, và hook
  claim có thể gọi runner mới dậy thay vì báo `runner-on-duty` mãi.

## Quy tắc version

- **Fix local không bao giờ tăng version.** Cây này giữ 2.0.3 / seq 7
  cho tới khi có patch ký nói khác.
- **Seq 8 để dành** cho patch ký tiếp theo từ Gemini
  (Ed25519, `relay_patch.py` verify trước khi apply).

## Bảo mật

- `RELAY_TOKEN` nằm trong Secure Vault (connector
  `custom.agent-relay`). Nó **không bao giờ** nằm trong repo, trong
  file, trong log hay trong memory. `config/state.json` tự ghi chú
  điều này.
- Public key Ed25519 của owner nằm trong `config/state.json`;
  envelope patch được verify bằng key này trước khi apply.
- Không bao giờ commit token, private key hay credential. Lệnh quét
  secret dưới đây phải luôn sạch:

```bash
grep -rniE "RELAY_TOKEN\s*=|-----BEGIN.*PRIVATE KEY-----|ghp_|github_pat_|sk-[A-Za-z0-9]{20,}" \
  relay.py relay_patch.py docs config tests work
```
