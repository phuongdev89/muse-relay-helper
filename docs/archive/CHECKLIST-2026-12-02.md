# Checklist Relay Gateway 2.0.0 — kiểm tra live ngày 2026-12-02 ~10:47–10:51 +07

Hệ đang chạy: 2.0.0/seq4, cutover 2026-12-02 00:07. Kiểm tra trực tiếp trên hệ live (không chạy lại upgrade).

## Kết quả: 9 PASS, 2 PARTIAL, 1 FAIL

1. **State 2.0.0/4/4; nonces/snapshot hợp nhất; pre-cutover + 3-1.1.2 nguyên; patch tiếp theo version_seq ≥ 5** — ✅ PASS. state.json: 2.0.0/4/4, used_nonces đã hợp nhất. Verify SHA-256: 4-2.0.0 18 file ALL OK; pre-cutover-1.1.2-seq3 15 file ALL OK; 3-1.1.2 (nằm ở supabase-relay/snapshots/) 8 file, verify sạch. last_seen 4 → patch tiếp theo ≥ 5.
2. **Job Supabase dở dang: submit về hệ cũ hoặc held + báo owner; không submit chéo sang gateway** — ✅ PASS. Cả 2 hook Supabase disabled; inbox hệ cũ trống; inbox gateway trống; không có submit chéo. (~10 file trong processing/held là held payload thời sự cố gateway 00:20–00:31, tin đã giao xong, không phải job Supabase.)
3. **Không token → 401 claim + WS; có token → welcome đúng recipient; hàng đợi trống → claim null** — ✅ PASS. Vừa chạy: claim-noauth → 401 unauthorized; ws-test-noauth → 401; claim-save → {"message": null}; listener sau restart nhận welcome (log 03:50 UTC).
4. **Upload thiếu binding → 400; đúng binding → gw_path, submit_result nhận đúng gw://** — ✅ PASS. Vừa chạy: upload-test-missing-ids → 400 missing_claim_binding. Upload đúng binding → đã chứng minh ở cutover (201 + gw_path, submit nhận).
5. **version/usage đúng schema bằng code, không tạo lượt worker** — ✅ PASS. Self-test 12/12 (case version-format, usage-format); live usage ở cutover trả quota thật; code bắt inline trong đường claim.
6. **Patch sai chữ ký → failed; version_seq ≤ LAST_SEEN → từ chối; rollback khôi phục được snapshot** — ✅ PASS. Self-test 12/12 (patch-reject-cases, patch-engine-*); snapshot verify ALL OK (nguồn rollback còn nguyên).
7. **Inbox một consumer: tranh nhau chỉ một thắng; submit xong dọn file; mất ack retry cùng payload chỉ 1 result** — ✅ PASS. Self-test (single-consumer, held-payload-retry); live đã thấy 409 result_already_exists / claim_mismatch xử lý đúng.
8. **Tin WS phát hiện trong 1 chu kỳ poll; cùng một tin không wake quá 1 lần/120s** — ✅ PASS. Live dummy 00:32 phát hiện <10s; log claim hook: wake #14 02:00:43 UTC, 2 poll sau bị chặn burst-suppression; throttle 120s/tin trong code.
9. **Burst 3 tin chat ~10s → 1 wake, 1 lượt, 3 submit đúng luật emoji/câu đầy đủ. Burst [chat, image, video] → 3 submit riêng đúng uuid** — ⚠️ PARTIAL. Dry-run 6/6 PASS (chỉ test cùng action). Live burst test CHƯA làm — cần Phương gửi 3 tin trong ~10s từ dashboard. Test chùm khác action (mục 14) và chat tạo tài nguyên (mục 15) cũng chưa test live.
10. **Stay-on: tin thứ hai sau tin đầu 3 phút xong trong ~1 phút, không wake mới, nhịp tim tươi, x-runner-id hai submit giống nhau** — ⚠️ PARTIAL. Timing + không wake + nhịp tim tươi đã chứng minh live (#14 ~5 phút cold, #15/#16 ~1 phút mỗi tin, 15 + 12 dòng "worker on duty, skip wake" liên tiếp). Nhưng x-runner-id giống nhau CHƯA chứng minh — header mới thêm 09:40 hôm nay, sau test #14–16. Cần test live mới (gửi 2 tin cách nhau vài phút, đối chiếu x-runner-id trên dashboard; server phải ghi header — phần Gehihi).
11. **Cứu tin kẹt: processing có sẵn lúc bắt đầu chờ → wait script báo NEW ngay; processing quá 240s → wake lại; chat inbox quá 60s chưa ai nhận → stuck-chat cứu** — ❌ FAIL (2/3 lỗ).
    - wait-for-work.sh dòng 23 SKIP *.processing.json — KHÔNG báo .processing có sẵn là NEW. LỖ.
    - Claim hook KHÔNG có ngoại lệ wake khi .processing quá 240s — worker_on_duty chặn MỌI wake khi nhịp tim tươi (trừ đường 401). LỖ. (Stuck-chat nhánh 2 CÓ wake chat chính khi .processing quá 240s — đã verify trong script — nhưng đó là cứu bằng chat chính, không phải wake worker mới.)
    - Chat inbox quá 60s chưa ai acquire → stuck-chat cứu: ✅ đã có (script + dry-run).
12. **Safety-flagged inbox → failed safety_check_failed từ sidecar; ngoài phạm vi → out_of_scope; không link public; file tạm xóa sau submit** — ✅ PASS. Fail-safety chứng minh live 30/11 (case ảnh trứng); out_of_scope trong code; cleanup_after_submit xóa inbox/.processing/sidecar/held + thư mục làm việc.

## Sự cố phát hiện lúc kiểm tra (đã xử lý tại chỗ)

WS listener CHẾT lần 4: pid 9206 sống ~02:00–03:44 UTC, log kết bằng "websocket closed while reading", heartbeat stale ~6 phút, không còn process. Watchdog đã wake relay-ws-stale 3 lần (03:35/03:39/03:43 UTC) nhưng listener vẫn chưa lên lúc kiểm tra. Đã restart tay (pid 7042, welcome 03:50 UTC, heartbeat tươi 10s). Lần này dùng append (>>) để giữ bằng chứng chết trong log thay vì ghi đè như trước. Trong lúc WS chết, hook claim (poll 5s HTTP) vẫn gánh hết traffic — tin 10:36 của Phương vẫn được trả lời.

## Lệch tên file so với spec

Spec ghi UUID lượt chạy ở work/runner-session.txt; hệ live đang dùng work/runner-id.txt (relay.py, chỉ thị worker, docs, self-test). Hành vi giống hệt nhau, chỉ khác tên.

## Còn chờ (không phải lỗi)

- Live burst test (mục 9), live stay-on đối chiếu x-runner-id (mục 10), test phía server về chuông (Gehihi).
- Sửa 3 lỗ: (1) đổi runner-id.txt → runner-session.txt; (2) wait script báo .processing có sẵn là NEW; (3) claim hook wake lại khi .processing quá 240s kể cả nhịp tim tươi.

## Sửa 3 lỗ — đã áp 2026-12-02 10:53–11:00 +07 (Phương: "Sửa cả 3 lỗ luôn đi")

Snapshot rollback trước khi sửa: snapshots/pre-fix-3-holes-2.0.0/ (18 file, zero drift vs 4-2.0.0).

1. **Đổi tên file runner-id.txt → runner-session.txt** — relay.py (hằng RUNNER_ID_FILE → RUNNER_SESSION_FILE + docstring + self-test), file live đã mv (UUID cũ 1bb086d9…), docs (RELAY_GATEWAY.md, spec rev5 §8/§11), chỉ thị worker. Cờ --runner-id / env RELAY_RUNNER_ID giữ nguyên (đó là tên header, không phải tên file). Worker ack đã tạo UUID mới 79789ab1… vào file mới.
2. **wait-for-work.sh báo STUCK** — .processing.json già >240s in `STUCK <id>...` (kể cả có sẵn từ đầu lượt chờ, không chụp làm "đã biết"); .processing non <240s thì chờ tiếp trong vòng lặp. Test 3/3: STUCK báo ngay sau ~1,1s với file kẹt 300s có sẵn; file non 60s → IDLE sau ~11s, không báo nhầm; tin .json thường → NEW như cũ.
3. **Claim hook wake relay-stuck-processing khi .processing >240s kể cả nhịp tim tươi** — chỉ nhánh claim-save null; burst 60s + throttle 120s/tin vẫn áp dụng. Dry-run 3/3 (+1 kiểm tra burst): kẹt 300s + nhịp tim tươi → wake; kẹt non 60s + nhịp tim tươi → im lặng; kẹt 300s + nhịp tim cũ → wake; wake kẹt lần 2 trong 60s → bị burst-suppression chặn đúng luật. Ngoại lệ KHÔNG áp cho nhánh claim-hit (tin mới về + có tin kẹt + worker đang trực: worker trực tự quét cả hai trong ~60s, không cần wake thêm làm tách batch).

Takeover (worker đã xác nhận): đọc sidecar .meta.json lấy claim_id, held payload có thì submit nguyên văn, không có thì làm lại rồi submit đúng claim_id đó; không nhận lại tin mình đã acquire; không submit lại tin đã xong (409).

Kiểm chứng: self-test 12/12 (case submit-headers chạy với tên file mới); test dummy chạy với cả 3 hook tắt, đã dọn sạch dummy + file throttle, nhịp tim khôi phục về mốc cũ, cả 3 hook bật lại; snapshot 4-2.0.0 refresh (18 file, 5 file đổi đúng như dự kiến, verify ALL OK); listener pid 7042 sống, heartbeat tươi 18s, inbox trống, claim-save null.

Mục 11 checklist giờ là ✅ PASS (cả 3 nhánh). Còn chờ live: burst test (mục 9), stay-on đối chiếu x-runner-id (mục 10) — cần Phương gửi tin từ dashboard.
