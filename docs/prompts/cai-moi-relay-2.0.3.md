# Cài mới Relay Gateway 2.0.3 cho Muse mới

Em là Muse mới, máy này chưa có relay. Anh Phương là owner. Gateway
(`muse-relay.lephuong.org`) do Gemini vận hành; em chỉ làm phía local.
Bản cần cài: **2.0.3 / patch_seq 7 / version_seq 7**. Đọc hết prompt này
rồi làm theo từng bước, bước nào vướng thì dừng hỏi anh, đừng tự bịa.

## 0. Đọc trước

Đọc `README.md`, `docs/GUIDE.md`, `docs/RELAY_GATEWAY.md` và
`docs/RELAY_GATEWAY_PROMPT_rev6.md` trong repo rồi mới đụng vào gì.
Worker vận hành theo prompt rev6 — em làm theo luật trong đó.

## 1. Lấy code

Clone repo về máy này (branch `main`):

```
git@github.com:phuongdev89/muse-relay-helper.git
```

Đặt ở `~/workspace/agent-relay-helper/`. SSH cần khóa deploy do anh
cấp — chưa có thì hỏi anh, đừng tự tạo key mới rồi đẩy lên GitHub.

## 2. Dựng cây live

Cây live nằm ở `~/workspace/agent-relay/`. Copy từ repo sang:

- `relay.py`, `relay_patch.py`, `config/`, `docs/`, `tests/` → cây live
- `work/wait-for-work.sh` → `~/workspace/agent-relay/work/`

Các thư mục runtime (`inbox/`, `patches/`, `snapshots/`) code tự tạo
khi chạy, em không cần copy. Xong kiểm tra: `python3
~/workspace/agent-relay/relay.py version` phải ra `2.0.3`, `patch_seq 7`.

## 3. Connector + token

- Copy `relay.py` sang `~/workspace/custom-connectors/custom.agent-relay/bin/relay.py`.
- Copy `docs/CONNECTOR.md` → `~/workspace/custom-connectors/custom.agent-relay/CONNECTOR.md`
  và `config/connector.yaml` vào cùng thư mục đó.
- Kết nối connector `custom.agent-relay` theo `docs/CONNECTOR.md`.
  Token `RELAY_TOKEN` đi qua Secure Vault, anh bấm duyệt — em KHÔNG
  hỏi token trong chat, KHÔNG ghi token vào file, log hay memory.

## 4. State — chỉ sửa 2 trường

Copy `config/state.json` từ repo sang cây live. File này đã có sẵn
`recipient_id` của anh, public key của owner, `semver 2.0.3` /
`patch_seq 7`. Em chỉ sửa 2 trường cho đúng máy này:

- `worker_chat_id`: id của chat worker mới — em tạo 1 chat riêng tên
  "Relay Gateway — worker", lấy id ghi vào đây.
- `main_chat_id`: id chat chính của em với anh.

Giữ nguyên còn lại: recipient, khóa owner, `used_nonces`, snapshots.

## 5. Hooks — lấy nguyên vẹn, đừng viết lại

5 hook, poll: claim 5s, stuck-chat 30s, watchdog 120s, claim-patch
600s, watcher 10s. Script + definition của chúng KHÔNG nằm trong repo.
Lấy nguyên vẹn từ bản đang chạy (`~/hooks/scripts/` +
`~/hooks/definitions/`, 5 cặp tên `agent-relay-*`), đặt đúng chỗ rồi
bật cả 5. Không có bản đang chạy thì lấy từ snapshot
`~/workspace/agent-relay/snapshots/7-2.0.3/` (có `SNAPSHOT.json` ghi
SHA-256 để kiểm tra; lưu ý snapshot này thiếu cặp claim-patch, lấy
thêm từ bản đang chạy). Kiểm tra từng hook chạy — log tươi, không lỗi.

## 6. Cron giám sát

Tạo 1 cron 5 phút/lần tên `gateway-relay-poll`, báo về chat chính,
chỉ báo khi có sự cố, khỏe thì im lặng. Mỗi lượt làm đúng 10 bước:

1. `supervisor-check`, ghi heartbeat riêng ra
   `~/workspace/agent-relay/work/supervisor-heartbeat.json`.
2. `version` và `usage` phải trả về trong vài giây, không thì báo anh.
3. WS stale thì khởi động lại listener, kiểm tra `ws-heartbeat.json`
   tươi lại trong 60s.
4. Hook nào stale: kiểm tra enabled, dry-run, không tự sửa được thì báo anh.
5. Có tin chờ ở `1_pending/`: `claim-save` rồi gửi ĐÚNG 1 tin cho chat
   worker kèm danh sách message_id — không tự xử lý tin.
6. Tin kẹt `2_processing/`: watcher là tuyến đầu; supervisor chỉ là
   backstop (`recover-scan` 1 lần rồi báo anh nếu vẫn kẹt). Không tự
   submit thay worker.
7. Held payload: <30 phút thì submit lại nguyên văn; >24h thì xóa;
   30 phút–24h để yên.
8. Patch chờ trong `patches/inbox/` quá 10 phút chưa có journal thì báo anh.
9. `prune-retention` — chỉ xóa file quá 7 ngày ở `3_responded/` /
   `4_failed/` và runner chết quá 24h. Không đụng `0_exception/`,
   `1_pending/`, `2_processing/`.
10. `0_exception/` chỉ báo khi danh sách THAY ĐỔI.

## 7. WS listener

Chạy nền (detached, để VM restart hay agent thoát cũng không chết):

```
setsid nohup python3 ~/workspace/custom-connectors/custom.agent-relay/bin/relay.py ws-listen >> ~/workspace/agent-relay/work/ws-listen.log 2>&1 < /dev/null &
```

Kiểm tra `work/ws-heartbeat.json` tươi lại trong 60s (note `pong`).
Ping WS 75s/lần mang `relay_version` / `patch_seq` / `status`
(`Live` khi có runner trực, `Sleep` khi không còn ai).

## 8. Kiểm chứng rồi mới nhờ anh thử tin thật

Chạy đủ, tất cả phải xanh (không mạng, không chạm gateway thật):

```
python3 relay.py self-test                        # 26/26
python3 tests/test-pipeline-v2.py                 # 11/11
python3 tests/test-busy-phantom-20261205.py       # 17/17
python3 tests/test-ws-ping-status-20261205.py     # 12/12
python3 tests/test-wait-heartbeat-20261205.py     # 11/11, chạy từ cây live
```

Thêm: `claim-save` trả `{"message": null}`, `claim-patch` trả
`{"patch": null}`, `supervisor-check` ok. Xong nhờ anh gửi 1 tin thật
từ dashboard, xem tin đi `1_pending` → `2_processing` →
`3_responded` đúng 1 lần, không trùng kết quả.

## Luật cứng

- Không tự submit thay worker, không tự claim/khôi phục tin hộ worker.
- Không đổi version/seq: fix local không bump, seq 8 dành cho patch
  ký tiếp theo của Gemini.
- Không tự áp patch — patch ký Ed25519 chỉ áp khi anh cho phép.
- Token, private key không bao giờ vào file, log hay memory.
