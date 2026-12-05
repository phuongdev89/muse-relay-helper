# Relay Gateway — Hướng dẫn vận hành

> Bản tiếng Anh: [GUIDE.md](GUIDE.md) ·
> Bản ngắn: [../README.vi.md](../README.vi.md)

Hướng dẫn này mô tả phía local của Muse Relay Gateway đúng như bản
**2.0.3 / patch_seq 7 / version_seq 7**. Bản thân gateway
(`muse-relay.lephuong.org`) do Gemini ("Gehihi") vận hành; repo này
là code phía owner: claim, chạy việc, submit, giám sát.

## 1. Kiến trúc

```
Dashboard / điện thoại của owner
        │  tin nhắn, ảnh, video, command, patch
        ▼
muse-relay.lephuong.org  ── WebSocket chuông ──▶ WS listener local
        │  (message_available / patch_available, chỉ có id)
        │  HTTP claim_message / claim_patch (lease 30 phút)
        ▼
inbox local (pipeline v2) ──▶ worker (1 runner mỗi lần dậy)
        │  submit_result / submit_patch_result
        ▼
gateway ──▶ owner thấy kết quả
```

Những nguyên tắc định hình toàn bộ code:

- **WebSocket chỉ-chuông.** Kết nối WS không bao giờ mang nội dung
  tin. Chuông chỉ báo "có tin", client claim qua HTTP. (Frame
  message/patch đẩy sẵn kiểu cũ vẫn được chấp nhận cho tới khi server
  xác nhận chỉ-chuông.)
- **Chỉ một host duy nhất.** Mọi traffic đi tới
  `muse-relay.lephuong.org`. Request có credential bị từ chối
  redirect.
- **Một consumer duy nhất.** Một chat worker (`Relay Gateway —
  worker`) sở hữu inbox. Claim/save idempotent theo message id, và
  submit đầu tiên thắng phía server (`409 result_already_exists`
  nghĩa là đã xong).
- **Inbox là nguồn sự thật.** Mỗi tin nằm đúng một trong 5 thư mục,
  chuyển bằng `os.rename` nguyên tử, sidecar (`.meta.json`) đi cùng:

  | Thư mục | Ý nghĩa |
  | --- | --- |
  | `0_exception/` | Không thu hồi được (retry > 3, không có runner, fail-safety) — cần xem tay, không bao giờ tự xóa |
  | `1_pending/` | Đã claim, chưa gom |
  | `2_processing/` | Runner đã gom (sidecar: `last_runner`, `retries`) |
  | `3_responded/` | Đã submit xong |
  | `4_failed/` | Đã submit lỗi (sidecar: `failed_reason`) |

## 2. Vòng đời runner

**Runner** là một lần dậy của worker: một UUID, file trạng thái ở
`inbox/runner/<uuid>.json`, và một vòng heartbeat tách ra.

```
booting → processing → idle (stay-on) → done (→ sleeping)
```

- **Dậy.** Worker tạo runner (`runner-status create`), reset
  `work/turn-count.txt` về 0, ghi uuid vào
  `work/runner-session.txt`, spawn `relay.py heartbeat`
  (chạm `last_heartbeat` mỗi 10 giây; cũ quá 15 giây coi như chết).
- **Gom.** `collect` chuyển mọi file `1_pending/` sang
  `2_processing/` theo drain order (command trước, rồi cũ trước),
  gắn `last_runner` vào từng sidecar. Gom lại sau 10 giây để bắt
  tin burst tới muộn.
- **Submit.** `submit_with_reclaim` lưu đúng payload vào
  `processing/held/<id>.json` **trước** khi submit, để mất ack thì
  thử lại bằng payload *giống hệt*. `409 claim_expired` thì
  claim lại một lần rồi submit lại với claim id mới; hết hạn lần
  hai thì bỏ sang `4_failed/` (`claim_expired`).
- **Trực (stay-on).** Xong một chùm, worker chạy
  `wait-for-work.sh 600 <runner-uuid>`: mỗi 5 giây chạy
  `claim-save`, quét `1_pending/`, chạm file runner và
  `work/worker-alive.txt`, respawn vòng heartbeat nếu thiếu. Có việc
  mới → in `NEW <ids>` rồi làm chùm mới. Im 10 phút → set state
  `done`, post `sleeping`, thoát `IDLE`.
- **Xoay.** Đủ 50 lượt submit thì waiter in `ROTATE`; worker báo
  cáo rồi thoát để tin sau gọi worker mới với context sạch.

Gộp burst (rev.3): tin chat thuần cùng thread được trả lời chung —
tin mới nhất nhận câu đầy đủ, mỗi tin cũ hơn chỉ nhận 1 emoji tích
cực ngẫu nhiên (`✅ 👍 👌 🙏 ✨ 😊`). Tin chat tạo tài nguyên, tin
ảnh/video, và command được xử lý + submit riêng theo đúng message id
+ claim id của chúng.

Command của owner (`stop` / `new`) được trả lời **bằng code**, không
qua worker: chúng bị bắt ngay trong đường claim và xử lý inline.
`stop` submit mọi job đang chạy dạng `failed` /
`stopped_by_owner_stop` (server từ chối status `stopped` với 400)
rồi kill vòng chờ stay-on. `new` kill vòng chờ, xóa file runner cũ,
bắt đầu runner mới.

## 3. Các hook

Tất cả hook nằm ở `~/hooks/` (`definitions/`, `scripts/`,
`state/agent-relay/`, `logs/`).

| Hook | Chu kỳ | Việc |
| --- | --- | --- |
| `agent-relay-claim` | 5 giây | `claim-save` (kéo hàng đợi server, tối đa 10 tin/lượt) + `wake-decision`: chỉ gọi dậy khi có pending, không có runner sống, không trong 240 giây boot brake, không trong 60 giây burst suppression, và có tin quá throttle 120 giây |
| `agent-relay-stuck-chat` | 30 giây | Gọi chat chính dậy vì tin chat đơn giản nằm quá 60 giây trong `1_pending/` (hoặc `2_processing/` quá 240 giây với runner đã chết). Hook này **không** kiểm tra runner có vẻ sống hay không — nhờ vậy tin kẹt sau lưng runner ma vẫn được cứu |
| `agent-relay-watcher` | 10 giây | `watcher-tick`: thu hồi tin `2_processing/` kẹt, cho idle-phantom runner về done, post thay đổi trạng thái runner lên `report_progress` |
| `agent-relay-watchdog` | 120 giây | Im lặng trừ khi có sự cố: việc tồn inbox quá 240 giây không ai nhận, processing hết lease, có patch đang chờ, hoặc WS heartbeat cũ quá 180 giây (restart listener) |
| `agent-relay-claim-patch` | 600 giây | Claim envelope patch |
| cron supervisor (`gateway-relay-poll`) | 5 phút | `supervisor-check`; chỉ báo về chat chính khi có sự cố. Submit lại held payload dưới 30 phút tuổi; xóa held payload quá 24 giờ |

Lỗi `report_progress` (404 / lỗi mạng) được bỏ qua lặng lẽ, không
bao giờ làm fail job. Post idle đã bắt đầu trả HTTP 200; watcher cứ
post trạng thái để dashboard nghe được thay đổi lifecycle khi endpoint
dần lên sóng.

## 4. Tham chiếu CLI (`relay.py`)

Chạy từ thư mục gốc của relay. Trợ giúp đầy đủ nằm trong docstring
đầu file `relay.py`.

| Lệnh | Dùng để |
| --- | --- |
| `claim` / `claim-save` | Claim một tin (save ghi vào `1_pending/`) |
| `collect --runner-id <uuid>` | Gom pending sang `2_processing/` theo chùm |
| `submit-result` | Submit kết quả (file payload hoặc flag) |
| `recover --message-id <id>` / `recover-scan` | Thu hồi tin `2_processing/` kẹt (`--dry-run` chỉ báo cáo) |
| `retire-idle-phantoms` | Cho idle-phantom runner về done (`--dry-run` chỉ báo cáo) |
| `retire-busy-phantoms` | Cho busy-phantom runner về done (`--dry-run` chỉ báo cáo) |
| `production-update --message-id <id> --stage <stage>` | Ghi một bước chuyển stage sản xuất vào sidecar của tin (chỉ local) |
| `runner-status --action create\|set\|heartbeat\|list\|delete\|alive` | Quản lý file runner |
| `heartbeat --runner-id <uuid>` | Vòng heartbeat nền (10 giây) |
| `wake-decision` / `stuck-scan` / `watcher-tick` | Điểm vào của hook (chỉ `watcher-tick` thay đổi trạng thái) |
| `supervisor-check` | Báo cáo sức khỏe JSON (chỉ đọc) |
| `prune-retention` | Xóa file responded/failed quá 7 ngày và file runner chết quá 24 giờ |
| `handle-command` | Xử lý tin `stop`/`new` đã claim bằng code |
| `version` / `usage` | JSON version local; mức dùng subscription |
| `self-test` | Suite acceptance tích hợp (26 case, không cần mạng) |

## 5. Watcher: wedged, idle phantom và busy phantom

Runner mà agent chết có thể trông vẫn sống, vì vòng heartbeat tách
ra (spawn bằng `setsid`, PPID 1) vẫn chạm `last_heartbeat`. Nhịp tim
tươi **không** phải bằng chứng còn sống. Watcher dùng 3 quy tắc
riêng; cả 3 đều cho runner về `done`, để vòng lặp mồ côi tự thoát ở
lượt chạm tiếp theo.

**Wedged** (`_is_wedged_rec`, fix 2026-12-05, vụ `244b7549`):
nhịp tim tươi **và** `processing[]` trống **và** runner còn giữ ít
nhất 1 tin trong `2_processing/` **và** không submit gì quá 120 giây.
Tin của nó được thu hồi về `1_pending/` (retries += 1), runner bị
cho về done.

**Idle phantom** (`_is_idle_phantom_rec`, fix 2026-12-05, vụ
`925a37bc` / `2804c8f4`): runner **không giữ** tin nào nên luật
wedged không nhìn thấy. Chỉ bị gắn cờ khi **tất cả** các điều sau
đúng:

- state `idle`, nhịp tim tươi (dưới 15 giây), `processing[]` trống,
  không giữ gì trong `2_processing/`;
- **cộng thêm một trong hai:**
  - *Runner không phải runner hiện tại* (uuid khác
    `runner-session.txt`): không submit quá 120 giây. Nó không bao
    giờ là waiter đang trực (chỉ worker của runner hiện tại mới chờ),
    nên file idle cũ là đồ thừa. 120 giây ân hạn để worker cũ kịp
    submit xong lúc bàn giao.
  - *Runner hiện tại*: không submit quá 300 giây **và**
    `worker-alive.txt` cũ quá 60 giây (waiter chạm nó mỗi 5 giây)
    **và** không có tiến trình `wait-for-work.sh` nào chạy cho nó
    (worker luôn truyền uuid làm `$2` nên waiter gắn được với từng
    runner).

**Không bao giờ bị gắn cờ:** runner thật đang trực. Lúc chờ, waiter
của nó giữ `worker-alive.txt` tươi; lúc làm việc, tin nằm trong
`processing[]`. Runner khỏe ngồi idle trọn 600 giây stay-on với
`last_progress_at` cũ, nên tuổi progress không bao giờ một mình kết
tội runner hiện tại. `worker-alive.txt` là file toàn cục nên chỉ dùng
làm bằng chứng phụ là *không có* waiter nào đang chạy, không bao giờ
dùng để đổ tội cho một runner cụ thể.

Tích hợp: idle phantom được tính là **không sống**
(`_is_alive_rec`), nên `live_runners()` / `wake_decision()` không còn
báo `runner-on-duty` vì chúng và hook claim có thể gọi runner mới
dậy; `list_runners()` suy chúng thành `gone`; `watcher_tick()` chạy
một lượt cho về done trên toàn bộ file runner kể cả khi
`2_processing/` trống (chỉ `recover_scan` thì không thấy chúng vì nó
chỉ duyệt tin).

**Busy phantom** (`_is_busy_phantom_rec`, fix 2026-12-05, vụ
`e5c050bf` / `a2b495ca`): agent chết **giữa lúc đang tạo tài nguyên**
trong khi vẫn giữ tin trong `processing[]`, nên cả luật wedged
(`processing[]` phải trống) lẫn luật idle (state phải là `idle`)
đều không nhìn thấy. Chỉ bị gắn cờ khi **tất cả** các điều sau đúng:

- state `processing`, nhịp tim tươi (dưới 15 giây), `processing[]`
  còn tin, vẫn giữ ít nhất 1 tin trong `2_processing/`;
- **không có hoạt động gì quá 900 giây**, trong đó hoạt động là một
  lần submit (`last_progress_at`, thiếu thì lấy `started_at`)
  **hoặc** một lần chạm stage sản xuất trên bất kỳ tin nào đang giữ
  (xem dưới).

Ngưỡng 900 giây cố tình vượt lease claim 10 phút: worker sống đang
gen tài nguyên dài thì đã chạm stage sản xuất trước mỗi bước dài
(theo spec cho worker) nên tín hiệu của nó vẫn tươi trong lease; chỉ
agent chết mới im quá lease. Gắn cờ nhầm cũng chỉ tốn một lần thu hồi
(retries += 1) rồi claim lại — runner mới tái dùng file
`resource_ready` thay vì tạo lại — không mất dữ liệu.
`list_runners()` suy busy phantom thành `stuck`;
`recover_message()` cho runner về done ngay lúc thu hồi (như luật
wedged — một khi tin đã rời `2_processing/` thì luật không còn thấy
runner nữa) và báo lý do `runner-busy-phantom`; lượt cho về done của
watcher lo cho các runner mà toàn bộ tin đều bị ghim nên không bao
giờ rời đi.

**Theo dõi sản xuất** (cùng fix): mỗi tin mang một bản ghi
`production` trong sidecar — `{output_dir, stage, updated_at,
output_path, size_bytes}` — **chỉ local, không bao giờ post lên
gateway**. `collect` ghi sẵn nó (tin image/video/audio/voice:
`output_dir` = `~/workspace/your_files/uploads/Relay/<message_id>/`;
tin chat thuần: null; stage `claimed`). Worker gọi `relay.py
production-update --message-id <id> --stage <stage> [--output-path
<file>] [--output-dir <dir>]` ở mỗi bước và trước mỗi bước dài; các
stage là `claimed` → `generating` → `resource_ready` (ghi kích thước
file) → `uploading` → `submitted`/`failed` (hai stage cuối helper tự
ghi khi submit). Tin được claim lại thì nối tiếp chứ không làm lại từ
đầu theo bản ghi này: stage `resource_ready` mà file còn ở
`output_path` thì chỉ upload + submit
(`production_reuse_decision`); còn lại thì tạo lại. Tin claim từ
trước fix này không có bản ghi thì fallback về lần submit /
`started_at` của runner.

**Tin bị ghim.** `a2b495ca-9576-4eac-9fc4-13ea7dc6a38c` (voice,
2026-12-05) bị ghim theo quyết định trực tiếp của owner (từ chối
takeover lúc 12:04 +07): `recover_message()` — điểm chặn duy nhất
mọi đường thu hồi tự động đều đi qua — luôn từ chối nó
(`pinned-no-recovery`), nên nó không bao giờ rời `2_processing/` bằng
đường tự động. Ghim không chặn việc cho runner chết của nó về done.
Muốn gỡ ghim phải có quyết định trực tiếp của người, không bao giờ
do watcher tự làm.

Dấu hiệu agent chết thật (để đọc dashboard bằng tay): không còn tiến
trình `wait-for-work.sh`, `worker-alive.txt` cũ quá 90 giây, không
còn dòng `runner-lifecycle.log` mới. Riêng PPID 1 không nói lên gì —
vòng heartbeat tách ra ngay cả khi agent còn sống.

## 6. Vận hành

**Deploy.** Copy `relay.py` lên cây live
(`~/workspace/agent-relay/relay.py`) **và** bản copy connector
(`~/workspace/custom-connectors/custom.agent-relay/bin/relay.py`) —
vòng heartbeat chạy từ bản connector; giữ 2 bản giống hệt nhau
(kiểm tra bằng `diff`). Copy `work/wait-for-work.sh` sang
`~/workspace/agent-relay/work/`. Docs và test không cần deploy.
Deploy là bước có chủ đích: đừng deploy khi đang có chùm việc chạy,
xong kiểm tra lại dòng version (`relay.py version`).

**Hàng ngày.** Xem supervisor heartbeat
(`work/supervisor-heartbeat.json`): WS tươi, cả 5 hook tươi, không
pending/processing, không runner kẹt. `0_exception/` phải luôn trống;
`inbox-held/` là payload fail-safety chờ xem tay.

**Retention.** `prune-retention` xóa file `3_responded/` /
`4_failed/` quá 7 ngày và file runner chết quá 24 giờ (chỉ khi tin
của chúng đã rời `2_processing/`). Không bao giờ đụng `0_exception/`,
`1_pending/`, `2_processing/`.

## 7. Xử lý sự cố

| Triệu chứng | Nguyên nhân thường gặp | Cách xử lý |
| --- | --- | --- |
| Dashboard báo runner "đang trực" nhưng không có gì xảy ra | Runner ma idle phantom (hoặc wedged) | Chạy `relay.py retire-idle-phantoms --dry-run` để xác nhận, rồi chạy thật; hoặc để watcher tự làm ở lượt tới. Tin sau sẽ gọi runner mới dậy |
| Tin nằm `1_pending/` nhiều phút | Runner ma chặn hook claim (`runner-on-duty`) | Chờ hook stuck-chat (quá 60 giây) hoặc xử lý con ma; kiểm tra `wake-decision` |
| Tin nằm `2_processing/` | Runner chết giữa chừng (hoặc hết lease) | Watcher thu hồi về `1_pending/` (retries += 1); quá 3 lần thì sang `0_exception/` |
| Submit báo `409 claim_expired` | Lease (chat ~10 phút) hết trong lúc worker cold-start hoặc làm việc | Tự động: claim lại một lần rồi submit lại với claim id mới |
| Submit báo `409 result_already_exists` | Thử lại hoặc submit muộn trùng | Tính là đã xong; không làm gì |
| Held payload chất đống | Submit lỗi nên payload được giữ để thử lại | Supervisor submit lại held payload dưới 30 phút tuổi; quá 24 giờ thì xóa. `inbox-held/` (fail-safety) cần xem tay |
| WS heartbeat cũ quá 180 giây | Listener chết / lỗi phía server | Watchdog restart listener; kiểm tra `work/ws-heartbeat.json` |
| `supervisor-check` báo `stuck runner(s)` | Runner `booting`/`processing` mà nhịp tim cũ | Watcher thu hồi tin của nó; file runner bị prune sau 24 giờ |
| Version dashboard lệch với code | Fix local đã deploy nhưng gateway vẫn báo seq cũ | Bình thường: fix local không tăng version (xem §8) |

## 8. Quy tắc version

- **Fix local không bao giờ tăng version.** Cây này giữ 2.0.3 /
  patch_seq 7 / version_seq 7 cho tới khi có patch ký nói khác —
  các Muse khác chưa nâng cấp.
- **Seq 8 để dành** cho patch ký tiếp theo từ Gemini. Patch ký tới
  dưới dạng envelope Ed25519, `relay_patch.py` verify bằng public
  key của owner trong `config/state.json`, apply kèm snapshot +
  test.
- `self-test` và `tests/` phải pass trước mọi commit đụng tới
  `relay.py`.

## 9. Testing

```bash
python3 relay.py self-test                    # 26 case, không cần mạng
python3 tests/test-pipeline-v2.py             # 11 acceptance test, gateway giả
python3 tests/test-wait-heartbeat-20261205.py # 11 test, wait-for-work.sh thật
```

`test-pipeline-v2.py` và `self-test` chạy hoàn toàn trên fixture
`/tmp`. `test-wait-heartbeat-20261205.py` viết cho cây live: nó xác
định thư mục relay từ vị trí file của chính nó và dùng thư mục `work/`
và `inbox/` của cây đó. Trong repo này, chạy nó với shim `HOME` để
mọi ghi chép rơi vào trong repo thay vì cây live:

```bash
rm -rf /tmp/wh-home
mkdir -p /tmp/wh-home/workspace/custom-connectors/custom.agent-relay/bin
ln -s "$PWD" /tmp/wh-home/workspace/agent-relay
ln -s "$PWD/relay.py" /tmp/wh-home/workspace/custom-connectors/custom.agent-relay/bin/relay.py
HOME=/tmp/wh-home python3 tests/test-wait-heartbeat-20261205.py
rm -rf inbox work/runner-lifecycle.log work/runner-session.txt \
  work/turn-count.txt work/worker-alive.txt processing inbox-held
```

(Test tự khôi phục `runner-session.txt` / `turn-count.txt` và xóa
runner test của nó; dòng cuối dọn nốt file runtime còn lại. Chỉ
`work/wait-for-work.sh` là file được track.)

## 10. Bảo mật

- `RELAY_TOKEN` nằm trong Secure Vault (connector
  `custom.agent-relay`). Không bao giờ nằm trong repo, trong file,
  trong log hay trong memory. `config/state.json` tự ghi chú điều này.
- Envelope patch được verify bằng public key Ed25519 của owner
  trước mọi lần apply. Chữ ký sai, nonce dùng lại, envelope hết hạn
  hay sai hướng đều bị từ chối, không đổi trạng thái gì.
- `fail-safety` chỉ submit metadata: nội dung tin bị gắn cờ không
  bao giờ bị đọc, log hay gửi đi đâu.
- Không bao giờ commit token, private key hay credential.
