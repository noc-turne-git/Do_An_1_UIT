# Chạy Agent B với Qwen trên catalog local

Môi trường này giữ nguyên class Agent B, truy vấn catalog, luật lọc, chấm điểm và
LLM chat hiện tại. Qwen là embedding chính của `npm run dev:all`: launcher cập nhật
đúng năm biến database/embedding trong `backend/.env` sang profile local, đồng thời
giữ cấu hình remote cũ trong `backend/.env.embedding-remote.local`. Vector database
nguồn không bị thay đổi. Không sửa logic Agent B hoặc đầu ra LLM.

```powershell
npm run dev:all
```

Lệnh tự khởi động Docker Desktop trên Windows nếu cần, build image CPU/tải model
nếu thiếu, bật Ollama và PostgreSQL, kiểm tra catalog, warmup rồi mở backend 8001
và frontend 5173. Lần đầu chưa có catalog sẽ tạo clone và embedding nên có thể lâu.
Trên máy mới, cấu hình profile nguồn đầy đủ theo `backend/.env.embedding-remote.example`
trước khi tạo clone. Supabase Auth và LLM chat vẫn cần cấu hình hợp lệ; nếu LLM dùng
9Router thì bật 9Router riêng.

## Dữ liệu và phạm vi

Snapshot của `public.places` có 976 bản ghi: 14 khu vực và 9 bản ghi chưa gán khu
vực. Clone dùng schema canonical của repo trên PostgreSQL 17 + pgvector local.
Ban đầu chỉ sao chép catalog. Lượt chat demo tiếp theo đã liên kết đúng ID/profile
`demo@example.com` sau đăng nhập Supabase Auth thật; không sao chép mật khẩu,
token hoặc lịch sử chat cũ. Đây không phải bản sao toàn bộ Supabase.
[Báo cáo chat dùng đúng Qwen Docker](../../logs/live-demo-qwen-20261220/report.md).

Snapshot gốc giữ nguyên cả vector/model/hash/timestamp cũ trong
`logs/agent-b-qwen/source-catalog.json`. Khi tạo clone, bốn cột embedding được để
trống rồi sinh bằng Qwen; catalog nguồn chỉ được đọc trong transaction
`READ ONLY`. SHA-256 toàn bộ catalog nguồn được đối chiếu lại sau khi hoàn thành.
Trigger `updated_at` ở clone có thể chạy khi ghi vector mới; các trường document
phải khớp snapshot và `embedding_hash` phải khớp `place_text` hiện tại.

| Thành phần | Địa chỉ / cấu hình |
| --- | --- |
| Ollama CPU | `http://127.0.0.1:11434/v1` |
| Model | `qwen3-embedding:0.6b`, 1024 chiều |
| PostgreSQL thử nghiệm | `127.0.0.1:55437`, database `travel_agent_b_qwen_test` |
| Backend mặc định | `http://127.0.0.1:8001` |
| Frontend mặc định | `http://localhost:5173`, proxy `/api` tới backend 8001 |
| Giới hạn Ollama | 2 CPU, 2 GiB RAM, không thêm swap |
| Giới hạn PostgreSQL | 0,5 CPU, 512 MiB RAM, không thêm swap |

File cấu hình local được tạo riêng và nằm trong `.gitignore` qua mẫu `*.local`:

- `docker/agent-b-qwen/.env.local`: credentials PostgreSQL clone, sinh ngẫu nhiên.
- `backend/.env.agent-b-qwen.local`: URL clone và cấu hình embedding Qwen.
- `backend/.env.embedding-remote.local`: database và embedding remote tương ứng.

Launcher giữ nguyên các biến LLM/Auth và cấu hình khác trong `backend/.env`.
Khi chạy, cặp database/encoder được truyền rõ vào tiến trình backend con để tránh
môi trường shell cũ chọn nhầm. Không tự động fallback giữa hai encoder: vector
Qwen và Nemotron có cùng số chiều nhưng thuộc hai không gian khác nhau.

## Chuẩn bị hoặc tiếp tục tạo vector

Chạy từ thư mục gốc:

```powershell
.venv/Scripts/python.exe -X utf8 -B scripts/agent_b_qwen_local.py init
docker compose -f compose.ollama.yaml -f compose.agent-b-qwen.yaml --profile embedding --profile agent-b-qwen up -d --wait
.venv/Scripts/python.exe -X utf8 -B scripts/agent_b_qwen_local.py prepare
```

Nếu máy mới chưa có image/model, build và pull trước theo
[hướng dẫn Ollama](../reports/OLLAMA_EMBEDDING_EVALUATION.md). PostgreSQL image đã ghim digest.

`prepare` chỉ ghi vào đúng user/database/cổng local đã quy định, từ chối URL khác.
Một lock ngăn hai worker cùng sở hữu checkpoint. Batch mặc định 10, một request
đồng thời; timeout 180 giây chỉ áp dụng cho worker backfill, không sửa timeout
global của backend. Mỗi batch dùng client embedding hiện tại, kiểm tra đủ vector
1024 chiều và giá trị hữu hạn/khác không, rồi ghi kèm model/hash/time trong một
transaction với điều kiện `xmin` chưa đổi. Không dùng `--force` và không ghi đè
vector đã có. Khi resume, các hàng còn NULL mới được tạo tiếp; hàng đã có phải
thuộc đúng model và khớp document.

Nếu có lỗi, dừng và giữ trace; không tự sửa vector, cắt chiều, đổi instruction
hoặc thay output của LLM. Có thể chạy lại `prepare` sau khi xử lý nguyên nhân.
Không chạy một worker mới trong lúc worker cũ chưa kết thúc.

Tiến độ đọc từ file, không cần truy cập database nguồn:

```powershell
Get-Content logs/agent-b-qwen/state.json
Get-Content logs/agent-b-qwen/prepare.stdout.log -Tail 3
```

Trạng thái `ready` chỉ được ghi sau khi kiểm tra toàn bộ ID/document/vector,
metadata và hash nguồn trước/sau. Raw HTTP request/response được lưu **trước**
validation tại `logs/agent-b-qwen/embedding-http/`, không chứa API key. Giữ các
file này khi điều tra lỗi; không chỉ dựa vào dòng tiến độ hoặc stdout.

## Kiểm tra và chạy Agent B

```powershell
.venv/Scripts/python.exe -X utf8 -B scripts/agent_b_qwen_local.py verify
.venv/Scripts/python.exe -X utf8 -B scripts/test_agent_b_qwen_scenarios.py --output logs/agent-b-qwen/scenarios-01
```

Thư mục output scenario phải mới để không ghi đè bằng chứng. Bộ kịch bản gọi
nguyên `GoogleRecommendationAgent.find_initial` với `BudgetCatalog` thật, thêm
quan sát SQL để lưu statement/binds/rows rồi trả nguyên kết quả. Không mock
provider, điểm số, kết quả hoặc query LLM. Input có cấu trúc được tạo theo contract
hiện tại; đây không phải phép đánh giá khả năng hiểu chat hoặc LLM xác minh feature.

Phạm vi gồm 14 kịch bản thông thường (mỗi khu vực một lần), cafe Đà Lạt, điểm bắt
buộc/tránh Đà Lạt và lưu trú ở mọi khu vực có khách sạn. Kịch bản kiểm tra:

- Có semantic SQL với `query_embedding` và đúng `embedding_models` của Qwen.
- Không có cảnh báo `embedding_missing` hoặc `embedding_fallback`.
- Có ứng viên thật, ID duy nhất, đáp ứng ràng buộc ID bắt buộc/tránh của kịch bản.
- Kịch bản lưu trú có ứng viên khách sạn từ catalog.

Kết quả và trace nằm trong thư mục output của từng lần chạy. Bất kỳ kịch bản lỗi
nào đều giữ input, output gốc đã nhận và SQL liên quan; không chỉnh output để làm
test pass. Kết quả này kiểm tra tích hợp, chưa chứng minh chất lượng ranking.

Để chạy riêng backend Qwen ở cổng phụ, không qua launcher mặc định:

```powershell
.venv/Scripts/python.exe -X utf8 -B scripts/agent_b_qwen_local.py serve
```

Lệnh `serve` riêng mặc định mở cổng 8002. `npm run dev:all` truyền cổng 8001.
Cả hai đều từ chối phục vụ trước khi catalog `ready`, kiểm tra lại vector và warmup
Qwen trước khi mở API. Frontend của `dev:all` luôn dùng proxy tới 8001.

## Dừng và quay về cấu hình cũ

Dừng `dev:all` bằng Ctrl+C (dừng frontend/backend, giữ Docker và dữ liệu). Để
chạy bản phụ remote với database nguồn tương ứng:

```powershell
npm run dev:remote
```

`dev:all:remote` vẫn là alias. Lệnh dùng `backend/.env.embedding-remote.local`
nếu có; nếu chưa có thì dùng cấu hình remote trong `backend/.env`.
Map/Explore cũng đọc database đã chọn qua API backend, còn Supabase Auth giữ nguyên.
Model remote có thể là Qwen nếu vector trong Supabase được tạo bằng Qwen.
Lệnh không khởi động Docker/Ollama; endpoint embedding phải truy cập được từ máy
chạy backend. Khi chuyển sang local lần đầu, cấu hình database remote vẫn được
giữ riêng kể cả khi hai database dùng cùng model embedding.
Lệnh này không ghi đè cấu hình chính Qwen trong `.env`. Khả năng phục vụ remote
phụ thuộc endpoint/model/key của provider. Kiểm tra ngày 20/12/2026: cấu hình
Nemotron cũ và cả tên model canonical vẫn trả HTTP 400; profile đã được giữ lại
nhưng cần xử lý phía provider trước khi dùng làm dự phòng hoạt động.
Muốn dừng container local để giảm RAM:

```powershell
npm run dev:services:stop
```

Giữ volume để tiếp tục sau; không dùng `down -v` nếu còn cần catalog đã tạo.
Chạy lại `npm run dev:all` để về Qwen và bật lại container. Lịch sử chat mới nằm
trong database của profile đã sử dụng; không tự đồng bộ chat giữa hai database.
Không copy vector giữa hai encoder, không alias Qwen với Nemotron.

Để chuyển database đang phục vụ thật sau này, vẫn cần quy trình staging,
kiểm định retrieval, cutover đồng bộ và rollback vector + metadata + cấu hình
trong [báo cáo khảo sát](../reports/OLLAMA_EMBEDDING_EVALUATION.md).

Kết quả và bằng chứng của phiên chạy ngày 20/12/2026 nằm trong
[báo cáo riêng](../reports/AGENT_B_QWEN_LOCAL_20261220.md).
