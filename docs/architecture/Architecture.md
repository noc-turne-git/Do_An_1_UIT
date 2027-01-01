# Bản đồ kiến trúc và điều hướng code

Đây là tài liệu chính để hiểu hệ thống và tìm nơi sửa code. Frontend gửi yêu cầu
đến FastAPI; backend xác thực, điều phối AI và lưu PostgreSQL/Supabase. LangGraph
điều phối các bước bên trong tool lập lịch. LLM Orchestrator chọn tool cho từng lượt chat.
Schema và nguồn catalog được mô tả ở [Database.md](Database.md).

## Luồng AI từ hội thoại đến lịch trình

`ai/orchestration/` quản lý lượt chat, lựa chọn tool, policy gọi tool và phản hồi.
`ai/tools/registry.py` đăng ký handler nghiệp vụ của từng lượt bằng hạ tầng
`ToolRegistry` và `ToolExecutor` trong `ai/agents/tools/`. Handler lập lịch và
tư vấn ở `ai/tools/itinerary/` và `ai/tools/destination/`, handler đọc catalog ở
`ai/tools/places/`. Hợp đồng tool và tương tác được chia sẻ qua `ai/schemas/`.

`ai/workflows/planning/` sở hữu `PlanTripService`, LangGraph, checkpoint,
invalidation, tương tác tìm kiếm/ngân sách và PlanningHandoff. Chat và API có
cấu trúc dùng chung service này. `ai/workflows/clarification/` giữ quy tắc câu hỏi,
`ai/workflows/destination/` giữ quy trình tư vấn trước khi lập lịch; cập nhật
TripRequest và tham chiếu giữa các lượt nằm ở `ai/workflows/`. Agent A/B/C và
các chức năng chuyên biệt của chúng nằm ở `ai/agents/`. Agent A dùng chung quy tắc
xác minh lựa chọn và múi giờ với workflow; Agent B dùng chung hợp đồng tương tác
với graph. `ai/planning/` sở hữu constraint planner, adapter, routing, solver và
validator. Backend lắp provider và persistence qua các interface hiện có.

Khi Chat phát một câu hỏi `destination_choice` mới, `PlanTripTool` gọi
`ai/workflows/destination/showcase.py` bên trong giao dịch của tool. Catalog reader
đọc tối đa 15 địa điểm mỗi khu vực trong một truy vấn, provider sự kiện đọc Tavily
basic song song và cache nguồn trong 6 giờ. Agent A `destination_highlights` nhận
tất cả khu vực cùng lúc, chọn ID địa điểm và viết tư vấn có cấu trúc. Nguồn web
là bằng chứng chưa được coi là sự kiện cho tới khi Agent A trích xuất ngày và địa
điểm. Validator chỉ kiểm schema, ID, mâu thuẫn trường và giới hạn; lỗi được trả về
chính Agent A tối đa một lần. Hết lượt thì rollback, giữ trạng thái trước tool.
Router render kết quả hợp lệ, bỏ qua Composer. `assistant.destination_showcase`
được lưu trong receipt của từng tin nhắn và phục hồi trong history; context chỉ
nhận nội dung và tham chiếu, không nhận ảnh. UI chỉ cho chọn thẻ trùng cả question
và episode hiện hành. Chọn đích không tạo lại phần tư vấn và không thêm must_visit.

Chat Context Manager tải Short-term Memory theo conversation. TurnContext giữ
context của lượt, Orchestrator dùng lại Agent Harness để compact các lượt cũ và
chọn nhóm context trước từng request. Repository ghi summary và cursor trong
giao dịch hoàn tất chat. Workflow và catalog tiếp tục sở hữu dữ liệu nghiệp vụ.
Xem [Short-term Memory](../ai/SHORT_TERM_MEMORY.md) để đọc thứ tự ưu tiên và sơ đồ.

Repository Saved Places dùng chung cho HTTP và `manage_favorite_places`. Chat API
xác nhận thao tác bằng receipt hiện hành và commit cùng tin phản hồi. Context
Manager truy xuất favorite theo tài khoản khi cần và Agent B chỉ dùng tín hiệu
trong khâu chọn ứng viên. Xem [Long-term Memory](../ai/LONG_TERM_MEMORY.md).

Repository `ProfilePreferences` và service `travel_preferences` quản lý các path typed
trong `profiles.preferences` cho onboarding, HTTP hồ sơ và `manage_travel_preferences`.
`ChatTravelPreferences` chuẩn bị thao tác, khóa hồ sơ và commit cùng receipt.
`ChatPreferenceSuggestions` truy xuất các nhóm có mapping ở biên collection của
LangGraph, dừng bằng ID offer và tiếp tục sau khi TripRequest được xác nhận.
`trips.preference_ledger` giữ quyết định theo trip qua nhiều hội thoại. `ChatNextTrip`
đọc `nextTrip` trong lượt tư vấn mới và lưu bước xác nhận trong draft/receipt.
Xem [Travel Preferences Memory](../ai/TRAVEL_PREFERENCES_MEMORY.md).

```mermaid
flowchart TD
    Chat[Chat API] --> Context[Context Manager]
    Context --> LLM[LLM Orchestrator]
    LLM -->|Chọn tên và tham số| Registry[ToolRegistry và ToolExecutor]
    Registry -->|recommend_destination| Consult[Tư vấn và xác minh theo catalog]
    Consult --> Result
    Registry -->|plan_trip| Plan[PlanTripService]
    Plan -->|Chọn điểm đến trước khi lập lịch| Consult
    Registry -->|get_place_details| PlaceRead[Tra danh tính và đọc catalog]
    Registry -->|estimate_route| Route[Resolve stop và định tuyến]
    Registry -->|estimate_place_cost| Cost[Đọc giá catalog và nhân số lượng bằng hàm giá của Agent C]
    Cost --> Router
    Registry -->|search_places| Search[Lọc catalog bằng SQL, xếp hạng bằng từ khóa và embedding khi cần]
    Search --> Router
    Registry -->|analyze_itinerary| Analysis[Tính số liệu từ lịch đã chấp nhận và snapshot đã lưu]
    Analysis --> Router
    Registry -->|get_travel_information| TravelInfo[Open-Meteo miễn phí / Tavily basic]
    TravelInfo --> Result
    TravelInfo -->|brief_weather: dự báo một ngày| WeatherReply[Router render Markdown từ facts]
    Route --> RouteReply[Dữ liệu tuyến có cấu trúc]
    RouteReply --> Router
    PlaceRead --> Router[Response Router]
    Structured[HTTP /run] --> Plan
    Plan --> Graph[Graph nhận TripRequest]
    Graph --> A[Destination Agent]
    A --> Constraints[Constraint Planner]
    Constraints --> B[Place Agent]
    B --> C[Budget Agent]
    C --> Handoff[PlanningHandoff]
    Handoff -->|Chat dựng ma trận trong graph| Engine[CP-SAT]
    Handoff -.-> Solve[HTTP /solve và RouteData]
    Solve -->|Cùng workflow| Engine
    Plan --> Result[Tool Result]
    Engine --> Validator[Validator]
    Engine -->|Thiếu ứng viên| B
    Engine -->|Còn thời gian thử lại| Engine
    Validator -->|Cần dữ liệu mới| Constraints
    Validator -->|Cần đánh giá lại ứng viên hoặc giá| B
    Validator -->|Cần kiểm tra lại bằng chứng giá| C
    Validator -->|accept| Accepted[Kết quả đã kiểm tra]
    Accepted -->|plan_trip đọc kết quả| Result
    Graph -->|Thiếu dữ liệu| Question[PendingQuestion]
    A -->|Cần thông tin hoặc lựa chọn| Question
    Question --> Result
    Result -->|Có thể xử lý tiếp| LLM
    Result -->|Cần dừng| Router
    LLM -->|Kết thúc| Router
    Router -->|NEEDS_INPUT| Builder[Question Builder hiển thị nhóm đã lưu]
    Router -->|Trò chuyện / kiến thức chung / context| Direct[Phản hồi trực tiếp từ Orchestrator]
    Router -->|Kết quả có facts và response_instruction| Composer[LLM Composer]
    Router -->|Chi tiết hoặc hỏi thêm về địa điểm| PlaceReply[Hiển thị dữ kiện catalog]
    PlaceReply -->|Có câu hỏi cụ thể| Composer
    Router -->|Lỗi hoặc chờ dữ liệu hệ thống| Notice[Thông báo bằng code]
    Builder -->|Lượt trả lời tiếp theo| Chat
```

Mỗi lượt chat có tối đa 4 bước suy luận thông thường, 3 lần gọi tool và một lần ghi
thành công qua `plan_trip` hoặc `recommend_destination`. Orchestrator có thể trả
`execute_tools` với `tool_plan.calls` (1–3 lời gọi đọc độc lập, mỗi tên tool một lần),
`after_tools` và `response_instruction` ngay trong một quyết định. Schema tham số lấy từ
registry hiện hành. Harness kiểm tra cả nhóm trước khi thực thi đồng thời, đếm từng tool
vào giới hạn chung và giữ kết quả theo thứ tự yêu cầu. `after_tools=compose` chuyển thẳng
sang router; `continue` gửi đủ kết quả về LLM để quyết định bước phụ thuộc tiếp theo.
`tool_response.py` giữ các phần hiển thị/receipt hiện có, gom facts hợp lệ cho tối đa một
Composer và hiển thị riêng thông báo của tool không có kết quả; `NOT_FOUND` không làm
mất kết quả đọc độc lập đã thành công. Tool ghi vẫn chạy riêng. Orchestrator có thể chạy thêm
một bước để sửa lỗi kiểm tra đầu ra. Sau `COMPLETED`, model có thể đọc lại kết quả
hoặc kết thúc. Sau `DESTINATION_RESOLVED`, router hỏi người dùng muốn làm gì tiếp.
Lỗi thực thi và lỗi kiểm tra đã hết lượt sửa dừng ngay tại runtime. Lời gọi đơn vẫn
dừng khi cần chờ hoặc hỏi người dùng; nhóm đọc dùng quyết định `after_tools` để
chuyển router hoặc trả kết quả về model. Đọc lại và
gửi lại cùng lời gọi không làm tăng counter. Xem [contract chat](../api/CHAT.md).

Registry chỉ công bố tool có handler. Với `get_place_details`, Router dựng thẻ chi tiết từ
kết quả terminal của catalog. Khi Orchestrator cung cấp câu hỏi cụ thể, Composer dùng dữ
kiện đã kiểm tra để viết câu trả lời bên dưới thẻ. Nếu tham số hoặc tham chiếu bị từ chối, Model có
thể sửa lời gọi đọc một lần. Nhóm lựa chọn địa điểm nằm trong receipt, còn câu hỏi lập
lịch thuộc workflow và episode.

| Thành phần | Đầu ra và trách nhiệm |
| --- | --- |
| Context Manager | Kiểm tra quyền, phiên bản và liên kết câu trả lời trước lượt model. Chiếu lịch sử, form, yêu cầu, ngày và câu hỏi đang mở. |
| LLM Orchestrator | Chọn tool và tham số hoặc trả FinishDecision `{kind, response_instruction, reply}`. Trả trực tiếp conversation/information dựa trên kiến thức chung hoặc context. response_instruction mang đầy đủ nội dung, ngôn ngữ, định dạng và phạm vi yêu cầu ngay trong lượt có sẵn. Với câu trả lời khớp chính xác câu hỏi đang mở, có thể tiếp tục `plan_trip` ngay từ bước đầu. AgentHarness giữ lịch sử tool, giới hạn và kiểm soát gọi lặp. |
| recommend_destination | Trước khi có workflow, Orchestrator xếp hạng tối đa ba ID từ catalog. `destination_consultation.consult` kiểm tra lựa chọn, ràng buộc và tạo câu hỏi. Agent A vẫn xếp hạng khi cần tư vấn phức tạp hoặc được ủy quyền. |
| get_place_details | Đọc một địa điểm theo PK đã xác thực, theo tên hoặc theo tham chiếu hội thoại. Resolver thuộc backend. Router hiển thị kết quả terminal bằng dữ kiện catalog. |
| estimate_route | Resolve 2–5 điểm theo thứ tự qua `PlaceIdentityResolver` và `CatalogPlaceReader`, rồi dùng `AISettings.build_routing_provider()` cho từng phương tiện đường bộ. Trả từng chặng, tổng quãng đường/thời gian, provenance ước tính và geometry OSRM nếu có. Chat Router gửi payload có cấu trúc để khung bản đồ bên phải hiển thị; fallback Haversine không có geometry và không vẽ đường chim bay. Không gọi planning workflow. |
| estimate_place_cost | Tính chi phí tối đa 5 địa điểm theo người, phòng, đêm, bữa, hoặc ước lượng tiền ăn theo khu vực. `ai/tools/budget/estimate_place_cost.py` xác định địa điểm qua `PlaceDetailsTool` và chọn dữ kiện theo thứ tự lượt hiện tại, `cost_context` của lần tính trước, TripRequest. `ai/agents/budget/quote.py` gọi lại `normalize_price` và quy tắc chia phòng của Agent C, không gọi LLM hay `BudgetAgent.evaluate`. Nơi không có trong catalog được tra qua Tavily một lần cho mỗi hội thoại, nguồn lưu ở `CostContext.web_prices` và Composer diễn đạt kèm link, không cộng vào tổng catalog. `ai/orchestration/cost_response.py` dựng câu trả lời; `CostContext` nằm trong receipt `_place_lookup`. Không ghi TripRequest và không gọi planning workflow. |
| search_places | Tìm và gợi ý địa điểm, độc lập với lập lịch. `ai/tools/places/search_places.py` xác định khu vực và điểm mốc, lọc giá, giờ mở cửa rồi xếp hạng; `place_catalog.search_public_places` lọc khu vực, danh mục, tên, khoảng cách bằng SQL. Chỉ gọi embedding khi có `semantic_query`; lỗi hoặc quá 6 giây thì xếp theo `keywords`. Favorite và Travel Preferences chỉ ảnh hưởng nhóm tìm kiếm hoặc thứ tự. Khi yêu cầu theo sở thích còn chung và hồ sơ có từ hai lựa chọn, tool trả `needs=interests` để hỏi trước; `SearchContext.interest_options` giữ các ID hợp lệ cho câu trả lời. `ai/orchestration/search_response.py` dựng câu trả lời, không gọi Composer. `SearchContext` nằm trong receipt `_place_lookup` và được `chat_context.load_search_context` đọc từ lần tìm gần nhất, kể cả khi có tool khác xen giữa. Không gọi Agent B, planning workflow hay ghi TripRequest. |
| analyze_itinerary | Trả lời câu hỏi về lịch đã chấp nhận: chi phí, di chuyển, mật độ, mức phù hợp, dữ kiện về lựa chọn, điểm có thể cải thiện. `ai/tools/itinerary/analyze_itinerary.py` lấy lịch từ run hiện tại, từ bản chụp trước khi sửa, hoặc từ biên nhận gần nhất qua `chat.py:_earlier_itinerary_evidence`. `ai/planning/itinerary_analysis.py` tính bằng hàm thuần và trả facts, findings, suggestions, limitations; Composer diễn đạt. Dùng kết quả Validator đã lưu vì quy tắc hiện tại có thể khác lúc lập lịch. Không gọi Agent A/B/C, Solver, Validator hay dịch vụ giá, không ghi TripRequest hoặc workflow. |
| plan_trip | Kiểm tra các thay đổi có cấu trúc, gộp với TripRequest cũ, tiếp tục graph hoặc đọc kết quả. |
| Response Router | Dùng snapshot để hiện tối đa 3 câu đã đánh số. conversation/information dùng nguyên văn FinishDecision.reply sau kiểm tra schema. Composer chỉ nhận purpose, response_instruction, status, facts, warnings. History, rolling summary và Context Builder tiếp tục thuộc Orchestrator. Question Builder và các nhánh phản hồi code giữ trách nhiệm hiện có. |
| get_travel_information | Tool đọc weather qua Open-Meteo và web_search qua Tavily basic. Địa điểm cụ thể tái sử dụng PlaceDetailsTool/PlaceIdentityResolver; 14 thành phố của catalog dùng tọa độ cố định từ GeoNames, thành phố khác dùng geocoding Open-Meteo. Kết quả có nguồn, ngày truy xuất, warnings; timeout/quota/thiếu dữ liệu trả lỗi hoặc yêu cầu làm rõ. Không tạo Agent, database hay embedding. |
| Destination Agent A | Resolve địa danh, đề xuất candidate hoặc trả điểm đến đã chọn theo intent/authority. Một candidate không tự cấp quyền chọn thay user. |
| Constraint Planner | Dùng request và defaults tường minh để tạo TimeConstraints; không gọi LLM để tối ưu lịch hoặc tự nới ràng buộc cứng. |
| Place Agent B | Code lập nhóm từ ý định đã lưu, truy vấn catalog, lọc và xếp hạng. LLM chỉ đọc bằng chứng cho điều kiện địa điểm bắt buộc chưa xác minh được bằng dữ liệu cấu trúc. |
| Budget Agent C | Tổng hợp giá/thiếu giá và đánh giá ngân sách. Đường catalog trả BudgetEvaluation; chưa đủ giá vẫn được ghi nhận trong handoff. |
| Planning Input Builder | Tổng hợp request, constraints, B/C thành PlanningHandoff; ghi blockers/conflicts. Backend chuyển thành PlanningInput sau khi có dữ liệu di chuyển hợp lệ. |
| Planning Engine | CP-SAT giải bài toán từ PlanningInput; trả nghiệm hoặc trạng thái infeasible/partial/error và chẩn đoán. |
| Validator | Kiểm tra Itinerary với PlanningInput, trả accept/replan/ask_user/fail. Không gọi LLM để thay đổi kết quả kiểm tra. |
| Explainer | Diễn đạt kết quả đã được chấp nhận. HTTP hiện dùng AcceptedSummary trả summary_message của itinerary. |

Catalog lưu `supported_meals`, `dish_types` và `meal_service_evidence` trong `places`.
B đọc các trường này, C giao bữa phục vụ với giờ mở cửa. Script
`scripts/backfill_meal_catalog.py` bổ sung dữ liệu local có ghi nguồn và phân biệt
ước lượng, chưa biết và thông tin đã rà soát. Script không gọi LLM.
`places.experience_type` phân loại trải nghiệm hẹp hơn taxonomy. B dùng trường này để
giữ pool đa dạng, Solver và Validator dùng chung `scheduling_policy.repeat_rules`.
C có thể dùng ngân sách tham chiếu mỗi lượt của cùng nhóm tham quan cho loại
địa điểm thay thế, giữ nguyên số lượt và phân tích sở thích do LLM trả về.

Trong chat, `selected_option_id` được đối chiếu với danh sách lựa chọn đang mở.
Khi chưa lập lịch, `conversations.trip_request` giữ dữ kiện chuyến đi và
`guest_graph_snapshot.destination_consultation` giữ trạng thái tư vấn của cả tài khoản
và khách. `chat_context.load_consultation` nhận diện bản ghi này qua khóa riêng.
Nút chọn gửi `destination_option_id` cùng phiên bản hội thoại, episode và câu hỏi.
Sau khi kiểm tra các ID, runtime gọi tool trực tiếp. Câu trả lời văn bản đi qua Orchestrator.
Khi bắt đầu lập lịch, graph nhận yêu cầu và ngữ cảnh tư vấn. Checkpoint của workflow
thay thế trạng thái tư vấn trong cùng giao dịch.
Danh sách ID hỗ trợ trong prompt lấy từ định nghĩa catalog. Việc đọc PostgreSQL
để xác minh còn dữ liệu chỉ diễn ra khi tool điểm đến chạy. Lượt chào hỏi dùng
một lần gọi Orchestrator và không truy vấn catalog.
Điểm đến đã được xác minh và `itinerary_requested` là hai trạng thái riêng. Khi
người dùng đã yêu cầu lập lịch, graph tiếp tục hỏi các thông tin còn thiếu sau khi
chốt điểm đến. Nếu chỉ tư vấn, router hỏi bước tiếp theo và graph giữ điểm đến.
`LangGraphOrchestrator._collect_trip_request` dùng cùng quy tắc khi nhận yêu cầu,
khi Agent A xác định điểm đến và khi tiếp tục từ checkpoint. Agent A có thể tư vấn
trước khi biết ngày và số người. Với yêu cầu lập lịch, graph hỏi phần ngày, số người
và thông tin phòng còn thiếu theo điều kiện. Chat tự lập lịch gom phương tiện, ngân
sách và các sở thích còn thiếu theo `missing_planner_preferences` (nhịp độ, hoạt động)
trước khi Constraint Planner dựng ràng buộc từng ngày. Các câu hỏi chuyên biệt của B, C và
Planning Engine vẫn đi qua cơ chế tương tác gắn với phiên bản đầu vào.

Chat đi qua `ai/interface.py:run_turn` và `orchestrate`. Đầu vào có cấu trúc và
tool dùng chung `PlanTripService.run` và `LangGraphOrchestrator.run_turn`.
Tên node và khóa artifact `request_parser` được giữ để đọc checkpoint cũ.
Chat đưa TripRequest đã kiểm tra vào node này. HTTP có cấu trúc dùng
`StructuredInput.parse` để validate. Không có LLM parser riêng.

Trong `llm_orchestrator.orchestrate`, `clarification_answers.exact_trip_answer` chỉ
nhận câu trả lời cho `trip_request` có `question_id` và `episode_id` khớp câu đang mở.
Với số người rõ ràng hoặc “chưa biết”, code có thể tạo `initial_tool_call` cho
`AgentHarness.run`. Nếu cả nhóm nhận “chưa biết” mà thiếu số câu, `plan_trip`
giữ nguyên snapshot và yêu cầu chỉ rõ mục. Nếu chỉ khớp một phần nội dung tin nhắn,
model nhận toàn bộ tin nhắn. Mọi lời gọi vẫn đi qua cùng policy, executor,
kiểm tra binding và router. Trace `agent_runtime.continuation` đánh dấu bước
bỏ qua model. Các bước sau vẫn có thể gọi model tùy kết quả tool.

## Điểm dừng, resume và lập lại

| Tình huống | Hành vi |
| --- | --- |
| Thiếu dữ liệu có thể hỏi hoặc cần lựa chọn điểm đến | Phát câu hỏi có identity, dừng chờ; câu trả lời phải thuộc đúng request/episode/question còn hiệu lực. |
| Builder trả PlanningHandoff | Chat xử lý câu hỏi, dựng ma trận và gọi Engine khi đủ dữ liệu. Với đầu vào HTTP có cấu trúc, caller xử lý blockers/conflicts và gửi handoff_id, place_ids, endpoints cùng ma trận thời gian/khoảng cách qua `/solve`. |
| Component yêu cầu dữ liệu upstream bằng DataRequirement | Làm mới provider đứng trước nó và dựng lại output phụ thuộc; không hỗ trợ phụ thuộc tiến tùy ý. |
| Engine infeasible/partial có đề xuất nới ràng buộc | `awaiting_relaxation`; cần user chấp thuận, không tự đổi hard constraints. |
| Engine infeasible/partial không có đề xuất | Route về Places để mở rộng ứng viên theo giới hạn; đường catalog có thể dừng lại ở handoff mới. |
| Validator yêu cầu replan | budget/price_integrity/must_visit quay về Places; input_integrity quay về Constraint Planner; lỗi khác quay về Engine. |
| Validator fail hoặc lỗi kỹ thuật/schema | Ghi lỗi, kết thúc failed; không công bố final_result. Cancellation được truyền tiếp. |
| Validator accept hợp lệ và Explainer thành công | Completed, trả kết quả đã chấp nhận. |

HTTP `/run` nạp lại snapshot khi phù hợp, khóa writer và kiểm tra
`expected_transitions` nếu caller gửi. `/solve` kiểm tra handoff và route data trước
khi tiếp tục graph. `/run` từ chối chạy mới trên request đã completed/failed;
caller tạo request mới theo API. Chat nhận đích mới rõ ràng sau failed bằng
workflow và episode mới. Sửa lịch đã hoàn thành giữ workflow, đổi điểm đến
mở episode khác. Bộ đếm lượt hỏi được lưu cùng checkpoint.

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
- Chat dùng node `chat_handoff` để dựng ma trận, chạy Engine và Validator trong LangGraph.
  Sau lần thử đầu tiên, chat tự điều phối tối đa hai vòng replan, trong thời gian của tool
  `plan_trip`. `ai/planning/quality.py` ánh xạ nguyên nhân Validator ghi nhận sang Agent B hoặc
  Engine, B có dữ liệu mới thì C đánh giá lại. Mỗi nơi chỉ được gọi lại vì chất lượng một lần
  trong lượt. Lịch hợp lệ tốt nhất được giữ và công bố nếu vòng sau lỗi, hết giờ hoặc không tốt hơn.
  Khi bước làm mới không thay đổi dữ liệu, chat dừng vòng lặp. Các lần thử
  được giữ trong snapshot và chỉ lịch đã qua Validator mới được công bố. Đề xuất thay đổi
  ràng buộc cứng dùng câu hỏi xác nhận có ID. HTTP có cấu trúc tiếp tục dùng checkpoint
  handoff và điểm vào `/solve`.
- Snapshot là JSON application do Persistence lưu/nạp, không phải LangGraph
  checkpointer. Resume phải giữ counter, identity, lịch sử và tham chiếu artifact.
  Dữ liệu final resolve cũ không cấp quyền chọn; luồng tư vấn hiện tại không dùng
  hết budget làm căn cứ tự chọn điểm đến.

## Phạm vi đang triển khai

HTTP đã dùng provider thật và solver/validator; không còn endpoint mock. Các fixture
trong `ai/workflows/planning/mock_workflow.py` phục vụ test và có Engine/Validator giả.
CLI trong `ai/planning/standalone.py` chạy độc lập trên dữ liệu Markdown; cùng Engine
nhưng cách chuẩn bị input và hai phase lưu trú thuộc CLI, không suy ra HTTP có đủ
các khả năng đó. Xem [PLANNING_ENGINE.md](../ai/PLANNING_ENGINE.md).

API `/solve` nhận ma trận di chuyển từ caller; bộ ghép giá có giới hạn nêu trong
[WORKSPACE.md](../api/WORKSPACE.md). Chat cập nhật TripRequest từ sở thích hồ sơ
qua xác nhận Suggestion Card hoặc tiếp tục nextTrip. HTTP chưa streaming; graph chưa dùng native checkpointer, chưa có
automatic provider retry/reconciliation và không bảo đảm external exactly-once.

## Entry point và luồng chính

| Đường vào | Bắt đầu đọc | Vai trò |
| --- | --- | --- |
| Khởi động local/remote | `tools/dev-all.mjs`, `scripts/agent_b_qwen_local.py:configure_primary/remote_settings` | `npm run dev:all` chọn Qwen CPU và catalog PostgreSQL local, khởi động Docker, kiểm tra vector rồi warmup. `npm run dev:remote` (alias cũ `dev:all:remote`) chọn cấu hình encoder + database Supabase remote; frontend cùng dùng proxy tới backend 8001. |
| Đồng bộ catalog, kiểm tra tương thích | `scripts/sync_catalog.py`, `backend/app/db/compatibility.py` | DB local là catalog phát triển chung; bản đồ đọc qua `backend/app/api/catalog.py`. Script chỉ đọc Supabase khi được gọi. API kiểm tra cột và model embedding khi khởi động. |
| Giao diện | `frontend/src/main.tsx`, `frontend/src/app/App.tsx`, `frontend/src/app/routes.tsx` | Khởi tạo React, providers và route; trang ghép các feature. |
| Chat | `backend/app/api/chat.py:send_message`, `ai/interface.py:run_turn` | Xác thực, khóa lượt, khôi phục ngữ cảnh và gọi LLM Orchestrator. |
| Chuyến đi, chia sẻ, danh mục | `backend/app/api/workspace.py`, `backend/app/repositories/workspace.py`, `backend/app/api/catalog.py` | Chủ chuyến quản lý metadata, link và thành viên. Thành viên cùng sửa workspace theo revision. Nội dung chỉnh tay lưu riêng với artifact. |
| Workflow HTTP | `backend/app/api/workflows.py:persist_run`, `backend/app/services/workflow_factory.py:get_graph_orchestrator` | Kiểm tra quyền, nạp snapshot, gắn WorkflowPersistence và chạy graph với catalog cùng Agent C. |
| Tiếp tục lập lịch | `backend/app/api/workflows.py:solve_request`, `backend/app/services/planning.py:planning_input` | Kiểm tra ID PlanningHandoff và ma trận của caller. Dùng chung `build_planning_input` với Chat để ghép giá, điều kiện và tập địa điểm được chọn rồi chạy CP-SAT và Validator. |
| Tiến độ chat | `backend/app/api/chat.py:chat_progress`, `frontend/src/features/chat/services/chatApi.ts` | Graph báo bước đang chạy và TripRequest đã kiểm tra qua `ai/workflows/planning/progress.py`. Tài khoản hoặc phiên khách đã gửi lượt đọc dữ liệu tạm bằng mã riêng của lượt. Frontend hiển thị thông tin này trong khi chờ kết quả lưu. |
| Danh sách Chat và Trip đã lưu | `backend/app/api/chat.py:list_conversations/save_conversation_trip`, `backend/app/api/workflows.py:list_saved_trips` | Liệt kê hội thoại và Trip theo chủ sở hữu. Trip do workflow tạo là bản nháp cho tới khi người dùng lưu một artifact itinerary đã được Validator chấp nhận. |
| Discover trong Chat | `frontend/src/features/chat/components/DiscoverPanel.tsx`, `backend/app/api/places.py:discover`, `backend/app/repositories/place_catalog.py:discover_places` | Đọc Trip đã lưu và truy vấn catalog theo Location của profile hoặc tọa độ được người dùng cho phép. |
| Python nội bộ | `ai/interface.py:build_orchestrator`, `ai/workflows/planning/graph_workflow.py:LangGraphOrchestrator.run_turn` | Lắp component theo cấu hình và chạy một lượt. `run` là adapter tương thích. |
| Kiểm thử Planning độc lập | `scripts/test_planning_engine.py`, `ai/planning/standalone.py:execute_run` | Đọc mock Markdown, lọc ID trước khi dựng PlanningInput, chạy CP-SAT hai phase và validator độc lập; không cần graph, backend hoặc DB. |
| Tiếp tục từ PlanningHandoff | `ai/workflows/planning/graph_workflow.py:_finish_handoff`, `ai/planning/handoff_adapter.py:build_planning_input` | Chat tiếp tục từ handoff hiệu lực sau khi graph kết thúc phần A/B/C. Adapter dựng PlanningInput và ma trận, Engine chạy CP-SAT một lần, Validator kiểm lịch trước khi công bố. Caller độc lập có thể dùng `ai/interface.py:plan_handoff`. |

Chat qua `ai/interface.py:run_turn` và đầu vào có cấu trúc cùng gọi `LangGraphOrchestrator.run_turn`. Các node LangGraph trong `graph_workflow.py` kiểm tra output theo contract và lưu artifact qua `WorkflowPersistence.save` nếu có DB. Graph gọi `WorkflowPersistence.finish_graph` khi dừng để ghi trạng thái và snapshot cùng nhau. Thứ tự thông thường là kiểm tra TripRequest → Destination → Constraint Planner → Places → Budget → Planning Input Builder → Engine → Validator → Explainer. `_route` có thể quay về bước trước hoặc dừng chờ dữ liệu. Chat dựng ma trận khi handoff sẵn sàng. Workflow HTTP có cấu trúc chờ caller gửi ma trận qua `/solve`.

## Trách nhiệm và quyền cập nhật

| Module | Trách nhiệm cần theo dõi |
| --- | --- |
| `shared/taxonomy.py` | Sở hữu 12 mã taxonomy catalog, nhãn, alias, quy tắc đối chiếu sở thích và tương thích snapshot. Các bước truy xuất và lập lịch giữ taxonomy chính, tag phụ và vai trò hoạt động trong các trường riêng. |
| `shared/contracts.py` | Hợp đồng `TripRequest`, `WorkflowState`, câu hỏi, câu trả lời, episode và provenance. `TripRequest.clear_declined_values`, `daily_days` và `RequestMeta.normalize_decisions` còn chuẩn hóa dữ liệu cũ, suy ra collection state, `missing_fields` và `parser_status` khi validate. |
| `backend/app/api/chat.py`, `backend/app/services/chat_context.py`, `ai/orchestration/context.py` | `send_message` kiểm tra phiên bản và câu hỏi. `resume_context` khôi phục tham chiếu cho client. `TurnContext.model_input` chuẩn bị ngữ cảnh cho Orchestrator. |
| `ai/orchestration/llm_orchestrator.py`, `ai/tools/registry.py`, `ai/orchestration/tool_policy.py`, `ai/agents/tools/__init__.py` | `orchestrate`, đăng ký `ToolDefinition`/`ToolSpec`, `ChatToolPolicy`, `ToolRegistry` và `ToolExecutor`. `ai/schemas/trip_tools.py` chứa schema tool lập lịch/tư vấn. |
| `ai/tools/itinerary/plan_trip.py`, `ai/tools/destination/recommend_destination.py`, `ai/tools/itinerary/result.py` | Handler lập lịch, handler tư vấn dùng Agent A, và `project_result` chiếu dữ kiện đã kiểm tra. Binding theo lượt giữ kết quả có thẩm quyền cho router và `read_result`. |
| `ai/workflows/planning/service.py`, `ai/workflows/request_updates.py` | `PlanTripService.update/run/solve` và `apply_changes`, dùng chung cho lập lịch, sửa lịch qua action và API có cấu trúc. |
| `ai/schemas/request_schema.py`, `ai/workflows/planning/answers.py` | Schema và từ vựng cho giá trị mới do model gửi; chiếu câu hỏi tương tác và kiểm tra câu trả lời theo option/action đã phát hành. Không sửa giá trị model để vượt kiểm tra. |
| `ai/orchestration/response_router.py`, `ai/workflows/clarification/clarification_questions.py`, `ai/orchestration/composer.py` | `route_response`, `prepare_question`, `render_question` và `compose`. |
| `ai/tools/places/get_place_details.py`, `ai/schemas/place_contracts.py`, `ai/orchestration/place_response.py` | Xác thực selector theo context, nhận kết quả đọc typed và hiển thị dữ kiện cùng trường thiếu, nguồn, trạng thái xác minh. |
| `backend/app/services/catalog_place_reader.py`, `place_identity_resolver.py`, `chat_context.py` | Reader mở phiên đọc riêng và dùng đường đọc PK chung với API catalog. Resolver tra đúng danh tính trong catalog. Chat giữ tham chiếu và nhóm lựa chọn trong JSON receipt của hội thoại. |
| `ai/workflows/planning/graph_workflow.py` | `GraphRun`, lập lịch qua `_route`, invalidation, kiểm tra/lưu output tại `_node` và `_save`, xử lý kết quả tại `_outcome`, vòng đời lượt và resume tại `run_turn/_execute`. |
| `ai/workflows/planning/workflow_state.py` | `WorkflowRun`, `StateMachine.update/fail/issue_question/clarify`: validate transition, tạo checkpoint, quản lý trạng thái câu hỏi và giới hạn lượt hỏi. |
| `ai/agents/recommendation/search_plan.py`, `agent.py`, `backend/app/repositories/place_catalog.py` | `build_groups` dùng ý định đã lưu và nhu cầu từng ngày. `GoogleRecommendationAgent.find_initial` truy xuất, kiểm tra và chọn điểm. `PlaceCatalog` đọc PostgreSQL và khoảng cách vector. Factory HTTP và `ai/interface.py:build_orchestrator` gắn các thành phần. |
| `ai/planning/engine.py`, `solvers/cp_sat.py`, `validator.py` | `CPSATPlanningEngine` và `ItineraryValidator` thực thi tối ưu và kiểm định qua CatalogGraph. `mock_data.py` chỉ phục vụ adapter kiểm thử, `standalone.py` sở hữu hai phase và logging độc lập. |
| `ai/agents/recommendation/features.py`, `ai/planning/handoff_adapter.py` | `verify_features` kiểm tra bằng chứng theo phạm vi. Adapter chỉ chuyển ID đã xác minh và đủ điều kiện giá sang `PlanningInput.required_place_groups`. CP-SAT và Validator kiểm tra số địa điểm khác nhau. |
| `ai/agents/budget/contracts.py:confirmed_lodging_nights`, `hotel_prices.py`, `ai/workflows/planning/planning_handoff.py` | Agent C và tương tác ngân sách dùng chung số đêm hiệu lực. Ưu tiên lựa chọn không cần lưu trú, số đêm trong TripRequest, câu trả lời tương tác còn hiệu lực, rồi mặc định số ngày trừ một. Giá trị mặc định không ghi đè TripRequest và được tính lại khi đổi ngày. Agent C lấy yêu cầu phân phòng cấp chuyến đi từ phân tích sở thích và tính phương án cho từng sức chứa tham chiếu. Handoff chuyển phương án, khoảng giá, điểm và lineage sang adapter lập lịch. |
| `ai/planning/handoff_adapter.py`, `ai/planning/routing_matrix.py`, `shared/planning_endpoints.py` | Adapter đối chiếu endpoint chỉ định với pool và `endpoint_locations`. Provider dựng hai ma trận cho vị trí thực. Adapter bổ sung đầu mở vào ma trận mô hình. Hợp đồng chung xác định endpoint mặc định cho Engine, extraction và Validator. |
| `ai/planning/engine.py`, `solvers/cp_sat.py`, `validator.py` | `CPSATPlanningEngine` thực thi Protocol Engine hiện có. Builder sở hữu biến, circuit, ràng buộc và objective mục 7.3. `ItineraryValidator` tính lại từ input và output. `standalone.py` sở hữu hai phase và logging cho CLI. |
| `ai/planning/neighborhoods.py`, `solvers/alns.py` | Với chuyến từ 50 node, `RouteSearch` tìm địa điểm, ngày, thứ tự, quán và khách sạn bằng ước lượng utility. `search_routes` dựng mô hình CP-SAT thu gọn để xếp giờ và kiểm mọi ràng buộc cứng. Chỉ nghiệm CP-SAT xác nhận được trả về, nếu không Engine chạy các pha trên mô hình đầy đủ. Dưới 100 node, `seed_full_model` chuyển nghiệm này thành điểm xuất phát cho các pha CP-SAT. Chính sách đường đi theo phương tiện nằm ở `scheduling_policy.ROAD_POLICIES`. |
| `ai/planning/scheduling_policy.py`, `constraint_planner.py`, `objectives.py` | Sở hữu khung khả dụng 08:00–22:00 mặc định, ưu tiên bữa/khách sạn, policy pace và chuẩn hóa điểm. Rest được Solver phân bổ trong gap hợp lệ; extraction xuất `departure_time` và `time_blocks`, Validator tính lại độc lập. Không ép check-in đứng cuối hoặc ép ngày kết thúc muộn. Chi tiết tại `docs/ai/PLANNING_SCHEDULING_POLICY.md`. |
| `backend/app/services/workflow_factory.py`, `ai/workflows/planning/planning_response.py` | Factory chat bật phần tiếp tục từ PlanningHandoff. Orchestrator lưu PlanningInput hiệu lực trong snapshot, cùng artifact lịch, kết quả Validator và attempt. Module trình bày dùng tên địa điểm và giờ từ lịch đã kiểm để soạn tin nhắn. Các caller yêu cầu checkpoint dừng ở bước đã chọn. |
| `backend/app/services/persistence.py` | `WorkflowPersistence`: giao dịch phát/nhận câu hỏi, artifact, projection, đối chiếu canonical DB với graph, JSON `GraphRun` snapshot và nạp lại. `backend/app/repositories/clarifications.py` giữ dữ liệu episode/câu hỏi/câu trả lời; `backend/app/repositories/workflows.py` giữ request projection. |

`TripRequest` không có một nơi ghi duy nhất: `request_updates.apply_changes` gộp các thay đổi từ tool, `clarification_answers.accept_answer`, `trip_request_defaults.apply_trip_defaults`, `destination_resolution.apply_resolved_destination` và `turns.seed_after_failed` tạo bản cập nhật theo từng tình huống; graph quyết định khi nào áp dụng và lưu artifact; validators trong contract chuẩn hóa/kiểm tra khi `model_validate`. Khi điều tra giá trị bị đổi, bắt đầu từ nguồn cập nhật phù hợp rồi theo `meta.field_sources`, `field_decisions`, selection provenance và artifact ID. Không suy nguồn từ giá trị đơn lẻ.

### Giao dịch và checkpoint

- Graph quyết định route, invalidation và bộ đếm thực thi. `StateMachine.update` kiểm tra từng chuyển trạng thái, giữ checkpoint trong bộ nhớ và ghi log khi bật trace.
- `WorkflowPersistence.graph_transaction` dùng lại savepoint của `PlanTripTool.execute` hoặc `PlanTripService.solve`, hoặc mở savepoint cho lời gọi graph trực tiếp. Khi solve, việc lưu `PlanningInput` và chạy tiếp graph nằm trong cùng savepoint để có thể dùng lại handoff nếu bị hủy.
- Trong lượt graph, `ClarificationRepository` vẫn khóa và ghi episode, câu hỏi, câu trả lời và bộ đếm ngay khi phát sinh. Các thao tác repository độc lập vẫn đồng bộ snapshot ngay.
- `finish_graph` ghi projection và snapshot chứa toàn bộ checkpoint trong cùng một UPDATE, đối chiếu với dữ liệu chính thức trong DB và gắn liên kết hội thoại. Nếu tool từ chối câu trả lời sau khi ghi, savepoint hoàn tác cả lượt xử lý của tool. `Database.session` quản lý commit cuối của HTTP. `load_graph` kiểm tra lại identity, lịch sử và bộ đếm khi resume.
- Chat dùng khóa `input_id` và khóa hội thoại. Khóa lượt độc lập tiếp tục có hiệu lực khi workflow commit checkpoint tìm kiếm bổ sung. Gửi lại cùng `input_id` và nội dung sẽ nhận phản hồi đã lưu.
- Lịch sử chat lấy ảnh chụp TripRequest từ biên nhận đã lưu của từng lượt. Frontend so sánh các trường hiển thị giữa hai lượt và gắn thẻ thông tin mới thành một mục riêng trước phản hồi tương ứng.
- Phản hồi trả lịch trình dùng phần hiển thị đã tạo từ lịch được Validator chấp nhận, kể cả lượt `read_result` xem lại lịch cũ. `TurnResult.itinerary_card` đánh dấu các lượt này; Composer không nhận các dòng lịch từng ngày. Biên nhận gắn phần hiển thị với đúng phản hồi. Checkpoint cung cấp phần hiển thị theo ID lịch cho biên nhận cũ.

## Ma trận định tuyến từ PlanningHandoff

Catalog giữ ghim gốc trong `latitude`, `longitude` và điểm tiếp cận đường bộ
trong `routing_latitude`, `routing_longitude`, `routing_label`. Ba trường sau
phải có đủ hoặc cùng trống. Khi chuẩn bị DB local, `data/road_access.json` bổ sung
các điểm đã rà soát. B truyền `location.road_access` và giữ ứng viên được xác định
là điểm đón trả. Adapter dùng tọa độ tiếp cận cho OSRM. Một bến tàu có thể làm đầu
chặng mà không thỏa yêu cầu tham quan đảo hay thay thế vé chung.

Engine lưu `road_access_points` cho các điểm đã xếp và đầu chặng trong Itinerary.
Validator đối chiếu với PlanningInput. Bản đồ dùng các điểm này để tải tuyến,
vẫn vẽ ghim ở vị trí gốc. Các chặng tàu chưa được mô hình hóa. Cờ
`visit_includes_cable_car` đánh dấu điểm có thời gian tham quan đã gồm cáp treo hai chiều.

Ngân sách lập lịch mặc định tính lưu trú, ăn uống, tham quan và hoạt động. LLM Orchestrator ghi nhận yêu cầu tính cả di chuyển và request giữ nguyên giá trị đó. Hệ thống vẫn lập lịch với ba nhóm được hỗ trợ, rồi `response_router.py` thêm thông báo chi phí chưa bao gồm tiền di chuyển. Orchestrator chỉ dừng khi ngân sách chỉ dành cho di chuyển. Agent C phân bổ giữa ba nhóm đủ điều kiện theo nhu cầu và ưu tiên. Adapter chuyển phạm vi và số tiền của cả nhóm sang Engine. Engine ghi các nhóm được cộng trong `Itinerary.budget_cost_categories`, Validator đối chiếu lại từ PlanningInput và persistence giữ trường này trong artifact. API trả phạm vi từ artifact đã lưu. Lịch lịch sử có thể thiếu trường này, khi đó giao diện dùng nhãn tổng trong phạm vi chung. Ma trận tuyến đường phục vụ thời gian, khoảng cách và phương tiện.

Adapter lấy một phương tiện nội vùng từ yêu cầu. Orchestrator hỏi lại khi thiếu hoặc mơ hồ. Nếu caller bỏ qua cả hai ma trận, Adapter dùng `OSRMRoutingMatrix` trong `ai/planning/road_routing.py`. Provider kiểm tra tọa độ, giữ riêng từng chiều, đổi giây sang phút và làm tròn lên theo đơn vị contract. Với `NoSegment`, provider cô lập tọa độ chưa snap được và thử lại phần còn lại. Các chặng chưa xác định do lỗi snap, lỗi dịch vụ hoặc thiếu số liệu hợp lệ có thể dùng Haversine với provenance `ESTIMATED`. Kết quả xác nhận không có tuyến và tọa độ không hợp lệ giữ ô `null`. CP-SAT chặn các cạnh đó, kể cả cạnh qua khách sạn được chọn. Validator bác lịch sử dụng cạnh bị chặn. Khi khách đổi phương tiện, graph invalidate các artifact phụ thuộc, gồm handoff, ma trận trong PlanningInput và lịch.

`AISettings.build_routing_provider` sở hữu cấu hình máy chủ `OSRM_BASE_URL`, `OSRM_WALKING_BASE_URL`, `OSRM_BICYCLE_BASE_URL`, `OSRM_MOTORBIKE_BASE_URL` và timeout. Factory backend và entry point AI truyền factory này vào graph. Ô tô, đi bộ và xe đạp dùng graph tương ứng. Xe máy dùng Haversine khi thiếu graph xe máy. Phương tiện công cộng dùng Haversine với tốc độ, hệ số khoảng cách và thời gian chờ riêng. Cả hai nguồn dữ liệu đi bộ áp dụng giới hạn 15 km/ngày. OSRM provider chia ma trận lớn thành các khối tối đa 100 tọa độ, giới hạn khoảng một yêu cầu/giây theo host trong tiến trình và cache kết quả hợp lệ 30 phút. Ngân sách thời gian gọi OSRM cho một ma trận là 40 giây.

Triển khai OSRM local ở `compose.osrm.yaml` dùng bốn graph riêng trên dữ liệu toàn Việt Nam;
`scripts/osrm-local.ps1` tải/kiểm checksum và điều phối chuẩn bị, `docker/osrm/prepare.sh`
dựng dữ liệu MLD, `docker/osrm/motorbike.lua` sở hữu profile xe máy. Xem
[hướng dẫn OSRM local](../ai/OSRM_LOCAL.md). Chat giữ nguyên số liệu OSRM khi chỉ thiếu
geometry; khoảng cách/thời gian và khả năng vẽ bản đồ là hai dữ kiện riêng. Khi dùng
ước lượng do thiếu dịch vụ hoặc graph, nội bộ vẫn lưu HAVERSINE và giao diện giải thích
"ước tính theo vị trí hai điểm, chưa xác minh theo đường bộ".
Provider bỏ nhịp giới hạn của demo server cho địa chỉ loopback của Docker local;
các server từ xa tiếp tục dùng giới hạn theo host.

Caller kiểm thử offline có thể truyền `routing_provider=HaversineRoutingMatrix(mode="car", speed_kmh=35)` hoặc provider khác theo `RoutingMatrixProvider`. Adapter đối chiếu phương tiện với cả hai ma trận. Engine và Validator đối chiếu với ràng buộc từng ngày. Itinerary ghi ID hai đầu, phương pháp, thời gian và khoảng cách của từng chặng đã chọn vào artifact đã kiểm tra. Endpoint chỉ định cần tọa độ trong pool hoặc `endpoint_locations` khi dùng provider. Caller cũng có thể cung cấp cặp ma trận chứa ID tương ứng.

Trong `PlanningInput`, endpoint trống từ ngày nhận đến ngày trả phòng dùng khách sạn do CP-SAT chọn. Những ngày ngoài kỳ lưu trú dùng đầu mở khi người dùng để trống. Chỉ ma trận mô hình có hàng và cột 0 cho đầu mở. Itinerary ghi `null` cho thời gian di chuyển qua các đầu này và tổng di chuyển chỉ cộng các chặng có dữ liệu định tuyến. `plan_handoff` gọi Engine một lần rồi chuyển kết quả sang Validator.

## Bằng chứng giá và vé dùng chung

Agent C lưu kết quả đánh giá và dữ kiện dùng để chọn giá. Adapter sao chép bằng chứng và khoảng chuẩn hóa vào `PlanningInput.price_snapshots` theo ID địa điểm. Engine chuyển snapshot sang Itinerary. Validator đối chiếu chi phí của từng hoạt động với khoảng giá theo nhóm và với số đêm đã lập lịch. PostgreSQL lưu bằng chứng trong artifact JSON bất biến và chi phí dự toán trong projection. API tải lại artifact đã chấp nhận.

`plan_trip` ghi giới hạn giá theo dịch vụ và đơn vị trong `TripRequest.price_limits`. Agent B giữ ứng viên có thể đáp ứng mục tiêu. Agent C đối chiếu giá đã chuẩn hóa và ghi kết quả theo ID điều kiện và ID ứng viên. Solver và Validator đối chiếu lại đơn vị, phạm vi dịch vụ và cận trên từ snapshot.

Với `TripRequest.meal_requirements`, Constraint Planner chiếu nhu cầu sang các cửa sổ bữa ăn theo ngày và giới hạn chuyến đi. Agent B và C dùng cửa sổ này để kiểm giờ phục vụ. Handoff giữ ID quán đã phân giải và Adapter chuyển điều kiện quán, bữa và ngày cho Solver và Validator.

### Sửa lịch trình đã chấp nhận

Mọi yêu cầu sửa đi qua `plan_trip` với action `itinerary_modification` và chạy cùng graph với lập lịch mới. Điều kiện lâu dài nằm trong TripRequest, gồm `visit_requirements` cho ngày, buổi, giờ và thời lượng của một điểm. Phần giữ nguyên và phần thay chỉ có hiệu lực trong lượt sửa, thuộc `keep` và `replace` của [PlanTripArgs](../../ai/schemas/trip_tools.py).

| Việc cần xem | Điểm vào |
|---|---|
| Đối chiếu `keep`, `replace` với lịch cũ, lưu và khôi phục lịch cũ, câu nêu nguyên nhân | [itinerary_edit.py](../../ai/workflows/planning/itinerary_edit.py) |
| Bắt đầu và kết thúc lượt sửa, chọn bước phải chạy lại | `_start_edit`, `_finish_edit`, `_edit_dependency` trong [graph_workflow.py](../../ai/workflows/planning/graph_workflow.py) |
| Quy tắc dùng chung cho Solver và Validator | [itinerary_edits.py](../../ai/planning/itinerary_edits.py) |
| Ràng buộc và chẩn đoán xung đột | `add_edit_constraints`, `explain_conflict` trong [cp_sat.py](../../ai/planning/solvers/cp_sat.py) |

Graph lưu bản chụp của lịch đã chấp nhận trong `GraphRun.edit` trước thay đổi đầu tiên. Nếu lượt sửa không cho ra lịch hợp lệ, graph trả lại bản chụp rồi mới ghi checkpoint, nên TripRequest và lịch cũ vẫn có hiệu lực. `TurnResult.edit_failure` mang nguyên nhân cho Response Router. Nếu lượt sửa cần hỏi người dùng, bản chụp được giữ đến khi có kết quả. Khi bữa ăn bắt buộc không vừa khung giờ, `_ask_about_meal_times` hỏi khách bỏ bữa hay đổi giờ. `keep` và `replace` gửi lúc câu hỏi đang mở được giữ trong `GraphRun.edit`.

### Ý định tìm kiếm và phạm vi điều kiện

Orchestrator gửi `preferences.taxonomy_interests` cùng sở thích khi gọi `recommend_destination` hoặc `plan_trip`. Mỗi mục giữ văn bản, mã taxonomy, dịch vụ, truy vấn, nguồn và mức bắt buộc. `TurnContext` sinh danh sách mã từ schema. `ServiceTag.cafe` khớp loại `cafe`, `coffee_shop` hoặc nhãn mở đầu “Quán cà phê ” trong mô tả của catalog. Thứ hạng embedding chỉ phục vụ tìm kiếm. Với checkpoint cũ thiếu ánh xạ, B dùng sở thích mềm làm truy vấn cùng nhóm mặc định.

Graph chọn bước chạy. `additional_constraints.type` và `scope` mô tả điều kiện, không cho model chọn tên hàm thực thi. Agent A xử lý vùng. B kiểm loại điểm cần tránh và `place_feature` cho hoạt động, bữa ăn, lưu trú, dịch vụ hoặc mọi địa điểm. Các trường giá, bữa ăn, thời gian và số phòng dùng hợp đồng chuyên biệt. Sửa tổng ngân sách trong luồng tương tác giữ tập ứng viên nếu đầu vào B không đổi và đánh giá lại C.

Mỗi lượt graph có tối đa một lần đọc mô tả cho tối đa 8 địa điểm, thêm một lần sửa khi sai hợp đồng. Thiếu bằng chứng được coi là chưa xác minh. Tìm bổ sung không cấp thêm lượt LLM. Với `all`, loại điểm chưa đạt trong đúng phạm vi. Với `at_least`, giữ tập ID đạt và số điểm tối thiểu đến Solver. Graph quản lý giới hạn ứng viên và danh sách ID loại trừ.

Agent C xác định giá và phạm vi vé chung từ [price_rules.py](../../ai/agents/budget/price_rules.py), Adapter chuyển sang `PlanningInput.shared_passes`, Engine và Validator tính tiền một lần theo kỳ hiệu lực. Planning Handoff ghi rõ ứng viên có vé chung chưa đủ giá hoặc phải đi tàu. Adapter lọc điểm tùy chọn và chặn điểm bắt buộc trước Solver. Orchestrator giải thích nguyên nhân và xác nhận thay đổi danh sách bắt buộc qua câu hỏi có ID. Xem hợp đồng và giới hạn tại [PLANNING_CONTRACTS.md](../ai/PLANNING_CONTRACTS.md).

## Bắt đầu điều tra theo triệu chứng

| Vấn đề | File/hàm đọc trước |
| --- | --- |
| Chọn sai tool hoặc gọi nhiều lần | `ai/orchestration/llm_orchestrator.py:orchestrate`, `ai/orchestration/tool_policy.py:ChatToolPolicy`, `ai/agents/runtime/harness.py:AgentHarness.run`. |
| Gộp sai câu trả lời hoặc gửi lại sau reload | `ai/workflows/clarification/clarification_answers.py:validate_bindings/accept_answer`, `backend/app/services/chat_context.py:resume_context`, `frontend/src/features/chat/services/useChatTurn.ts:useChatTurn`. |
| Đã có lịch nhưng phản hồi sai trạng thái | `ai/tools/itinerary/result.py:project_result`, `ai/orchestration/response_router.py:route_response`. |
| Giá trị `TripRequest`, `missing_fields` hoặc nguồn dữ liệu sai | `shared/contracts.py:TripRequest.clear_declined_values/daily_days/should_ask`, `RequestMeta.normalize_decisions`; sau đó hàm tạo cập nhật tương ứng ở bảng trên. |
| Câu hỏi lặp, answer sai hoặc hết lượt hỏi | `ai/workflows/planning/workflow_state.py:StateMachine.issue_question/clarify`, `ai/workflows/clarification/clarification_answers.py:accept_answer`; nếu có DB, `WorkflowPersistence.issue_question` và `ClarificationRepository.issue/answer`. |
| Route, replan, invalidation hoặc retry sai | `ai/workflows/planning/graph_workflow.py:LangGraphOrchestrator._route/_node/_invalidate/_outcome`. |
| Resume, snapshot hoặc artifact lệch DB | `backend/app/services/persistence.py:WorkflowPersistence.load_graph/finish_graph/_validate_canonical/graph_transaction`, `graph_workflow.py:LangGraphOrchestrator.run_turn/_execute` và `backend/tests/test_checkpoint_batch.py`. |
| Chat và đầu vào có cấu trúc khác nhau | `backend/app/api/chat.py:send_message`, `backend/app/api/workflows.py:persist_run`, `backend/app/services/workflow_factory.py`, `ai/interface.py:run_turn`. |
| UI, route hoặc dữ liệu frontend | `frontend/src/app/routes.tsx`, trang tại `frontend/src/pages/`, feature tại `frontend/src/features/`, `frontend/src/services/api/client.ts`. |
| Calendar và Itinerary | `frontend/src/features/itinerary/components/TripSchedule.tsx` → `services/workspaceService.ts`. Cả hai dùng query workspace theo chuyến và tài khoản; Calendar giữ bản nháp đến Save, Itinerary đọc dữ liệu đã lưu. `CalendarBoard.tsx` chỉ hiển thị và xử lý kéo thả. |
| Bản đồ trong chi tiết chuyến đi | `frontend/src/pages/TripPage.tsx` → `SavedTripDetail.tsx` / `TripDetailRedesign.tsx` → `TripWorkspace.tsx` → `TripMapPanel.tsx`. `SavedItineraryMap` đọc snapshot lịch đã lưu; `SavedTripMap` đọc `GET /api/v1/trips/{trip_id}/map` cho workspace chỉnh tay. `features/map/components/TripMap.tsx` chỉ hiển thị dữ liệu được truyền vào. |

Với lỗi theo một run cụ thể, dùng quy trình trace trong `AGENTS.md` trước khi đọc log thô.

## Phần frontend còn áp dụng

Khi người dùng chọn Save as trip, API khóa hội thoại, đối chiếu revision và ID artifact của lịch hiện hành, rồi ghi `trips.saved_itinerary_id`. Danh sách Trips dùng `GET /trips?scope=library` để lấy chuyến tạo thủ công, chuyến đã lưu và chuyến người dùng tham gia. Danh sách bỏ qua bản nháp tự tạo trong Chat (`is_chat_draft`). Bộ lọc `saved_only=true` vẫn chỉ lấy lịch đã lưu của chủ sở hữu. Khi tải lại một Trip đã lưu, API dùng artifact được tham chiếu để đọc lịch và tên địa điểm lịch sử. Lịch mới do workflow tạo có thể tiếp tục xuất hiện trong Chat, người dùng chọn Save updated itinerary để cập nhật tham chiếu của Trip. API hội thoại cho phép đổi tiêu đề và xóa cuộc hội thoại cùng tin nhắn, giữ Trip đã lưu và các artifact của workflow.

Chủ chuyến mở bản đã lưu theo mặc định. `SavedTripSection` mở trình sửa ngay trong từng tab Itinerary, Calendar và Trip preferences bằng nút Edit của tab; không có chế độ Edit workspace chung. Thành viên mở workspace trực tiếp. `WorkspaceView.has_activity_overrides` cho biết đã có lịch chỉnh tay, kể cả khi người dùng xóa hết hoạt động. Calendar, Itinerary và Map đọc lịch chỉnh tay sau khi lưu và khi tải lại; khi chưa chỉnh tay, chúng hiển thị lịch đã lưu. Chỉnh tay và lưu lịch từ Chat là hai thao tác riêng.

Frontend dùng React, TypeScript, Vite, React Router, TanStack Query và Zustand. `app/` giữ router/providers; `pages/` ghép feature; `features/` giữ UI và nghiệp vụ theo domain; `components/` và `hooks/` ở gốc dành cho phần dùng chung; `services/api/` là HTTP client. Giữ trạng thái UI cục bộ ở component, dữ liệu server trong TanStack Query và trạng thái client chia sẻ trong store khi cần. Feature gọi API qua service/hook; phần dùng chung không phụ thuộc ngược vào page/feature. Đây là nguyên tắc điều hướng, không phải bảo đảm mọi file hiện tại đều tuân thủ.

Tab Map dùng chung component MapLibre/OpenFreeMap cho kết quả thật và dữ liệu mẫu. `SavedItineraryMap` dựng điểm từ tên/tọa độ của artifact đã lưu, giữ ngày trống, điểm ghé lại, điểm thiếu tọa độ và các đầu ngày thực; không đọc thay bằng lịch chỉnh tay. `SavedTripMap` nhóm điểm theo ngày thực trong workspace cho màn hình chỉnh sửa. Truy vấn catalog và tùy chọn lịch mẫu chỉ áp dụng cho `TripMapPanel` khi thiếu dữ liệu chuyến đi. `TripMap` sở hữu tương tác bản đồ, bộ lọc và selection. Dữ liệu `trip.mapData` được caller cung cấp ưu tiên hơn catalog mặc định. Component bản đồ không gọi agent/LLM hoặc tự lập lịch.

`TripMapPanel` dùng `features/trip/map/useTripRoutes.ts` để tải và lưu tạm hình học tuyến. `roadRoutes.ts` dùng tọa độ `roadAccess` cho yêu cầu tuyến và giữ tọa độ gốc của ghim. Nếu artifact có dữ liệu theo chặng, bản đồ chỉ tải hình học cho chặng OSRM đã lưu theo máy chủ, profile và các tùy chọn trong provenance. Chặng Haversine giữ nét chấm nối thẳng hai điểm kèm chú thích ước tính, không gọi OSRM để vẽ. Trình duyệt giới hạn khoảng một yêu cầu mỗi giây trong mỗi tab. Máy chủ OSRM cần hỗ trợ CORS. `VITE_OSRM_BASE_URL` ở thư mục gốc áp dụng cho bản đồ chưa có provenance, mặc định là máy chủ demo công cộng. Số liệu di chuyển của lịch đã lưu lấy từ artifact. [OSRM Route](https://project-osrm.org/docs/v5.24.0/api/#route-service)

`features/place/components/PlaceDetailsMap.tsx` ghép `TripMap` với `PlaceDetailPanel` trên Map của chuyến đi. `TripMap` hiển thị thẻ xem nhanh trên ghim và phát `onOpenPlaceDetails`. `ExploreView` giữ một khung chi tiết chung cho thẻ trong danh sách và thẻ xem nhanh trên ghim. Khung nằm ở cột danh sách để bản đồ bên phải giữ trạng thái khi mở hoặc đóng chi tiết. Khung chi tiết đọc catalog theo đúng ID qua `features/place/services/mapPlaceService.ts:fetchPlaceDetail`.

Explore dùng cùng `public.places`, bộ đọc `features/place/services/mapPlaceService.ts`, bộ chuyển đổi `features/place/services/catalogAdapters.ts` và cache catalog theo khu vực với Map của chuyến đi. Bộ đọc gọi `GET /api/v1/place-catalog` (projection `areas`, `index`, `map`, phân trang ổn định theo `place_id`, lọc nhiều `area_id`) và `GET /api/v1/places/{place_id}` cho chi tiết. `backend/app/repositories/place_catalog.py:read_map_catalog` sở hữu truy vấn và danh sách cột công khai; session backend theo `DATABASE_URL` của profile đã chọn, không đọc catalog qua Supabase client trình duyệt. Supabase client tiếp tục phục vụ Auth. Thẻ và ghim dùng cùng `place_id`, tọa độ và phân loại; `usePlaces.ts` sở hữu truy vấn. Khung nhìn theo điểm đến dùng chung nằm trong `features/map/destinationViews.ts`. Saved places đọc và ghi qua API `/api/v1/saved-places` theo tài khoản đăng nhập.

## Tài liệu chi tiết

- [TRAVEL_INFORMATION.md](../ai/TRAVEL_INFORMATION.md): tool thời tiết/web, hợp đồng Composer và cấu hình miễn phí.
- [llm_orchestrator_version1.md](../ai/llm_orchestrator_version1.md): baseline Orchestrator/Composer trước thay đổi.
- [CLARIFICATION_POLICY.md](../ai/CLARIFICATION_POLICY.md): provenance, thẩm quyền chọn destination, bộ đếm, lifecycle và tương thích.
- [CHAT.md](../api/CHAT.md): API hội thoại, identity, idempotency và log.
- [WORKSPACE.md](../api/WORKSPACE.md): API chuyến đi và payload `/run` → `/solve`.
- [PLANNING_ENGINE.md](../ai/PLANNING_ENGINE.md): CLI CP-SAT độc lập, mô hình, giả định khách sạn và log.
- [Database.md](Database.md): schema, sở thích, quan hệ và quyền dữ liệu.
- [testing.md](../testing.md): kiểm thử, mock và lịch trình mẫu.
