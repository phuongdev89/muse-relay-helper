# Relay Pipeline v2 (semver 2.0.3, patch_seq 7) — Spec thiết kế

- **Ngày:** 2026-12-04
- **Trạng thái:** Đã duyệt hướng 23:31 4/12 — Phương yêu cầu soạn prompt patch + prompt endpoint (xem `archive/relay-v2-prompts.md`).
- **Tác giả thiết kế:** Phương (đề xuất tối 2026-12-04) + Phú (review, chỉnh 5 điểm)
- **Phạm vi:** chỉ luồng tin nhắn (message) của Relay Gateway 2.0.2. Hàng đợi patch
  (`patches/inbox`, hook `agent-relay-claim-patch` poll 600s) giữ nguyên, không đụng.
- **Tài liệu liên quan:** `RELAY_GATEWAY_PROMPT_rev6.md` (luật hiện hành),
  `archive/PROGRESS_STATUS_SPEC.md` (spec report_progress 2/12, đã bị bỏ),
  `~/hooks/definitions/agent-relay-claim.json` (prompt worker hiện tại),
  `~/hooks/scripts/agent-relay-claim.sh` (hook claim poll 5s).

---

## 1. Bối cảnh — vì sao phải làm lại

Sự cố tối 2026-12-04 (tin "alo em" `c29f066c`, 20:34): tin bị kẹt 14+ phút không
ai trả lời. Điều tra xong cho ra 3 gốc rễ:

1. **Khóa kẹt không có hạn.** `acquire_processing` (`relay.py` ~dòng 253) chỉ kiểm
   tra file `.processing.json` có tồn tại không — không kiểm tra tuổi, không kiểm
   tra chủ nó còn sống hay đã chết. Runner đầu acquire xong rồi biến mất (không
   rõ vì sao, không có log), file `.processing.json` khóa vĩnh viễn, mọi runner
   sau đều nhận `acquired=false` rồi dừng im.
2. **Race lúc boot.** Runner boot 2–4 phút mới chạy lệnh `acquire` đầu tiên.
   Trong lúc đó file vẫn là `1.json`, hook vẫn thấy là tin chờ xử lý; throttle
   120 giây hết trước khi runner đầu kịp acquire → hook gọi thêm runner thứ hai
   cho cùng một tin.
3. **Runner im lìm + leo thang không tới tay anh.** Worker dừng ở `acquire=false`
   thì dừng im không báo cáo. Báo cáo kẹt 20:40:47 nằm ở chat chính dạng handoff
   ẩn, Phương không thấy.

Số liệu đo được tối đó (dùng cho mọi ngưỡng trong spec này):

- Lease claim của tin chat thực tế chỉ **~6 phút** (3 tin đo được:
  `7ab0ff15` 20:27:46 → hết 20:33:14; `c29f066c` 20:34:30 → hết 20:40:58;
  `70559708` 20:52:16 → hết 20:59:15). Lưu ý: `archive/PROGRESS_STATUS_SPEC.md` ghi
  lease 30 phút — con số đó không khớp với đo thực tế, cần xác nhận lại với
  Gemini khi làm.
- Worker cold-start **2–3 phút**; hook giãn wake ~2 phút/lần (throttle 120s +
  chặn burst 60s).

## 2. Mục tiêu thiết kế

- Mọi tin đều có **trạng thái nhìn thấy được** (thư mục = trạng thái), không còn
  trạng thái ẩn trong hậu tố file hay trong đầu worker.
- Runner chết thì tin **tự hồi** về chờ xử lý, có giới hạn số lần, không lặp vô
  hạn, không cần người can thiệp.
- Worker chỉ nhận việc **khi đã sẵn sàng**, gom cả batch một lần — hết race
  lúc boot.
- Hook giữ mỏng: chỉ poll + gọi dậy + đọc trạng thái. Mọi bước chuyển trạng thái
  nằm trong `relay.py` (lệnh con mới), để test được.

**Giữ nguyên, không đổi:** luật gộp burst rev.3 (chỉ tin chat thuần gộp thành 1
câu trả lời chung, tin cũ nhận 1 emoji; tin tạo tài nguyên và tin image/video/
command xử lý riêng đúng message_id + claim_id); routing chỉ theo @mention;
`submit_with_reclaim` (409 `claim_expired` → re-claim 1 lần rồi submit lại;
409 `result_already_exists` → không submit nữa); đường `fail-safety` (đọc inbox
bị flag thì dùng sidecar, không dùng nội dung đã đọc); stay-on 10 phút sau mỗi
chùm; xoay runner sau 50 lượt submit; header `X-Worker-Chat-Id` /
`X-Runner-Id` trên mọi submit.

## 3. State machine — 5 thư mục trong inbox

Thư mục gốc: `~/workspace/agent-relay/inbox/` (giữ nguyên vị trí). Bên trong:

| Thư mục | Nghĩa | Ai ghi vào | Ai dời ra |
|---|---|---|---|
| `0_exception/` | Tin treo không rõ nguyên nhân, cần người xem | Hook (recovery) | Người (tay), sau khi xem xong |
| `1_pending/` | Tin đã claim, chờ worker xử lý | WS listener, hook claim | Worker (khi gom batch) |
| `2_processing/` | Tin đang được 1 runner xử lý | Worker (khi gom batch) | Worker (xong → 3/4); hook (runner chết → 1_pending) |
| `3_responded/` | Đã submit thành công (done) | Worker sau submit ok | Supervisor dọn sau 7 ngày |
| `4_failed/` | Đã submit failed, hoặc lỗi đã biết (safety/timeout/lease) | Worker sau submit failed | Supervisor dọn sau 7 ngày |

Quy tắc chung:

- **Một tin chỉ ở đúng 1 thư mục tại một thời điểm.** Mọi bước chuyển là
  `os.rename` trong cùng filesystem (atomic), kèm sidecar `.meta.json` đi cùng.
- **Ghi file mới là atomic + idempotent:** ghi ra file tạm `.<id>.tmp` trong
  cùng thư mục rồi rename; nếu message_id đã tồn tại ở **bất kỳ** thư mục nào
  trong 5 thư mục thì không ghi đè (giữ nguyên hành vi `write_inbox_atomic`
  hiện tại).
- **Retry counter:** lưu trong `.meta.json` sidecar, trường `retries` (mặc định
  0). Mỗi lần hook hồi tin từ `2_processing` về `1_pending` thì `retries += 1`.
  `retries > 3` → đẩy thẳng sang `0_exception`, không retry nữa (chống tin độc
  làm chết runner lặp vô hạn).

### Sơ đồ chuyển trạng thái

```
gateway ──claim──> 1_pending ──worker gom batch──> 2_processing
                                              ├─ submit done ──> 3_responded
                                              ├─ submit failed / lỗi đã biết ──> 4_failed
                                              └─ runner chết (hook phát hiện) ──> 1_pending (retries+1)
                                                                                 └─ retries > 3 ──> 0_exception
0_exception ──người xem xong──> 1_pending (làm lại) hoặc xóa tay
3_responded / 4_failed ──supervisor, sau 7 ngày──> xóa
```

## 4. Định dạng file

### 4.1 File tin nhắn — `<message_uuid>.json`

Giữ nguyên nội dung claim JSON hiện tại (toàn bộ claim trả về từ gateway).
Nằm trong thư mục trạng thái tương ứng, không còn hậu tố `.processing.json`.

### 4.2 Sidecar — `<message_uuid>.meta.json`

Đi cùng file tin qua mọi thư mục. Giữ nguyên các trường hiện tại
(`message_id`, `claim_id`, `action`, `thread_id`, `claim_expires_at`), thêm:

- `retries`: số lần đã hồi về `1_pending` (mặc định 0).
- `last_runner`: uuid của runner gần nhất đã xử lý tin này (để truy vết).
- `failed_reason`: lý do khi vào `4_failed` (`safety` / `timeout` /
  `claim_expired` / `submit_failed` / ...).

### 4.3 File trạng thái runner — `runner/<uuid>.json`

Thư mục mới: `~/workspace/agent-relay/inbox/runner/` (đặt cạnh 5 thư mục trạng
thái để hook quét một chỗ). **Do chính runner tạo khi boot xong, hook chỉ đọc.**

```json
{
  "uuid": "<runner uuid>",
  "state": "booting | idle | processing | done",
  "worker_chat_id": "9a614875-3346-4920-9269-0fffe5ac28f2",
  "started_at": "<ISO 8601>",
  "stay_on_pid": "<pid của tiến trình wait-for-work.sh, nếu có>",
  "last_heartbeat": "<ISO 8601, chạm lại mỗi 10s>",
  "processing": ["<message_id đang xử lý>", "..."],
  "submitted_count": 0
}
```

- `last_heartbeat` là **nguồn sống duy nhất** hook dùng để kết luận runner còn
  sống hay đã chết. `stay_on_pid` chỉ là thông tin phụ, không dùng làm điều
  kiện kill (xem §8.3).
- Runner xóa file của mình khi thoát hẳn (sau stay-on IDLE hoặc ROTATE). Nếu
  runner chết bất ngờ, file còn lại với `last_heartbeat` cũ — hook dựa vào đó
  mà hồi tin.

### 4.4 Trạng thái runner — 4 tự báo + 2 watcher suy ra

Runner tự ghi `state` vào `runner/<uuid>.json` mỗi khi chuyển chặng (chỉ đổi
khi chuyển chặng; vòng lặp heartbeat 10s chỉ chạm `last_heartbeat`, không đụng
tới `state`):

| Trạng thái | Nghĩa | Ai ghi/suy ra |
|---|---|---|
| `booting` | Vừa dậy, đang nạp context, chưa gom tin | Runner (ghi ngay khi session lên được) |
| `idle` | Đã sẵn sàng, đang trực (stay-on), không có tin đang xử lý | Runner |
| `processing` | Đang xử lý tin, kèm danh sách `message_id` trong file trạng thái | Runner |
| `done` | Đã xong (hết 10 phút trực hoặc đủ 50 lượt), chuẩn bị thoát; watcher dọn file sau đó | Runner |
| `stuck` | Nhịp tim quá 15s không cập nhật trong khi đang `booting`/`processing` | Watcher suy ra (runner kẹt thì không tự báo được) |
| `sleeping` | Không có file nào trong `runner/` **và** không có bản ghi gọi dậy nào trong 4 phút gần nhất — hệ thống đang ngủ, không phải chết | Watcher suy ra |

Lưu ý cold start: trong 2–4 phút boot, runner chưa ghi được file trạng thái.
Watcher suy ra `booting` từ bản ghi lúc hook gọi dậy: đã gọi dưới 4 phút mà
chưa thấy file thì coi như đang `booting`, không gọi thêm; quá 4 phút vẫn chưa
thấy file thì coi như lần gọi dậy đó hỏng, gọi lại. Nếu `1_pending` có tin mà
hệ thống đang `sleeping` thì đó chính là tín hiệu để hook gọi runner dậy.

## 5. Luồng claim — WS và hook đều ghi vào `1_pending/`

### 5.1 WS listener (chuông)

Không đổi về nguyên tắc, chỉ đổi đích ghi: `_ws_on_bell` nhận chuông
`message_available` → HTTP `claim_message` (`do_claim(save=True)`) → ghi
`<id>.json` + sidecar vào **`1_pending/`** (thay vì inbox phẳng như hiện tại).
Dedup: kiểm tra cả 5 thư mục trước khi ghi; đã tồn tại ở đâu thì bỏ qua, không
ghi đè. WS **không** gọi worker dậy — việc đó là của hook (§8).

### 5.2 Hook claim (poll 5s)

`agent-relay-claim.sh` giữ nhịp poll 5s và claim-save tối đa 10 tin/lượt
(burst). Thay đổi:

- Đích ghi: `1_pending/` (như §5.1), dedup qua cả 5 thư mục.
- Sau claim, hook **không wake ngay** nếu đã có runner sống (xem §8.1). Chỉ
  wake khi: có file trong `1_pending/` **và** không có runner nào còn sống.
- Các phanh hiện tại giữ nguyên: chặn burst 60s sau bất kỳ lần wake nào,
  throttle 120s/mỗi message.

### 5.3 Race claim đồng thời (WS vs hook)

WS và hook có thể claim cùng lúc. Gateway là trọng tài: claim thứ hai của cùng
một tin sẽ nhận tin khác hoặc null (hàng đợi đã hết). Phía local, ghi file là
atomic + idempotent (§3), nên hai bên cùng ghi một message_id cũng không tạo
trùng lặp.

## 6. Luồng worker — gom batch khi đã sẵn sàng

Đây là thay đổi cốt lõi so với hiện tại (hiện tại: acquire từng tin ngay khi
dậy; v2.1: gom cả batch sau khi boot xong).

1. **Wake:** hook gọi worker chat dậy, kèm danh sách `message_ids` (như hiện
   tại). Worker boot 2–4 phút như cũ — trong lúc này hook **không** gọi thêm
   runner khác, vì các tin vẫn nằm trong `1_pending/` và luật wake (§8.1) chỉ
   wake khi không có runner sống; runner đang boot chưa có file trạng thái nên
   hook cần thêm một phanh: **không wake lại cùng một batch trong 240s** kể từ
   lần wake đầu (bằng đúng thời gian boot tối đa), kể cả khi chưa thấy file
   runner. Phanh này ghi vào `~/hooks/state/agent-relay/` như các phanh hiện
   tại.
2. **Tạo runner:** boot xong, runner tự tạo UUID mới, ghi
   `runner/<uuid>.json` (khởi tạo `last_heartbeat` = giờ tạo), reset
   `work/turn-count.txt` về 0 (như luật stay-on hiện tại).
3. **Khởi động nhịp tim nền:** runner spawn một vòng lặp nền chạm
   `last_heartbeat` trong `runner/<uuid>.json` mỗi **10 giây**. Vòng lặp chết
   theo khi runner thoát. **Không trông chờ agent nhớ chạm tay** — agent đang
   chạy một bước dài (gen ảnh, render) sẽ không chạm gì cả.
4. **Gom batch:** runner liệt kê toàn bộ file trong `1_pending/`, sắp xếp theo
   `drain-order` (command `stop`/`new` trước, còn lại cũ nhất trước), rồi
   **di chuyển từng file sang `2_processing/`** bằng rename (kèm sidecar).
   File nào đã biến mất (runner khác gom trước) thì bỏ qua lặng lẽ, không lỗi.
   Sau bước này, hook không còn thấy tin chờ trong `1_pending/` nữa nên không
   gọi thêm runner — hết race lúc boot.
5. **Xử lý lần lượt:** với mỗi tin trong `2_processing/` (theo thứ tự đã gom):
   cập nhật `processing` trong `runner/<uuid>.json`; làm việc theo đúng luật
   hiện tại (đọc `group.system_prompt`, burst-merge, routing @mention, upload
   file qua `relay.py upload-file`, đặt tên `yyyy-mm-dd_hh-mm-ss_<slug>`).
   Submit đúng 1 lần bằng `submit-result` trước `claim_expires_at`; 409
   `claim_expired` → re-claim 1 lần rồi submit lại (giữ `submit_with_reclaim`);
   409 `result_already_exists` → không submit nữa, coi như xong.
6. **Kết cục từng tin:**
   - Submit `done` → dời sang `3_responded/`.
   - Submit `failed`, hoặc lỗi đã biết (safety → đường `fail-safety`; timeout;
     lease hết sau khi đã re-claim 1 lần) → ghi `failed_reason` vào sidecar,
     dời sang `4_failed/`.
   - Runner chết giữa chừng → tin ở lại `2_processing/`, hook hồi theo §8.2.
7. **Stay-on (giữ nguyên rev.5, chỉ đổi đích quét):** sau khi xử lý xong cả
   chùm, runner chạy `wait-for-work.sh 600` — vòng lặp này quét **`1_pending/`**
   mỗi 5s (thay vì inbox phẳng), chạm nhịp tim mỗi vòng, xử lý chùm mới rồi
   trực tiếp lượt 600s mới; IDLE thì báo 1 dòng rồi thoát (xóa
   `runner/<uuid>.json` của mình); ROTATE (đủ 50 lượt submit) thì báo cáo rồi
   thoát để runner mới dậy. Không xóa `worker-alive.txt` khi thoát (giữ luật
   cũ — file này vẫn dùng cho supervisor/watchdog).

## 7. Nhịp tim & liveness — 10s / 15s

- **Nhịp:** vòng lặp nền chạm `last_heartbeat` mỗi **10 giây** (§6.3).
- **Ngưỡng chết:** `now - last_heartbeat > 15 giây` (10s chu kỳ + 5s dung sai)
  thì coi runner đã chết/mắc kẹt. Hook poll mỗi 5s nên phát hiện chậm nhất
  ~20 giây sau khi runner chết.
- **Vì sao 15s là an toàn:** nhịp tim do vòng lặp nền chạm, không phụ thuộc
  agent. Runner render dài vẫn chạm đều, nên quá 15s không chạm nghĩa là tiến
  trình nền đã chết theo runner — tức runner chết thật, không phải chậm.
- **Vì sao không dùng PID:** runner là agent session, không phải process
  thường; hook không `kill` được nó bằng PID, và PID đổi sau mỗi lần VM
  replace. PID chỉ ghi thêm làm thông tin truy vết.
- **(Fix 2026-12-05) Vòng lặp nền không phải nguồn nhịp tim duy nhất:** tối 5/12 phát
  hiện vòng lặp worker spawn lúc boot KHÔNG chạy trong lúc stay-on (file
  runner đóng băng ở 01:01:20 trong khi vòng chờ vẫn sống tới 01:12) —
  spawn fire-and-forget, không verify/khởi động lại. Từ fix này: trong lúc
  stay-on, `wait-for-work.sh` (process chắc chắn sống vì worker block
  trên nó) tự chạm file runner mỗi 5s và respawn vòng lặp khi thiếu;
  watchdog hook respawn vòng lặp thiếu cho runner đang sống (chỉ khi
  worker-alive.txt tươi <90s — runner chết thì để watcher suy ra
  stuck/gone, không hồi sinh nhịp tim). Ngưỡng 15s KHÔNG đổi.

## 8. Hook — giữ mỏng, 3 nhiệm vụ

Hook (`agent-relay-claim.sh`, poll 5s) chỉ làm 3 việc. Mọi bước chuyển trạng
thái gọi lệnh con mới của `relay.py` (để test được), không viết logic dài bằng
bash.

### 8.1 Wake — khi nào gọi worker dậy

Wake khi **cả 3** điều kiện đúng:

1. Có file trong `1_pending/`.
2. Không có runner sống: không tồn tại `runner/<uuid>.json` nào có
   `last_heartbeat` tươi (< 15s), **và** không trong 240s kể từ lần wake gần
   nhất cho cùng batch (phanh boot, §6.1).
3. Không bị chặn burst (60s) và tin chưa bị throttle (120s) — giữ phanh hiện
   tại.

### 8.2 Recovery — hồi tin kẹt

Mỗi vòng poll, hook quét `2_processing/`:

- Với mỗi tin, đọc `last_runner` trong sidecar → tìm `runner/<uuid>.json`:
  - Runner còn sống (heartbeat tươi, không kẹt) → bỏ qua.
  - Runner chết (heartbeat quá 15s) hoặc file runner đã mất → gọi
    `relay.py recover --message-id <id>`: dời tin + sidecar về `1_pending/`,
    `retries += 1`, cập nhật `last_runner` rỗng.
  - Runner kẹt ma (wedged — heartbeat vẫn tươi vì vòng heartbeat mồ côi
    còn chạy, nhưng agent đã chết: xem §17) → hồi như runner chết, đồng
    thời retire runner đó (state done) để vòng heartbeat mồ côi thoát và
    hook claim có thể wake runner mới.
  - Nếu sau khi tăng mà `retries > 3` → dời sang `0_exception/` thay vì
    `1_pending/`, ghi rõ lý do vào sidecar (`failed_reason: retry_exceeded`).
- Tin trong `2_processing/` mà không có `last_runner` trong sidecar (treo
  không rõ nguyên nhân — vd runner chết trước khi kịp ghi) → dời sang
  `0_exception/` để người xem, không tự retry.

### 8.3 Không kill runner

Thiết kế gốc của Phương có bước "sống nhưng không khớp pid → kill runner".
**Bỏ bước này**, thay bằng thu hồi khóa:

- Lý do: không có cách `kill` một agent session bằng PID; kill nhầm runner
  đang làm việc sẽ gây trùng lặp và mất kết quả.
- Thay thế: khi runner cũ đã chết (heartbeat quá 15s), hook chỉ dời tin của
  nó về `1_pending/` (thu hồi khóa). Nếu runner cũ thực ra còn sống và submit
  sau, gateway trả 409 `result_already_exists` (đã có sẵn trong
  `submit_with_reclaim`) — không sợ trùng kết quả. Tin nào runner cũ đã submit
  thành công thì file đã sang `3_responded/`, hook không đụng tới nữa.

## 9. Phân loại lỗi → `4_failed` hay `0_exception`

| Tình huống | Đích | Ghi chú |
|---|---|---|
| Submit `done` | `3_responded/` | |
| Submit `failed` (lỗi đã biết: safety, timeout, lease hết sau 1 lần re-claim) | `4_failed/` | `failed_reason` trong sidecar |
| Đọc inbox bị flag safety → đường `fail-safety` | `4_failed/` | Giữ nguyên luật: không dùng gì từ lần đọc bị flag |
| Runner chết, `retries ≤ 3` | `1_pending/` (hồi) | `retries += 1` |
| Runner chết, `retries > 3` | `0_exception/` | Tin độc, cần người xem |
| Tin trong `2_processing/` không có `last_runner` | `0_exception/` | Treo không rõ nguyên nhân |
| Tin trong `0_exception/` đã xem xong | `1_pending/` (làm lại) hoặc xóa tay | Chỉ người làm, hook không tự dời |

## 10. Post trạng thái runner lên — đã chốt: làm endpoint (23:31 4/12)

Phương chốt làm endpoint `POST /functions/v1/report_progress` phía Gemini
(spec `archive/PROGRESS_STATUS_SPEC.md` ngày 2/12, mở lại sau khi đã bỏ vì sợ delay).
Prompt gửi Gemini đã soạn trong `archive/relay-v2-prompts.md` (prompt 2): watcher gửi
trạng thái runner lên mỗi 10s (kèm `runner_id`, `stage`, `last_heartbeat`,
danh sách tin đang xử lý); gateway hiển thị đúng trạng thái được báo, KHÔNG
thả claim ngay khi nhận stuck — chỉ thả claim sau 5 phút không có bất kỳ báo
cáo nào, phòng khi watcher cũng chết. Recovery (§8.2) vẫn chạy được chỉ bằng file local nên không
phụ thuộc endpoint này — endpoint chỉ phục vụ hiển thị và thả claim sớm.

Trước khi endpoint có: `runner/<uuid>.json` chính là bản trạng thái; hook và
supervisor đọc nó để quyết định wake/hồi. Dashboard chưa thấy được file local
nên Phương chỉ thấy kết quả cuối qua submit.

## 11. Retention & dọn dẹp

- `3_responded/` và `4_failed/`: supervisor (cron `gateway-relay-poll` 5 phút)
  xóa file quá **7 ngày** tuổi. (Hiện tại supervisor xóa held quá 24h; luật mới
  nới ra 7 ngày để còn tra vết.)
- `0_exception/`: **không tự xóa**, chỉ người xem và dọn tay.
- `runner/`: file của runner đã thoát hẳn thì runner tự xóa; file của runner
  chết thì supervisor xóa sau 24h (sau khi đã hồi hết tin của nó).
- `1_pending/` / `2_processing/`: không tự xóa bao giờ (tin chưa có kết cục).

## 12. Điểm chưa rõ — kiểm chứng TRƯỚC khi làm

1. **Hồi tin KHÔNG claim lại — nhưng lease hết lúc submit thì sao?**
   Đính chính rõ: đẩy tin từ `2_processing` về `1_pending` chỉ là move file
   local, giữ nguyên claim_id — recovery không claim lại gì cả. Phát hiện
   chết chỉ mất ~15–20s nên với tin chat (lease ~6 phút) vẫn còn thừa thời
   gian submit bằng claim_id cũ. Câu hỏi còn lại chỉ là: nếu lease đã hết
   lúc submit thì sao — server trả 409 `claim_expired`, rồi
   `submit_with_reclaim` re-claim (nó claim tin đầu hàng đợi, có thể là tin
   khác) và submit lại bằng claim_id mới thì có khớp không? Vụ `d15735fa`
   (2/12) gợi ý claim lại trả về null. **Test:** tạo 1 tin test, claim rồi
   để lease hết, thử submit bằng claim_id cũ, ghi lại phản hồi của server.
2. **Lease chat thực tế là 6 phút hay 30 phút?** Đo thực tế 3 tin tối 4/12 đều
   ~6 phút; spec 2/12 ghi 30 phút. Cần Gemini xác nhận con số đúng — vì nó
   quyết định job dài có kịp làm lại trong 1 lease hay không.
3. **Đích post trạng thái** (§10) — chờ Phương chốt.

## 13. Migration & rollout

1. **Snapshot** toàn bộ `~/workspace/agent-relay/` (code + inbox + work) và
   `~/hooks/scripts/agent-relay-claim.sh` + `~/hooks/definitions/agent-relay-claim.json`
   trước khi đụng gì. (Luật: không sửa đường relay live khi chưa có snapshot
   và chưa có lệnh của Phương.)
2. **Implement trong `relay.py`:** lệnh con mới `collect` (gom batch
   `1_pending` → `2_processing`), `recover` (hồi tin kẹt), `runner-status`
   (đọc/ghi `runner/<uuid>.json`), `heartbeat` (vòng lặp nền 10s). Sửa
   `claim-save` / `do_claim` ghi vào `1_pending/`; sửa `submit-result` dời
   file sang `3_responded/`/`4_failed/` thay vì xóa; sửa `drain-order` quét
   `1_pending/`; sửa `supervisor-check` theo luật retention §11. Xóa dần code
   `.processing.json` cũ (hàm `acquire_processing` thay bằng `collect`).
3. **Hook:** `agent-relay-claim.sh` thêm nhánh recovery (§8.2) + luật wake mới
   (§8.1) + phanh boot 240s; gọi lệnh con `relay.py` thay vì tự xử lý file
   bằng bash.
4. **Worker prompt** (`agent-relay-claim.json`): thay bước 1 "acquire từng tin"
   bằng bước "gom batch" (§6); thêm bước tạo `runner/<uuid>.json` + khởi động
   nhịp tim nền; `wait-for-work.sh` đổi đích quét sang `1_pending/`.
5. **Test local** theo checklist §14, trên tin giả, với hook thật đã tắt
   (luật test hook bằng file giả: phải tắt hết hook quét inbox trước).
6. **Cutover:** chọn lúc inbox trống (đêm khuya, không có job đang chạy), dời
   file còn lại trong inbox phẳng sang `1_pending/` (kèm sidecar), bật hook
   mới. **Rollback:** khôi phục snapshot, dời file về lại inbox phẳng.

## 14. Acceptance tests (chạy local trước khi cutover)

1. Gửi 1 tin chat: đi đúng `1_pending` → `2_processing` → `3_responded`,
   dashboard nhận kết quả 1 lần duy nhất.
2. Giết runner giữa chừng (không submit): trong ~20s hook phát hiện, tin về
   lại `1_pending`, runner mới làm lại và submit ok; không trùng kết quả.
3. Tin độc làm chết runner 4 lần liên tiếp: sau lần thứ 3 thì vào
   `0_exception/`, không retry nữa, không gọi worker nữa.
4. Gửi 3 tin chat cùng thread trong ~10s: chỉ 1 wake, 1 runner gom cả 3,
   gộp burst đúng luật (tin mới nhất nhận câu đầy đủ, tin cũ mỗi tin 1 emoji).
5. Gửi lệnh `stop`/`new` lẫn trong batch tin thường: lệnh được xử lý trước
   (drain-order).
6. Hai runner cùng gom một batch: mỗi tin chỉ vào `2_processing/` của đúng 1
   runner; runner còn lại thấy `1_pending/` trống thì thoát lặng, không lỗi.
7. Tin hết lease trong lúc làm lại: submit ăn 409 `claim_expired` → re-claim
   1 lần → submit lại ok; quá 1 lần thì vào `4_failed/`.
8. Runner cũ sống lại và submit sau runner mới: ăn 409
   `result_already_exists`, không tạo kết quả trùng.
9. Tin bị flag safety: vào `4_failed/` theo đường `fail-safety`, không lộ nội
   dung đã đọc.
10. File trong `3_responded/` quá 7 ngày: supervisor xóa; file trong
    `0_exception/` quá 7 ngày: supervisor **không** xóa.

## 15. Phạm vi loại trừ (không làm trong v2.1)

- Hàng đợi patch (`patches/inbox`, `claim_patch`, `submit_patch_result`) giữ
  nguyên.
- WS listener, cơ chế chuông, auth/token: không đổi.
- Upload file (`upload-file`, `gw://`) và submit: không đổi, chỉ đổi bước dời
  file sau submit (xóa → dời sang `3_responded/`/`4_failed/`).
- Endpoint `report_progress` làm song song phía gateway theo prompt 2 trong
  `archive/relay-v2-prompts.md` (không nằm trong patch client này).

## 16. Fix 2026-12-05 (bản 2.0.3) — nhịp tim stay-on + lifecycle post

Nguyên nhân gốc: vòng heartbeat nền worker spawn lúc boot là fire-and-forget
(`nohup ... &`, không verify, không log, không restart) — thực tế nó KHÔNG
chạy trong lúc stay-on wait của runner a1990f6c, nên supervisor-check gắn cờ
stuck + sleeping giả (01:04, 01:08 ngày 2026-12-05, đã xác minh là báo động
giả cả 2 lần). Sửa: `wait-for-work.sh` nhận thêm runner uuid ($2, fallback
runner-session.txt nhưng CHỈ khi có file runner cho uuid đó — lệnh `new` ghi
uuid mới vào đó mà chưa có file runner), tự chạm file runner mỗi 5s trong
lúc chờ, tự respawn vòng heartbeat thiếu (setsid nohup, check mỗi ~30s), tự
set state idle + post report_progress stage idle khi vào chờ, tự set state
done + post stage sleeping khi thoát sạch sau chờ IDLE (ROTATE chỉ set done;
NEW không đổi gì — collect set processing). `heartbeat_loop` chịu được lỗi
đọc/chạm thoáng qua (chỉ thoát sau 3 lần đọc thiếu liên tiếp). Watchdog hook
respawn vòng heartbeat thiếu cho runner đang sống (chỉ khi worker-alive.txt
tươi <90s). Mọi lifecycle post ghi vào work/runner-lifecycle.log. Ngưỡng kẹt
15s và luật sleeping KHÔNG đổi; watcher giữ nguyên báo cáo stuck/sleeping
suy ra làm backstop. Endpoint report_progress vẫn chờ Gemini phía server —
các post mới chỉ là best-effort cho đến khi endpoint tồn tại.

Acceptance tests mới (tests/test-wait-heartbeat-20261205.py, hooks TẮT lúc test):

11. Stay-on wait mô phỏng ≥60s với runner test: tuổi last_heartbeat trong
    file runner luôn <15s trong suốt lượt chờ (đo mỗi 5s); vòng heartbeat
    nền được respawn khi thiếu.
12. Thoát sạch sau chờ IDLE: report_progress stage `sleeping` được gọi đúng
    1 lần với đúng runner_id (gateway giả lập ghi nhận), file runner ở
    state done; vào chờ đã post stage `idle` 1 lần.
13. Không regression xử lý tin: self-test + test-pipeline-v2.py 10/10 pass
    sau đổi; collect/submit/drain-order không đổi.

## 17. Fix 2026-12-05 (bản 2.0.3) — phát hiện runner ma (wedged) trong quét watcher

Nguyên nhân gốc: quét recovery của watcher chỉ dựa vào một tín hiệu duy
nhất là nhịp tim trong file runner. Vòng heartbeat là tiến trình tách rời
(`setsid nohup`, PPID 1 ngay từ lúc spawn) nên khi agent chết nó vẫn sống
và tiếp tục chạm file runner mỗi 10s — runner ma trông như còn sống mãi,
watcher bỏ qua tin của nó, tin kẹt vô hạn trong `2_processing/`. Sự cố
thật: runner 244b7549 gom 2 tin lúc 10:14, trả xong ảnh 10:19:44 rồi biến
mất; tin voice 769c1bc5 nằm yên tới 10:29, lease hết 10:24:24. (Tin voice
cuối cùng được cứu bởi đường watchdog relay-processing-expired sau khi vòng
heartbeat mồ côi tự chết ~10:29 làm nhịp tim cũ đi — không phải bởi watcher.
Nếu vòng đó không tự chết, tin vẫn kẹt. Đây là lần thứ hai cùng kiểu ma,
sau ec56bd5f buổi sáng.)

Sửa (giữ nguyên 2.0.3/seq 7, không bump version):
- Runner ghi thêm `last_progress_at` (khởi tạo lúc tạo runner, cập nhật
  mỗi lần submit xong một tin trong `note_submit_done`).
- Hàm mới `is_runner_wedged(uuid)`: heartbeat tươi NHƯNG `processing[]`
  trống, runner vẫn giữ ≥1 tin trong `2_processing/`, và không có tiến
  triển nào >120s (`WEDGED_NO_PROGRESS_SECS`). Runner đang làm việc thật
  không bao giờ thỏa cả ba (lúc gen thì tin nằm trong `processing[]`;
  khoảng giữa hai tin chỉ vài giây).
- `is_runner_alive` trả False khi wedged (cộng thêm guard state done);
  `live_runners` và `list_runners` (inferred stuck) dùng chung một vị
  ngữ, nên wake-decision, stuck-scan, supervisor-check và Space đều thấy
  runner ma là chết. `recover_message` hồi tin của runner ma như runner
  chết (lý do `runner-wedged`) và retire runner đó (state done) để vòng
  heartbeat mồ côi thoát.
- Không dùng PPID làm tín hiệu: vòng heartbeat spawn bằng `setsid` nên
  PPID 1 ngay cả khi agent còn sống.

Acceptance tests mới (self-test, mục `phantom-wedged`): runner ma mô phỏng
(heartbeat tươi, processing trống, giữ 1 tin, last progress 300s trước)
→ wedged, không alive, không nằm trong live_runners, inferred stuck,
dry-run recover đề xuất về `1_pending`, recover thật dời tin + retire
runner về done. Hai trường hợp phủ định: runner đang làm việc
(processing có tin) và runner không giữ tin nào đều KHÔNG wedged và vẫn
alive. Kết quả: self-test 23/23, test-pipeline-v2.py 10/10,
test-wait-heartbeat-20261205.py 11/11.

Còn mở (không làm trong fix này): agent chết GIỮA lúc gen (tin vẫn nằm
trong `processing[]`, chưa submit lần nào) thì điều kiện processing trống
không bắt được — cần thêm ngưỡng thời gian dài riêng cho trường hợp đó.


---

*Spec này là bản nháp để Phương duyệt. Mọi con số (10s heartbeat, 15s ngưỡng
chết, 240s phanh boot, tối đa 3 retry, dọn sau 7 ngày) đều lấy từ đo thực tế
tối 4/12 và từ đề xuất của Phương tối đó — chỉnh được khi duyệt.*
