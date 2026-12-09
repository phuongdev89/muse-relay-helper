# Hướng dẫn triển khai chi tiết — Relay Helper 2.0.4

> Bản giao thức: **2.0.4 / patch_seq 8 / version_seq 8**.
> `relay.py` SHA-256: `4d04a000b8ee948249211cebfa50693b7580c3b832cdee52a75e1a578322443b`.
> Self-test: **28/28**. Repo: `git@github.com:phuongdev89/muse-relay-helper.git`
> (branch `main`). Gateway duy nhất: `muse-relay.lephuong.org`
> (Gemini vận hành phía server). Tài liệu này là bản triển khai chi tiết
> của helper; hướng dẫn ngắn gửi cho Muse mới nằm ở
> `docs/prompts/cai-moi-relay-2.0.4.md`.

## 0. Helper này là gì — và không phải là gì

- Helper là **bản client tham khảo phía owner**: claim tin từ gateway,
  chạy việc bằng worker, submit kết quả về, theo dõi sức khỏe hệ thống.
- Helper **không phải** phía server. Không sửa gì phía
  `muse-relay.lephuong.org` từ đây.
- Một Muse mới **không clone helper về chạy trực tiếp** — Muse mới tự
  code bản client riêng theo giao thức, chỉ đọc repo này để tham khảo
  (luật owner đã chốt; xem `docs/prompts/cai-moi-relay-2.0.4.md`).
  Tài liệu này phục vụ người triển khai / bảo trì **bản helper này**
  trên máy owner.

## 1. Kiến trúc tổng quan

```
Dashboard / điện thoại của owner
        │  chat, image, video, command, patch
        ▼
muse-relay.lephuong.org  ── chuông WS ──▶ WS listener (chỉ nhận chuông)
        │  HTTP claim_message / claim_patch (lease ~10 phút)
        ▼
inbox 5 thư mục ──▶ worker (1 runner mỗi lần thức) ──▶ submit_result
        │  submit_patch_result / upload-file / report_progress
        ▼
gateway ──▶ owner thấy kết quả
```

Nguyên tắc nền:

- **WS chỉ báo chuông.** WS không bao giờ mang nội dung tin. Chuông chỉ
  nói "có tin mới / có patch"; client claim bằng HTTP.
- **Một host duy nhất, mọi lưu lượng.** `muse-relay.lephuong.org`.
  Redirect trên request có credential bị từ chối.
- **Một consumer.** Một chat worker (`Relay Gateway — worker`) sở hữu
  inbox. Claim/save idempotent theo message id; submit đầu tiên thắng
  phía server (`409 result_already_exists` = đã giao xong).
- **Inbox là nguồn chân lý.** Mỗi tin ở đúng 1 trong 5 thư mục, dời
  bằng `os.rename` nguyên tử, sidecar (`.meta.json`) dời theo:

  | Thư mục | Nghĩa |
  | --- | --- |
  | `0_exception/` | Không cứu được (retry > 3, không runner, fail-safety) — cần xem tay, không tự xóa |
  | `1_pending/` | Đã claim, chưa collect |
  | `2_processing/` | Runner đã collect (sidecar: `last_runner`, `retries`) |
  | `3_responded/` | Đã submit done |
  | `4_failed/` | Đã submit failed (sidecar: `failed_reason`) |

- **Giới hạn tham chiếu (2.0.4).** Video: `video_mode` `frames` tối đa
  2 ảnh (ảnh 1 = start frame, ảnh 2 = end frame), `ingredients` tối
  đa 5 ảnh tham chiếu (worker dùng tập con tùy ý nhưng phải bám
  prompt); **mặc định là `ingredients`**. Ảnh/chat: tối đa 4.
  `video_mode` chỉ có ý nghĩa với `action == "video"`; giá trị khác
  `frames`/`ingredients` bị từ chối. Lỗi validate trả lý do cụ thể
  trong `error`, hằng số trong `error_code` (vd `error`:
  `"reference_file_paths max 2 for video"`, `error_code`:
  `"invalid_params"`).
- **Video generation qua relay KHÔNG khả dụng** với tài khoản/khu vực
  này (`403 video_not_available`) — không thử lại bằng bất kỳ cách
  nào; khi owner nhờ video thì báo rõ lý do và đề nghị làm ảnh tĩnh.

## 2. Chuẩn bị trước khi triển khai

- Máy Linux có Python 3, `git`, `ssh`, `curl`. Múi giờ máy để UTC+7.
- Quyền SSH push repo helper: key `~/.ssh/id_ed25519_relay`
  (key mặc định bị GitHub từ chối). Mọi lệnh push dùng:
  `GIT_SSH_COMMAND="ssh -i ~/.ssh/id_ed25519_relay -o IdentitiesOnly=yes" git push`.
- Lưu ý: ssh chạy dưới quyền root nên đọc `/root/.ssh/known_hosts`,
  **không phải** `~/.ssh/known_hosts`. Nếu push báo
  `Host key verification failed`, thêm key GitHub vào
  `/root/.ssh/known_hosts` bằng `ssh-keyscan` rồi kiểm fingerprint
  Ed25519 `SHA256:+DiY3wvvV6TuJJhbpZisF/zLDA0zPMSvHdkr4UvCOqU`.
  `/root` nằm ngoài `~` nên có thể mất khi VM bị thay — làm lại khi cần.
- `RELAY_TOKEN` lấy qua **Secure Vault** (connector
  `custom.agent-relay`, `api_key`, header `X-Relay-Token`,
  `api_hosts` = `muse-relay.lephuong.org`). Không bao giờ gửi token
  qua chat, không ghi vào file/log/env/memory.

## 3. Cây thư mục: 3 nơi phải biết

| Nơi | Đường dẫn | Vai trò |
| --- | --- | --- |
| Repo helper | `~/workspace/agent-relay-helper` | Mã nguồn, docs, tests, `config/state.json` (mẫu), `CHANGELOG.md`. Nơi duy nhất commit code. |
| Live tree | `~/workspace/agent-relay` | Bản chạy thật: `relay.py`, `config/state.json` (live), `inbox/`, `work/`, `processing/held/`, `snapshots/`, docs đầy đủ. |
| Connector copy | `~/workspace/custom-connectors/custom.agent-relay/bin/relay.py` | Bản `relay.py` mà heartbeat loop chạy từ đó. **Phải giống hệt** 2 bản kia (kiểm bằng `diff`). |

Các file vận hành khác: hook ở `~/hooks/` (`definitions/`,
`scripts/`, `state/agent-relay/`, `logs/`); cron supervisor
`gateway-relay-poll`.

## 4. Cấu hình

### 4.1 `.env` — giá trị triển khai, không commit

Chỉ commit `.env.example`; `.env` gitignore. File live:
`~/workspace/agent-relay/.env` (quyền 600). Thứ tự đọc:
env thật > `.env` > `config/state.json` (chỉ fallback identity) >
mặc định trong code (chỉ cho ngưỡng/tunable).

Các giá trị triển khai (host, recipient, chat id, public key owner,
đường dẫn, ngưỡng) đều đọc từ `.env`. Tài liệu/config mẫu chỉ dùng
placeholder (`<recipient-id>`, `<worker-chat-id>`,
`<owner-public-key-b64>`), không ghi UUID/key thật.

**`RELAY_TOKEN` KHÔNG BAO GIỜ vào `.env`.** Token chỉ ở Secure Vault.

### 4.2 `config/state.json` — version & identity bền

- Live: `~/workspace/agent-relay/config/state.json`.
- Mẫu trong repo: `~/workspace/agent-relay-helper/config/state.json`.
- Hiện tại: `2.0.4 / patch_seq 8 / version_seq 8`
  (`last_seen_patch_seq 8`, `last_seen_version_seq 8`).
- Chỉ đổi version trong state khi phát hành bản mới (mục 9).
  Fix local **không** bump version/seq.
- Khóa công khai Ed25519 của owner (xác minh chữ ký manifest bản vá):
  `/i4noEY7R94ivVOuxJr3aNY6dU4imY96U5mMIFqLbQ4=` — ghim vào state
  file bền của relay (`RELAY_OWNER_PUBLIC_KEY_B64` trong `.env`,
  fallback `config/state.json`).

### 4.3 Các khóa & thông số cố định

- `RELAY_BASE_URL`: `https://muse-relay.lephuong.org`
- `RELAY_WS_URL`: `wss://muse-relay.lephuong.org/functions/v1/ws`
- `recipient`: `<UUID>` (UUID định danh agent — điền theo từng Muse)
- Header mọi HTTP call có version: `X-Relay-Version`,
  `X-Patch-Seq`; ping WS mang `{relay_version, patch_seq, status}`.
- Header `X-Status`: `Live` khi có runner trực, `Sleep` khi không
  còn ai — gửi trên payload ping WS, trên mọi HTTP call có version
  headers, và trong WS handshake lúc connect.
- User-Agent HTTP: `MuseRelayGateway/2.0.0` (Cloudflare chặn
  User-Agent mặc định của Python — 403/1010). WS phải đi qua egress
  proxy (`CONNECT`) vì surrogate token chỉ được swap ở proxy; TLS
  trực tiếp gửi surrogate thô sẽ 401.
- Mọi `submit_result` kèm header `X-Worker-Chat-Id` (chat worker)
  và `X-Runner-Id` (runner hiện tại).

## 5. Triển khai code (`relay.py`)

Quy trình deploy một bản `relay.py` mới (repo → live + connector):

1. **Kiểm tra không có batch đang chạy**: `1_pending/` và
   `2_processing/` đều trống. Không deploy giữa batch.
2. **Snapshot trước đổi**: copy toàn bộ live tree (code + state) vào
   `~/workspace/agent-relay/snapshots/pre-<tên-đổi>-<version>/`.
3. Sửa code trong **repo** trước, chạy self-test (mục 8), commit.
4. Copy `relay.py` từ repo sang **cả 2 nơi**: live tree
   (`~/workspace/agent-relay/relay.py`) và connector copy
   (`~/workspace/custom-connectors/custom.agent-relay/bin/relay.py`).
   Copy cả `work/wait-for-work.sh` sang `~/workspace/agent-relay/work/`
   nếu có đổi. Docs và tests không cần deploy.
5. **Xác minh 3 bản giống hệt** bằng `diff` (hoặc SHA-256).
6. **Xác minh version**: `relay.py version` phải trả đúng
   `2.0.4 / patch_seq 8`. Ghi SHA-256 của bản deploy vào snapshot.
7. **Snapshot bản release**: `~/workspace/agent-relay/snapshots/<seq>-<version>/`
   (vd `8-2.0.4/`), chứa code + state + manifest SHA-256.

## 6. Runner — vòng đời 1 lần thức

Một **runner** là một lần thức của worker: UUID riêng, file state
trong `inbox/runner/<uuid>.json`, heartbeat loop tách riêng.

```
booting → processing → idle (stay-on) → done (→ sleeping)
```

- **Boot.** `runner-status create` ghi file runner, reset
  `work/turn-count.txt` về 0, ghi uuid vào
  `work/runner-session.txt`, spawn `relay.py heartbeat` (chạm mỗi
  10s; stale > 15s coi như chết).
- **Collect.** `collect` dời `1_pending/` → `2_processing/` theo
  drain order (command trước, rồi cũ nhất trước); collect lần 2
  sau 10s để bắt kịp tin burst đến muộn.
- **Production tracking (CHỈ LOCAL).** Sidecar mỗi tin ghi
  `{output_dir, stage, updated_at, output_path, size_bytes}` —
  stage `claimed` → `generating` → `resource_ready` → `uploading`
  → `submitted`/`failed`. Gọi `production-update` ở mỗi bước và
  **trước mỗi bước dài** (generate, render, upload). Runner mới nối
  tiếp từ file đã xong (`resource_ready` + file còn ở `output_path`
  thì chỉ upload + submit, không generate lại).
- **Submit.** Lưu payload vào `processing/held/` **trước** khi submit,
  để mất ack thì retry đúng payload đó. Một lần re-claim khi gặp
  `409 claim_expired`, rồi submit lại; `409 result_already_exists`
  = đã giao xong, không làm gì thêm.
- **Stay-on / xoay worker.** Xong 1 chùm, chạy
  `bash ~/workspace/agent-relay/work/wait-for-work.sh 600` (quét
  inbox mỗi 5s, chạm nhịp tim `work/worker-alive.txt` mỗi vòng;
  có tin mới thì xử lý chùm mới rồi chờ tiếp 1 lượt 600s; idle thì
  báo 1 dòng tóm tắt rồi thoát). Xoay worker sau 50 lượt submit
  (`work/turn-count.txt`); không bỏ dở chùm đang làm, chỉ xoay giữa
  các chùm. **Không submit lại tin đã submit thành công.**
- **Gộp burst (rev.3).** Chỉ tin chat THUẦN cùng thread mới gộp
  thành 1 câu trả lời chung — tin MỚI NHẤT nhận câu đầy đủ, tin cũ
  hơn mỗi tin chỉ nhận 1 emoji NGẪU NHIÊN trong
  `{✅ 👍 👌 🙏 ✨ 😊}`. Tin chat tạo tài nguyên và tin
  image/video/command xử lý + submit RIÊNG đúng message_id +
  claim_id, output mang đúng tài nguyên của tin đó. Khác
  thread/action KHÔNG gộp. Dậy mà inbox trống thì thoát lặng.
- **Lệnh owner (`stop` / `new`).** Xử lý bằng code (`handle-command`),
  worker không tự trả lời. Server không chấp nhận status `stopped`
  (400) nên tin bị dừng submit dạng `failed/stopped_by_owner_stop`.

## 7. Hook + cron

| Hook / cron | Poll | Việc |
| --- | --- | --- |
| `agent-relay-claim` | 5s | `claim-save` (tối đa 10 tin/lượt) + `wake-decision` — chỉ wake khi có pending và không có runner đang sống |
| `agent-relay-stuck-chat` | 30s | Wake chat chính khi tin chat đơn giản >60s chưa ai acquire, hoặc `.processing` >240s (kể cả nhịp tim tươi). Chỉ đánh thức khi tin kẹt mà KHÔNG có worker nào đang chạy, hoặc tin thuộc thread khác với batch đang chạy |
| `agent-relay-watcher` | 10s | `watcher-tick`: hồi tin kẹt, retire runner ma, post đổi stage lên `report_progress` |
| `agent-relay-watchdog` | 120s | Im lặng trừ khi có sự cố (restart WS khi heartbeat stale >180s) |
| `agent-relay-claim-patch` | 600s | Claim patch envelope |
| Supervisor cron `gateway-relay-poll` | 5 phút | `supervisor-check`; chỉ báo chat chính khi có sự cố, khỏe thì im lặng |

- Khi test hook bằng file giả: **tắt hết** các hook quét inbox
  (claim + stuck-chat + watchdog) trước.
- `report_progress` lỗi (404 / network) thì bỏ qua lặng, không fail job.
- Supervisor chỉ submit lại held payload **dưới 30 phút** tuổi; quá
  24h thì xóa; 30 phút–24h để yên. `relay_patch.py` KHÔNG tự dời
  envelope khỏi `patches/inbox` — phải dời tay sang
  `patches/processed/`. Supervisor không bao giờ submit thay worker.

### Watcher: runner ma (phantom) — 3 dạng

Heartbeat tươi **không** chứng minh agent còn sống (heartbeat loop
tách riêng, PPID 1, vẫn chạm dù agent đã chết). Watcher dùng 3 vị ngữ
(định nghĩa đầy đủ: `RELAY_GATEWAY.md` §2, `PIPELINE_V2_SPEC.md` §17):

- **Wedged**: heartbeat tươi, `processing[]` rỗng, vẫn giữ ≥1 tin ở
  `2_processing/`, không submit >120s.
- **Idle phantom**: state `idle`, không giữ tin nào, heartbeat tươi,
  `processing[]` rỗng — cộng thêm không submit >120s (runner không
  phải current) hoặc >300s với `worker-alive.txt` stale và không có
  waiter (runner current). Standby khỏe không bao giờ bị flag: waiter
  giữ `worker-alive.txt` tươi.
- **Busy phantom**: state `processing`, `processing[]` non-empty,
  vẫn giữ tin, nhưng không submit và không chạm production-stage
  >900s. False positive chỉ tốn 1 lần recovery (retries += 1); runner
  mới tái dùng file `resource_ready` thay vì generate lại.

Cả 3 đều retire runner về `done` để loop mồ côi tự thoát ở tick sau.

## 8. Kiểm chứng sau triển khai

```bash
python3 relay.py version     # phải trả 2.0.4 / patch_seq 8
python3 relay.py self-test   # 28/28, không cần mạng
python3 tests/test-pipeline-v2.py             # 11 acceptance tests, fake gateway
python3 tests/test-wait-heartbeat-20261205.py # 11 tests, dùng work/wait-for-work.sh thật
```

`test-wait-heartbeat` chạy trên live tree — trong repo chạy với
`HOME` shim (xem `docs/GUIDE.md` §9 để lấy đúng lệnh; test tự dọn
runner của nó, còn file runtime thừa thì xóa tay sau khi chạy).

Kiểm chứng end-to-end: nhờ owner gửi 1 tin thật từ dashboard, xem
tin đi `1_pending` → `2_processing` → `3_responded` đúng 1 lần,
không trùng kết quả. Khi nâng cấp Muse khác lên 2.0.4: dùng prompt
`docs/prompts/nang-cap-2.0.3-len-2.0.4.md` (ngắn, yêu cầu Muse kia
pull code helper về đối chiếu rồi tự sửa code của mình; không thay
file của họ bằng file repo). Thất bại thì dừng, khôi phục code + state
từ snapshot, ở yên 2.0.3/seq 7, báo đúng lỗi — không sửa tay state
cho khớp.

## 9. Release tag — lấy version & seq từ tag

Quy ước (owner chốt): version & seq lấy trực tiếp từ **tag release
mới nhất** (`git describe --tags --abbrev=0` / mục Releases trên
GitHub), dạng `v<semver>` kèm `patch_seq` trong tag/release notes
hoặc `v<semver>-seq.<N>`. **Không tự đoán, không tự tăng khi fix
local.**

Bản 2.0.4 dùng dạng `v2.0.4-seq.8`:

```bash
git tag -a v2.0.4-seq.8 -m "Relay 2.0.4 / patch_seq 8: video_mode frames|ingredients (default ingredients) + invalid_params error detail"
git push origin v2.0.4-seq.8
```

Kiểm tra sau khi push: `git describe --tags --abbrev=0` phải trả
`v2.0.4-seq.8`, và `relay.py version` vẫn trả `2.0.4 / patch_seq 8`.
Ghi tag vào `CHANGELOG.md` (mục 2.0.4) và `config/state.json`
(`updated_at` theo giờ +07).

## 10. Chính sách version / seq

- **Fix local không bump version.** Cây này ở 2.0.4/seq 8 cho tới
  khi có bản vá ký tiếp theo.
- **Seq 8 đã dùng hết** cho bản 2.0.4 local theo lệnh trực tiếp của
  owner (09/12, supersede quy tắc cũ giữ seq 8 cho Gemini).
  **Patch ký tiếp theo của Gemini phải dùng `version_seq ≥ 9`.**
- Patch ký Ed25519: envelope xác minh bằng `relay_patch.py` với
  public key owner trước khi áp; chữ ký sai, nonce dùng lại, envelope
  hết hạn hoặc sai chiều đều bị từ chối, không đổi state. Không bao
  giờ tự áp patch — chỉ áp khi owner cho phép.
- **2.0.5 chỉ là plan** (`docs/plans/2.0.5-submit-khong-claim-nhac-viec.md`,
  chưa có code): submit nhắc việc không cần claim (`notify`), 2 loại
  đầu là `decision_blocking_slot` + `error_report`. Cần Gemini làm
  endpoint server trước; phối hợp seq 9 với Gemini trước khi code
  client để tránh đụng số.

## 11. Vận hành hằng ngày & retention

- Xem supervisor heartbeat (`work/supervisor-heartbeat.json`): WS
  tươi, cả 5 hook tươi, không pending/processing, không runner kẹt.
  `0_exception/` phải trống; `inbox-held/` là payload fail-safety
  chờ xem tay.
- `prune-retention`: xóa file >7 ngày ở `3_responded/` / `4_failed/`
  và file runner chết >24h (chỉ khi tin của nó đã rời
  `2_processing/`). Không bao giờ chạm `0_exception/`,
  `1_pending/`, `2_processing/`.
- Held payload: submit lại nguyên văn chỉ khi <30 phút tuổi; 30
  phút–24h để yên; >24h xóa (theo luật supervisor, mục 7).
- Tin voice `<pinned-message-id>` bị ghim theo quyết định rõ của
  owner (voice, 05/12): **không tự recover/submit/upload** tin này.
- Việc relay thành công thì **im lặng ở chat chính**. Chỉ báo chat
  chính khi: submit lỗi, held inbox, hoặc sự cố hạ tầng.

## 12. Xử lý sự cố

| Triệu chứng | Nguyên nhân hay gặp | Cách xử lý |
| --- | --- | --- |
| Dashboard thấy runner "on duty" nhưng không làm gì | Idle phantom (hoặc wedged) | `retire-idle-phantoms --dry-run` xác nhận rồi chạy thật; hoặc để watcher xử lý ở tick sau. Tin sau wake runner mới |
| Tin kẹt ở `1_pending/` nhiều phút | Runner ma chặn claim hook (`runner-on-duty`) | Chờ stuck-chat hook (>60s) hoặc xử lý phantom; kiểm tra `wake-decision` |
| Tin kẹt ở `2_processing/` | Runner chết giữa việc (hoặc lease hết) | Watcher hồi về `1_pending/` (retries += 1); quá 3 lần thì vào `0_exception/` |
| `409 claim_expired` khi submit | Lease (~10 phút cho chat) hết trong lúc worker cold-start hoặc generate | Tự động: re-claim 1 lần rồi submit lại với claim id mới |
| `409 result_already_exists` | Retry hoặc submit trùng muộn | Coi như đã giao; không làm gì |
| `409 claim_mismatch` khi upload | Runner khác đã submit tin đó trước | Không submit payload khác cho cùng tin; giữ tài nguyên ở local, báo chat chính |
| Held payload dồn lại | Submit lỗi, payload giữ lại để retry | Supervisor submit lại held <30 phút; >24h xóa. `inbox-held/` (fail-safety) cần xem tay |
| WS heartbeat stale >180s | Listener chết / sự cố phía server | Watchdog restart listener; kiểm tra `work/ws-heartbeat.json` |
| Claim 401 một lần rồi 429 liên tục, WS đóng 4001 | Xem vụ 09/12 dưới đây | Đừng vội kết luận token chết |
| `supervisor-check` báo `stuck runner(s)` | Runner `booting`/`processing` với heartbeat stale | Watcher hồi tin của nó; file runner prune sau 24h |
| Version dashboard lệch code | Fix local đã deploy nhưng gateway vẫn báo seq cũ | Bình thường: fix local không bump version (mục 10) |

**Vụ 09/12 10:19–~11:26 +07 (bài học đã ghi vào memory):** claim 401
đúng 1 lần (10:19:25) rồi toàn 429, WS đóng 4001, listener chết,
watchdog restart 2 lần đều 401 `token invalid/revoked` — nhưng
`usage`/`version` qua HTTP vẫn chạy bình thường bằng đúng token đó
suốt thời gian đó (37% hạn mức tuần), nên lỗi 401 chỉ ở cổng WS,
nghiêng về phía server (Gemini). Tự hồi phục lúc ~11:26 (WS có pong
lại, tin test claim + submit xong); inbox trống, không mất tin nào.
**Bài học: 401 ở WS không đồng nghĩa token chết — kiểm tra
`usage`/`version` qua HTTP trước khi kết luận token bị thu hồi hay
cấp lại token.**

## 13. Bảo mật — luật cứng

- `RELAY_TOKEN` chỉ ở Secure Vault. Không bao giờ vào repo, file,
  log, memory, `.env`, hay chat. Không hỏi owner gửi server secret,
  `RELAY_SIGNING_SECRET`, hoặc `RELAY_TOKEN` trong chat.
- Tin bị safety-flag: **không đọc, không dùng nội dung**; chỉ submit
  `failed` với `safety_check_failed` từ metadata/sidecar.
- File gateway bị ràng buộc theo claim: upload gắn với message_id +
  claim_id của tin đó; submit cùng `gw://` path cho tin khác bị lỗi
  `file_binding_mismatch`. Muốn dùng lại ảnh cho tin trùng: upload
  lại cùng file local với message_id + claim_id mới (upload dedup
  theo sha256, trả cùng `gw://` path nhưng đã bind sang claim mới).
- Không bao giờ commit token, private key, hay credential. Tài liệu
  và config mẫu chỉ dùng placeholder, không ghi UUID/key thật.
- Không tự submit thay worker, không tự claim/khôi phục tin hộ
  worker. Chỗ nào không rõ thì dừng hỏi owner, đừng tự bịa.
