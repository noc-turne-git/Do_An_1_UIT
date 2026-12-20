# Lịch sử thiết kế models và Constraint Planner

> Ghi chú triển khai cũ, có các quyết định đã được thay thế. Thiết kế hiện tại xem [Planning contracts](../ai/PLANNING_CONTRACTS.md).

> Planning Engine CP-SAT và validator độc lập đã được triển khai trong `ai/planning/`.
> Xem [PLANNING_ENGINE.md](../ai/PLANNING_ENGINE.md) cho đường chạy mới. Phần mô tả skeleton
> bên dưới áp dụng cho các adapter mock. Chat tiếp tục từ PlanningHandoff sang Engine và Validator.

> Cập nhật persistence: xem [README.md](../../README.md) và [supabase/README.md](../../backend/supabase/README.md). Nội dung dưới mô tả skeleton trước đồng bộ. Hiện ID là UUID, trip_id tách request_id; state không chứa questions/history/attempts/errors. LangGraph is the sole orchestrator, with optional WorkflowPersistence; see GRAPH_WORKFLOW.md.

Nguồn chính: `docs/architecture/Cấu trúc schema.md`, đối chiếu các quyết định tương thích trong `docs/architecture/Backend_ERD.md`. Mở rộng `shared/contracts.py` hiện có, dùng nguyên Protocol trong `ai/agents/interfaces.py`. Không có schema thay thế, agent thật, Planning Engine, Validator hay endpoint lập lịch trình.

## Chạy

`Budget.scope` quy định đơn vị số tiền theo nhóm/người và ngày/chuyến. `includes`/`excludes` quy định nhóm chi phí. Danh sách mặc định có `food`, `accommodation`, `attraction_tickets`. `local_transport` trong yêu cầu được giữ để Orchestrator xin xác nhận, rồi mới lập lịch nếu đã xác nhận phạm vi hỗ trợ. `PlanningPlace.budget_category` giữ nhóm do Agent C phân loại, kể cả cà phê được xếp như hoạt động nhưng chi phí thuộc ăn uống. `Itinerary.budget_cost_categories` lưu các nhóm dùng để tính tổng. Artifact cũ có thể thiếu trường này. `PlanningInput.travel_cost_per_km` và `TripBudget.transport_reserve_per_person` mặc định `null` và phục vụ tương thích lịch sử.

Từ thư mục `backend`:

```powershell
python -m pytest -q -rs
python -m ai.planning.generate_samples
```

Lệnh thứ hai tái tạo fixture minh họa, không gọi mạng. Cài môi trường mới theo README bằng `pip install -e ./shared -e ./ai -e './backend[test]'` trước khi chạy.

Kết quả chạy thực tế sau triển khai: **87 passed, 2 skipped, 1 warning**. Hai test PostgreSQL được skip vì chưa cấu hình DATABASE_URL/TEST_DATABASE_URL. Warning hiện hữu của Starlette TestClient về httpx; không có lỗi test. Chưa xác minh PostgreSQL server trong lần chạy này.

## Gọi từ LangGraph Orchestrator

```python
import json
from pathlib import Path
from shared.contracts import TripRequest, DestinationResult
from ai.planning.constraint_planner import (
    DeterministicConstraintPlanner, PlannerDefaults, ConstraintPlanningError,
)

request = TripRequest.model_validate_json(Path('shared/samples/trip_request.json').read_text(encoding='utf-8'))
defaults = PlannerDefaults.model_validate_json(Path('shared/samples/planner_defaults.json').read_text(encoding='utf-8'))
try:
    constraints = DeterministicConstraintPlanner().plan(request, defaults)
except ConstraintPlanningError as error:
    structured_error = error.as_dict()
```

Cũng có `await planner.build(request, destination, defaults=defaults.model_dump())`, đúng chữ ký Protocol hiện có. Destination không tham gia tính khung thời gian. `plan()` đồng bộ, thuần Python, tái lập và không sửa input.

`ConstraintPlanningError` kế thừa `ApplicationError`, có `code`, `issues`, `pending_fields`, `as_dict()`. Codes từng issue: `missing_required_field`, `unknown_required_value`, `missing_source`, `conflicting_constraints`. Người dùng đã khai chưa biết (`null`, source=user) không bị thêm lại vào pending_fields, trừ các trường never-default theo [CLARIFICATION_POLICY.md](../ai/CLARIFICATION_POLICY.md). Thiếu dữ liệu chạy vẫn báo `unknown_required_value` nếu không có default hợp lệ.

## Quy tắc đã triển khai

- Pydantic v2; extra=forbid; version mặc định 1.0, chỉ nhận major 1; enum đã được liệt kê giữ nguyên case. Các enum chưa có tập giá trị đầy đủ vẫn là `str` theo skeleton.
- Tiền và phút là integer nghiêm ngặt, không âm, không nhận bool/string/float làm tiền. Khoảng min ≤ max. Không nhận NaN/infinity. Không đổi null thành 0.
- Ngày ISO; khoảng ngày bao gồm hai đầu; duration_days nếu có phải khớp khoảng ngày. Arrival/departure phải có timezone và departure không trước arrival. Timezone kiểm bằng IANA; HH:MM được kiểm định dạng.
- Daily preference không trùng day hoặc vượt chuyến đi. TimeConstraints có ngày liên tiếp, bắt đầu day=1. Khung hoạt động start ≤ end; số hoạt động min ≤ target ≤ max; target luôn soft. Thời lượng ăn phải nằm được trong khung bữa ăn; min ≤ typical ≤ max cho visit duration.
- Nguồn inferred trong metadata cần confidence. Visit duration estimated cũng cần confidence. ESTIMATED price cần cost và confidence, cho phép min=0 khi max>0. UNKNOWN giữ cost=null. Khoảng min=max=0 yêu cầu VERIFIED_FREE.
- PlanningInput giữ hai ma trận vuông, đúng đơn vị, cùng mode và thứ tự ID. Ma trận chứa ứng viên, endpoint cố định và đầu mở mà mô hình sử dụng. Trong kỳ lưu trú, endpoint để trống tham chiếu khách sạn do CP-SAT chọn. Các ID đầu mở chỉ có hàng và cột 0. Itinerary để `null` cho thời gian di chuyển qua đầu mở. Must-visit phải thuộc danh sách ứng viên và không giao avoid. PlanningInput chỉ nhận giá có dữ liệu.
- DestinationResult kiểm sự nhất quán selected/selected_region, số ứng viên khi needs_user_choice, danh sách rỗng khi no_valid_candidate.
- Activity kiểm arrival ≤ start ≤ departure. ValidationResult kiểm severity; is_valid=true chỉ khi không có violations và đủ 14 rule names theo bảng 8.4. Đây là kiểm hợp đồng, không thực thi 14 quy tắc trên lịch trình.
- WorkflowRun giữ pending_questions/answers_history; WorkflowState giữ destination_episode.
  Canonical policy phân kind theo mục đích: trip_request tối đa 3; destination_info
  và destination_choice dùng chung 2 lượt của episode. needs_more_info dùng structured
  information_requests; no_valid_candidate dùng recovery/constraint proposal.
  Legacy đọc được không có nghĩa được nhận lựa chọn. Xem CLARIFICATION_POLICY.md.
- Planner cần start_date/end_date và tính số ngày bao gồm hai đầu. Daily override ưu tiên hơn preferences toàn chuyến; trường thiếu dùng cấu hình tường minh. return_by là cận trên, lấy sớm hơn activity_end; có thể dùng riêng khi activity_end chưa có.
- Source đọc từ `TripRequest.meta.field_sources`. Dữ liệu user là hard, inferred/default là soft; target luôn soft kể cả user. Có giá trị nhưng thiếu source thì báo lỗi, không tự đoán. Defaults do planner áp luôn soft, input không bị sửa và không thêm field ngoài TimeConstraints để lưu nguồn. Orchestrator có thể truy nguồn từ request + cấu hình đầu vào.
- Các trường preferences thiếu chỉ dùng default khi caller bật `allow_preference_defaults` (đã hết lượt hỏi/đã chấp thuận), hoặc người dùng đã khai chưa biết. Planner không tự tăng clarification_round hay gọi LLM hỏi lại. Ngày bắt đầu/kết thúc không có default trong PlannerDefaults. Bảng default production cho interests/pace/transport_modes là **planned** trong cấu hình clarification policy, không nằm trong PlannerDefaults fixture.
- Meal windows lấy từ cấu hình; không có bảng giờ ăn cố định hay suy luận từ interest=food, không tự tạo bữa bắt buộc hoặc chi phí ăn. Chính sách cấu hình hiện tại: optional meal lấy phần giao đủ duration với khung ngày; không đủ thì bỏ. Required meal giữ khả năng vượt biên soft; chỉ báo xung đột khi không đủ duration trong biên hard. Rest cứng vượt độ dài khung ngày cứng cũng báo xung đột. Không đánh giá khả thi tuyến đường/số địa điểm vì chưa có dữ liệu địa điểm ở bước này.
- start_location_id/end_location_id vẫn null sau planner; tên địa điểm không được giả làm ID. Builder tương lai resolve theo quy định tài liệu. additional_constraints và must_do dạng văn bản không được planner diễn giải bằng heuristic.

## Fixtures

JSON riêng cho cả 7 loại được yêu cầu, thêm `time_constraints.json` và `planner_defaults.json`. Cùng chuyến Đà Lạt 14–16/11/2026, 3 ngày, p001/p002/p003, VND, có weekly_schedule và special_hours. `generate.py` viết tay dữ liệu minh họa qua models, không triển khai Builder/Engine/Validator. PlanningInput fixture resolve endpoint bằng `hotel` và dùng ma trận mock 4×4. Tổng giá fixture: 190.000–310.000 VND. Mỗi ngày một hoạt động nên tổng di chuyển giữa các hoạt động bằng 0 theo mục 8.5; chặng đầu mock 10 phút vẫn được giữ riêng trên activity. ValidationResult là mock contract, không phải kết quả chạy Validator thật.

## Những điểm còn mâu thuẫn hoặc chưa rõ

1. Không có bảng pace → giờ/số hoạt động/rest, không có quy tắc chính thức sinh meal_windows, không có daily transport/meal override trong TripRequest. Vì vậy các số mặc định phải được caller truyền; fixture defaults chỉ là minh họa, không phải policy production. Chính sách giao khung bữa ăn nêu trên cần chốt khi bổ sung thiết kế.
2. Tài liệu chưa định nghĩa đường dẫn source cho phần tử array. Quy ước triển khai là `daily_preferences.0.activity_start` (index 0-based trong array), khác với day=1-based. Khi thiếu cả daily record, lỗi chỉ rõ day và đường dẫn `daily_preferences[day=N].field`; không tạo giả một phần tử request.
3. Mục 3 nói giá trị user là hard, nhưng ví dụ pace/transport có is_hard=false. Planner theo quy tắc văn bản và source; chưa có trường riêng để người dùng nói một sở thích user chỉ là soft. Cần bổ sung thiết kế nếu muốn phân biệt ý định đó.
4. Chưa có shape xác định cho admission_price_raw và relaxation_suggestions; giữ dict opaque như skeleton. Danh sách đầy đủ của pace/transport/category/scope/flexibility/constraint.type chưa có; không tự dựng enum đóng.
5. Destination policy đã chốt tại CLARIFICATION_POLICY.md: bốn intent, authority và provenance;
   ANY chỉ default rank 1 sau final resolve; UNKNOWN/UNSPECIFIED không default.
   Contracts/persistence triển khai ở Commit 2–3; parser, routing và Chat còn planned.
6. Ví dụ checked_rules dùng day_window nhưng bảng 8.4 dùng day_start_window. Model chọn bảng 8.4 khi kiểm đủ 14 rules. Không tự normalize tên.
7. Mục 7 có chi phí/chặng về; mục 8.5 bỏ chi phí di chuyển và chỉ cộng thời gian giữa hoạt động. Fixture theo 8.5, không giải quyết thay Engine/Validator. Trọng số mẫu normalized=true nhưng không tổng bằng 1; không ép tổng khi chưa rõ nghĩa normalized.
8. Giờ mở cửa qua nửa đêm chưa được hỗ trợ bởi Validator theo 8.5; models vẫn giữ dữ liệu nguồn, không tự sửa thành giờ khác. Không ép weekday duy nhất vì một ngày có thể có nhiều khoảng mở cửa.
9. Ví dụ JSONC có syntax lỗi, ma trận sai kích thước, tổng tiền không khớp, excludes=[null]. Fixtures sửa các lỗi đó theo cấu trúc interfaces hiện có. Mọi step contract có schema_version theo mục 10, kể cả ví dụ bỏ qua field.

Các điểm lưu trữ và mâu thuẫn khác vẫn được ghi trong `docs/architecture/Backend_ERD.md`.


## Bằng chứng giá nguồn và chi phí của chuyến đi

`PlanningInput.price_snapshots` và `Itinerary.price_snapshots` là các map tùy chọn theo `place_id`. Mỗi snapshot giữ `source_status`, `evaluated_status`, VND, khoảng đã chuẩn hóa, chi phí một lượt cho nhóm hoặc một đêm cho nhóm, confidence, nguồn, điều kiện, party size, dữ kiện chọn giá, biểu giá nguồn đầy đủ và ID artifact Agent C khi có. `published_price.snapshot_as_of` ghi mốc của bộ dữ liệu. `catalog_price_updated_at` là thời điểm cập nhật bản ghi catalog.

Trạng thái nguồn gồm VERIFIED_PRICE, VERIFIED_FREE, DOCUMENTED_PRICE, ESTIMATED, ESTIMATED_FREE và UNKNOWN. Hai nhãn VERIFIED và UNVERIFIED của evaluation cũ vẫn đọc được. Một giá xác minh ở nguồn có thể cho ra chi phí dự toán của chuyến đi. Trạng thái chi phí vẫn dùng ESTIMATED cho giá dương, VERIFIED_FREE cho giá xác minh bằng 0, ESTIMATED_FREE cho dự toán bằng 0, và UNKNOWN với khoảng null. Ứng viên UNKNOWN vẫn có bằng chứng trong snapshot và bị loại khỏi tập ứng viên có thể xếp lịch. Chi phí khách sạn tính theo giá đêm cận trên nhân số đêm như trước, với khoảng gốc và phân phòng được lưu trong snapshot. API đọc từ artifact đã lưu. Lịch cũ có thể thiếu snapshot.

## Phạm vi vé dùng chung

`PlanningHandoff.shared_purchase_exclusions` giữ ID, vai trò bắt buộc, mã `shared_purchase_unsupported`, khóa sản phẩm nếu biết, liên kết nguồn và cảnh báo của Agent C. Ứng viên tùy chọn bị loại khỏi tập đủ điều kiện để Solver chọn được phương án khác. Ứng viên bắt buộc chặn trước Solver và tiếp tục nằm trong yêu cầu đến khi khách xác nhận thay đổi. Biểu giá độc lập có nguồn và điều kiện được xác nhận vẫn có thể áp dụng. CP-SAT chưa có biến mua sản phẩm dùng chung.

## Ước tính di chuyển

`Itinerary.routing_estimate` giữ phương tiện, tổng khoảng cách tính theo mét và provenance của ma trận. `summary.total_travel_minutes` là tổng trên cùng các chặng có dữ liệu. Đầu mở không có bằng chứng tuyến đường. Phương tiện công cộng dùng ước tính tọa độ và thời gian phụ trợ, với tuyến, trạm dừng, vùng phục vụ và lịch chạy chưa xác minh. Lịch cũ có thể thiếu trường ước tính này.
