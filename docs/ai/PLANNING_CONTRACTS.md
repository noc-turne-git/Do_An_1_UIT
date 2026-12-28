# Models và Constraint Planner

Tài liệu này mô tả các hợp đồng đang dùng trong code. Luồng và trách nhiệm từng
thành phần nằm ở [Architecture](../architecture/Architecture.md); cấu trúc lưu
trữ nằm ở [Database](../architecture/Database.md).

## Hợp đồng dữ liệu

- [shared/contracts.py](../../shared/contracts.py) định nghĩa TripRequest,
  DestinationResult, TimeConstraints, PlanningInput, Itinerary và ValidationResult.
- [ai/agents/interfaces.py](../../ai/agents/interfaces.py) định nghĩa Protocol
  của các thành phần. Mỗi bước nhận và trả dữ liệu có kiểu.
- [planning_handoff.json](../../shared/schemas/planning_handoff.json) mô tả
  dữ liệu bàn giao. Chat dựng PlanningInput sau khi có dữ liệu định tuyến;
  Engine trả kết quả để Validator kiểm trước khi công bố.
- `TripRequest.visit_requirements` đặt ngày, buổi, giờ và thời lượng cho một điểm, hoặc số
  lượt ghé một loại điểm. `is_hard` phân biệt điều kiện bắt buộc với ưu tiên.
- `PlanningInput.baseline` mô tả lịch đã chấp nhận khi sửa lịch: hoạt động cũ, phần phải giữ,
  phần được thay và khách sạn. Lập lịch mới không có trường này.
- `must_do` là dữ liệu cũ. Mục chưa có trường tương ứng không chặn lập lịch, và kết quả nêu rõ mục
  chưa được áp dụng. Orchestrator không ghi thêm mục mới.
- Lỗi schema do Pydantic báo; lỗi ứng dụng dùng ApplicationError. Quy tắc hỏi lại
  và quyền chọn điểm đến nằm ở [Clarification policy](CLARIFICATION_POLICY.md).

## Constraint Planner

[DeterministicConstraintPlanner](../../ai/planning/constraint_planner.py) dựng
TimeConstraints từ TripRequest và PlannerDefaults tường minh. Planner không gọi
LLM hoặc dịch vụ ngoài và không tối ưu lịch trình.

`plan(request, defaults)` là hàm đồng bộ. Adapter async
`build(request, destination, defaults=...)` dùng cùng logic; destination không
tham gia tính khung giờ. ConstraintPlanningError cung cấp `code`, `issues`,
`pending_fields` và `as_dict()` cho caller xử lý.

Planner cần số ngày (`duration_days` hoặc khoảng ngày bắt đầu/kết thúc). Ngày cụ thể
là tùy chọn: khi chưa cung cấp, `TimeDay.date` và `ItineraryDay.date` giữ `null`,
lịch vẫn có Day 1, Day 2… và UI hiện “chưa cung cấp”. Không tạo ngày mẫu.
Giờ mở cửa khi chưa có ngày đi dùng các khung giờ tuần có thể phục vụ; Validator
ghi lưu ý cần kiểm tra lại lịch mở cửa/ngoại lệ sau khi chốt ngày. Biểu giá có điều
kiện ngày hiệu lực không được coi là đã thỏa mãn khi ngày còn trống.
Chính sách defaults, nguồn dữ liệu,
ưu tiên theo ngày và giờ đến/rời được áp dụng trước khi bàn giao cho Engine.
Những yêu cầu bắt buộc chưa rõ phải được xác nhận trước khi lập lịch.

Khung khả dụng cứng được tách khỏi giờ mong muốn mềm; pace, cửa sổ bữa,
giờ khách sạn, giờ khởi hành và các block nghỉ/tự do được mô tả tại
[PLANNING_SCHEDULING_POLICY.md](PLANNING_SCHEDULING_POLICY.md). Các trường mới
được truyền qua schema; không tự viết lại đầu ra Agent hoặc lịch đã lưu.

## Phạm vi ngân sách

`Budget.scope` quy định đơn vị số tiền theo nhóm/người và ngày/chuyến.
`includes`/`excludes` quy định nhóm chi phí; mặc định gồm ăn uống, lưu trú và
vé tham quan. Yêu cầu gồm đi lại được giữ để Orchestrator xin xác nhận phạm vi
hỗ trợ. `PlanningPlace.budget_category` giữ nhóm do Agent C phân loại;
`Itinerary.budget_cost_categories` ghi phạm vi dùng để tính tổng.
Các trường chi phí di chuyển cũ được giữ cho tương thích.

## Bằng chứng giá nguồn và chi phí của chuyến đi

`PlanningInput.price_snapshots` và `Itinerary.price_snapshots` là các map tùy chọn theo `place_id`. Mỗi snapshot giữ `source_status`, `evaluated_status`, VND, khoảng đã chuẩn hóa, chi phí một lượt cho nhóm hoặc một đêm cho nhóm, confidence, nguồn, điều kiện, party size, dữ kiện chọn giá, biểu giá nguồn đầy đủ và ID artifact Agent C khi có. `published_price.snapshot_as_of` ghi mốc của bộ dữ liệu. `catalog_price_updated_at` là thời điểm cập nhật bản ghi catalog.

Trạng thái nguồn gồm VERIFIED_PRICE, VERIFIED_FREE, DOCUMENTED_PRICE, ESTIMATED, ESTIMATED_FREE và UNKNOWN. Hai nhãn VERIFIED và UNVERIFIED của evaluation cũ vẫn đọc được. Một giá xác minh ở nguồn có thể cho ra chi phí dự toán của chuyến đi. Trạng thái chi phí vẫn dùng ESTIMATED cho giá dương, VERIFIED_FREE cho giá xác minh bằng 0, ESTIMATED_FREE cho dự toán bằng 0, và UNKNOWN với khoảng null. Ứng viên UNKNOWN vẫn có bằng chứng trong snapshot và bị loại khỏi tập ứng viên có thể xếp lịch. Chi phí khách sạn tính theo giá đêm cận trên nhân số đêm như trước, với khoảng gốc và phân phòng được lưu trong snapshot. API đọc từ artifact đã lưu. Lịch cũ có thể thiếu snapshot.

## Phạm vi vé dùng chung

`PlanningHandoff.shared_purchase_exclusions` giữ ID, vai trò bắt buộc, mã `shared_purchase_unsupported`, khóa sản phẩm nếu biết, liên kết nguồn và cảnh báo của Agent C. Ứng viên tùy chọn bị loại khỏi tập đủ điều kiện để Solver chọn được phương án khác. Ứng viên bắt buộc chặn trước Solver và tiếp tục nằm trong yêu cầu đến khi khách xác nhận thay đổi. Biểu giá độc lập có nguồn và điều kiện được xác nhận vẫn có thể áp dụng. Danh sách này còn ghi điểm phải đi tàu với mã `boat_transit_unsupported`.

Vé chung đã có giá nằm trong `PlanningInput.shared_passes`, gồm khóa sản phẩm, các điểm được dùng, giá cả nhóm và số ngày hiệu lực. CP-SAT, tìm kiếm tuyến và Validator tính tiền một lần cho mỗi kỳ hiệu lực. Lượt đến đầu tiên mang toàn bộ giá vé, các lượt sau có chi phí 0. Mọi lượt thuộc vé đều có `Activity.shared_pass_key`.

`PlanningInput.candidate_exclusions` ghi một mã lý do cho mỗi ứng viên bị loại. Tập mã nằm ở `ExclusionReason` trong
`shared/contracts.py`. Input cũ không có trường này.

## Ước tính di chuyển

`PlanningInput.routing_quality` cho biết độ tin cậy của ma trận theo số cặp điểm có hướng: `HIGH` khi mọi cặp lấy từ
mạng đường bộ, `MEDIUM` khi dưới một nửa là ước tính đường chim bay, `LOW` cho các trường hợp còn lại. Độ tin cậy này
không gồm tình trạng giao thông.

`Itinerary.routing_estimate` giữ phương tiện, tổng khoảng cách tính theo mét và provenance của ma trận. `summary.total_travel_minutes` là tổng trên cùng các chặng có dữ liệu. Đầu mở không có bằng chứng tuyến đường. Phương tiện công cộng dùng ước tính tọa độ và thời gian phụ trợ, với tuyến, trạm dừng, vùng phục vụ và lịch chạy chưa xác minh. Lịch cũ có thể thiếu trường ước tính này.
