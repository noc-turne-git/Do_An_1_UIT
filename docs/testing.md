# Test commands

Run Python commands from the repository root after installing dependencies as described in [README](../README.md). On Windows, use
`.venv\Scripts\python.exe` in place of `python`.

| Group | Command | Purpose |
| --- | --- | --- |
| Smoke | `python -m pytest -q -m smoke` | Fast API, access control, and contract checks. |
| Focused | `python -m pytest -q -m "not live and not postgres"` | Offline Backend and AI behavior. |
| Full regression | `python -m pytest -q` | All Python tests, including the configured local PostgreSQL suites. |

Run `python -m pytest -q -m "postgres and not live"` to check PostgreSQL separately.
Use fresh, empty local databases with `test` in their names. Migrations require pgvector.
CI uses four databases because the import tests create their own tables.
Each suite skips when its URL is unset.

| Variable | Suite |
| --- | --- |
| `TEST_DATABASE_URL` | Canonical migrations and workflow persistence |
| `INTERACTION_TEST_DATABASE_URL` | Chat interactions and planning checkpoints |
| `HOTEL_TEST_DATABASE_URL` | Hotel import |
| `IMPORT_TEST_DATABASE_URL` | Place import and price rollback |
| `SYNC_TEST_DATABASE_URL` | Copying Supabase places without losing local edits |

Run frontend checks from the repository root:

| Group | Command | Purpose |
| --- | --- | --- |
| Frontend tests | `npm --prefix frontend test` | Run the Vitest suite. |
| Frontend build | `npm --prefix frontend run build` | Check TypeScript and build the application. |

See [the documentation index](README.md) for setup and feature-specific checks.

Kiểm tra định tuyến đường bộ với `python -B -m pytest -q ai/tests/test_road_routing.py ai/tests/test_routing_matrix.py`.
Suite OSRM dùng HTTP double để kiểm tra ma trận có hướng, đổi đơn vị, chia khối, lỗi dịch vụ,
chặng không có đường đi và việc giữ provenance qua CP-SAT/Validator. Các fixture solver/interaction
offline truyền hoặc thay provider bằng Haversine một cách tường minh; ứng dụng không dùng provider này làm fallback.
`frontend/tests/trip-map.test.tsx` kiểm tra tab Map của lịch đã lưu dùng bản đồ tương tác chung,
giữ ngày trống/điểm thiếu tọa độ và không thay tuyến lỗi bằng đoạn thẳng.

Chính sách giờ ngày, khách sạn, bữa ăn, hoạt động tối và pace được kiểm tra bằng
`python -B -m pytest -q ai/tests/test_planning_quality.py ai/tests/test_planning_quality_contracts.py`.
Fixture ứng viên trong suite này là dữ liệu kiểm thử; ma trận có hướng được đóng băng từ OSRM.
`frontend/tests/planning-time-blocks.test.tsx` kiểm tra hiển thị nghỉ/thời gian tự do.

Benchmark trước/sau dùng `python -B scripts/benchmark_planning_quality.py --root "logs/planning engine/quality_20261220" --phase after --repeats 5`.
Chạy phase `before` trên phiên bản trước khi sửa; không ghi đè input hay kết quả đã lưu.
Thư mục chứa hash nguồn, input/output từng lần, model, solver log, Validator, metrics,
`comparison.json`, `comparison.csv` và `report.md`. Các ca đã chạy được giữ nguyên khi tiếp tục.
Chi tiết ràng buộc và objective ở [chính sách lập lịch](ai/PLANNING_SCHEDULING_POLICY.md).

## Baseline toàn bộ pipeline

`scripts/pipeline_baseline.py` chạy Agent B, Agent C, CP-SAT và Validator thật trên 8 chuyến cố định,
cùng 4 input ghi từ trace Đà Lạt. Script không gọi LLM; Agent C dùng chiến lược mặc định và
thời gian di chuyển tính theo Haversine. Kết quả dùng để so sánh trước/sau, không đại diện cho chat thật.

```powershell
python -B scripts/pipeline_baseline.py capture agent_results/<đợt>          # đọc catalog, đo pool, lưu PlanningInput
python -B scripts/pipeline_baseline.py solve agent_results/<đợt>            # lập lịch và đo kết quả
python -B scripts/pipeline_baseline.py solve agent_results/<đợt> --inputs agent_results/baseline_20261228/inputs   # chỉ so Engine
python -B scripts/pipeline_baseline.py compare agent_results/baseline_20261228 agent_results/<đợt>
```

Baseline trước cải thiện nằm ở `agent_results/baseline_20261228`. Giữ nguyên `--jobs` khi so thời gian Solver.

## Mock workflow

Fixture adapters ở `ai/workflows/planning/mock_workflow.py`; state dùng chung ở
`ai/workflows/planning/workflow_state.py`. Mock Engine/Validator trả dữ liệu mẫu,
không thực thi tối ưu/kiểm định nghiệp vụ. Fixture dùng Đà Lạt 14–16/11/2026,
p001/p002/p003 và VND; input ngoài fixture có thể trả lỗi có cấu trúc.
Các endpoint mock HTTP đã gỡ; mock được gọi bằng Python trong test.

Suite liên quan: `backend/tests/test_mock_workflow.py`,
`backend/tests/test_full_backend.py`, `backend/tests/test_business_parity.py`.
Các test dùng doubles để tạo tình huống thiếu dữ liệu, lỗi, infeasible và replan.
Không dùng kết quả mock làm bằng chứng provider thật hoặc CP-SAT đã chạy.

## Kiểm tra chat trên trình duyệt

1. Chạy dự án theo README, đăng nhập và gửi tin nhắn; ghi lại conversation_id và X-Trace-Run-ID.
2. Reload URL, kiểm tra lịch sử vẫn còn; tài khoản khác không đọc được chat đó.
3. Gửi lại cùng input_id và payload để kiểm tra receipt trả lại kết quả đã commit;
   cùng input_id nhưng payload khác phải bị từ chối.
4. Kiểm tra prepare-trip với input thiếu, input hợp lệ và retry; không tạo trip trùng.
5. Trả lời câu hỏi với đúng episode/question, thử answer cũ hoặc khác episode;
   kiểm tra các trường hợp chưa biết, linh hoạt, ủy quyền và trì hoãn.

Không mặc định mọi tin nhắn đều không tạo trip: planning turn có thể tạo trip/workflow,
còn hội thoại thông thường giữ trạng thái. Xem [CHAT.md](api/CHAT.md).
Live orchestrator smoke cần provider thật; test scripted không xác nhận chất lượng hiểu tiếng Việt.

## Đối chiếu tài khoản demo trên Supabase dev

Chạy `python backend/scripts/seed_demo_account.py` từ thư mục gốc khi cần tạo hoặc nâng cấp
`demo@example.com` trên database trong `backend/.env`. Cần có schema workspace và danh mục
Đà Lạt, Đà Nẵng và Nha Trang. Script tra tên theo `places.area_id` và dừng nếu thiếu hoặc trùng, giữ nguyên danh mục
và các chỉnh sửa của người dùng. Lần chạy sau không tự lưu lại địa điểm đã bỏ lưu.

Dùng SQL Editor để kiểm tra mục Saved. Sau lần tạo đầu tiên có Hồ Xuân Hương và Chợ Đà Lạt.

```sql
SELECT s.place_id, p.name, p.area_id, s.saved_at
FROM auth.users u
JOIN public.saved_places s ON s.user_id = u.id
JOIN public.places p ON p.place_id = s.place_id
WHERE u.email = 'demo@example.com'
ORDER BY s.saved_at DESC, s.place_id;
```

Nút Save to trip ghi vào `trips.workspace.ideas` của chuyến đã chọn. Địa điểm trong lịch
Đà Lạt lấy từ phiên bản lịch mới nhất. Bản lịch mẫu cũ được giữ trong lịch sử.
Hai lịch Đà Nẵng và Nha Trang lưu ở `trips.workspace.activities`, giữ ID cũ của Kyoto và Lisbon.
Sau khi seed, đối chiếu `GET /api/v1/trips/{trip_id}/workspace` với `places.place_id`.
Đà Lạt có 9 điểm trong 3 ngày, Đà Nẵng có 14 điểm trong 7 ngày và Nha Trang có 8 điểm trong 4 ngày.
Người cùng nhóm dùng chung project thấy dữ liệu đã seed. Với database riêng, cần chạy seed sau khi nạp catalog.
Chỉ dùng tài khoản này ở dev/test.

## Kiểm tra Google trên Supabase Auth

Migration Alembic không cấu hình nhà cung cấp OAuth. Kiểm tra `external.google` ở
`GET /auth/v1/settings` của project frontend với header `apikey` là publishable key.
Nếu giá trị là `false`, tạo OAuth client dạng Web trong Google Cloud, thêm origin
`http://localhost:5173` và URI chuyển hướng `https://<project-ref>.supabase.co/auth/v1/callback`.
Ở Supabase Auth, bật Google, nhập Client ID và Client Secret rồi thêm
`http://localhost:5173/auth/callback` vào Redirect URLs. Điều chỉnh origin theo môi trường.
Giữ Client Secret trong cấu hình provider. Xem [hướng dẫn Supabase](https://supabase.com/docs/guides/auth/social-sign-in/auth-google).

## Lịch trình mẫu trên dev/test

Dùng một project Supabase dành cho dev/test đã có schema hiện tại. Cấu hình `backend/.env` với `DATABASE_URL`, `SUPABASE_URL` và `SUPABASE_PUBLISHABLE_KEY`, rồi trỏ `.env.local` của frontend tới cùng project. Xem [hướng dẫn chạy ứng dụng](../README.md) và [thiết lập database](architecture/Database.md).

### Seed và mở chuyến đi

Từ thư mục gốc, sau khi kích hoạt Python environment của dự án:

```powershell
$env:SAMPLE_ITINERARY_PASSWORD = '<mật khẩu bạn chọn cho tài khoản test>'
# Lần đầu, nhập legacy service_role key của project dev/test trong shell backend.
$env:SUPABASE_SERVICE_ROLE_KEY = '<legacy service_role key>'
python -m backend.scripts.seed_sample_itinerary
```

Đăng nhập frontend với email `itinerary-test@example.com` và mật khẩu đã đặt trong `SAMPLE_ITINERARY_PASSWORD`. Các lần seed sau dùng lại mật khẩu này. Giữ service role key ở shell backend và bỏ biến khỏi shell sau khi seed nếu cần. [Supabase Auth Admin](https://supabase.com/docs/reference/python/auth-admin-createuser)

Mở URL mà script in ra, mặc định là `http://localhost:5173/trips/10000000-0000-4000-8000-000000000001`. Trang chi tiết dùng `GET /api/v1/trips/{trip_id}` và `GET /api/v1/trips/{trip_id}/itinerary`, gửi bearer token của tài khoản đang đăng nhập. Endpoint lịch trả phiên bản lưu mới nhất của chuyến đi và tên địa điểm từ bảng `places`. Dùng URL trực tiếp do script in ra để kiểm tra đúng chuyến đã seed.

Script dùng cùng repository với luồng lập lịch để ghi artifact và các bảng chi tiết. Bản ghi `workflow_requests` cung cấp liên kết khóa ngoại cho artifact. Khi chạy lại với cùng fixture, script trả lại cùng ID của lịch.

### Test tự động

Đặt `TEST_DATABASE_URL` tới một PostgreSQL local trống, dùng riêng cho test và có tên DB chứa `test`. Fixture pytest tạo schema và các user giả lập trong DB đó. Test dùng auth dependency override cho chủ chuyến đi và tài khoản khác.

```powershell
python -m pytest backend/tests/test_database.py -k seeded_itinerary -q
npm --prefix frontend test -- saved-itinerary.test.tsx
```

### Checklist trình duyệt

1. Seed hai lần và xác nhận cả hai lần trả cùng URL và ID artifact. Đăng nhập với tài khoản test và mở URL.
2. Đối chiếu [lịch](../shared/samples/itinerary.json) và [tên địa điểm](../shared/samples/itinerary_places.json). Có đúng ba ngày, lần lượt 6, 1 và 2 hoạt động. Ngày đầu bắt đầu với **Hồ Xuân Hương** lúc **08:00–08:50**. **Vườn hoa Thành phố Đà Lạt** hiển thị giờ đến **09:10** và giờ bắt đầu **09:15**.
3. Thu hẹp cửa sổ. Kiểm tra dòng tên dài và đoạn ghi chú xuống dòng, tên giữ dấu tiếng Việt và hoạt động có thời gian di chuyển `null` không hiện nhãn thời gian di chuyển.
4. Reload ngay trên URL chuyến đi. Trong Network, kiểm tra endpoint lịch trả `200` và giao diện vẫn có cùng ngày, giờ, tên và ghi chú. Có thể đăng nhập tài khoản khác để xác nhận endpoint lịch trả `404`.
