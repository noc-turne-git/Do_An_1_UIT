# Planning Engine CP-SAT độc lập

Chạy tại gốc repository, không cần backend, database, LLM hay Maps. Giải bài
toán bằng cùng một CP-SAT Engine cho cả hai phase. CLI tự chuẩn bị input từ mock;
không gọi B/C hoặc graph. Backend cũng dùng Engine này nhưng ghép input theo
[luồng HTTP riêng](../architecture/Architecture.md).

Xem [Tối ưu ngân sách lập lịch](BUDGET_OPTIMIZATION.md) để biết luồng
profile chi tiêu, handoff và các pha tìm kiếm dùng cho Chat và structured API.

## Cài đặt và CLI PowerShell

```powershell
.\.venv\Scripts\python.exe -m pip install -e ./shared -e './ai[planning,test]'
.\.venv\Scripts\python.exe scripts/test_planning_engine.py
```

CLI hỏi hai danh sách `must_visit`, `optional_places`, số ngày và tùy chọn chuyến
đi. Có thể để trống một danh sách; hợp hai danh sách phải có ít nhất một ID.
Không phân biệt hoa/thường, nhận dấu cách hoặc dấu phẩy. ID sai, trùng trong một
danh sách hoặc trùng giữa hai danh sách bị từ chối. `ALL` chỉ dùng khi chủ động
chọn cả kho làm ứng viên đề xuất.

```powershell
.\.venv\Scripts\python.exe scripts/test_planning_engine.py --must-visit 'A B C' --optional-places 'D E F G' --days 1
.\.venv\Scripts\python.exe scripts/test_planning_engine.py --must-visit C --optional-places P --days 1 --budget 100000
.\.venv\Scripts\python.exe scripts/test_planning_engine.py --must-visit A --optional-places 'B S H1 H2' --days 2 --meals lunch --target-activities-per-day 1 --budget 1500000
```

`must_visit` chứa điểm tham quan/cafe phải ghé đúng một lần. Nhà hàng/khách sạn
là ứng viên dịch vụ, nhập trong `optional_places`; không mặc định ghé mọi quán
hoặc chọn mọi khách sạn. Nếu đưa chúng vào must_visit thì CLI báo lỗi, không âm
thầm bỏ yêu cầu bắt buộc. Điểm tham quan/cafe trong optional_places có thể được
chọn hoặc bỏ. Không có chế độ chọn một loại bắt buộc/đề xuất cho cả tập input.

Các tùy chọn chuyến đi: `--budget`, `--start-date`, `--day-start`, `--day-end`,
`--daily-windows '08:00-21:00,09:00-18:00'`, `--meals breakfast,lunch,dinner`,
`--nights`, `--target-activities-per-day`. Không cấu hình target thì không phạt
số điểm; target=0 là một mong muốn tường minh, không phải giá trị mặc định.

## Lưu trú và cấu hình kỹ thuật

Số đêm mặc định = số ngày−1. Chuyến có lưu trú tự chạy Phase 1 và Phase 2,
không cần cờ bật khách sạn. Phải nhập ứng viên khách sạn trong optional_places;
thiếu thì báo lỗi, không tự bổ sung. Một ngày mặc định 0 đêm nên không cần
Phase 2. Có thể khai `--nights 0` khi chủ động không yêu cầu phần lưu trú.

Phase 1 chưa có khách sạn; Phase 2 chọn đúng một ứng viên và tối ưu lại toàn
bộ lịch trình. Draft hợp lệ chỉ là hint mềm. Một khách sạn, liên tiếp N đêm từ
ngày 1, checkout ngày N+1; 1≤N<days. Nhận/trả phòng 15 phút mỗi lần;
nhận sau giờ cho phép, trả trước hạn; ngày đến chưa được ăn sáng miễn phí.
Chi phí N đêm chỉ tính một lần. Nhận phòng không bắt buộc đứng cuối ngày;
có thể tiếp tục hoạt động, ăn uống rồi quay về. Các đầu mút chưa xác định vẫn là virtual.

Điểm vào `ai.interface.plan_handoff` chạy CP-SAT một lần. Khi có N đêm đã xác
nhận, điểm đầu và cuối mặc định từ ngày nhận phòng đến hết ngày trả phòng
là khách sạn được chọn trong lần solve đó. Điểm chỉ định theo ngày được ưu
tiên, sau đó là địa điểm đến và rời chuyến cho ngày đầu và ngày cuối. Ngày
ngoài kỳ lưu trú dùng đầu mở ở mỗi phía còn trống. Giá trị 0 của đầu mở trong
ma trận phục vụ mô hình. Output để `null` cho thời gian di chuyển qua đầu mở
và thời điểm đến điểm cuối nếu chặng cuối đi qua đầu mở. Tổng di chuyển
chỉ cộng chặng có dữ liệu định tuyến.

Defaults kỹ thuật nằm riêng ở `ai/planning/configuration.py`: 10 giây/phase,
1 worker, seed 42, không retry. CLI tương tác không hỏi các thông số này.
Khi kiểm thử có thể truyền `--time-limit 30 --workers 8 --seed 42`. Weights
cũng có cấu hình riêng, mặc định (1.0, 0.3, 0.2, 0.5), chưa có logic suy trọng
số động. API nhận bản sao cấu hình, không sửa defaults dùng chung.

## Utility và chuẩn hóa

```text
U = 1.0*S - 0.3*T - 0.2*C - 0.5*(P + P_pace + P_time + P_fit) - 0.01*W_idle
S = 0.75*S_visit + 0.2*S_meal + 0.05*S_hotel
T = min(1, tổng phút di chuyển / tổng độ dài khung giờ ngày)
C = midpoint(tổng chi phí min, max trong phạm vi được chọn) / D_cost
P = tổng 5 nhóm tỷ lệ qua các ngày / (5 * số ngày)
```

Mẫu số score tách riêng theo số visit ứng viên, số meal slots và một khách sạn;
không dùng bữa ăn/khách sạn để làm bão hòa điểm visit.
Thời gian di chuyển gồm các chặng khách sạn thực sự được mô hình hóa; không
tuyên bố tối ưu mét. Mẫu số S/T cố định từ input của phase, không tính từ tập
solver chọn. Vẫn dùng cấu trúc ActivityCount sẵn có để kiểm giới hạn cứng.

Có ngân sách: `D_cost = budget.amount`, kể cả khi được phép overrun. Hard
budget vẫn dùng `cost_max <= floor(amount*(100+max_overrun_percent)/100)`.
C có thể lớn hơn 1 khi midpoint vượt amount nhưng vẫn trong trần được phép.
Không có ngân sách: tái sử dụng tham chiếu cố định từ toàn bộ ứng viên của phase,
gồm must_visit và optional_places: tổng max giá visit + số meal slots × max giá
nhà hàng + max giá khách sạn × số đêm + max giá cạnh × cận số cạnh
(số visit + meal slots + 2 dịch vụ phòng nếu có + số ngày). Chỉ cộng khoản trong
budget.includes trừ excludes. Mẫu số bằng 0 đóng góp 0. Không tạo giá mới hoặc
tính lại mẫu số theo lời giải. score_budget chỉ hiển thị, không vào objective.

Các nhóm P cơ bản giữ trung bình 5×days; các ưu tiên pace/thời điểm/độ phù hợp
và thời gian chờ không dùng cho nghỉ được tính riêng theo
[chính sách lập lịch](PLANNING_SCHEDULING_POLICY.md):

| Nhóm | Công thức mỗi ngày |
|---|---|
| Số điểm tham quan/cafe | Không có target: 0. Có target: min(1, abs(visit_count−target)/(max_count−min_count)) |
| Biên giờ mềm | min(1, phần vượt hai biên mềm/độ dài khung ngày) |
| Nghỉ mềm | min(1, phút thiếu được phân bổ/phút nghỉ mềm yêu cầu); không tự coi mọi thời gian chờ là nghỉ |
| Overrun | max(0,cost_max−amount)/(B−amount), lặp cùng tỷ lệ qua các ngày |
| Sở thích mềm | số sở thích chưa phục vụ/số sở thích mềm |

Mẫu số 0 hoặc nhóm không áp dụng đóng góp 0, không đổi mẫu số trung bình 5×days.
`target_activities_per_day` độc lập với must_visit; chỉ đếm tham quan/cafe.
Bữa ăn, nhận/trả phòng và di chuyển vẫn chiếm thời gian, không vào số điểm mong
muốn. Pace dùng các target/max/busy mềm theo từng ngày và không ép đủ target.
Các hệ số hữu tỷ được nhân LCM thành số nguyên chính xác; không còn phá hòa
bằng tổng start hoặc thưởng kết thúc muộn. Không có solver/heuristic thứ hai.

## Sửa lịch đã chấp nhận

Khi có `PlanningInput.baseline`, Engine tìm quanh lịch cũ trước, rồi giải mô hình đầy đủ với gợi ý
từ kết quả đó. Utility trừ thêm `P_change`: bỏ hoặc thêm một điểm tính 1, dời giờ tính 1/600 mỗi
phút, đổi khách sạn tính 2, mất một bữa đã có tính 10. Ngày có thiết lập mới chỉ tính 1/50 cho mỗi
điểm bị bỏ. Yêu cầu ghé dạng ưu tiên không đạt tính 3. Validator tính lại `P_change` từ lịch kết quả.

Phần giữ nguyên, phần thay và `visit_requirements` bắt buộc là ràng buộc cứng. Khi mô hình vô nghiệm,
`explain_conflict` tìm nhóm yêu cầu không thể cùng đáp ứng, trước hết trên mô hình bỏ di chuyển. Kết
quả nằm trong `diagnostics.unsatisfied_constraints` với tiền tố `edit_conflict`.

## Log được sinh tự động

```text
logs/planning engine/lan_N/
├── 01_Input.md
├── 02_Processing.md
├── 03_Result.md
└── raw/
```

Terminal chỉ có câu hỏi, tiến độ, trạng thái phase/validator và đường dẫn tuyệt
đối. Các lần chạy mới không ghi vào ai/logs/standalone/planning_engine; mọi log
lịch sử tại cả hai nơi được giữ nguyên. Tự tăng lan_N bằng mkdir độc quyền.

01_Input: yêu cầu hai danh sách, bảng đủ các ứng viên được nhập, các matrix
phút/mét/VND của từng phase, cấu hình solver/weights tách riêng. 02_Processing:
model summary, công thức và mẫu số thật, bảng callback thực tế theo thứ tự,
phân tích khách sạn rồi Phase 2; trạng thái/bound/thời gian và thay số Utility
của nghiệm tốt nhất. Callback không đại diện toàn bộ nhánh/phương án đã xét.
03_Result: lịch Draft/Final theo bảng từng ngày, điểm được chọn/bỏ, thời gian,
chi phí, ngân sách, so sánh hai phase và validator PASS/FAIL/N/A/SKIPPED; lỗi có
giá trị thực tế/điều kiện yêu cầu. Không có nghiệm thì không tạo lịch/số liệu giả.

raw giữ JSON/JSONL đầy đủ, pipeline.log, model.pbtxt, solver.log, snapshot,
validation, itinerary.txt, error và artifacts.json. Kiểm file tồn tại/đọc được/
có dữ liệu trước thông báo hoàn tất. solutions.jsonl được rỗng nếu không có
callback; không bịa lời giải để làm đầy file. Cấu trúc cấp trên được kiểm đúng
ba Markdown và raw. Batch runner ghi chỉ mục vào raw/scenario_results.json.

## Nguồn dữ liệu và giới hạn

[mock_planing_engine.md](../../ai/planning/mock_planing_engine.md) không thay đổi:
30 bản ghi, taxonomy B/C và Hotel Mock riêng; CLI đọc trực tiếp Markdown. Giá
hoạt động cho một nhóm cố định, phòng theo đêm. Matrix tạo từ tọa độ/cấu hình
mock, hỗ trợ override có hướng; chỉ ID đã nhập và node ảo vào solver.

Một timezone, hoạt động trong cùng ngày, một khách sạn liên tiếp, nghỉ tích lũy
giữa hoạt động. normalized=false không hỗ trợ; quá nhiều mẫu số có thể vượt
int64 và được báo lỗi. Bài lớn có thể FEASIBLE/UNKNOWN trong time limit.
UNKNOWN không phải vô nghiệm; Phase 2 INFEASIBLE vẫn giữ Draft, không tăng
budget hoặc bỏ must_visit. Không commit/push tự động.

Chỉ chạy kiểm tra liên quan khi sửa phần này:

```powershell
.\.venv\Scripts\python.exe -m pytest -c pytest.ini ai/tests/test_planning_engine.py -q
```


## Provider định tuyến

Ứng dụng dùng OSRM theo [Architecture](../architecture/Architecture.md), không
có fallback Haversine. Ma trận có hướng và provenance được giữ qua Solver,
Validator và bản đồ. Lỗi NoRoute/NoSegment dừng lập lịch và giữ dữ liệu đã lưu.

Chỉ fixture offline hoặc caller kiểm thử tường minh mới truyền
`HaversineRoutingMatrix`. Bảng dưới mô tả provider kiểm thử lịch sử này, không
phải cấu hình mặc định của ứng dụng:

| Phương tiện | km/h | Hệ số khoảng cách | Phút phụ trợ mỗi chặng |
| --- | ---: | ---: | ---: |
| walking | 4 | 1,2 | 0 |
| bicycle | 12 | 1,3 | 0 |
| motorbike | 30 | 1,3 | 0 |
| car | 25 | 1,4 | 0 |
| public_transport | 15 | 1,5 | 15 |

Provider offline nhân Haversine với hệ số và chia vận tốc giả định. Giới hạn
quãng đường của provenance (nếu có) tiếp tục được cả Engine và Validator kiểm.
Các phép so sánh chất lượng lập lịch mới đóng băng ma trận OSRM thực và không
gọi lại provider giữa hai phiên bản. Ngân sách mới tiếp tục loại phí di chuyển
theo TR-06.
