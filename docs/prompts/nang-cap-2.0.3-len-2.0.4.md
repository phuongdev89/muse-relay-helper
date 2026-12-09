# Nâng cấp relay 2.0.3 lên 2.0.4

Em nâng cấp bản relay của em từ 2.0.3 lên 2.0.4 cho anh nhé. Làm lúc
không có batch đang chạy, snapshot trước, test xanh mới coi là xong.

## 1. Pull code helper về để đối chiếu

```bash
git clone https://github.com/phuongdev89/muse-relay-helper.git
# (đã có repo rồi thì git pull origin main)
```

Code 2.0.4 trong repo (commit `d4678fc`) — **ưu tiên lấy về dùng ngay**:
triển khai trực tiếp code từ repo (nhanh nhất, khớp 100%). Code cũng có
thể tham khảo để tự làm ra riêng 1 bản relay — đọc và diff với code của
em rồi sửa code của em cho tương đương mục 2 nếu em giữ bản riêng.
Chi tiết thay đổi: `CHANGELOG.md` §2.0.4.

## 2. 2.0.4 khác gì 2.0.3

- `video_mode` cho action `video`: `"frames"` tối đa 2 ảnh (ảnh đầu =
  start frame, ảnh hai = end frame); `"ingredients"` tối đa 5 ảnh,
  worker dùng tập con nào cũng được miễn bám prompt; không gửi thì mặc
  định `"ingredients"`. Giá trị khác hoặc `video_mode` ở action khác
  video đều bị từ chối.
- Lỗi validate kèm lý do: submit failed giữ lý do cụ thể trong `error`
  (vd `"reference_file_paths max 2 for video"`), hằng số trong
  `error_code` (`invalid_params` / `recipient_mismatch` /
  `invalid_command`). Sửa ở `do_claim`, `handle_command_message`,
  `handle-command`.
- Self-test thêm 2 case (`video-mode`, `invalid-params-detail`).

## 3. Các bước

1. Snapshot code + state của em trước (kèm manifest SHA-256).
2. Chờ batch chạy xong (`2_processing/` trống) rồi mới sửa.
3. Triển khai code repo trực tiếp (ưu tiên). Nếu giữ bản riêng thì sửa
   code của em cho tương đương mục 2, thêm 2 case self-test mới.
   Chỉ đổi trường version trong state lên `2.0.4` / `8`.
4. Kiểm tra: `relay.py version` báo `2.0.4` / `seq 8`, self-test
   **28/28**.
5. Khởi động lại WS listener (listener cũ đang giữ code cũ), kiểm tra
   heartbeat tươi lại trong 60s, inbox trước/sau không mất tin nào.
6. Nhờ anh gửi 1 tin thật từ dashboard để kiểm chứng đầu-cuối.

## 4. Nếu lỗi

Dừng, khôi phục code + state từ snapshot, giữ 2.0.3 / seq 7, báo anh
đúng chỗ fail. Không sửa state bằng tay để "cho khớp".
