# Checklist áp patch OTA 2.0.1 / seq 5 — SUPERVISOR 5 PHÚT

- Patch: 12735c2a-f910-45d2-87dd-c0f3b7755e13, claim 1c5da0ba-570d-4e0c-b4bf-5e816d783157 (lease tới 10:15 UTC).
- Áp xong: 2026-12-02 16:54 +07 (09:54 UTC). Server đã ghi nhận: HTTP 201 `{"status": "recorded", "result_status": "applied"}`.
- Người cho phép: Phương — "cho phép vá patch đến từ OTA" (16:49 +07).

## PASS/FAIL kèm bằng chứng

| Hạng mục (theo prompt ký trong patch) | Kết quả | Bằng chứng |
|---|---|---|
| state 2.0.1/5/5 | PASS | `state.json`: semver 2.0.1, patch_seq 5, version_seq 5, last_seen 5; nonce 2d6def99... đã tiêu thụ |
| snapshot 5-2.0.1 | PASS | `snapshots/5-2.0.1/`: 19 file (18 chuẩn + relay_patch.py), SHA-256 khớp file live |
| supervisor enabled nhịp 5 phút, có next run | PASS | cron `gateway-relay-poll`, interval 5m, enabled, next run 16:57:25 +07; lượt chạy tay đầu tiên succeeded 09:55:41–09:56:20 UTC (39s), heartbeat `work/supervisor-heartbeat.json` đã ghi |
| version/usage về trong vài giây | PASS | `relay.py version` → 2.0.1/5 ngay; `relay.py usage` → 39% used, reset 2026-12-07T20:33:00+07:00 |
| usage parse TZ +07/UTC/GMT | PASS (test 3/3) | "Dec 7 8:33 PM UTC" → 2026-12-08T03:33:00+07:00; "Dec 7 1:33 PM GMT" → 2026-12-07T20:33:00+07:00; format lạ → mặc định now+7d, không treo |
| supervisor-check | PASS | Chạy trực tiếp: JSON đầy đủ (WS, 4 hook, inbox, held, patch); phát hiện đúng WS stale 489.5s và 14 held cũ; sau restart listener: WS tươi 11.2s |
| self-test | PASS | 12/12 (13 dòng `"ok": true` gồm top-level), không lỗi — chạy lại sau áp |
| hook dry-run | PASS | claim hook dry-run: silent "relay queue empty" |
| lượt khỏe không báo chat | PASS | Lượt supervisor đầu tiên: succeeded, không có result_summary, không nhắn chat |
| job cũ không submit chéo | PASS | Hệ Supabase cũ vẫn disabled; state tiến sạch 4→5; không có submit nào sang hệ cũ |
| held payload submit lại đúng một kết quả | CẢNH BÁO (xem dưới) | Resubmit held 034060fa ("alo e", đã giao tay ngày 01/12) trả về **200 submitted thay vì 409** → claim cũ hết hạn vẫn được chấp nhận, có thể trùng trả lời trên dashboard. Supervisor đã khóa luật: chỉ submit lại held DƯỚI 30 phút tuổi; quá 24 giờ thì xóa; 30 phút–24 giờ để yên |
| processing quá 240s được wake/re-claim | ĐÃ CHỨNG MINH TRƯỚC | Test ở fix 3 lỗ ngày 2026-12-02 10:53 (stale 300s + heartbeat tươi → wake; non 60s → im lặng); không test lại trong patch này |
| test đóng chat web 30–60 phút, ghi thời điểm claim | ĐANG CHẠY | Supervisor là cron, chạy độc lập với chat: lượt đầu đã chạy xong trong lúc không có chat nào mở. Quan sát tiếp 30–60 phút; nếu lượt nào lỗi sẽ báo chat chính |

## Lỗi phát hiện trong lúc áp (đã sửa)

1. **relay_patch.py `call_patch` thiếu header User-Agent** → Cloudflare chặn 403 (body rỗng). Cả 2 lần submit đầu đều 403. Đây là bug #1 hồi staging mà chỉ relay.py được sửa, relay_patch.py bị sót. Đã sửa: thêm `User-Agent: MuseRelayGateway/2.0.0`; submit lại → **201 recorded/applied**.
2. **Journal resume có claim_id null** — worker chạy apply không truyền `--claim-id`, nên resume xong không submit được kết quả (submit_patch_result: null). Đã submit tay bằng claim_id trong envelope (1c5da0ba...). Bài học: lần sau apply patch phải truyền `--claim-id`.
3. **relay_patch.py `snapshot` chỉ chụp 9 file** (thiếu 3 hook script còn lại, spec rev2–4, cron-body, wait-for-work) — lệnh `snapshot --patch-seq 4` đã ghi đè manifest 4-2.0.0 từ 18 file xuống 9 file. Đã khôi phục tay về 18 file; snapshot 5-2.0.1 top-up lên 19 file (thêm relay_patch.py).
4. **relay_patch.py không dời envelope khỏi patches/inbox sau khi áp** — đã dời tay sang `patches/processed/`; nếu không, hook claim-patch sẽ mãi báo "already in inbox" và không bao giờ claim patch mới.
5. **WS listener chết lần 5** (heartbeat stale 489.5s, chết lúc ~09:44 UTC) — đã restart tay, heartbeat tươi; supervisor từ nay tự restart khi stale >180s.

## Trạng thái cuối

- State 2.0.1/5/5; patch tiếp theo version_seq ≥ 6.
- Cron gateway-relay-poll: enabled, 5 phút, báo chat chính chỉ khi có sự cố.
- 14 held payload cũ (5.5–17h tuổi) đang để yên theo luật 30 phút–24 giờ; supervisor sẽ xóa khi quá 24 giờ.
- Inbox rỗng; patch inbox rỗng; WS tươi; 4 hook đều enabled và log tươi.
