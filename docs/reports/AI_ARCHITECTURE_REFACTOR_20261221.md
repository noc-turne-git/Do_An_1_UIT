# Audit và refactor kiến trúc AI Travelio

Ngày 21/12/2026. Căn cứ source của nhánh hiện tại và [Thiết kế 12 Business Tools](../tools/Travelio_Thiet_ke_12_Business_Tools%20%281%29.pdf), gồm cả phần Memory System và Implementation Roadmap. Phạm vi là refactor các nghiệp vụ đã có và ranh giới của các module liên quan.

## 1. Hiện trạng trước refactor

```mermaid
flowchart TD
    Chat[Chat API / chat_context] --> Interface[ai.interface.run_turn]
    Interface --> Context[TurnContext]
    Context --> O[LLM Orchestrator]
    O --> R[business_tools + ChatToolPolicy]
    R --> H[AgentHarness / ToolExecutor]
    H --> P[PlanTripTool / PlanTripService]
    H --> D[PlaceDetailsTool]
    P --> C[Destination consultation]
    C --> A[Agent A]
    P --> G[LangGraph]
    HTTP[API /run và /solve] --> P
    G --> A
    G --> B[Agent B]
    G --> BC[Agent C]
    G --> PE[Handoff / Routing / CP-SAT / Validator]
    D --> Catalog[Catalog reader / resolver]
    Catalog --> DB[(PostgreSQL)]
    G --> Persistence[WorkflowPersistence]
    Persistence --> DB
    P --> Router[Response Router / Composer]
    D --> Router
    Router --> Chat
```

### Luồng chạy thực tế

1. `backend/app/api/chat.py:send_message` kiểm tra principal, revision, identity câu hỏi, khóa lượt, khôi phục snapshot và đọc lịch sử. Luồng chat thông thường đi qua `ai/interface.py:run_turn`. API có cấu trúc cũng dùng `PlanTripService` và LangGraph.
2. `TurnContext` chiếu các trường có thể chỉnh sửa, yêu cầu chuyến đi, ngày, lịch sử, các câu hỏi và tham chiếu địa điểm đã phát. `llm_orchestrator.orchestrate` xác định tool được cung cấp trong lượt và đưa context vào `AgentHarness`. Câu trả lời có binding chính xác có thể đi vào cùng harness qua `initial_tool_call`.
3. `AgentHarness` nhận quyết định có cấu trúc từ LLM, giới hạn số bước, số lần gọi, token và retry. `ToolExecutor` tra registry, đối chiếu quyền gọi, validate input, chạy handler với timeout và validate/serialize output trước khi tạo `ToolResult`.
4. `PlanTripTool.execute` gọi `PlanTripService.update`, xác minh binding/patch, giữ giao dịch và gọi `LangGraphOrchestrator.run_turn`. Graph quản lý câu hỏi, trạng thái, artifact, invalidation và rerun các stage. Tool chiếu kết quả từ workflow; `COMPLETED` yêu cầu itinerary feasible và Validator accept.
5. `recommend_destination` được đăng ký bằng `PlanTripTool.recommend`. Phần xác minh tham số, catalog và trạng thái tư vấn nằm chung file `plan_trip.py`. `CatalogDestinationAgent.select` chấp nhận ranking được Orchestrator cung cấp và đối chiếu khu vực thực tế. Agent A tự xếp hạng ở những luồng cần xử lý riêng.
6. `get_place_details` xử lý selector theo PK, tên hoặc reference, hỗ trợ single/batch và sử dụng `PlaceReader`, `IdentityResolver` do backend cung cấp. Handler đọc catalog; router dựng receipt và nội dung hiển thị, Composer diễn đạt câu hỏi cụ thể dựa trên dữ kiện đã đọc.
7. `ChatToolPolicy` điều phối một lời gọi mỗi bước, giữ giới hạn writer và retry. `ResponseRouter` chọn câu hỏi, lỗi, phản hồi trực tiếp hay Composer theo trạng thái. Backend ghi receipt, tin nhắn, snapshot và commit giao dịch.

### Audit các thành phần chuyên biệt

| Thành phần | Implementation và khả năng dùng chung |
| --- | --- |
| Agent A | `CatalogDestinationAgent.available_areas/select`, `AreaRanking`, `catalog.py`. Có thể kiểm tra khu vực theo catalog, nhận ranking có sẵn hoặc thực hiện ranking. Quy tắc authority và múi giờ dùng chung giữa tư vấn và lập lịch. |
| Agent B | `GoogleRecommendationAgent.find/find_initial` phụ thuộc TripRequest, destination, timezone và time constraints. `_find`/`_collect_catalog` dùng taxonomy, embedding và repository. `embeddings.py`, `scoring.py`, bộ lọc/validation và phần chọn ứng viên có thể sử dụng theo hợp đồng tìm kiếm độc lập. `selection.py` còn chứa quota theo ngày, cần chọn logic phù hợp với nghiệp vụ cụ thể. |
| Agent C | `BudgetAgent.evaluate` kết hợp đọc giá, điều kiện đoàn, phân phòng, phân tích sở thích/phân bổ ngân sách, định giá và scoring. `prices.py:normalize_price/resolve_published_price`, `hotel_prices.py:room_occupancies`, `price_validation.py` có thể dùng trong nghiệp vụ tính giá riêng. |
| Planning | `DeterministicConstraintPlanner`, `PlanningHandoff`, `build_planning_input`, `OSRMRoutingMatrix`/`HaversineRoutingMatrix`, `CPSATPlanningEngine` và `ItineraryValidator` đã có các contract rõ ràng. Matrix provider có thể được gọi độc lập bằng điểm thực và phương tiện. |
| Backend | `workflow_factory.py` lắp provider, `WorkflowPersistence` quản lý giao dịch và checkpoint. `PlaceCatalog`, `BudgetCatalog`, `CatalogPlaceReader`, `PlaceIdentityResolver` và workspace/profile/saved-place repository hoặc service cung cấp dữ liệu theo nghiệp vụ. |

### Vấn đề tổ chức được xác định

- `business_tools.py` gộp khai báo schema, registry và policy chat. Các trách nhiệm này có lý do thay đổi khác nhau.
- `plan_trip.py` gộp handler lập lịch, handler tư vấn điểm đến, projection và service mà API có cấu trúc cùng gọi. Điều này làm các caller của service phụ thuộc vào module tool chat.
- `orchestration/` chứa cả graph, state/checkpoint, policy câu hỏi, adapter handoff, quản lý giá và quota tìm kiếm. Các module tương tác được Agent B và backend import từ chính package chat.
- Handler đọc địa điểm đã có interface truy cập dữ liệu độc lập. Đặt handler theo nghiệp vụ giúp cả registry và backend định vị nơi thay đổi dễ hơn.
- `AgentHarness`, `ToolExecutor`, `ToolResult`, phần scoring/price normalization và solver đã là thành phần dùng chung; không cần thêm executor hay sao chép logic A/B/C.

## 2. Kiến trúc sau refactor

```mermaid
flowchart TD
    Chat[Chat API] --> O[ai/orchestration\nContext / LLM Orchestrator]
    O --> Policy[ChatToolPolicy]
    O --> Registry[ai/tools/registry.py]
    Registry --> Runtime[AgentHarness / ToolExecutor]
    Policy --> Runtime
    Runtime --> Trip[tools/itinerary\nplan_trip + read_result]
    Runtime --> Rec[tools/destination\nrecommend_destination]
    Runtime --> Details[tools/places\nget_place_details]
    Trip --> Service[workflows/planning/service.py]
    API[Structured /run and /solve] --> Service
    Service --> Graph[workflows/planning\nLangGraph + state + interactions]
    Service --> Consult[workflows/destination\nconsultation]
    Rec --> Consult
    Consult --> A[Agent A]
    Graph --> A
    Graph --> B[Agent B]
    Graph --> C[Agent C]
    Graph --> Engine[ai/planning\nConstraints / Handoff adapter / Routing / Solver / Validator]
    Graph --> Persist[WorkflowPersistence]
    Details --> Ports[PlaceReader / IdentityResolver]
    Ports --> Catalog[Backend catalog]
    Persist --> DB[(PostgreSQL)]
    Catalog --> DB
    Trip --> Result[Typed result / turn binding]
    Rec --> Result
    Details --> Result
    Result --> Router[Response Router / Composer]
    Router --> Chat
```

### Ranh giới thực thi

| Package | Trách nhiệm sau refactor |
| --- | --- |
| `ai/orchestration/` | Ngữ cảnh chat, chọn tool, giới hạn/policy, render phản hồi và Composer. |
| `ai/tools/` | Registry nghiệp vụ và handler theo domain. Khai báo schema-only của các tool dự kiến có vị trí riêng. |
| `ai/workflows/planning/` | `PlanTripService`, LangGraph, versioned state, interaction, candidate pool, quota, handoff và projection itinerary. API có cấu trúc và handler chat cùng gọi service. |
| `ai/workflows/destination/`, `ai/workflows/clarification/` | Tư vấn trước khi lập lịch, quy tắc câu hỏi và binding dùng chung. `request_updates.py`, `date_normalization.py`, `turns.py` giữ cập nhật request và identity. |
| `ai/agents/` | Agent A/B/C, chức năng chuyên biệt, interface, adapter và runtime thực thi agent/tool chung. `destination/resolution.py` và `timezone.py` là chức năng xác minh được dùng bởi Agent A và workflow. |
| `ai/planning/` | Time constraints, adapter PlanningInput, routing, thuật toán tối ưu và validator. |
| `ai/schemas/` | `ToolResult` runtime, hợp đồng tool lập lịch/tư vấn/đọc địa điểm và hợp đồng tương tác được dùng bởi nhiều tầng. |

### Cây thư mục thực tế của phần được tổ chức lại

Các package agent và planning hiện hữu vẫn có đầy đủ module chuyên biệt như trước. Cây dưới đây mở rộng các package có thay đổi ownership.

```text
ai/
├── interface.py
├── orchestration/
│   ├── composer.py
│   ├── context.py
│   ├── llm_orchestrator.py
│   ├── orchestrator_contracts.py
│   ├── place_response.py
│   ├── response_router.py
│   └── tool_policy.py
├── tools/
│   ├── registry.py
│   ├── budget/
│   │   └── contracts.py
│   ├── destination/
│   │   └── recommend_destination.py
│   ├── itinerary/
│   │   ├── plan_trip.py
│   │   └── result.py
│   └── places/
│       ├── get_place_details.py
│       └── search_contracts.py
├── workflows/
│   ├── clarification/
│   │   ├── clarification_answers.py
│   │   ├── clarification_policy.py
│   │   └── clarification_questions.py
│   ├── destination/
│   │   ├── consultation.py
│   │   └── response.py
│   ├── planning/
│   │   ├── budget_interactions.py
│   │   ├── candidate_pool.py
│   │   ├── dependency_invalidation.py
│   │   ├── graph_workflow.py
│   │   ├── interaction_policy.py
│   │   ├── interaction_runtime.py
│   │   ├── mock_workflow.py
│   │   ├── planning_handoff.py
│   │   ├── planning_response.py
│   │   ├── progress.py
│   │   ├── score_aggregation.py
│   │   ├── search_progress.py
│   │   ├── search_quota.py
│   │   ├── search_targets.py
│   │   ├── service.py
│   │   ├── trip_request_defaults.py
│   │   └── workflow_state.py
│   ├── date_normalization.py
│   ├── request_updates.py
│   └── turns.py
├── agents/
│   ├── destination/  (agent.py, catalog.py, output.py, prompts.py, resolution.py, timezone.py)
│   ├── recommendation/
│   ├── budget/
│   ├── adapters/
│   ├── llm/          (bổ sung legacy.py)
│   ├── runtime/
│   ├── skills/
│   └── tools/        (hạ tầng ToolSpec/ToolDefinition/ToolRegistry/ToolExecutor)
├── planning/
├── prompts/
└── schemas/
    ├── interaction_contracts.py
    ├── place_contracts.py
    ├── runtime.py
    └── trip_tools.py
```

Các package mới có `__init__.py` và được đưa vào khai báo package discovery trong `ai/pyproject.toml`. Routing, travel information, memory và các tool CRUD sẽ có package/module khi có implementation thực tế. Thư mục `tools/` ở gốc repo vẫn dành cho script phát triển.

## 3. Business tool và thành phần tái sử dụng

Tài liệu PDF có 12 tool. Nhánh hiện tại bổ sung `recommend_destination`, tổng cộng 13 tên nghiệp vụ được xem xét trong bảng.

| Tool | Trạng thái sau refactor | Thành phần tái sử dụng |
| --- | --- | --- |
| `plan_trip` | Handler đã chạy | `PlanTripTool` → `PlanTripService` → LangGraph, A/B/C, Constraint Planner, Handoff, matrix, Solver và Validator. |
| `modify_itinerary` | Có action `itinerary_modification` trong `plan_trip` | `PlanTripService`, `request_updates`, `dependency_invalidation`, workflow hiện tại và Validator. Tên tool riêng sẽ được bổ sung khi thực hiện nghiệp vụ này. |
| `manage_itinerary` | Đề xuất, backend có chức năng nền | `WorkspaceRepository`, API workflow và chat save; quyền truy cập, revision và accepted artifact. |
| `search_places` | `ToolSpec` schema-only | `tools/places/search_contracts.py`; `PlaceCatalog.fetch_candidates_by_taxonomy/fetch_references`, giới hạn, embedding, lọc và scoring của B khi triển khai. `find()` hiện cần dữ liệu lập lịch đầy đủ. |
| `get_place_details` | Handler đã chạy, single/batch | `PlaceDetailsTool`, `PlaceReader`, `IdentityResolver`, `CatalogPlaceReader`, repository và `place_contracts.py`. |
| `compare_places` | Đề xuất | Catalog reader, `agents/recommendation/scoring.py`, `agents/budget/prices.py` và `hotel_prices.py`. |
| `estimate_place_cost` | `ToolSpec` schema-only | `tools/budget/contracts.py`; `BudgetCatalog`, price normalization, published tariffs, hotel occupancy và validation của C khi triển khai. |
| `analyze_itinerary` | Đề xuất | Accepted artifact, `BudgetEvaluation`, cost snapshots, score và Validator. |
| `estimate_route` | Đề xuất | `RoutingMatrixProvider`, OSRM/Haversine và tọa độ catalog đã xác thực. |
| `get_travel_information` | Đề xuất | Resolve khu vực/múi giờ của A, catalog và provider weather/web dự kiến trong PDF. |
| `manage_favorite_places` | Đề xuất, backend có chức năng nền | API saved places, repository/user identity, catalog. |
| `manage_travel_preferences` | Đề xuất, backend có dữ liệu nền | Profile preferences, service quản lý patch và retrieval khi triển khai. |
| `recommend_destination` | Handler đã chạy | Hàm độc lập `tools/destination/recommend_destination.py` nhận catalog Agent A, gọi `workflows/destination/consultation.py` và chiếu kết quả. Binding `PlanTripTool.recommend` giữ trạng thái đã xác thực cho router. |

Các tool nghiệp vụ hiện tại vẫn giữ đúng số handler và điều kiện xuất hiện trong registry. `search_places` và `estimate_place_cost` chỉ có khai báo, nên executor và LLM vẫn nhận cùng tập công cụ có thể chạy như trước.

## 4. Cơ chế tool, trạng thái và trace

- `ai/agents/tools/__init__.py` tiếp tục sở hữu generic registry/executor. `ai/schemas/runtime.py:ToolResult` là envelope dùng chung với `call_id`, `tool_name`, output hoặc error, duration và thông tin validation. Kết quả bên trong giữ kiểu riêng (`PlanTripResult`, `PlaceLookupResult`) để biểu đạt đúng dữ kiện và trạng thái nghiệp vụ.
- `ai/tools/registry.py` chỉ lắp schema, handler, mô tả, timeout và side-effect metadata. Thứ tự công bố và handler đủ điều kiện đã được kiểm tra parity với phiên bản trước refactor.
- `ChatToolPolicy` ở riêng trong `orchestration/tool_policy.py`. Luồng vẫn giới hạn một lời gọi mỗi bước, tối đa bốn bước suy luận thông thường, ba tool calls, một lần sửa lỗi validation và một writer thành công. Lời gọi trùng ID được replay từ harness. `read_result`, lỗi binding và terminal result giữ quy tắc hiện có.
- `PlanTripService` giữ thao tác cập nhật request, binding, graph continuation và solve. `PlanTripTool` giữ binding theo lượt, savepoint và kết quả có thẩm quyền. Handler tư vấn có thể được gọi bằng context/catalog A trực tiếp. `result.py` chiếu trạng thái đã kiểm tra cho LLM; router chỉ diễn đạt dữ kiện và câu hỏi theo contract.
- Trace, token accounting, timeout và retry tiếp tục đi qua harness. Tên step, event, agent/tool, schema trace và payload recording được giữ. Source module trong diagnostic stack/caller metadata sẽ phản ánh vị trí code mới.

Đã đọc lại trace lịch sử `ai/logs/conversations/conversation014/runs/run006/events.jsonl` bằng `ai.trace_view` với run ID `7e716f4e-ebde-411e-a5cb-4efa2b75a2fe`. Event 28 chuẩn bị context, 44 gọi tool, 53 nhận tool result, 60 chọn nhánh response, 79 hoàn thành router và 88 kết thúc HTTP 201. Event 88 ghi 2 lần gọi LLM, 11.445 token. Payload tool result ở `payloads/670814122f49999df58f0c02ba5a0fcfcf0beb4d48e208d369280a9bb2a4a4b3.json`. Đây là kiểm tra khả năng đọc trace cũ và đối chiếu luồng, không phát sinh yêu cầu LLM mới.

## 5. Các thay đổi file chủ yếu

| File trước refactor (trong `ai/orchestration/`) | Vị trí mới hoặc thay đổi |
| --- | --- |
| `business_tools.py` | `ai/tools/registry.py`; policy sang `ai/orchestration/tool_policy.py`; schema-only sang `ai/tools/places/search_contracts.py` và `ai/tools/budget/contracts.py`. |
| `plan_trip.py` | `ai/tools/itinerary/plan_trip.py` (binding), `ai/tools/itinerary/result.py` (projection), `ai/tools/destination/recommend_destination.py` (handler), `ai/workflows/planning/service.py` (service dùng chung). |
| `place_tools.py`, `place_contracts.py` | `ai/tools/places/get_place_details.py`, `ai/schemas/place_contracts.py`. |
| `orchestrator_contracts.py` | Tách `ai/schemas/trip_tools.py`; schema quyết định và Composer vẫn ở `ai/orchestration/orchestrator_contracts.py`. |
| `graph_workflow.py`, `workflow_state.py`, `mock_workflow.py`, `dependency_invalidation.py`, `progress.py`, `trip_request_defaults.py` | `ai/workflows/planning/` (cùng tên file). Đường dẫn fixture điều chỉnh theo độ sâu package mới. |
| `budget_interactions.py`, `candidate_pool.py`, `interaction_policy.py`, `interaction_runtime.py`, `search_progress.py`, `search_quota.py`, `search_targets.py`, `score_aggregation.py`, `planning_handoff.py`, `planning_response.py` | `ai/workflows/planning/` (cùng tên file), bảo toàn policy, lineage, quota và tính toán. |
| `interaction_contracts.py` | `ai/schemas/interaction_contracts.py`, dùng chung với B, graph, persistence và schema export. |
| `clarification_answers.py`, `clarification_policy.py`, `clarification_questions.py` | `ai/workflows/clarification/`. |
| `destination_consultation.py`, `destination_response.py` | `ai/workflows/destination/consultation.py`, `response.py`. |
| `destination_resolution.py`, `destination_timezone.py` | `ai/agents/destination/resolution.py`, `timezone.py`. |
| `request_updates.py`, `date_normalization.py`, `turns.py` | `ai/workflows/` (cùng tên file). |
| `llm.py` | `ai/agents/llm/legacy.py`, adapter mock cũ được kiểm thử bởi backend. |
| Các module orchestration còn lại | Import các package mới; `llm_orchestrator.py` lắp binding/registry/policy đã tách. |
| `ai/interface.py`, `ai/config.py`, `ai/agents/`, `ai/planning/handoff_adapter.py`, `shared/contracts.py`, `shared/export_schemas.py` | Cập nhật đường dẫn dependency; giữ contract và thuật toán. |
| Backend API, service, repository, script và test | Cập nhật các import thực tế để dùng cùng service, graph, contract và fixture ở package mới. |
| `ai/pyproject.toml` | Thêm `ai.tools*` và `ai.workflows*` vào package discovery. |
| `docs/architecture/Architecture.md`, `docs/api/CHAT.md`, `docs/testing.md` | Cập nhật ownership và hướng điều tra hiện hành. Các báo cáo audit có ngày trước refactor là tài liệu lịch sử. |

## 6. Kiểm thử và đối chiếu

Lệnh regression đầy đủ tại root repo (Python trong `.venv`):

```powershell
.venv/Scripts/python.exe -m pytest -q -m 'not live and not postgres' --tb=short
```

| Giai đoạn | Kết quả |
| --- | --- |
| Baseline trước refactor | 1.022 passed, 70 deselected, 18 subtests passed (138,68 giây). |
| Sau nhóm handler, registry, policy và service | 188 passed, 6 deselected (31,64 giây), nhóm agent runtime, LLM orchestrator, place details, question batches, catalog destination, trace, chat API và planning API. |
| Sau nhóm workflow, shared contracts và integration | 1.022 passed, 70 deselected, 18 subtests passed (135,73 giây). |
| Sau khi chuyển hai schema-only sang package nghiệp vụ và hoàn tất refactor | 1.022 passed, 70 deselected, 18 subtests passed (133,79 giây). |

Đối chiếu bổ sung đã chạy offline:

- So sánh AST 30 module di chuyển, bỏ qua các import. 29 module giống nhau; `mock_workflow.py` chỉ sửa độ sâu `Path(__file__).resolve().parents[3]` để tìm đúng fixture.
- Trong 87 file Python có sẵn được chỉnh sửa, 86 file giữ nguyên AST khi bỏ qua import. File còn lại là `orchestrator_contracts.py`, nơi các class schema lập lịch/tư vấn được tách ra. Các file Python mới parse thành công và `git diff --check` hoàn tất.
- Tạo lại registry baseline trong bộ nhớ từ source `HEAD` và so sánh schema, mô tả, thứ tự tool, handler flag, timeout, side effect, propagation với registry mới: cả 5 khai báo giống nhau.
- Ba schema quyết định/phản hồi LLM (`FinishDecision`, `ComposerOutput`, `PlaceAnswerOutput`) giống baseline. 17 schema công khai được tạo lại trong bộ nhớ và đối chiếu với JSON hiện có: giống toàn bộ.
- Kiểm tra cấu hình package discovery bao phủ các package mới có `__init__.py`. Môi trường hiện tại thiếu `setuptools` để build wheel mới offline, nên kiểm tra này ở mức cấu hình và import source.
- Trace viewer vẫn đọc được trace trước refactor. Regression suite bao phủ các trường hợp trace, runtime, hạn mức, replay tool call, validation retry, graph resume, interactions, budget/route/solver/Validator và API qua fixture/mock.

## 7. Rủi ro, giới hạn và công việc còn lại

- 70 test thuộc nhóm live/PostgreSQL được loại khỏi regression offline. Kiểm thử với database tích hợp thực tế và wheel cài đặt độc lập cần môi trường tương ứng.
- Các caller nội bộ đã chuyển sang đường dẫn mới. `ai.interface` vẫn là điểm vào Python và HTTP contract giữ nguyên. Script bên ngoài repo từng import trực tiếp đường dẫn `ai.orchestration.*` đã được di chuyển sẽ cần cập nhật import tương ứng.
- `graph_workflow.py` vẫn là module lớn quản lý nhiều nhánh LangGraph. Việc chia nhỏ quy trình bên trong cần một đợt thay đổi có kiểm thử resume và transaction tương ứng; đợt này ưu tiên bảo toàn checkpoint, routing và replan.
- `PlanTripTool` vẫn giữ binding chung của hai handler lập lịch và tư vấn. Điều này bảo toàn nguồn kết quả của router và `read_result`. Khi thêm các tool khác, cần chọn cách lưu kết quả theo loại nghiệp vụ, bổ sung policy read/write và cách route output theo schema của tool mới.
- Agent B và Agent C còn có các API cấp chuyến đi. `search_places` và `estimate_place_cost` cần contract riêng cho việc gọi chức năng tìm kiếm/tính giá trực tiếp. Các hàm scoring, normalization và repository đã có thể tái sử dụng; việc tách thêm thực hiện khi có caller thật.
- Audit ghi nhận một hành vi đã tồn tại trong `ai/agents/budget/agent.py:115`, `:129`, `:140`, `:143`: `BudgetAgent.evaluate` dùng `model_copy(update=...)` để lọc ưu tiên, điều chỉnh `lodging_nights`, bổ sung `special_needs` và thông tin phòng trong preference. Có cả nhánh `fallback_preference`. Đây là phần cần đánh giá riêng theo quy định xử lý kết quả LLM của repo. Đợt refactor giữ nguyên implementation Agent C và không cấp thêm quyền thay đổi đầu ra.

**Mức độ sẵn sàng** — Cao ở mức tổ chức package và khả năng tái sử dụng. Việc thêm handler mới có điểm đăng ký, contract, hạ tầng executor và thành phần nghiệp vụ rõ ràng. Từng feature tương lai vẫn cần nghiệp vụ, phân quyền, schema, chính sách thực thi và kiểm thử tương ứng. Cơ chế router/stop policy hiện tại được thiết kế cho ba tool đang chạy; việc mở rộng sẽ thuộc phạm vi triển khai tool tiếp theo.

**Đầu ra LLM** — Refactor không bổ sung hành vi chỉnh sửa, thay thế hay ghi đè đầu ra LLM. Các validation, provenance, retry và phản hồi có cấu trúc đang có được giữ nguyên. Không có thay đổi schema database, API contract, giao diện, thuật toán chấm điểm/giá hoặc CP-SAT/Validator. Không triển khai thêm business tool, không commit và không push.


## Phụ lục. Danh sách file thay đổi

### File mới (các package, module đã di chuyển và báo cáo) (49)

```text
ai/agents/destination/resolution.py
ai/agents/destination/timezone.py
ai/agents/llm/legacy.py
ai/orchestration/tool_policy.py
ai/schemas/interaction_contracts.py
ai/schemas/place_contracts.py
ai/schemas/trip_tools.py
ai/tools/__init__.py
ai/tools/budget/__init__.py
ai/tools/budget/contracts.py
ai/tools/destination/__init__.py
ai/tools/destination/recommend_destination.py
ai/tools/itinerary/__init__.py
ai/tools/itinerary/plan_trip.py
ai/tools/itinerary/result.py
ai/tools/places/__init__.py
ai/tools/places/get_place_details.py
ai/tools/places/search_contracts.py
ai/tools/registry.py
ai/workflows/__init__.py
ai/workflows/clarification/__init__.py
ai/workflows/clarification/clarification_answers.py
ai/workflows/clarification/clarification_policy.py
ai/workflows/clarification/clarification_questions.py
ai/workflows/date_normalization.py
ai/workflows/destination/__init__.py
ai/workflows/destination/consultation.py
ai/workflows/destination/response.py
ai/workflows/planning/__init__.py
ai/workflows/planning/budget_interactions.py
ai/workflows/planning/candidate_pool.py
ai/workflows/planning/dependency_invalidation.py
ai/workflows/planning/graph_workflow.py
ai/workflows/planning/interaction_policy.py
ai/workflows/planning/interaction_runtime.py
ai/workflows/planning/mock_workflow.py
ai/workflows/planning/planning_handoff.py
ai/workflows/planning/planning_response.py
ai/workflows/planning/progress.py
ai/workflows/planning/score_aggregation.py
ai/workflows/planning/search_progress.py
ai/workflows/planning/search_quota.py
ai/workflows/planning/search_targets.py
ai/workflows/planning/service.py
ai/workflows/planning/trip_request_defaults.py
ai/workflows/planning/workflow_state.py
ai/workflows/request_updates.py
ai/workflows/turns.py
docs/reports/AI_ARCHITECTURE_REFACTOR_20261221.md
```

### Vị trí cũ đã được di chuyển/tách (32)

```text
ai/orchestration/budget_interactions.py
ai/orchestration/business_tools.py
ai/orchestration/candidate_pool.py
ai/orchestration/clarification_answers.py
ai/orchestration/clarification_policy.py
ai/orchestration/clarification_questions.py
ai/orchestration/date_normalization.py
ai/orchestration/dependency_invalidation.py
ai/orchestration/destination_consultation.py
ai/orchestration/destination_resolution.py
ai/orchestration/destination_response.py
ai/orchestration/destination_timezone.py
ai/orchestration/graph_workflow.py
ai/orchestration/interaction_contracts.py
ai/orchestration/interaction_policy.py
ai/orchestration/interaction_runtime.py
ai/orchestration/llm.py
ai/orchestration/mock_workflow.py
ai/orchestration/place_contracts.py
ai/orchestration/place_tools.py
ai/orchestration/plan_trip.py
ai/orchestration/planning_handoff.py
ai/orchestration/planning_response.py
ai/orchestration/progress.py
ai/orchestration/request_updates.py
ai/orchestration/score_aggregation.py
ai/orchestration/search_progress.py
ai/orchestration/search_quota.py
ai/orchestration/search_targets.py
ai/orchestration/trip_request_defaults.py
ai/orchestration/turns.py
ai/orchestration/workflow_state.py
```

### File cập nhật contract, import, packaging, integration hoặc tài liệu (91)

```text
ai/agents/adapters/mock.py
ai/agents/destination/agent.py
ai/agents/interfaces.py
ai/agents/recommendation/agent.py
ai/agents/recommendation/supplemental.py
ai/agents/runtime/demo.py
ai/config.py
ai/interface.py
ai/orchestration/composer.py
ai/orchestration/context.py
ai/orchestration/llm_orchestrator.py
ai/orchestration/orchestrator_contracts.py
ai/orchestration/place_response.py
ai/orchestration/response_router.py
ai/planning/handoff_adapter.py
ai/pyproject.toml
ai/tests/support.py
ai/tests/test_agent_runtime_graph.py
ai/tests/test_budget_acceptance.py
ai/tests/test_budget_agent.py
ai/tests/test_budget_allocation.py
ai/tests/test_budget_category_updates.py
ai/tests/test_budget_p0.py
ai/tests/test_budget_published_conditions.py
ai/tests/test_catalog_destination.py
ai/tests/test_clarification_contracts.py
ai/tests/test_clarification_policy.py
ai/tests/test_clarification_questions.py
ai/tests/test_date_normalization.py
ai/tests/test_destination_budget.py
ai/tests/test_destination_resolution.py
ai/tests/test_destination_strict_output.py
ai/tests/test_destination_timezone.py
ai/tests/test_diagnostic_logging.py
ai/tests/test_graph_workflow.py
ai/tests/test_intent_action_pr2.py
ai/tests/test_interaction_contracts.py
ai/tests/test_interaction_graph.py
ai/tests/test_interaction_policy.py
ai/tests/test_llm_orchestrator.py
ai/tests/test_package_boundaries.py
ai/tests/test_place_details.py
ai/tests/test_place_recommendation.py
ai/tests/test_planning_handoff.py
ai/tests/test_planning_quality_contracts.py
ai/tests/test_planning_requirements.py
ai/tests/test_question_batches.py
ai/tests/test_question_policy_pr1.py
ai/tests/test_recommendation_graph_integration.py
ai/tests/test_request_parser_destination_mapping.py
ai/tests/test_road_routing.py
ai/tests/test_scoped_recommendation.py
ai/tests/test_search_operations.py
ai/tests/test_taxonomy.py
ai/tests/test_trip_request_defaults.py
ai/tests/test_turn_processing.py
backend/app/api/chat.py
backend/app/api/workflows.py
backend/app/repositories/clarifications.py
backend/app/repositories/supplemental_operations.py
backend/app/services/catalog_place_reader.py
backend/app/services/chat_context.py
backend/app/services/persistence.py
backend/app/services/place_identity_resolver.py
backend/app/services/planning.py
backend/app/services/trip_summary.py
backend/scripts/verify_agent_ab.py
backend/tests/canonical_cases.py
backend/tests/test_basic.py
backend/tests/test_business_parity.py
backend/tests/test_chat_api.py
backend/tests/test_chat_parser.py
backend/tests/test_chat_place_context.py
backend/tests/test_checkpoint_batch.py
backend/tests/test_database.py
backend/tests/test_full_backend.py
backend/tests/test_graph_api.py
backend/tests/test_hotel_workflow.py
backend/tests/test_interaction_database.py
backend/tests/test_langgraph_audit.py
backend/tests/test_mock_workflow.py
backend/tests/test_persistence.py
backend/tests/test_place_identity_resolver.py
backend/tests/test_planning_api.py
docs/api/CHAT.md
docs/architecture/Architecture.md
docs/testing.md
scripts/benchmark_planning_quality.py
scripts/replay_multi_agent_scores.py
shared/contracts.py
shared/export_schemas.py
```
