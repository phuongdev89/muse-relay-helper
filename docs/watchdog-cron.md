# Agent Relay Gateway watchdog — SUPERSEDED (không tạo cron từ file này)
# id cron cũ: agent-relay-watchdog, every 5m — ĐÃ THAY THẾ ở cutover
# 2026-12-02 00:07 theo mục 11: watchdog giờ là HOOK IM LẶNG
# agent-relay-watchdog (poll 300s, script ~/hooks/scripts/agent-relay-watchdog.sh),
# chỉ wake khi inbox có việc tồn, .processing quá lease, có patch chờ,
# hoặc WS heartbeat quá 180s cũ. Cron supabase-relay-watchdog (hệ cũ)
# đã DISABLE. File này chỉ giữ làm bản tham chiếu nội dung watchdog.
# Xem chi tiết tại ~/workspace/agent-relay/docs/RELAY_GATEWAY.md mục 9.
