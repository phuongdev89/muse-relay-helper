# Nhắn Gemini — WebSocket listener chết liên tục tối 2/12

Tin nhắn soạn sẵn để Phương copy-paste gửi Gemini. Viết "Gemini", không viết "Gehihi" (theo quy tắc Phương dặn).
Bằng chứng lấy từ log client tối 2/12, cập nhật tới 19:30 — lúc đó listener (pid 13809) vẫn sống, heartbeat tươi.

---

Gemini ơi, nhờ bạn xem giúp phía server: WebSocket listener bên mình (relay client 2.0.1, recipient a4f7d218-9c1f-4061-8f41-874ca42e5e91, wss://muse-relay.lephuong.org/functions/v1/ws) tối nay chết liên tục — 5 lần trong khoảng 25 phút, từ 19:02 đến 19:23 giờ VN (12:00–12:25 UTC). Tính cả ngày hôm nay là 10 lần.

| Lần | Phát hiện | Pong cuối (UTC) | Restart |
|-----|-----------|-----------------|---------|
| 6 | 19:02 | 11:58:13 | pid 9498, welcome 12:02:57 |
| 7 | 19:07 | 12:03:43 | pid 10616, pong 12:08:13 |
| 8 | 19:12 | 12:08:43 | pid 11643, pong ~12:13:43 |
| 9 | 19:17 | 12:14:13 | pid 12805, pong 12:18:43 |
| 10 | 19:23 | 12:18:43 | pid 13809, pong 12:23:13 |

Mỗi bản restart chỉ pong được vài chục giây đến ~1–2 phút rồi dừng hẳn. Log bên client toàn lặp lại chu kỳ này:

{"ws": "reconnect", "in_seconds": 2.1, "http_status": 503}
{"ws": "reconnect", "in_seconds": 5.1, "http_status": 503}
{"ws": "reconnect", "in_seconds": 15.1, "http_status": 503}
{"ws": "welcome"}
{"ws": "disconnected", "error": "websocket closed while reading"}

Bên mình đã kiểm tra: restart là chạy lại bình thường, heartbeat tươi, hook/inbox/claim đều khỏe, claim nguyên tử nên không xử lý trùng. Tin nhắn vẫn qua được bằng HTTP claim dự phòng nên chưa mất tin nào — chỉ là WS cứ 1–2 phút lại đứt.

Nhờ bạn kiểm tra giúp 3 điểm:
1. Server có deploy/restart gì trong khoảng 12:00–12:25 UTC không?
2. Vì sao endpoint WS trả 503 khi client reconnect, và vì sao kết nối bị đóng chỉ 1–2 phút sau khi welcome?
3. Có giới hạn gì (rate limit, proxy/load balancer cắt kết nối) áp lên WS của recipient này không?

Cảm ơn bạn.

---

## Cập nhật ngày 4/12 (gửi kèm tin trên)

Tình hình không khá hơn mà còn nặng thêm, nên mình gửi thêm bằng chứng mới:

- Đêm 2 → rạng sáng 3/12: chết thêm 13 lần trong khoảng 05:22–08:32 giờ VN, rồi ổn định từ 08:37.
- Sáng 4/12: chết thêm 10 lần từ tối 3/12 tới sáng 4/12. Lúc 09:39 ngày 4/12, kiểm tra trực tiếp thấy server trả **HTTP 530 (Cloudflare báo origin down)** — lúc đó cả chuông WS lẫn claim HTTP đều ngưng, relay không nhận việc mới được. Không mất tin nào, inbox trống.
- Trưa 4/12: listener hồi lại lúc 11:02 và sống liền 77 phút (đoạn sống lâu nhất trong 2 ngày), rồi chết tiếp lúc 12:19, 17:22 và 18:02. Từ đó tới giờ, mỗi lần restart xong process chỉ sống được khoảng 1 phút rồi chết — heartbeat trông tươi chỉ vì supervisor bên mình restart lại mỗi 5 phút.
- Client hiện tại: relay 2.0.2/seq6, recipient như trên. Tin nhắn vẫn qua được bằng HTTP claim dự phòng khi server còn sống, nhưng chuông realtime thì chập chờn cả ngày.

Nhờ bạn xem giúp thêm: server có sự cố origin down lúc khoảng 02:39 UTC ngày 4/12 không, và vì sao kết nối WS chỉ sống được ~1 phút sau mỗi lần restart?
