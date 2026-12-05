# CƠ CHẾ TRẠNG THÁI JOB — đang khởi động / đã khởi động / đang suy nghĩ / đã trả lời

Spec đề xuất 2026-12-02 (Phương hỏi; chờ Gehihi chốt endpoint rồi mới làm phía client).
Mục đích: dashboard hiện được job đang ở chặng nào, thay vì chỉ thấy "chưa có gì" rồi
đùng một cái có kết quả. Trạng thái nằm ở thời gian khởi động của worker (~2–3 phút)
là phần lớn cảm giác chậm.

## 1. Các trạng thái hiển thị

| # | Trạng thái | Nghĩa | Ai biết |
|---|-----------|-------|---------|
| 0 | `chờ_xử_lý` | Tin đã tạo, chưa ai claim (DB: pending) | Server đã biết sẵn |
| 1 | `đang_khởi_động` | Đã claim (DB: processing) nhưng chưa có progress report nào — suy ra worker đang boot | Server suy ra |
| 2 | `đã_khởi_động` | Worker đã acquire + nạp context xong, chuẩn bị làm | Worker báo |
| 3 | `đang_suy_nghĩ` | Worker đang xử lý (đọc prompt, gen, render...) | Worker báo |
| 4 | `đã_trả_lời` | submit_result thành công (done) hoặc failed | Server đã biết sẵn |

Trạng thái 0 và 4 server đã có trong DB, dashboard hiện được ngay không cần sửa gì.
Trạng thái 1 server tự suy ra (processing + chưa có report). Chỉ trạng thái 2 và 3
cần worker báo — vì chỉ worker mới biết mình boot xong và bắt đầu nghĩ lúc nào.

## 2. Endpoint phía server (Gehihi)

```
POST /functions/v1/report_progress
Auth: X-Relay-Token (như claim/submit)
Headers: X-Relay-Version, X-Patch-Seq (như claim/submit)
Body: {
  "message_id": "<uuid>",
  "claim_id": "<uuid>",
  "stage": "booted" | "thinking",
  "note": "<tùy chọn, tối đa 200 ký tự, vd tên bước đang làm>"
}
Response 200: {"ok": true, "stage": "<stage>", "at": "<server timestamp>"}
```

Quy tắc:
- `claim_id` phải khớp claim hiện tại của message, sai thì 409 `claim_mismatch` (client bỏ qua, không fail job).
- Chỉ nhận khi message còn `processing`; đã done/failed thì 409 (client bỏ qua).
- Idempotent: gửi trùng `(message_id, stage)` nhiều lần vẫn 200, không lỗi.
- DB: nếu bảng messages đã có cột metadata/json thì ghi vào đó, không cần đổi schema;
  nếu không thì thêm 2 cột `progress_stage` (text, nullable) và `progress_at`
  (timestamptz, nullable). Ghi rõ migration nếu có.
- Không đổi claim/submit/upload/download hay WS bell.

## 3. Dashboard hiển thị

- Chip trạng thái theo bảng trên + thời gian đã trôi qua từ lúc claim
  (vd "đang suy nghĩ · 1:20").
- Nếu `processing` mà quá 5 phút không có report nào mới → hiện gợi ý
  "có thể bị kẹt" (chỉ là gợi ý, không phải lỗi — worker vẫn có thể đang
  render job dài; lease 30 phút mới hết).
- Cập nhật qua WS push nếu có, không thì poll cùng nhịp với danh sách job.
- Client cũ không bao giờ báo progress vẫn chạy bình thường: dashboard hiện
  "đang khởi động" từ lúc claim tới lúc submit (fallback, không vỡ gì).

## 4. Phía client (Muse làm SAU khi Gehihi chốt endpoint)

- `relay.py report-progress --message-id <id> --claim-id <id> --stage booted|thinking`
  (graceful: endpoint chưa có / 404 / lỗi mạng → lặng lẽ bỏ qua, KHÔNG bao giờ
  fail job vì báo trạng thái).
- Worker gọi 2 điểm, ghi vào instruction của chat worker:
  - Ngay sau `acquire` thành công và nạp context xong → `booted`.
  - Khi bắt đầu làm thật (đọc prompt xong, trước lúc gen/render) → `thinking`.
  - Job dài (image/video render >60s): gọi lại `thinking` mỗi 60s làm heartbeat,
    kèm `note` là bước đang làm (vd "đang render clip 2/3").
- Không đổi claim/submit, không đổi hook, không đổi WS listener.

## 5. Nghiệm thu

1. Gửi 1 job chat: dashboard hiện lần lượt `đang khởi động` → `đã khởi động` →
   `đang suy nghĩ` → `đã trả lời`, đúng thứ tự, không nhảy cóc.
2. Gửi 1 job image/video dài: trong lúc render, chip `đang suy nghĩ` cập nhật
   elapsed time, không đứng yên quá 60s.
3. Giết worker giữa chừng (không submit): sau 5 phút không có report mới,
   dashboard hiện gợi ý "có thể bị kẹt"; lease hết thì job về lại hàng đợi như cũ.
4. Client cũ (không báo progress): job vẫn chạy bình thường, dashboard chỉ hiện
   "đang khởi động" tới lúc có kết quả.
5. `report_progress` sai claim_id → 409, job không bị ảnh hưởng.
