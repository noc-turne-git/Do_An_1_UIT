# Bản đồ kiến trúc và điều hướng code

Đây là tài liệu chính để hiểu hệ thống và tìm nơi sửa code. Frontend gửi yêu cầu
đến FastAPI; backend xác thực, điều phối AI và lưu PostgreSQL/Supabase. LangGraph
quyết định bước tiếp theo; agent cung cấp dữ liệu; CP-SAT tạo lịch; Validator kiểm tra.
Schema mô tả bản code đang phát triển ở [Database.md](Database.md), chưa đưa lên Supabase chính.

## Luồng AI từ hội thoại đến lịch trình

```mermaid
flowchart TD
    Input[Chat hoặc TripRequest có cấu trúc] --> Parser[Parser: trích xuất và kiểm tra]
    Parser --> Destination[Destination: resolve và chọn điểm đến]
    Destination --> Constraints[Constraint Planner: khung thời gian và ràng buộc]
    Constraints --> Places[Agent B: tìm và chấm điểm địa điểm]
    Places --> Budget[Agent C: đánh giá giá và ngân sách]
    Budget --> Handoff[PlanningHandoff: tổng hợp và kiểm tra dữ liệu]
    Handoff --> RouteData[Caller gửi dữ liệu di chuyển qua solve]
    RouteData --> Engine[CP-SAT: tối ưu lịch trình]
    Engine --> Validator[Validator: kiểm tra lịch]
    Validator --> Result[Explainer và kết quả được chấp nhận]
    Parser -. thiếu thông tin .-> Wait[Chờ người dùng]
    Destination -. cần thông tin hoặc lựa chọn .-> Wait
    Wait -. trả lời đúng câu hỏi .-> Input
    Validator -. cần lập lại .-> Engine
```

Sơ đồ là đường đi thông thường khi lập lịch, không phải mọi tin nhắn đều chạy hết
chuỗi. Tư vấn thông thường giữ trạng thái lập kế hoạch; trao đổi chọn điểm đến có
thể diễn ra khi TripRequest chưa đủ dữ liệu. Graph có thể dừng, thất bại hoặc quay
về bước trước theo output có cấu trúc. LLM không tự quyết định route bằng văn xuôi.

| Thành phần | Đầu ra và trách nhiệm |
| --- | --- |
| Parser | Trích xuất thay đổi từ hội thoại và gộp vào TripRequest; contract kiểm tra kiểu, ngày, tiền và provenance. Không sở hữu bộ đếm/câu trả lời. |
| Destination Agent A | Resolve địa danh, đề xuất candidate hoặc trả điểm đến đã chọn theo intent/authority. Một candidate không tự cấp quyền chọn thay user. |
| Constraint Planner | Dùng request và defaults tường minh để tạo TimeConstraints; không gọi LLM để tối ưu lịch hoặc tự nới ràng buộc cứng. |
| Place Agent B | Đọc catalog, tìm kiếm và chấm mức phù hợp; dữ liệu giờ mở cửa, thời lượng và ID được chuyển tiếp cho các bước sau. |
| Budget Agent C | Tổng hợp giá/thiếu giá và đánh giá ngân sách. Đường catalog trả BudgetEvaluation; chưa đủ giá vẫn được ghi nhận trong handoff. |
| Planning Input Builder | Tổng hợp request, constraints, B/C thành PlanningHandoff; ghi blockers/conflicts. Backend chuyển thành PlanningInput sau khi có dữ liệu di chuyển hợp lệ. |
| Planning Engine | CP-SAT giải bài toán từ PlanningInput; trả nghiệm hoặc trạng thái infeasible/partial/error và chẩn đoán. |
| Validator | Kiểm tra Itinerary với PlanningInput, trả accept/replan/ask_user/fail. Không gọi LLM để thay đổi kết quả kiểm tra. |
| Explainer | Diễn đạt kết quả đã được chấp nhận. HTTP hiện dùng AcceptedSummary trả summary_message của itinerary. |

Chat dùng `ai/interface.py:run_turn` để trích xuất văn bản. Đầu vào HTTP có cấu trúc
đã là TripRequest. Cả hai đi vào `LangGraphOrchestrator.run_turn`; `run` giữ tương
thích cho caller Python cũ. `workflow_factory.py` lắp provider thật cho HTTP, gồm
catalog, Agent C, CPSATPlanningEngine và ItineraryValidator.

## Điểm dừng, resume và lập lại

| Tình huống | Hành vi |
| --- | --- |
| Thiếu dữ liệu có thể hỏi hoặc cần lựa chọn điểm đến | Phát câu hỏi có identity, dừng chờ; câu trả lời phải thuộc đúng request/episode/question còn hiệu lực. |
| Builder trả PlanningHandoff | Dừng trước Engine; caller xử lý blockers/conflicts và gửi handoff_id, place_ids, endpoints cùng ma trận thời gian/khoảng cách qua `/solve`. |
| Component yêu cầu dữ liệu upstream bằng DataRequirement | Làm mới provider đứng trước nó và dựng lại output phụ thuộc; không hỗ trợ phụ thuộc tiến tùy ý. |
| Engine infeasible/partial có đề xuất nới ràng buộc | `awaiting_relaxation`; cần user chấp thuận, không tự đổi hard constraints. |
| Engine infeasible/partial không có đề xuất | Route về Places để mở rộng ứng viên theo giới hạn; đường catalog có thể dừng lại ở handoff mới. |
| Validator yêu cầu replan | budget/price_integrity/must_visit quay về Places; input_integrity quay về Constraint Planner; lỗi khác quay về Engine. |
| Validator fail hoặc lỗi kỹ thuật/schema | Ghi lỗi, kết thúc failed; không công bố final_result. Cancellation được truyền tiếp. |
| Validator accept hợp lệ và Explainer thành công | Completed, trả kết quả đã chấp nhận. |

HTTP `/run` nạp lại snapshot khi phù hợp, khóa writer và kiểm tra
`expected_transitions` nếu caller gửi. `/solve` kiểm tra handoff và route data trước
khi tiếp tục graph. `/run` từ chối chạy mới trên request đã completed/failed;
caller tạo request mới theo API. Chat có đường lifecycle riêng: explicit destination
sau failed tạo workflow/episode mới, giữ lịch sử cũ. Quy trình tạo episode mới sau
completed còn planned; không reset budget trên episode đang có để tiếp tục hỏi.

Trước khi chạy một node, graph xóa output hiện tại của node và các bước phụ thuộc,
bỏ tham chiếu artifact/latest markers tương ứng, xóa final_result/explanation.
Upstream còn hợp lệ được giữ. Output mới được validate rồi nhận artifact ID mới;
lịch sử artifact và attempt cũ vẫn tồn tại. Component nhận bản sao input.

## Dữ liệu và giới hạn của một lượt

- `TripRequest` là yêu cầu có kiểu và nguồn dữ liệu; không phải toàn bộ trạng thái workflow.
- `WorkflowState` giữ identity, trạng thái, bước, tham chiếu artifact và counter.
  `WorkflowRun`/`GraphRun` bổ sung output, câu hỏi/câu trả lời, lịch sử, checkpoint,
  attempt, route reason, visit count, retry và seed.
- Episode là một vòng chọn điểm đến; question/answer giữ identity và snapshot.
  AISettings mặc định giới hạn collection và thông tin destination là 10; caller
  dùng trực tiếp GraphLimits/ClarificationPolicy có collection default 3.
  destination_info/choice cùng tăng counter episode, nhưng destination_choice vẫn
  được phát khi chạm giới hạn thông tin. Chỉ câu hỏi mới thành công mới tăng counter.
- `GraphLimits` mặc định: repair 3, retry Engine 3, transition 80 mỗi graph turn,
  tối đa 400 candidate. Cấu hình HTTP và solver có thể giới hạn chặt hơn.
  Chạy lại Agent A, retry cùng question và trả lời câu hỏi cuối đang mở không tự
  tạo thêm lượt hỏi. Hết lượt không cấp quyền chọn mặc định; delegation phải gắn
  với danh sách đã tư vấn và lượt user tiếp theo. Xem [policy](../ai/CLARIFICATION_POLICY.md).
- Snapshot là JSON application do Persistence lưu/nạp, không phải LangGraph
  checkpointer. Resume phải giữ counter, identity, lịch sử và tham chiếu artifact.
  Dữ liệu final resolve cũ không cấp quyền chọn; luồng tư vấn hiện tại không dùng
  hết budget làm căn cứ tự chọn điểm đến.

## Phạm vi đang triển khai

HTTP đã dùng provider thật và solver/validator; không còn endpoint mock. Các fixture
trong `ai/orchestration/mock_workflow.py` phục vụ test và có Engine/Validator giả.
CLI trong `ai/planning/standalone.py` chạy độc lập trên dữ liệu Markdown; cùng Engine
nhưng cách chuẩn bị input và hai phase lưu trú thuộc CLI, không suy ra HTTP có đủ
các khả năng đó. Xem [PLANNING_ENGINE.md](../ai/PLANNING_ENGINE.md).

Caller HTTP hiện cung cấp ma trận di chuyển; bộ ghép giá có giới hạn nêu trong
[WORKSPACE.md](../api/WORKSPACE.md). Chat chưa tự dùng profiles.preferences để điền
TripRequest. HTTP chưa streaming; graph chưa dùng native checkpointer, chưa có
automatic provider retry/reconciliation và không bảo đảm external exactly-once.

## Entry point và luồng chính

| Đường vào | Bắt đầu đọc | Vai trò |
| --- | --- | --- |
| Giao diện | `frontend/src/main.tsx`, `frontend/src/app/App.tsx`, `frontend/src/app/routes.tsx` | Khởi tạo React, providers và route; trang ghép các feature. |
| Chat | `backend/app/api/chat.py:send_message`, `ai/interface.py:run_turn` | Nhận lượt hội thoại, dựng ngữ cảnh và gọi graph; parser trích xuất đầu vào cho graph. |
| Chuyến đi, chia sẻ, danh mục | `backend/app/api/workspace.py`, `backend/app/repositories/workspace.py`, `backend/app/api/catalog.py` | Chủ chuyến quản lý metadata, link và thành viên. Thành viên cùng sửa workspace theo revision. Nội dung chỉnh tay lưu riêng với artifact. |
| Workflow HTTP | `backend/app/api/workflows.py:persist_run`, `backend/app/services/workflow_factory.py:get_graph_orchestrator` | Kiểm tra quyền, nạp snapshot, gắn WorkflowPersistence và chạy graph với catalog cùng Agent C. |
| Tiếp tục lập lịch | `backend/app/api/workflows.py:solve_request`, `backend/app/services/planning.py:planning_input` | Kiểm tra ID PlanningHandoff, ghép dữ liệu di chuyển và giá, tiếp tục graph với CP-SAT và validator. |
| Python nội bộ | `ai/interface.py:build_orchestrator`, `ai/orchestration/graph_workflow.py:LangGraphOrchestrator.run_turn` | Lắp component theo cấu hình và chạy một lượt. `run` là adapter tương thích. |
| Kiểm thử Planning độc lập | `scripts/test_planning_engine.py`, `ai/planning/standalone.py:execute_run` | Đọc mock Markdown, lọc ID trước khi dựng PlanningInput, chạy CP-SAT hai phase và validator độc lập; không cần graph, backend hoặc DB. |

Chat qua `ai/interface.py:run_turn` và đầu vào có cấu trúc cùng gọi `LangGraphOrchestrator.run_turn`. Các node LangGraph trong `graph_workflow.py` kiểm tra output theo contract, lưu artifact và trạng thái mới qua `WorkflowPersistence.sync/save_graph` nếu có DB. Thứ tự thông thường là Parser → Destination → Constraint Planner → Places → Budget → Planning Input Builder → Engine → Validator → Explainer. `_route` có thể quay về bước trước hoặc dừng chờ dữ liệu. HTTP dừng ở PlanningHandoff để nhận ma trận di chuyển qua API solve.

## Trách nhiệm và quyền cập nhật

| Module | Trách nhiệm cần theo dõi |
| --- | --- |
| `shared/contracts.py` | Hợp đồng `TripRequest`, `WorkflowState`, câu hỏi, câu trả lời, episode và provenance. `TripRequest.clear_declined_values`, `daily_days` và `RequestMeta.normalize_decisions` còn chuẩn hóa dữ liệu cũ, suy ra collection state, `missing_fields` và `parser_status` khi validate. |
| `ai/orchestration/request_parser.py` | Trích xuất lượt văn bản thành bản nháp `TripRequest`; không sở hữu lịch sử câu trả lời, bộ đếm hay quyết định route. |
| `ai/orchestration/graph_workflow.py` | `GraphRun`, lập lịch qua `_route`, invalidation, kiểm tra/lưu output tại `_node` và `_save`, xử lý kết quả tại `_outcome`, vòng đời lượt và resume tại `run_turn/_execute`. |
| `ai/orchestration/workflow_state.py` | `WorkflowRun`, `StateMachine.update/fail/issue_question/clarify`: validate transition, tạo checkpoint, quản lý trạng thái câu hỏi và giới hạn lượt hỏi. |
| `ai/agents/recommendation/agent.py`, `backend/app/repositories/place_catalog.py` | `GoogleRecommendationAgent.find` lập nhóm taxonomy, lấy và chấm điểm địa điểm. `PlaceCatalog` đọc catalog PostgreSQL và tìm kiếm embedding. `backend/app/services/workflow_factory.py` gắn các thành phần cho HTTP. `ai/interface.py:build_orchestrator` phục vụ caller Python riêng. |
| `ai/planning/engine.py`, `solvers/cp_sat.py`, `validator.py` | `CPSATPlanningEngine` và `ItineraryValidator` thực thi tối ưu và kiểm định qua CatalogGraph. `mock_data.py` chỉ phục vụ adapter kiểm thử, `standalone.py` sở hữu hai phase và logging độc lập. |
| `backend/app/services/persistence.py` | `WorkflowPersistence`: giao dịch phát/nhận câu hỏi, artifact, projection, đối chiếu canonical DB với graph, JSON `GraphRun` snapshot và nạp lại. `backend/app/repositories/clarifications.py` giữ dữ liệu episode/câu hỏi/câu trả lời; `backend/app/repositories/workflows.py` giữ request projection. |

`TripRequest` không có một nơi ghi duy nhất: parser tạo đầu vào; `clarification_answers.accept_answer`, `trip_request_defaults.apply_trip_defaults`, `destination_resolution.apply_resolved_destination` và `turns.seed_after_failed` tạo bản cập nhật theo từng tình huống; graph quyết định khi nào áp dụng và lưu artifact; validators trong contract chuẩn hóa/kiểm tra khi `model_validate`. Khi điều tra giá trị bị đổi, bắt đầu từ nguồn cập nhật phù hợp rồi theo `meta.field_sources`, `field_decisions`, selection provenance và artifact ID. Không suy nguồn từ giá trị đơn lẻ.

Trạng thái cũng có ba ranh giới cần đọc cùng nhau: graph quyết định route, invalidation và bộ đếm thực thi; `StateMachine` kiểm tra và ghi transition/checkpoint; Persistence đối chiếu và ghi canonical episode/câu hỏi/câu trả lời, projection, artifact và snapshot. `save_graph/load_graph` dùng JSON application snapshot, không phải LangGraph checkpointer. Resume phải giữ identity của câu hỏi/episode, lịch sử, giới hạn lượt, tham chiếu artifact và tương thích snapshot cũ. Không di chuyển các trách nhiệm này chỉ để gom file.

## Bắt đầu điều tra theo triệu chứng

| Vấn đề | File/hàm đọc trước |
| --- | --- |
| Giá trị `TripRequest`, `missing_fields` hoặc nguồn dữ liệu sai | `shared/contracts.py:TripRequest.clear_declined_values/daily_days/should_ask`, `RequestMeta.normalize_decisions`; sau đó hàm tạo cập nhật tương ứng ở bảng trên. |
| Câu hỏi lặp, answer sai hoặc hết lượt hỏi | `ai/orchestration/workflow_state.py:StateMachine.issue_question/clarify`, `ai/orchestration/clarification_answers.py:accept_answer`; nếu có DB, `WorkflowPersistence.issue_question` và `ClarificationRepository.issue/answer`. |
| Route, replan, invalidation hoặc retry sai | `ai/orchestration/graph_workflow.py:LangGraphOrchestrator._route/_node/_invalidate/_outcome`. |
| Resume, snapshot hoặc artifact lệch DB | `backend/app/services/persistence.py:WorkflowPersistence.load_graph/save_graph/_validate_canonical/sync`; sau đó `graph_workflow.py:LangGraphOrchestrator.run_turn/_execute` và repository liên quan. |
| Chat và đầu vào có cấu trúc khác nhau | `backend/app/api/chat.py:send_message`, `backend/app/api/workflows.py:persist_run`, `backend/app/services/workflow_factory.py`, `ai/interface.py:run_turn`. |
| UI, route hoặc dữ liệu frontend | `frontend/src/app/routes.tsx`, trang tại `frontend/src/pages/`, feature tại `frontend/src/features/`, `frontend/src/services/api/client.ts`. |
| Calendar và Itinerary | `frontend/src/features/itinerary/components/TripSchedule.tsx` → `services/workspaceService.ts`. Cả hai dùng query workspace theo chuyến và tài khoản; Calendar giữ bản nháp đến Save, Itinerary đọc dữ liệu đã lưu. `CalendarBoard.tsx` chỉ hiển thị và xử lý kéo thả. |
| Bản đồ trong chi tiết chuyến đi | `frontend/src/pages/TripPage.tsx` → `TripDetailRedesign.tsx` → `TripWorkspace.tsx` → `TripMapPanel.tsx:SavedTripMap` đọc `GET /api/v1/trips/{trip_id}/map` cho chuyến đã lưu. `features/map/components/TripMap.tsx` chỉ hiển thị dữ liệu được truyền vào. |

Với lỗi theo một run cụ thể, dùng quy trình trace trong `AGENTS.md` trước khi đọc log thô.

## Phần frontend còn áp dụng

Frontend dùng React, TypeScript, Vite, React Router, TanStack Query và Zustand. `app/` giữ router/providers; `pages/` ghép feature; `features/` giữ UI và nghiệp vụ theo domain; `components/` và `hooks/` ở gốc dành cho phần dùng chung; `services/api/` là HTTP client. Giữ trạng thái UI cục bộ ở component, dữ liệu server trong TanStack Query và trạng thái client chia sẻ trong store khi cần. Feature gọi API qua service/hook; phần dùng chung không phụ thuộc ngược vào page/feature. Đây là nguyên tắc điều hướng, không phải bảo đảm mọi file hiện tại đều tuân thủ.

Tab Map tải lười component MapLibre/OpenFreeMap. Với chuyến đã lưu, `SavedTripMap` nhóm điểm theo ngày thực trong workspace và truyền cả danh sách ngày trống nếu chưa lên lịch. Truy vấn catalog và tùy chọn lịch mẫu chỉ áp dụng cho `TripMapPanel` khi thiếu dữ liệu chuyến đi. `TripMap` sở hữu tương tác bản đồ, bộ lọc và selection. Dữ liệu `trip.mapData` được caller cung cấp ưu tiên hơn catalog mặc định. Component bản đồ không gọi agent/LLM hoặc tự lập lịch.

`TripMapPanel` dùng `features/trip/map/useTripRoutes.ts` để tải và lưu tạm tuyến ô tô theo chuỗi tọa độ. `roadRoutes.ts` gửi kinh độ, vĩ độ theo thứ tự ghé trong từng ngày đến [OSRM Route](https://project-osrm.org/docs/v5.24.0/api/#route-service) và tách GeoJSON theo chặng. Trình duyệt mặc định gọi máy chủ demo công cộng, giới hạn một yêu cầu mỗi giây trong mỗi tab. Khi triển khai chính thức, đặt `VITE_OSRM_BASE_URL` ở thư mục gốc trỏ tới máy chủ OSRM riêng hỗ trợ CORS. `TripMap` chỉ vẽ các chặng có dữ liệu và có cả hai đầu đang hiển thị. Tuyến trên bản đồ không thay đổi lịch hoặc ma trận di chuyển của solver.

Explore dùng cùng `public.places`, bộ đọc `features/place/services/mapPlaceService.ts`, bộ chuyển đổi `features/place/services/catalogAdapters.ts` và cache catalog theo khu vực với Map của chuyến đi. Thẻ và ghim dùng cùng `place_id`, tọa độ và phân loại; `usePlaces.ts` sở hữu truy vấn. Khung nhìn theo điểm đến dùng chung nằm trong `features/map/destinationViews.ts`. Saved places đọc và ghi qua API `/api/v1/saved-places` theo tài khoản đăng nhập.

## Tài liệu chi tiết

- [CLARIFICATION_POLICY.md](../ai/CLARIFICATION_POLICY.md): provenance, thẩm quyền chọn destination, bộ đếm, lifecycle và tương thích.
- [CHAT.md](../api/CHAT.md): API hội thoại, identity, idempotency và log.
- [WORKSPACE.md](../api/WORKSPACE.md): API chuyến đi và payload `/run` → `/solve`.
- [PLANNING_ENGINE.md](../ai/PLANNING_ENGINE.md): CLI CP-SAT độc lập, mô hình, giả định khách sạn và log.
- [Database.md](Database.md): schema, sở thích, quan hệ và quyền dữ liệu.
- [testing.md](../testing.md): kiểm thử, mock và lịch trình mẫu.
