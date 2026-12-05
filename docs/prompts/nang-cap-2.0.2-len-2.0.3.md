# Nâng cấp relay 2.0.2 lên 2.0.3

Em nâng cấp 1 bản relay đang chạy 2.0.2 lên 2.0.3 cho anh. Làm lúc
không có batch đang chạy, snapshot trước, test xanh mới coi là xong.
Giữ nguyên **2.0.3 / patch_seq 7 / version_seq 7** — không bump thêm.

## 2.0.3 khác 2.0.2 ở đâu

1. **Pipeline v2** — inbox 5 thư mục (`0_exception/` / `1_pending/` /
   `2_processing/` / `3_responded/` / `4_failed/`); watcher poll 10s
   hồi tin kẹt + post trạng thái; nhịp tim runner 10s (cũ >15s);
   worker gom cả batch sau boot; drain-order (lệnh `stop`/`new`
   trước); bỏ hẳn lệnh `acquire`; retry tối đa 3 lần rồi vào
   `0_exception/`; retention 7 ngày.
2. **Bắt runner ma** — 3 dạng watcher cho về `done`: wedged (giữ
   tin, `processing[]` rỗng, không submit >120s), idle-phantom (rảnh,
   không giữ tin nào), busy-phantom (chết giữa lúc tạo tài nguyên,
   giữ tin, không động tĩnh >900s).
3. **Production tracking, chỉ local** — sidecar mỗi tin ghi
   `claimed` → `generating` → `resource_ready` → `uploading` →
   `submitted`/`failed`; runner mới nối tiếp từ file đã xong, không
   tạo lại (lệnh `production-update`).
4. **Ping WS mang status Live/Sleep** (mới nhất) — listener gửi kèm
   mỗi 75s: `Live` khi có runner trực, `Sleep` khi không còn ai.
   Server có đọc JSON trong ping hay không là phía Gemini.
5. **Worker prompt lên rev6** (production tracking + busy-phantom).
   Chi tiết đầy đủ: `docs/PIPELINE_V2_SPEC.md` và `docs/GUIDE.md` §5.

## File nào thay, cái gì giữ nguyên

**Thay** (lấy từ repo `muse-relay-helper`, branch `main`):

- `relay.py` — cả 2 bản: cây live `~/workspace/agent-relay/relay.py`
  và connector `~/workspace/custom-connectors/custom.agent-relay/bin/relay.py`
- `work/wait-for-work.sh`
- `docs/` (`RELAY_GATEWAY.md`, `PIPELINE_V2_SPEC.md`, prompt rev6),
  `tests/` (thêm `test-busy-phantom-20261205.py`,
  `test-ws-ping-status-20261205.py`)
- Thêm hook mới `agent-relay-watcher` (script + definition, poll 10s)

**Giữ nguyên:** token (Secure Vault), recipient, khóa owner,
`used_nonces`, snapshots cũ, tin trong inbox + sidecar, 4 hook cũ
(claim, stuck-chat, watchdog, claim-patch), cron giám sát, gateway
và server. Runner đang sống thì để nó làm xong batch rồi mới nâng
cấp — không nâng cấp giữa chừng.

**Riêng `config/state.json`:** CHỈ sửa 6 trường `semver` / `version` /
`patch_seq` / `version_seq` / `last_seen_patch_seq` /
`last_seen_version_seq` → `2.0.3` / `7`. Giữ nguyên còn lại
(recipient, khóa, nonces, `worker_chat_id`, `main_chat_id`).
Đi đường patch ký thì `relay_patch.py apply` tự làm việc này.

## Các bước

1. **Snapshot trước** — `relay_patch.py snapshot` (ghi manifest
   SHA-256) hoặc copy nguyên cây live ra ngoài. Ghi lại: version hiện
   tại, số tin từng thư mục inbox, runner đang trực.
2. **Dừng lúc rảnh** — chờ batch đang chạy xong hẳn (`2_processing/`
   trống), rồi mới thay file. Không thay file giữa batch.
3. **Thay file** — copy file mới từ repo vào đúng 2 vị trí live của
   `relay.py` (cây live + connector), `wait-for-work.sh`, docs, tests.
   Thêm hook watcher, bật lên.
4. **Kiểm tra code mới** — `relay.py version` ra `2.0.3` / `seq 7`;
   sha256 2 bản live giống hệt bản repo. Chạy đủ test (không mạng,
   không chạm gateway thật):
   `self-test` 26/26, `test-pipeline-v2.py` 11/11,
   `test-busy-phantom-20261205.py` 17/17,
   `test-ws-ping-status-20261205.py` 12/12,
   `test-wait-heartbeat-20261205.py` 11/11 (chạy từ cây live, hoặc
   HOME shim theo `docs/GUIDE.md` §9).
5. **Khởi động lại WS listener** — listener cũ đang giữ code cũ trong
   bộ nhớ. Kill process cũ, chạy lại `relay.py ws-listen` nền, kiểm
   tra `work/ws-heartbeat.json` tươi lại trong 60s. Đối chiếu inbox
   trước/sau: không mất tin nào.
6. **Kiểm chứng cuối** — `supervisor-check` ok (trừ issue held cũ đã
   biết nếu có); nhờ anh gửi 1 tin thật từ dashboard, xem tin đi
   `1_pending` → `2_processing` → `3_responded` đúng 1 lần
   (test 1 trong `PIPELINE_V2_SPEC.md` §14; đủ 10 test đó thì càng tốt).

## Nếu lỗi — rollback

Test nào fail, hoặc version/sha không khớp: dừng, KHÔNG tag, KHÔNG
báo xong. Khôi phục file từ snapshot bước 1, giữ state ở 2.0.2 /
seq 6, báo anh đúng chỗ fail + file snapshot để xem lại. Không sửa
state bằng tay để "cho khớp".
