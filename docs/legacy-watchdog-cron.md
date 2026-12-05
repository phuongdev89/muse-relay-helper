# Agent Relay Gateway watchdog — LEGACY, SUPERSEDED (không tạo cron từ file này)
# File duy nhất còn lại sau khi gộp docs/cron-body.md và docs/watchdog-cron.md
# (2 file cũ giống hệt nhau) thành docs/legacy-watchdog-cron.md.
# id cron cũ: agent-relay-watchdog, every 5m — ĐÃ THAY THẾ ở cutover
# 2026-12-02 00:07 theo mục 11: watchdog giờ là HOOK IM LẶNG
# agent-relay-watchdog (poll 300s, script ~/hooks/scripts/agent-relay-watchdog.sh),
# chỉ wake khi inbox có việc tồn, .processing quá lease, có patch chờ,
# hoặc WS heartbeat quá 180s cũ. Cron supabase-relay-watchdog (hệ cũ)
# đã DISABLE. File này chỉ giữ làm bản tham chiếu nội dung watchdog.
# Quy tắc: Muse không list/delete/move file relay trên Gateway (Dropbox).
# Xem chi tiết tại ~/workspace/agent-relay/docs/RELAY_GATEWAY.md mục 9.
