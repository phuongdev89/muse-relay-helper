# Nâng cấp relay 2.0.3 lên 2.0.4

> Prompt này gửi cho các Muse đang chạy 2.0.3 / patch_seq 7. Không gửi
> cho Muse đã ở 2.0.4 (Muse Phú, recipient a4f7d218-...).

Em nâng cấp 1 bản relay đang chạy 2.0.3 lên 2.0.4 cho anh. Làm lúc
không có batch đang chạy, snapshot trước, test xanh mới coi là xong.
Giữ nguyên **2.0.4 / patch_seq 8 / version_seq 8** — không bump thêm.

## Nguyên tắc đầu tiên — đọc kỹ trước khi làm gì

Repo `muse-relay-helper` bản 2.0.4 (branch `main`, commit `d4678fc`)
**CHỈ ĐỂ THAM KHẢO**. Không thay file của em bằng file trong repo. Đọc
repo để biết 2.0.4 khác 2.0.3 ở đâu, rồi **tự sửa code của em cho tương
đương**. Giữ nguyên cây code, state, inbox của em. Anh Phương chốt như
vậy.

## 2.0.4 khác 2.0.3 ở đâu — code của em phải làm tương đương

1. **`video_mode` cho action `video`** (`validate_params` trong
   `relay.py`) — param mới, chỉ cho action video:
   - `"frames"` — ảnh tham chiếu là start/end frame: ảnh đầu tiên là
     start frame, ảnh thứ hai là end frame, tối đa 2 ảnh.
   - `"ingredients"` — ảnh tham chiếu để tạo video: tối đa 5 ảnh,
     worker được dùng bất kỳ tập con nào, không bắt buộc dùng hết,
     nhưng phải bám theo prompt.
   - Không gửi `video_mode` thì mặc định là `"ingredients"` (tối đa 5
     ảnh).
   - Giá trị khác, hoặc `video_mode` ở action khác video, đều bị từ
     chối với lỗi rõ ràng.
   - Giới hạn cũ giữ nguyên cho action khác: image/chat tối đa 4 ảnh
     tham chiếu.
2. **Lỗi validate kèm lý do cụ thể** — trước đây khi params không hợp
   lệ, submit failed chỉ trả `error` = `error_code` = `"invalid_params"`
   (hoặc `"invalid_command"`), phía gateway không biết phải sửa gì.
   Giờ giữ lý do cụ thể trong `error` (vd `"reference_file_paths max 2
   for video"`) và hằng số trong `error_code`. Sửa ở cả 3 chỗ:
   `do_claim`, `handle_command_message`, `handle-command`
   (`failed_payload(message, <lý do>, error_code=<hằng số>)`).
3. **Self-test thêm 2 case** — `video-mode` (9 trường hợp: frames
   2-ok/3-no, ingredients 5-ok/6-no, default 2-ok/5-ok/6-no, bad-mode-no,
   mode-on-image-no) và `invalid-params-detail` (frames 3 ảnh lỗi
   "max 2", mặc định 6 ảnh lỗi "max 5", command sai prompt). Tổng
   self-test 2.0.4 là **28/28**.
4. **Docs + CHANGELOG** — `CHANGELOG.md` mới (mục 2.0.4 đầy đủ, các mục
   ngắn 2.0.3 → 2.0.0); `docs/RELAY_GATEWAY.md` §1 (state 2.0.4/8,
   patch tiếp theo `version_seq >= 9`) và §5 (params + video_mode);
   `docs/RELAY_GATEWAY_PROMPT_rev6.md` §7; `docs/CONNECTOR.md`
   (2.0.4/seq 8 + mục bản 2.0.4). Cập nhật theo đúng nội dung đó.

Chi tiết đầy đủ: `CHANGELOG.md` §2.0.4 và `docs/RELAY_GATEWAY.md` §5
trong repo — đọc tham khảo, không copy file. SHA-256 của `relay.py`
2.0.4 trong repo để đối chiếu (không phải để thay file):
`4d04a000b8ee948249211cebfa50693b7580c3b832cdee52a75e1a578322443b`.

## Giữ nguyên — không đụng

Token (Secure Vault), recipient, khóa owner, `used_nonces`, snapshots
cũ, tin trong inbox + sidecar, hook/cron của em (chỉ thêm/sửa hành
vi, không thay bằng file repo), gateway và server. Runner đang sống
thì để nó làm xong batch rồi mới nâng cấp — không nâng cấp giữa
chừng. Riêng trường version trong state của em: chỉ đổi lên `2.0.4`
/ `8` (cả `semver`, `version`, `patch_seq`, `version_seq`,
`last_seen_patch_seq`, `last_seen_version_seq`, thêm snapshots
`"8": "8-2.0.4"`).

## Các bước

1. **Snapshot trước** — backup nguyên cây code + state của em ra
   ngoài (kèm manifest ghi SHA-256). Ghi lại: version hiện tại, số
   tin từng thư mục inbox, runner đang trực.
2. **Dừng lúc rảnh** — chờ batch đang chạy xong hẳn (`2_processing/`
   trống), rồi mới sửa code. Không sửa giữa batch.
3. **Sửa code của em** từng điểm ở mục trên, đối chiếu với code tham
   khảo trong repo (đọc, không copy file). Thêm 2 case self-test mới
   ở mục trên.
4. **Kiểm tra code mới** — version của em báo `2.0.4` / `seq 8`.
   Chạy self-test của em: phải **28/28** mới được coi là xong.
5. **Khởi động lại WS listener của em** — listener cũ đang giữ code
   cũ trong bộ nhớ. Kill process cũ, chạy lại listener nền, kiểm tra
   heartbeat tươi lại trong 60s. Đối chiếu inbox trước/sau: không mất
   tin nào.
6. **Kiểm chứng cuối** — supervisor-check ok (trừ issue held cũ đã
   biết nếu có); nhờ anh gửi 1 tin thật từ dashboard, xem tin đi
   `1_pending` → `2_processing` → `3_responded` đúng 1 lần. Gửi thử
   1 tin video không kèm `video_mode` với 3 ảnh tham chiếu: phải qua
   validate (mặc định ingredients, tối đa 5); gửi 1 tin video
   `"video_mode": "frames"` với 3 ảnh: phải fail với error
   `"reference_file_paths max 2 for video"`.

## Nếu lỗi — rollback

Test nào fail, hoặc hành vi không khớp: dừng, KHÔNG báo xong. Khôi
phục code + state từ snapshot bước 1, giữ 2.0.3 / seq 7, báo anh đúng
chỗ fail + file snapshot để xem lại. Không sửa state bằng tay để
"cho khớp".
