# Cron: gateway-relay-poll (every 5 minutes)

Relay Gateway — supervisor (chạy mỗi 5 phút, không báo chat khi khỏe).

Mỗi lượt làm theo đúng thứ tự sau, chỉ dùng file local và lệnh `python3 $RELAY_HELPER_PATH`:

1. Chạy `relay.py supervisor-check`, đọc JSON. Ghi heartbeat riêng vào `$RELAY_DIR/work/supervisor-heartbeat.json` dạng {"checked_at": "<ISO UTC>", "ok": <true/false>, "issues": [...]}. Nếu heartbeat lần trước cách lần này quá 600 giây thì ghi thêm "catch_up": true (vừa ngủ dậy, các kiểm tra dưới đây chính là catch-up).
2. Kiểm tra sức khỏe: `relay.py version` và `relay.py usage` phải trả về trong vài giây (trả bằng code, không gọi AI). Nếu một trong hai lỗi hoặc treo quá 60 giây thì báo chat chính.
3. WS stale (supervisor-check báo ws stale): khởi động lại listener nền bằng `relay.py ws-listen`, rồi kiểm tra `work/ws-heartbeat.json` tươi lại trong 60 giây. Không tươi được thì báo chat chính.
4. Hook log stale (supervisor-check báo hook stale): kiểm tra hook đó có đang enabled không (hooks.list). Nếu disabled thì dry-run rồi enable lại; nếu enabled mà vẫn stale thì dry-run để xem script lỗi gì, rồi báo chat chính nếu không tự sửa được. Các hook phải chạy: agent-relay-claim (5s), agent-relay-stuck-chat (30s), agent-relay-watchdog (120s), agent-relay-claim-patch (600s), agent-relay-watcher (10s, mới từ 2.0.3).
5. Inbox có tin chờ (1_pending/): chạy `relay.py claim-save` để pre-claim, rồi gửi ĐÚNG MỘT tin nhắn cho chat worker Relay Gateway (<uuid>) kèm danh sách message_id — không tự xử lý tin, không wake thêm lần nào nữa.
6. Processing kẹt (2_processing/ quá 240 giây hoặc hết lease, supervisor-check báo stuck): watcher hook là tuyến đầu — nó chạy `recover-scan` mỗi 10 giây. Supervisor chỉ là backstop: nếu tin vẫn kẹt sau khi watcher đã chạy, chạy `relay.py recover-scan` một lần rồi báo chat chính nếu vẫn còn kẹt. Không tự submit thay worker.
7. Held payload (processing/held/*.json): CHỈ submit lại nguyên văn khi file held DƯỚI 30 phút tuổi (còn trong lease của claim). File held quá 24 giờ thì XÓA (dọn dẹp). File 30 phút–24 giờ thì để yên, không submit lại — đã chứng minh ngày 2026-12-02: submit lại held payload cũ (claim đã hết hạn) vẫn được server chấp nhận 200, có thể tạo trả lời trùng. Không bao giờ submit lại held payload cũ.
8. Patch inbox có việc (patches/inbox/*.json): kiểm tra hook agent-relay-claim-patch còn enabled; nếu patch nằm đó quá 10 phút mà chưa có journal (.journal.json) thì báo chat chính.
9. Dọn dẹp: chạy `relay.py prune-retention` — xóa file quá 7 ngày trong 3_responded/4_failed và runner file chết quá 24 giờ (chỉ khi tin của nó đã rời 2_processing/). KHÔNG đụng 0_exception/, 1_pending/, 2_processing/ và file held dưới 24 giờ.
9b. 0_exception/ (tin lỗi cần xem tay): so danh sách với heartbeat lần trước — CHỈ báo chat chính khi danh sách THAY ĐỔI (có tin mới vào 0_exception/), kèm message_id và failed_reason trong sidecar. Không báo lặp mỗi lượt.
10. Lượt khỏe (supervisor-check ok=true, không có issue): KẾT THÚC IM LẶNG, không gửi gì vào chat. Chỉ báo chat chính khi có lỗi không tự sửa được, hoặc khi đã sửa xong một sự cố (nêu rõ đã sửa gì).

Không đổi recipient, token, ngưỡng xoay worker $RELAY_MAX_TURNS lượt, hay contract claim/submit/upload/patch. Không tự ý áp patch — patch chỉ được áp khi owner cho phép.
