# Khảo sát Qwen3 Embedding 0.6B qua Ollama CPU

> Tài liệu lịch sử: số liệu và trạng thái áp dụng cho đợt ghi nhận, không xác nhận thiết kế hoặc môi trường hiện tại. Xem [mục lục tài liệu](../README.md).

Ngày khảo sát: 20/12/2026 (Asia/Bangkok).

Bước tiếp theo đã tạo catalog Qwen local riêng để chạy Agent B; xem
[Agent B Qwen local](../ai/AGENT_B_QWEN_LOCAL.md). Các số đo `run-01` dưới đây thuộc
benchmark độc lập ban đầu; database nguồn vẫn giữ nguyên ở cả hai giai đoạn.

## Phạm vi và điểm tích hợp

Repo chưa có Docker Compose khi bắt đầu khảo sát. `compose.ollama.yaml` thêm một
stack tùy chọn, chỉ chạy Ollama; backend và database hiện tại không được chuyển
sang Docker. Không sửa Agent B, frontend, schema, client embedding, cấu hình thật
hay vector hiện có. Không chạy `scripts/embed_places.py --force`.

Client `ai/agents/recommendation/embeddings.py` đã dùng OpenAI SDK với
`model`, `dimensions=1024`, `encoding_format="float"`, `input` là danh sách chuỗi.
Base URL `/v1` được SDK nối thành `POST /v1/embeddings`. Client kiểm tra đủ số vector,
index liên tục, 1024 chiều, giá trị hữu hạn và vector khác không. Benchmark gọi
nguyên client này; không cắt chiều, chuẩn hóa lại, thêm instruction hoặc sửa vector.

Các điểm sở hữu hiện tại được giữ nguyên:

- `ai/config.py:AISettings`: model, endpoint, key, số chiều, ngôn ngữ truy vấn.
- `scripts/embed_places.py:place_text`: JSON gồm name, types, primary_taxonomy,
  taxonomy_tags, address, description; vẫn là định dạng document để backfill.
- `ai/agents/recommendation/agent.py:_collect_catalog/_hotel_rows`: tạo embedding
  truy vấn, truy xuất catalog và xử lý lỗi theo logic hiện tại.
- `backend/app/repositories/place_catalog.py:embedding_status`: chỉ bật semantic
  khi khu vực có vector đúng model và không có vector khác model trong phạm vi.
  Nếu trộn model, đường hiện tại có thể quay về taxonomy/rating với
  `embedding_missing`; không dùng điều đó làm cơ chế chuyển đổi.
- `_compatible_models` chỉ công nhận hai alias của Nemotron hiện tại. Qwen phải
  giữ ID riêng `qwen3-embedding:0.6b`, tuyệt đối không thêm alias sang Nemotron.

**1024 chiều giống nhau không có nghĩa hai encoder cùng không gian vector.**
Đổi endpoint/model cho backend trước khi có corpus tương ứng sẽ không phải một
lần chuyển đổi semantic hoàn chỉnh.

## Cấu hình CPU và ngân sách bộ nhớ

Compose build image local `travel-web/ollama-cpu:0.13.0-r0` từ
`docker/ollama-cpu/Dockerfile`. Base Alpine 3.23 đã ghim digest
`469c9ea410b9215eaee7976ba6c0639039b444be8e5d638f7abbada189971eb2`
(Alpine 3.23.8); gói `ollama=0.13.0-r0` lấy từ repository distro với kiểm tra
chữ ký mặc định của `apk`. Đây là bản Ollama CPU do Alpine đóng gói, không phải
image upstream `ollama/ollama`; image không chứa CUDA/ROCm. Docker hiển thị image
74,9 MB. Gói này báo binary/API version
`0.0.0`; không suy version phần mềm từ chuỗi đó.
Benchmark ghi `apk list --installed ollama`, Alpine release, image ID và model
digest để nhận diện đúng runtime đã đo. Nếu nâng package phải benchmark lại.

Model vẫn là `qwen3-embedding:0.6b`, Q8_0, 639.150.858 byte trên đĩa, digest
`ac6da0dfba84a81fdbfbaf330198c33cd77c4cdfc53e8bc50eb581914a15621d`.
Không dùng kích thước file này để suy ra RAM thực tế.

| Thiết lập | Giá trị | Mục đích |
| --- | --- | --- |
| CPU quota | 2 CPU | Hạn chế tranh chấp với backend và hệ điều hành |
| RAM cgroup | 2 GiB | Giới hạn cứng riêng Ollama |
| RAM + swap cgroup | 2 GiB | Không cho container dùng swap thêm |
| Model đồng thời | 1 | Không giữ nhiều model trong RAM |
| Request song song | 1 | Hạn chế cấp phát và tranh chấp CPU |
| Hàng đợi | 4 | Tránh tích tụ vô hạn trên laptop |
| Context | 2048 | Đã xác nhận `/api/ps` và runner `KvSize:2048` |
| Keep alive | 2 phút | Tự giải phóng model khi không dùng |
| GPU | Không map device; CUDA/ROCm ẩn; Vulkan tắt | Chạy CPU, xác minh lại `size_vram=0` |
| Cổng host | `127.0.0.1:11434` | Chỉ phục vụ máy local |

Mức 2 GiB là giới hạn chạy thử, chưa phải tuyên bố đủ cho mọi độ dài document.
Batch 10 chỉ kiểm tra mười văn bản mẫu ngắn. Giới hạn context không thay thế kiểm
tra độ dài corpus trước migration; không tự cắt văn bản nguồn. Với dữ liệu dài,
cần báo lỗi và thống nhất cách xử lý trước khi tạo lại embedding.

Laptop thực tế: Intel Core i3-N305, 8 nhân/8 luồng; RAM nhìn thấy 8.247.566.336
byte (khoảng 7,68 GiB); Docker Desktop/WSL2 được cấp 3.936.587.776 byte (3,67 GiB).
Lúc kiểm tra chỉ còn khoảng 824 MiB RAM vật lý trống. Có các container TrafficLens
đang chạy; đây là nguồn nhiễu và áp lực RAM của lần đo.

## Chạy lại benchmark, không đụng database

Chạy từ thư mục gốc repo, dùng Python môi trường đã cài dependencies của project.
Lần đầu cần Internet để tải image/model; inference sau đó dùng local.

```powershell
docker compose -f compose.ollama.yaml --profile embedding config --quiet
docker compose -f compose.ollama.yaml --profile embedding build ollama
docker compose -f compose.ollama.yaml --profile embedding up -d --wait
docker compose -f compose.ollama.yaml --profile embedding exec -T ollama ollama pull qwen3-embedding:0.6b
.venv/Scripts/python.exe -X utf8 -B scripts/benchmark_ollama_embeddings.py --output logs/ollama-qwen3-20261220/run-01
```

Output phải là thư mục mới để không ghi đè bằng chứng của lần trước. Nếu lần đo
lỗi, `benchmark.json` giữ trạng thái `failed`, lỗi và các phép đo đã hoàn tất.
`logs/` nằm trong `.gitignore`: cần lưu trữ riêng nếu chia sẻ số liệu cho nhóm.

Script không nạp `backend/.env`, không khởi tạo Database/engine, không SELECT,
INSERT, UPDATE hoặc DELETE. Dữ liệu là hai dòng đầu từ mỗi CSV Hà Nội, Đà Nẵng,
Hội An, Đà Lạt, TP.HCM; ID và văn bản giữ theo nguồn. Chuyển kiểu CSV qua
`validate_row` hiện tại rồi gọi `place_text`, giống cách document được biểu diễn
trong backfill, không tự dựng văn bản benchmark ngắn hơn.

Quy trình:

1. Kiểm tra container không được cấp GPU; ghi quota, giới hạn RAM, image/model
   digest, phiên bản Ollama, Python, các container chạy cùng.
2. Unload model và kiểm tra `/api/ps` trống; lấy RAM nền. Đây là cold load của
   runner, **không** bao gồm tải model từ Internet và không bảo đảm OS page cache lạnh.
3. Một request cold cho địa điểm đầu tiên.
4. Ba vòng, mỗi vòng gọi tuần tự đủ 10 địa điểm: 30 request warm đơn.
5. Ba request warm batch 10: đo tổng thời gian request và thời gian khấu hao mỗi
   địa điểm. Khấu hao không phải latency của một request đơn.
6. Lưu nguyên HTTP request/response trước validation, gồm cả các response retry
   của SDK nếu có. Khi validation lỗi, dừng; không sửa vector trả về.
7. Lấy cgroup v2 `memory.current`, `memory.peak`, `memory.stat`, `memory.events`,
   swap và CPU usage; kiểm tra model resident có `size_vram=0` và trạng thái OOM.

Latency đo end-to-end từ Python trên Windows qua port Docker, bao gồm SDK,
serialization, network local, queue và retry hiện có. Không phải thời gian kernel
inference. p50/p95 dùng nearest-rank; p95 của chỉ ba batch là max, không đại diện
đuôi phân phối production. HTTP response chứa `usage` để đối chiếu độ dài token.

Bộ nhớ có nhiều ý nghĩa khác nhau:

- `memory.current`: toàn bộ RAM tính vào cgroup, gồm page cache.
- `memory.peak`: đỉnh cgroup từ lúc container được tạo; có thể gồm cả quá trình
  pull model, không mặc định là đỉnh riêng inference.
- `working_set_bytes = memory.current - inactive_file`: xấp xỉ working set như
  Docker thường hiển thị, không phải RSS riêng tiến trình model.
- `memory.stat.anon`: anonymous memory; không bao gồm toàn bộ model mmap/file.
- Sampler chạy mỗi 0,5 giây sau khi hoàn thành một lệnh đọc Docker, có overhead;
  đỉnh sampled có thể bỏ sót spike. `memory.peak` là kiểm tra bổ sung của kernel.

RAM container không phải tổng RAM Windows + WSL + backend + frontend. Chỉ kết
luận phù hợp laptop 8 GB khi cả tải tổng thể và độ dài corpus đã được kiểm tra.

## Kết quả thực đo

**Trạng thái: PASS, đã chạy model thật qua client hiện tại.**
Lần đo `run-01` từ 01:17:39 đến 01:21:08 ngày 20/12/2026 (Asia/Bangkok), gồm cả
preflight/unload trước các phép đo. Chỉ container Ollama chạy trong Docker lúc đo.
Host trước benchmark còn 638,8 MiB RAM vật lý trống; một snapshot giữa lần đo là
694,4 MiB. Những giá trị này không phải đỉnh RAM tổng hệ thống.

| Phép đo | Số request | Trung bình | p50 | p95 | Min–max |
| --- | --- | --- | --- | --- | --- |
| Cold single | 1 | 20,688 s | 20,688 s | 20,688 s | 20,688–20,688 s |
| Warm single, 10 địa điểm × 3 vòng | 30 | 2,835 s | 2,612 s | 3,953 s | 1,979–5,117 s |
| Warm batch 10 × 3 vòng | 3 | 23,783 s/batch | 23,990 s | 24,153 s | 23,207–24,153 s |

Warm single đạt khoảng 0,353 địa điểm/giây; batch 10 đạt 0,420 địa điểm/giây.
Batch khấu hao khoảng 2,378 s/địa điểm, không phải latency phản hồi 2,378 s cho
cả batch. p95 batch chỉ có 3 mẫu nên bằng max; cần tập đo lớn hơn cho SLA.

| RAM và trạng thái | Giá trị |
| --- | --- |
| Cgroup khi model đã unload, trước đo | 25,77 MiB |
| Đỉnh working set lấy mẫu | 1.164.701.696 byte = 1,085 GiB |
| Đỉnh cgroup do kernel ghi nhận | 1.173.123.072 byte = 1,093 GiB |
| Cgroup cuối benchmark, model còn resident | 1.162.100.736 byte = 1,082 GiB |
| Swap của container cuối benchmark | 0 byte |
| `memory.events`: max / oom / oom_kill | 0 / 0 / 0 |
| Container `OOMKilled` | false |
| GPU | `size_vram=0`, không cấp device; log offload 0/29 layer |
| Runner | CPU alderlake, NumThreads:2, Parallel:1, KvSize:2048 |

Số đo gọi đơn từng địa điểm (3 vòng; max cũng là p95 nearest-rank của 3 mẫu):

| Địa điểm | Ký tự đầu vào | Trung bình | p50 | Max |
| --- | --- | --- | --- | --- |
| Phố đi bộ Trịnh Công Sơn | 279 | 2,574 s | 2,381 s | 3,070 s |
| Chùa Kim Liên | 288 | 2,966 s | 3,106 s | 3,320 s |
| Bán đảo Sơn Trà | 286 | 2,153 s | 2,173 s | 2,307 s |
| Bãi biển Non Nước | 260 | 2,985 s | 2,599 s | 3,833 s |
| Làng nghề đèn lồng Hội An | 315 | 2,552 s | 2,328 s | 3,005 s |
| Bảo tàng Nghề truyền thống Hội An | 302 | 3,645 s | 3,213 s | 5,117 s |
| An Cafe Đà Lạt | 284 | 3,043 s | 3,052 s | 3,775 s |
| Cà phê Tùng | 299 | 2,602 s | 2,635 s | 2,637 s |
| Hội quán Hà Chương | 313 | 3,134 s | 2,838 s | 3,953 s |
| Bánh mì Hòa Mã | 293 | 2,699 s | 2,618 s | 2,897 s |

| Yêu cầu kiểm tra | Kết quả |
| --- | --- |
| Compose CPU, 2 CPU / 2 GiB, localhost | `docker compose config` hợp lệ |
| Chuẩn bị 10 địa điểm | Đủ 10 ID duy nhất; văn bản 260–315 ký tự |
| Tái sử dụng client hiện tại | Script import và gọi nguyên `embedding_client` / `embed_texts` |
| Đầu ra 1024 chiều từ Ollama thật | **61/61 vector hợp lệ**, 34/34 HTTP 200; đủ index, hữu hạn, khác không |
| RAM inference / latency đơn / batch | Đã đo; xem bảng trên |
| CPU thực tế, VRAM bằng 0 | Đã xác minh log runner, cgroup và `/api/ps` |
| Test recommendation/catalog hiện có | **40 passed, 1 deselected**; 13 cảnh báo deprecation từ dependency |
| Vector DB, cấu hình backend, logic Agent B | Không thay đổi; không truy cập DB |

Lệnh kiểm chứng offline đã chạy:

```powershell
.venv/Scripts/python.exe -X utf8 -B -m pytest -q ai/tests/test_place_recommendation.py backend/tests/test_place_catalog.py -m 'not live and not postgres'
```

Raw evidence của lần đo thành công:
`logs/ollama-qwen3-20261220/run-01/benchmark.json`, `request-001.json` đến
`request-034.json`, `response-001.json` đến `response-034.json`, `ollama.log`.
Đã kiểm tra độc lập đủ 34 request gốc có model đúng, dimensions=1024,
encoding_format=float và tổng cộng 61 vector 1024 chiều. L2 norm đo được khoảng
0,999999491–1,000000330; script chỉ đo norm, không chuẩn hóa hoặc sửa vector.
Image digest thực đo:
`travel-web/ollama-cpu@sha256:1c9e235d9afe770b1ebaa6427b899e91309e4b7707ee67c4b5313a466394cb8a`.

Trước khi sửa, image upstream `ollama/ollama:0.40.24` tải layer khoảng 3,3 GB rồi
vướng bước extract/pull. Log Docker có lỗi cleanup snapshot sau khi hủy pull;
kiểm tra tiếp gặp `Wsl/Service/0x8007274c` và log kernel
`UtilAcceptVsock: Waiting for abnormally long accept`. Đã dừng pull, stop Docker,
`wsl --shutdown`, start Docker lại khi không có container ứng dụng chạy; sau đó
build image CPU nhỏ từ Alpine và chạy thành công. Không đủ bằng chứng quy lỗi
gốc cho RAM: trước lúc WSL mất phản hồi, WSL còn khoảng 3,1 GiB available và không
thấy OOM. Không sửa `.wslconfig`, không tăng ngân sách RAM, không reset/prune
Docker, không xóa image/volume của project khác.

Log ban đầu ở `logs/ollama-qwen3-20261220/preparation-blocked/` được giữ nguyên như
lịch sử thất bại, không dùng `preflight.json` cũ làm trạng thái cuối. Log build
CPU và pull model nằm cạnh thư mục `run-01`.

Đã nhận diện Helpdesk là container `helpdesk-db` và volume `app_helpdesk_pgdata`.
Container đã dừng nên xóa không giải phóng thêm RAM; chưa cần dùng quyền xóa mà
người dùng đã cho phép. Các container TrafficLens có chạy ở đầu khảo sát; trước
khi thử khởi động lại Docker, không còn container chạy. Không xóa tài nguyên của
Helpdesk hoặc TrafficLens trong khảo sát này.

**Kết luận:** chạy được trên CPU của laptop 8 GB với quota 2 CPU, cgroup 2 GiB;
đỉnh đo được 1,093 GiB và không OOM cho tập văn bản ngắn này. RAM tổng máy vẫn
chật, chưa benchmark đồng thời frontend/backend và workload chat đầy đủ. Khuyến
nghị giữ một worker/model, context 2048; bắt đầu backfill bằng batch 1. Batch 10
có throughput nhỉnh hơn nhưng khoảng 24 giây/request, gần timeout embedding
mặc định 30 giây; chưa nên dùng batch lớn hơn. Khởi động rồi warmup model trước
khi nhận request; keep-alive 2 phút tiết kiệm RAM nhưng request sau khi model
unload sẽ chịu cold load trở lại. Dừng stack khi không dùng để trả RAM.

Chưa đề xuất đổi cấu hình backend đang phục vụ: cần đánh giá chất lượng retrieval
và staging đủ corpus trước khi cutover. Kết quả này chỉ xác nhận tương thích và
tài nguyên trên 10 mẫu, không chứng minh ranking tốt hơn encoder hiện tại.

## Cấu hình ứng dụng sau khi đủ điều kiện chuyển đổi

Đây là cấu hình đề xuất, **chưa áp dụng** vào `backend/.env` hoặc default code:

```dotenv
PLACE_EMBEDDING_MODEL=qwen3-embedding:0.6b
PLACE_EMBEDDING_BASE_URL=http://127.0.0.1:11434/v1
PLACE_EMBEDDING_API_KEY=ollama
PLACE_EMBEDDING_DIMENSIONS=1024
```

Key `ollama` chỉ là giá trị SDK/client hiện tại yêu cầu; Ollama local bỏ qua key.
Nếu backend sau này nằm trong cùng Compose network, URL là
`http://ollama:11434/v1`, không phải localhost của container backend. Không sửa
LLM chat/model của Agent B. Timeout benchmark 180 giây phục vụ đo cold load, không
tự tăng timeout global backend; so sánh latency với timeout chat/plan hiện tại
trước cutover. Dùng healthcheck và warmup trước nhận traffic nếu cold load quá lâu.

Qwen hỗ trợ query instruction, nhưng thử nghiệm này dùng nguyên văn query/doc
contract hiện tại. Không thêm prefix bằng code và không thay query LLM tạo ra.
Muốn đánh giá instruction phải là thử nghiệm riêng được duyệt; embedding version
phải ghi cả recipe và model digest.

## Đề xuất tạo lại embedding và rollback an toàn

Chưa triển khai hoặc chạy các bước ghi dữ liệu dưới đây. Ưu tiên staging rồi đổi
toàn bộ corpus trong một đợt bảo trì để giữ nguyên kiến trúc và logic Agent B.

1. **Chốt version và snapshot.** Ghim image digest, model digest/Q8_0, số chiều,
   `place_text` recipe, ngôn ngữ query, corpus snapshot và hash đầu vào. Sao lưu
   đầy đủ `place_id`, vector cũ, `embedding_model`, `embedding_hash`, `embedded_at`,
   dấu phiên bản nguồn; lưu cấu hình provider cũ ở nơi bảo mật. Bao gồm cả khách
   sạn và mọi khu vực đang phục vụ. Giữ nguyên NULL và precision vector trong
   backup, không round qua CSV. Thử restore trên database clone trước cutover.
2. **Tạo staging riêng.** Bảng hoặc file artifact theo migration ID chứa
   `place_id`, input hash, recipe version, model digest, vector(1024), timestamp
   và trạng thái. Đọc nguồn theo snapshot; worker gọi client hiện tại, batch nhỏ
   (bắt đầu 1, thử 4/10 theo số đo), một worker; commit staging từng batch và
   checkpoint để resume. Không dùng worker backfill hiện tại trực tiếp lên
   `public.places` vì script đó ghi cột vector đang hoạt động. Mỗi lần ghi staging
   phải kiểm tra input hash còn khớp; gặp lỗi dừng batch, giữ response gốc.
3. **Kiểm định trước chuyển.** Đủ ID duy nhất và coverage toàn bộ phạm vi; vector
   1024 hữu hạn, khác không; đúng model/hash/recipe. So sánh ranking trên tập truy
   vấn tiếng Việt có nhãn về địa điểm, quán ăn, cafe và khách sạn. Đo Recall@k /
   nDCG@k hoặc tỷ lệ top-k đúng dựa trên nhãn, kiểm tra lọc area/taxonomy/giá/giờ
   vẫn giữ nguyên. Benchmark 10 document chỉ chứng minh khả năng chạy và chi phí,
   chưa chứng minh chất lượng semantic. Thử cả văn bản dài nhất và tải Agent B.
4. **Cutover có bảo trì.** Drain request chat/workflow và dừng mọi worker ghi
   catalog. Đối chiếu lại input hash/count với staging trong transaction; có
   thay đổi thì hủy, tạo lại staging phần thay đổi. Cập nhật atomically cả vector
   và metadata từ staging vào các cột đang dùng, không để trạng thái trộn encoder
   được phục vụ. Lưu manifest các ID đã cập nhật. Xử lý HNSW hiện tại theo kích
   thước thực tế (index phải cập nhật đúng vector; REINDEX/ANALYZE nếu cần).
   Chỉ sau commit mới đổi đồng bộ cấu hình embedding trên mọi backend instance,
   restart, warmup, smoke test semantic và mở traffic. Nếu thao tác lỗi trước
   commit, rollback transaction. Không đổi cấu hình trước khi corpus tương ứng
   đã sẵn sàng.
5. **Rollback sau commit.** Drain/dừng ghi lần nữa; xác minh manifest và input
   version. Nếu catalog không đổi, restore đầy đủ vector + model/hash/time cũ
   trong một transaction; giữ nguyên dữ liệu catalog khác. Nếu catalog đã đổi,
   không phục hồi vector cũ không khớp nội dung: phải đối soát hoặc tạo lại bằng
   provider cũ trên nội dung mới trong staging, rồi kiểm định trước khi mở lại.
   Sau commit restore, trả cấu hình cũ đồng bộ, restart/warmup và smoke test.
   Giữ backup/staging tới hết thời gian theo dõi đã thống nhất. Việc chỉ đổi
   endpoint về provider cũ khi DB đang chứa vector Qwen không phải rollback hợp lệ.

Không cần thêm cột đọc mới hoặc thay đổi query/ranking Agent B theo phương án này.
Nếu sau này yêu cầu chuyển đổi không downtime, cần thiết kế versioned corpus và
chọn corpus atomically; đó là thay đổi kiến trúc riêng, nằm ngoài khảo sát này.

## Dừng thử nghiệm

```powershell
docker compose -f compose.ollama.yaml --profile embedding stop
```

Lệnh trên giải phóng RAM, giữ model trên volume để lần sau không tải lại. Không
xóa volume của database hoặc Docker project khác. Không dùng `docker system prune`.

Sau lần đo thành công đã dừng riêng stack benchmark, container exit code 0;
image và model volume được giữ lại. Windows có thể chưa thấy RAM trống tăng ngay
vì WSL vẫn giữ bộ nhớ/cache. Muốn dừng cả WSL cần bảo đảm không có workload Docker
khác đang dùng; không mặc định tắt Docker mỗi lần dừng Ollama.

Để khởi động lại với model đã có:

```powershell
docker compose -f compose.ollama.yaml --profile embedding up -d --wait
```

Healthcheck chỉ kiểm tra server/list model, chưa warmup runner. Lần embedding đầu
sau khi start hoặc sau khi model hết keep-alive vẫn có thể mất khoảng 21 giây.

## Tài liệu đối chiếu

- [Ollama Docker CPU](https://docs.ollama.com/docker)
- [OpenAI-compatible API](https://docs.ollama.com/api/openai-compatibility)
- [Qwen3 Embedding 0.6B trên Ollama](https://ollama.com/library/qwen3-embedding:0.6b)
- [Model card Qwen 0.6B, 1024 chiều](https://huggingface.co/Qwen/Qwen3-Embedding-0.6B)
- [Ollama concurrency và keep alive](https://docs.ollama.com/faq)
- [Gói Ollama của Alpine 3.23](https://pkgs.alpinelinux.org/packages?branch=v3.23&name=ollama)
