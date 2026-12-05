# 2 prompt cho Pipeline v2 (soạn 23:31 4/12, theo đúng mẫu patch 2.0.1/2.0.2)

- Trạng thái hiện tại: relay 2.0.2, patch_seq=6, last_seen_patch_seq=6. Patch tiếp theo: version_seq=7, semver 2.0.3.
- Spec đầy đủ: `~/workspace/agent-relay/docs/PIPELINE_V2_SPEC.md` (đã cập nhật 6 trạng thái runner §4.4).
- Lưu ý: lease chat lên 10 phút là việc riêng gửi Gemini, KHÔNG nằm trong 2 prompt dưới đây.

---

## Prompt 1 — Gửi qua patch (client relay: 2.0.2 -> 2.0.3, SEQ 7)

```
# Prompt patch: Pipeline v2 — inbox 5 thư mục + watcher + heartbeat runner (2.0.2 -> 2.0.3, SEQ 7)

Điều kiện nền: relay đang ở 2.0.2, patch_seq=6, last_seen_patch_seq=6. Nếu đã ở 2.0.3/7/7 thì chỉ chạy checklist kiểm chứng, không áp lại. Nếu state khác, dừng và báo owner.

Manifest bắt buộc: direction="upgrade", semver="2.0.3", version_seq=7, target_patch_seq=null, target_semver=null, recipient khớp Muse này, chữ ký Ed25519 hợp lệ, nonce chưa dùng, expires_at không quá 7 ngày, operations 1–20 mục và đúng allowlist. Sai bất kỳ điều kiện nào thì record failed, không sửa state bằng tay.

Trước khi áp: snapshot-current để giữ mốc 6-2.0.2.

Thực hiện đúng spec tại ~/workspace/agent-relay/docs/PIPELINE_V2_SPEC.md (bản nháp đã duyệt hướng): inbox chia 5 thư mục 0_exception/1_pending/2_processing/3_responded/4_failed; WS và hook claim ghi vào 1_pending; worker boot xong mới gom toàn bộ 1_pending sang 2_processing rồi xử lý lần lượt; runner tự tạo runner/<uuid>.json, nhịp tim nền 10s, quá 15s coi như chết; hook giữ mỏng, thêm watcher (poll 10s) lo recovery + post trạng thái; retry tối đa 3 lần rồi sang 0_exception; retention 7 ngày cho 3_responded/4_failed.

Trạng thái runner (bổ sung cho spec §4.3): runner tự báo booting/idle/processing/done; watcher suy ra stuck (nhịp tim quá 15s) và sleeping (không có file runner nào và không có wake trong 4 phút gần nhất; có tin trong 1_pending mà sleeping thì gọi runner dậy).

Không đổi: luật burst rev.3, routing @mention, submit_with_reclaim, fail-safety, stay-on 10 phút, xoay runner sau 50 submit, header X-Worker-Chat-Id/X-Runner-Id, hàng đợi patch, WS/chuông, auth/token, recipient. Không kill runner bằng PID — thu hồi bằng cách dời file (spec §8.3).

Kiểm chứng: chạy đủ 10 acceptance tests ở spec §14 trên tin giả (tắt hết hook quét inbox trước khi test). Test nào fail thì rollback về snapshot 6-2.0.2 và record failed.
```

---

## Prompt 2 — Gửi Gemini (gateway code endpoint nhận status)

```
# Endpoint nhận trạng thái runner — POST /functions/v1/report_progress

Làm endpoint mới cho Relay Gateway, dựa trên spec archive/PROGRESS_STATUS_SPEC.md (đã có sẵn phía client). Mục đích: dashboard hiện được runner đang ở chặng nào và phát hiện runner chết sớm, thay vì chỉ thấy "đang xử lý" rồi im lặng.

## 1. Contract

POST /functions/v1/report_progress
Auth: X-Relay-Token (như claim/submit). Headers: X-Relay-Version, X-Patch-Seq (như claim/submit).
Body: {
  "runner_id": "<uuid của runner>",
  "worker_chat_id": "<uuid chat worker cố định>",
  "stage": "booting" | "idle" | "processing" | "done" | "stuck" | "sleeping",
  "message_id": "<uuid, null khi báo trạng thái runner chung>",
  "claim_id": "<uuid, null khi báo trạng thái runner chung>",
  "processing": ["<message_id đang xử lý>", "..."],
  "note": "<tùy chọn, tối đa 200 ký tự, vd bước đang làm>"
}
Response 200: {"ok": true, "stage": "<stage>", "at": "<server timestamp>"}
- claim_id sai so với claim hiện tại của message → 409 claim_mismatch (client bỏ qua, không fail job).
- Chỉ nhận báo cáo theo tin khi message còn processing; đã done/failed → 409 (client bỏ qua).
- Idempotent: gửi trùng vẫn 200, không lỗi.
- DB: ghi vào cột metadata/json nếu có, không đổi schema nếu không cần; nếu chưa có thì thêm 2 cột progress_stage (text, nullable) và progress_at (timestamptz, nullable).
- Ai gửi trạng thái nào: runner tự gửi booting/idle/processing/done; stuck và sleeping do WATCHER gửi (runner không tự báo được cái chết/vắng mặt của chính nó) — stuck gửi ngay khi nhịp tim quá 15s kèm message_ids; sleeping gửi khi không còn runner nào + không có wake gần đây.

## 2. Dashboard

- Chip trạng thái theo stage + thời gian đã trôi qua từ lúc claim (vd "đang xử lý · 1:20").
- Nếu quá 5 phút không có report mới (cả watcher cũng im) → hiện gợi ý "có thể bị kẹt" (chỉ là gợi ý, không phải lỗi).
- Client cũ không bao giờ báo progress vẫn chạy bình thường: dashboard hiện "đang khởi động" từ lúc claim tới lúc submit.

## 3. Không thả claim khi nhận stuck — chỉ thả khi mất hẳn báo cáo

- Gateway hiển thị đúng trạng thái được báo, KHÔNG thả claim ngay khi nhận stuck: tin hồi local vẫn submit bằng claim_id cũ, nên claim phải còn hiệu lực.
- Chỉ thả claim khi một claim đang processing mà quá 5 phút không có bất kỳ báo cáo nào — phòng trường hợp watcher cũng chết.
- Không đổi claim/submit/upload/download hay WS bell.

## 4. Nghiệm thu

1. Gửi 1 job chat: dashboard hiện lần lượt booting → processing → done, đúng thứ tự, không nhảy cóc.
2. Giết worker giữa chừng (không submit): watcher gửi stuck sau 15s, dashboard hiện trạng thái stuck, claim KHÔNG bị thả ngay; sau 5 phút không có báo cáo nào, claim được thả và claim lại trả về đúng tin đó.
3. Client cũ (không báo progress): job vẫn chạy bình thường.
4. report_progress sai claim_id → 409, job không bị ảnh hưởng.
```
