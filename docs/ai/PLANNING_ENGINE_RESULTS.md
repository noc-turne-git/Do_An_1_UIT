# Báo cáo triển khai và kiểm thử Planning Engine

> Đây là báo cáo lịch sử của implementation trước khi chuyển sang hai danh sách
> must_visit/optional_places và sửa phạt số điểm. Các con số, đường dẫn log và
> lệnh cũ được giữ để đối chiếu lịch sử. CLI/công thức hiện tại xem
> [PLANNING_ENGINE.md](PLANNING_ENGINE.md); các lần chạy mới có ba báo cáo Markdown tự sinh.

Kiểm thử trên Windows/PowerShell, Python 3.14, OR-Tools 9.15.6755,
nhánh `feat/planning-engine`. Không commit/push. Không chạy backend hoặc DB,
không gọi LLM/Maps/API giá trong chương trình lập lịch.

## Trạng thái trước và phạm vi thay đổi

Trước triển khai, `engine.py`, `objectives.py`, `constraints.py`, `solvers/cp_sat.py`
và `utils/travel_matrix.py` rỗng; `solvers/alns.py` cũng là file rỗng, được giữ nguyên.
`GoogleRecommendationAgent.find` là Agent B thật, dùng catalog/Google và LLM.
`ai/agents/budget/agent.py` rỗng; Agent C chỉ có contract và MockBudgetModule.
MockPlanningInputBuilder chỉ join fixture; MockPlanningEngine/MockValidator trả
fixture, không thực hiện tối ưu/kiểm định nghiệp vụ. Những adapter graph này
vẫn giữ nguyên. Engine mới mở rộng đúng module có sẵn, chưa tích hợp graph.

Contract B thật là `PlaceCandidate`: ID, tên, category/types, vị trí, opening_hours,
visit_duration, suitability, cluster_id và metadata hiển thị/provenance. C thật
là `CostedPlaceCandidate`: định danh, score_places, price_status/confidence,
estimated_total_cost có min/max/currency, admission_price_raw, score_budget;
`BudgetResult` là envelope places/missing_costs/budget_reason.

Mock giữ projection cần cho scheduling: ID/tên/category/types, tọa độ, ca mở cửa,
typical_minutes, score_places, cluster_id; status/confidence, min/max/currency và
score_budget nhập tay. Không nhân bản định danh B/C. Bỏ ảnh/Maps URL/rating,
recommendation/suitable_time_slots, mô tả provenance và admission_price_raw vì
model dùng khoảng giá đã chuẩn bị. Theo thiết kế mục 7.3, score_budget không vào
PlanningInput hoặc objective; không có công thức Budget Score tự tạo.

Hotel Mock riêng có ID/tên/tọa độ, score, nightly_cost/currency, check_in/out,
breakfast_included, cửa sổ/duration ăn sáng. Vẫn nằm chung trong
[mock_planing_engine.md](../../ai/planning/mock_planing_engine.md), đủ 30 ID.
Các giá trị đều giả lập, chi phí cho nhóm kiểm thử cố định và một phòng.

Các bổ sung shared contract tương thích dữ liệu cũ: PlanningHotel và cấu hình
hotel/transport/interest mapping trong PlanningInput; kind/meal_type cho Activity;
đầu mút/đoạn về cho ItineraryDay; selected hotel/nights cho Itinerary; native status
cho Diagnostics; num_workers mặc định 1 cho SolverConfig. Schema JSON được tái xuất.
Không đổi contract B/C.

## File và trách nhiệm

| File | Vai trò |
|---|---|
| ai/planning/mock_planing_engine.md | Nguồn 30 bản ghi và cấu hình travel duy nhất |
| ai/planning/mock_data.py | Loader bảng Markdown, chọn ID, kiểm input, adapter PlanningInput |
| ai/planning/utils/travel_matrix.py | Ma trận xác định, override có hướng, submatrix, giá từng cạnh |
| ai/planning/solvers/cp_sat.py | Biến visit/meal/start/next/hotel, circuit, thời gian, budget, hotel services |
| ai/planning/objectives.py | Utility chuẩn hóa, hệ số nguyên hữu tỷ chính xác và phá hòa thời gian sớm |
| ai/planning/extraction.py | Đọc cạnh/thời gian thật; không lập lịch thay solver |
| ai/planning/engine.py | Solver/callback/heartbeat/native logs, Protocol plan async |
| ai/planning/validator.py | Tính lại độc lập từ source input/output, không import solver/model |
| ai/planning/standalone.py | Hai phase, phân tích khách sạn, giữ draft khi final thất bại |
| ai/planning/reporting.py | lan_N, JSON snapshots, formatter và comparison |
| ai/planning/cli.py; scripts/test_planning_engine.py | Tương tác hoặc flags PowerShell |
| scripts/run_planning_scenarios.py | Chạy chín kịch bản theo thứ tự tăng độ phức tạp |
| ai/tests/test_planning_engine.py | Oracle nhỏ, ràng buộc, corruption tests, CLI và artifacts |
| shared/contracts.py; shared/schemas/planning_input.json; shared/schemas/itinerary.json | Bổ sung contract có default và wire schema |
| ai/pyproject.toml | Planning/test extra OR-Tools; đóng gói Markdown |
| .gitignore | Bỏ qua thư mục test tạm |
| docs/architecture/Architecture.md; docs/ai/PLANNING_CONTRACTS.md | Entry point và ranh giới implementation mới |

Giải thích biến/ràng buộc/bữa ăn/khách sạn/objective, cách cài/chạy/sửa mock/đọc
matrix/callback/log và các giới hạn nằm trong [hướng dẫn](PLANNING_ENGINE.md).

## Kết quả automated tests

74 test Planning Engine mới đã pass, bao gồm đủ 6 hoán vị ABC, chiều matrix,
ngày rỗng, nhiều ngày, đóng cửa/ca đặc biệt/nhiều ca, chờ, đủ transfer, max budget,
midpoint, budget scope/overrun, Optional, bữa lặp và bữa sáng khách sạn.
Có test đầu ra bị sửa sai ID/duration/cost/travel/score/met/waiting, không nhận
kết quả validation FAIL, giữ log input sai/INFEASIBLE/UNKNOWN/MODEL_INVALID.
UNKNOWN do time limit cực nhỏ và MODEL_INVALID do domain lỗi được tạo trong
test bằng **solver thật**, không giả trạng thái production.

Hồi quy offline AI + backend: **349 passed, 23 deselected, 18 subtests passed**
(69.70 giây ở lần kiểm tra cuối). Đã đọc lại và validate độc lập cả 12 output
phase có lời giải trong các log cuối, không chạy lại solver hay ghi đè log cũ.
23 ca live/PostgreSQL được loại theo marker; 13 warning có sẵn từ langsmith dùng
asyncio.iscoroutinefunction bị deprecated. Không khởi động server hay database.

```powershell
.\.venv\Scripts\python.exe -B -m pytest -c pytest.ini -q -m 'not postgres and not live' --tb=short -p no:cacheprovider --basetemp=.tmp-planning-complete-regression
```

## Chín lần chạy thật

Mọi lần trong bảng dùng mặc định 10 giây/phase, một CP-SAT worker, seed 42.
Các thư mục dưới đều trong `logs/planning engine/`; các log thử trước đó được giữ.

| Run | Input | Draft | Phase 2 | Kết quả | Log |
|---|---|---|---|---|---|
| 1 | A B C, 1 ngày Mandatory | OPTIMAL | SKIPPED | 23 phút, score 254, validator PASS | lan_12 |
| 2 | A C J, 1 ngày Mandatory | OPTIMAL | SKIPPED | J→A→C; 39 phút; không có B | lan_13 |
| 3 | A C J M O P, 3 ngày Mandatory | OPTIMAL | SKIPPED | Ngày 1 P; ngày 2 O; ngày 3 J→C→A→M; đủ 6 điểm | lan_14 |
| 4 | A C J M O P, 1 ngày Optional, 700000 | OPTIMAL | SKIPPED | J→C→A→M→O; bỏ P; max 407578 VND | lan_15 |
| 5 | A B C Q R S X, đủ 3 bữa | OPTIMAL | SKIPPED | Q sáng; S trưa/tối; 17 phút; max 282444 VND | lan_16 |
| 6 | A C J M Q R S T X H1 H2, 2 ngày, đủ bữa, 1 đêm, 3000000 | OPTIMAL | OPTIMAL | Tự chọn H1; đủ 6 bữa, 4 điểm Mandatory; validator PASS | lan_17 |
| 7 | A B C, bắt buộc trưa | INPUT_ERROR | SKIPPED | Thiếu quán trong input; không tự thêm | lan_18 |
| 8 | A B H1 H2, 2 ngày, 100000 | OPTIMAL | INFEASIBLE | Draft hợp lệ được giữ; phòng rẻ nhất 450000 > budget | lan_19 |
| 9 | ALL, 3 ngày Optional, đủ bữa, khách sạn, 5000000 | UNKNOWN | UNKNOWN | Chưa có lời giải trong 10 giây; không kết luận vô nghiệm | lan_20 |

Run 6 draft: chi phí 427780–607780, travel 73 phút, waiting 557 phút,
score_places 873, không có phòng. Final: 878686–1058686 VND, travel 75 phút,
waiting 541 phút, 29343 m, score_places 873 và hotel score 85. Phòng 450000,
food 270000–410000, visit 100000–140000, transport 58686 VND.
Phase 2 đạt OPTIMAL trong 8.926 giây. Các điểm C/A/M/J chuyển từ cùng ngày
ở draft sang C ngày 1 và A/M/J ngày 2; draft không bị cố định. Chỉ phân tích H1/H2.
Chi phí tăng do bổ sung phạm vi lưu trú, không phải bằng chứng tối ưu kém hơn.

Run 9 có 6100 biến/10283 ràng buộc sau khi loại cạnh chắc chắn bất khả thi,
138 node thời gian trên ba ngày. Không có model validation error. Time limit
10 giây chưa đủ để tìm feasible incumbent; phase 2 có 5429 branches, 101 conflicts
trong lần một worker này. Một lần phụ 8 workers/10 giây (`lan_21`) cho draft
FEASIBLE nhưng phase 2 vẫn UNKNOWN; native log cho thấy phase 2 hết giờ trong
presolve/probing. Đây là giới hạn hiệu năng quan sát được, không phải chứng minh
input ALL vô nghiệm. Có thể tăng --time-limit/--workers; kết quả vẫn phải qua
validator và FEASIBLE không được gọi là tối ưu toàn cục.

Lần phụ **30 giây/phase, 8 workers**, `lan_22`, đã có **FEASIBLE ở cả hai phase**
và validator PASS. Final chọn H3 cho 2 đêm, 14 điểm tham quan/cafe, đủ 9 bữa;
cost 1428226–1728226 VND, travel 272 phút, distance 109113 m, waiting 525 phút.
Phòng 700000, food 295000–435000, activities 215000–375000, transport 218226 VND;
place score 1857, hotel score 80. Phase 2 ghi 8 callback, wall 30.689 giây,
native objective 3308523519878119, bound 5122256362501431; chưa chứng minh tối ưu.
Các node final đều thuộc ALL đã nhập; chi phí tối đa thấp hơn budget 5000000.

```powershell
.\.venv\Scripts\python.exe scripts/test_planning_engine.py --places ALL --days 3 --mode optional --meals breakfast,lunch,dinner --hotel required --budget 5000000 --time-limit 30 --workers 8
```

## Kiểm chứng đầy đủ A B C

Nguồn: `lan_12/02_selected_mock_data.json`. Chỉ có ba bản ghi; H1–H4 và các mục
khác không được đưa vào candidate_places hoặc matrix. Matrix thật thêm hai node
virtual toán học; không thêm địa điểm thực tế.

| ID | Tên | Tọa độ mock | Giờ | Duration | Score | Cost min/max |
|---|---|---|---|---:|---:|---:|
| A | Bãi biển Mỹ Khê | 16.0544,108.2470 | 06:00–21:00 | 60 | 88 | 0/0 |
| B | Công viên Biển Đông | 16.0678,108.2455 | 06:00–21:00 | 45 | 74 | 0/0 |
| C | Bảo tàng Điêu khắc Chăm | 16.0600,108.2230 | 08:00–17:00 | 90 | 92 | 60000/80000 |

Thứ Hai 2026-12-14; ca ngày 08:00–21:00, không yêu cầu bữa hay khách sạn.
Matrix phút và mét:

| Phút FROM/TO | A | B | C |
|---|---:|---:|---:|
| A | 0 | 5 | 20 |
| B | 5 | 0 | 18 |
| C | 20 | 18 | 0 |

| Mét FROM/TO | A | B | C |
|---|---:|---:|---:|
| A | 0 | 1800 | 6500 |
| B | 1800 | 0 | 6000 |
| C | 6500 | 6000 | 0 |

Ba visit và ba start: `[A,1]`, `[B,1]`, `[C,1]`.
13 next: START→END/A/B/C; A→END/B/C; B→END/A/C; C→END/A/B.
Không có biến meal/hotel. Các self-loop dùng phủ định visit, cạnh END→START
cố định; 3 window, 6 waiting, return_time và biến objective phụ. Model có tổng
38 biến, 58 ràng buộc; danh sách thật và proto nằm trong phase folder.

Ràng buộc chính: mỗi visit=1; circuit liên thông, không subtour; start không
trước 480; A/B kết thúc ≤1260, C≤1020; precedence A→B cộng 60+5, B→C cộng
45+18, các chiều khác dùng đúng matrix. Không ràng buộc thời gian lên END→START.
Ngân sách không giới hạn nên không có hard monetary cap. Cost vẫn được tính.

Objective là utility theo hướng dẫn, không chỉ là 23 phút:

```text
S = 254/300 = 0.8466666666666667
T = 23/780 = 0.029487179487179487
C = midpoint(75600,95600)/132000 = 0.6484848484848484
P = (3/3)/5 = 0.2
U = S - 0.3*T - 0.2*C - 0.5*P = 0.6081235431235431
LCM = 17160000; M = 4318
native = (LCM*U)*M - sum(start) = 45060055567
best bound = 45060055567; OPTIMAL; wall = 0.022896 s
```

Hai callback thực sự trong `lan_12/phase_1_draft/solutions.jsonl`:

| # | Elapsed s | Tuyến | Travel | Waiting | Native objective | Best bound lúc callback |
|---|---:|---|---:|---:|---:|---:|
| 1 | 0.0177439 | C→B→A | 23 | 1 | 45060055492 | 46373591360 |
| 2 | 0.0206000 | A→B→C | 23 | 0 | 45060055567 | 46373591295 |

Đây là incumbent callbacks, không phải mọi nhánh/lịch trình solver đã xem xét.
Callback thứ hai cải thiện phá hòa giờ bắt đầu, utility chính bằng nhau.

| Bắt đầu | Kết thúc | Hoạt động |
|---|---|---|
| 08:00 | 09:00 | A |
| 09:00 | 09:05 | Di chuyển A→B |
| 09:05 | 09:50 | B |
| 09:50 | 10:08 | Di chuyển B→C |
| 10:08 | 11:38 | C |

Visit=195 phút, travel=23, waiting=0, distance=7800 m.
Cost tham quan=60000–80000; transport=15600; tổng=75600–95600 VND.
Selected edges: START→A, A→B, B→C, C→END; start[A]=480, start[B]=545,
start[C]=608. Kết quả cuối: VIRTUAL_START→A→B→C→VIRTUAL_END.

Ground truth tay, chỉ tính cạnh giữa ba điểm:

| Hoán vị | Phút | Mét | Cost min/max |
|---|---:|---:|---:|
| A B C | 23 | 7800 | 75600–95600 |
| A C B | 38 | 12500 | 85000–105000 |
| B A C | 25 | 8300 | 76600–96600 |
| B C A | 38 | 12500 | 85000–105000 |
| C A B | 25 | 8300 | 76600–96600 |
| C B A | 23 | 7800 | 75600–95600 |

Cả sáu đều đủ giờ. Score và count penalty không đổi; tuyến 23 phút cũng có
chi phí thấp nhất trong sáu hoán vị nên là tối ưu theo utility mặc định. Với
weights chỉ travel trong test oracle, CP-SAT cũng đạt đúng 23 phút. Phá hòa tổng
start chọn ABC (1633) thay CBA (1706 nếu không chờ), không làm đổi utility chính.

Validator độc lập PASS tất cả nhóm áp dụng, recompute khớp cost/score/met/travel/
waiting/utility. meal_window/hotel/budget/rest_time ghi N/A vì không yêu cầu;
không nhận PASS giả cho bữa ăn. Xem trực tiếp:

- `logs/planning engine/lan_12/phase_1_draft/validation.json`
- `logs/planning engine/lan_12/phase_1_draft/model_summary.json`
- `logs/planning engine/lan_12/phase_1_draft/model.pbtxt`
- `logs/planning engine/lan_12/phase_1_draft/solver.log`
- `logs/planning engine/lan_12/phase_1_draft/itinerary.txt`

Chạy lại bằng lệnh chính xác:

```powershell
.\.venv\Scripts\python.exe scripts/test_planning_engine.py --places 'A B C' --days 1
```

Log tạo lan_N mới; thời gian/callback có thể khác theo máy. Không ghi đè lan_12.
Các giới hạn mô hình (một timezone/ngày không qua nửa đêm, một khách sạn liên
tiếp, nhóm chi phí cố định, giới hạn int64 và khả năng UNKNOWN bài lớn) được
ghi đầy đủ trong [PLANNING_ENGINE.md](PLANNING_ENGINE.md).
