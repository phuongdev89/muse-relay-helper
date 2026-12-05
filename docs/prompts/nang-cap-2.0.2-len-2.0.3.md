# Nâng cấp relay 2.0.2 lên 2.0.3

Em nâng cấp 1 bản relay đang chạy 2.0.2 lên 2.0.3 cho anh. Làm lúc
không có batch đang chạy, snapshot trước, test xanh mới coi là xong.
Giữ nguyên **2.0.3 / patch_seq 7 / version_seq 7** — không bump thêm.

## Nguyên tắc đầu tiên — đọc kỹ trước khi làm gì

Repo `muse-relay-helper` bản 2.0.3 (branch `main`) **CHỈ ĐỂ THAM
KHẢO**. Không thay file của em bằng file trong repo. Đọc repo để biết
2.0.3 khác 2.0.2 ở đâu, rồi **tự sửa code của em cho tương đương**.
Giữ nguyên cây code, state, inbox của em. Anh Phương chốt như vậy.

## 2.0.3 khác 2.0.2 ở đâu — code của em phải làm tương đương

1. **Pipeline v2** — inbox 5 thư mục (`0_exception/` / `1_pending/` /
   `2_processing/` / `3_responded/` / `4_failed/`); watcher poll 10s
   hồi tin kẹt + post trạng thái; nhịp tim runner 10s (chết khi
   >15s); worker gom cả batch sau boot; bỏ hẳn lệnh `acquire`; retry
   tối đa 3 lần rồi vào `0_exception/`; retention 7 ngày.
2. **Bắt runner ma** — watcher cho về `done` 3 dạng: wedged (giữ
   tin, `processing[]` rỗng, không submit >120s), idle-phantom (rảnh,
   không giữ tin nào), busy-phantom (chết giữa lúc tạo tài nguyên,
   giữ tin, không động tĩnh >900s).
3. **Production tracking, chỉ local** — sidecar mỗi tin ghi
   `claimed` → `generating` → `resource_ready` → `uploading` →
   `submitted`/`failed`; runner mới nối tiếp từ file đã xong, không
   tạo lại.
4. **Ping WS mang status Live/Sleep** (mới nhất) — listener gửi kèm
   mỗi 75s: `Live` khi có runner trực, `Sleep` khi không còn ai.
   Server có đọc JSON trong ping hay không là phía Gemini.
5. **Worker prompt lên rev6** (production tracking + busy-phantom).
   Đọc `docs/RELAY_GATEWAY_PROMPT_rev6.md` trong repo để sửa luật
   worker của em cho khớp.

Chi tiết đầy đủ: `docs/PIPELINE_V2_SPEC.md` và `docs/GUIDE.md` §5
trong repo — đọc tham khảo, không copy file.

## Giữ nguyên — không đụng

Token (Secure Vault), recipient, khóa owner, `used_nonces`, snapshots
cũ, tin trong inbox + sidecar, hook/cron của em (chỉ thêm/sửa hành
vi, không thay bằng file repo), gateway và server. Runner đang sống
thì để nó làm xong batch rồi mới nâng cấp — không nâng cấp giữa
chừng. Riêng trường version trong state của em: chỉ đổi lên `2.0.3`
/ `7`.

## Các bước

1. **Snapshot trước** — backup nguyên cây code + state của em ra
   ngoài (kèm manifest ghi SHA-256). Ghi lại: version hiện tại, số
   tin từng thư mục inbox, runner đang trực.
2. **Dừng lúc rảnh** — chờ batch đang chạy xong hẳn (`2_processing/`
   trống), rồi mới sửa code. Không sửa giữa batch.
3. **Sửa code của em** từng điểm ở mục trên, đối chiếu với code tham
   khảo trong repo (đọc, không copy file). Thêm hook watcher (poll
   10s) nếu code của em chưa có.
4. **Kiểm tra code mới** — version của em báo `2.0.3` / `seq 7`.
   Chạy test của em (tự viết/bổ sung cho các hành vi mới; ngưỡng tham
   khảo từ test repo: 26/11/17/12/11).
5. **Khởi động lại WS listener của em** — listener cũ đang giữ code
   cũ trong bộ nhớ. Kill process cũ, chạy lại listener nền, kiểm tra
   heartbeat tươi lại trong 60s. Đối chiếu inbox trước/sau: không mất
   tin nào.
6. **Kiểm chứng cuối** — supervisor-check ok (trừ issue held cũ đã
   biết nếu có); nhờ anh gửi 1 tin thật từ dashboard, xem tin đi
   `1_pending` → `2_processing` → `3_responded` đúng 1 lần
   (test 1 trong `PIPELINE_V2_SPEC.md` §14; đủ 10 test đó thì càng tốt).

## Nếu lỗi — rollback

Test nào fail, hoặc hành vi không khớp: dừng, KHÔNG báo xong. Khôi
phục code + state từ snapshot bước 1, giữ 2.0.2 / seq 6, báo anh đúng
chỗ fail + file snapshot để xem lại. Không sửa state bằng tay để
"cho khớp".
