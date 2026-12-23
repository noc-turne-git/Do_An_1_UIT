# Long-term Memory cho sở thích du lịch của Travelio

Kết quả triển khai, lệnh chạy và các ca đã xác minh nằm trong [Báo cáo nghiệm thu](TRAVEL_PREFERENCES_MEMORY_ACCEPTANCE.md). Các mục audit bên dưới ghi lại hiện trạng trước triển khai. Hai migration triển khai thực tế là `20261222_profile_preferences` và `20261222_trip_pref_ledger`. Backend lưu trạng thái đề xuất ở `trips.preference_ledger` và chỉ giữ ID offer trong checkpoint. Profile API trả inventory typed và revision từng path để hai cập nhật độc lập vẫn có thể được lưu.

Audit source và thiết kế triển khai `manage_travel_preferences`. `profiles.preferences` là nguồn chuẩn của hồ sơ dài hạn. Sở thích hồ sơ chỉ vào TripRequest qua Suggestion Card đã xác nhận. Chuyến dự kiến `nextTrip` có luồng tư vấn và xác nhận riêng. Phần audit mô tả code hiện tại. Các phần sau mô tả thiết kế và công việc triển khai.

Tài liệu liên quan gồm [Thiết kế 12 Business Tools](../tools/Travelio_Thiet_ke_12_Business_Tools%20%281%29.pdf), trang 13–14, [bản đồ kiến trúc](../architecture/Architecture.md), [schema](../architecture/Database.md), [Short-term Memory](SHORT_TERM_MEMORY.md) và [Long-term Memory](LONG_TERM_MEMORY.md).

## 1. Audit onboarding, hồ sơ và persistence

### Từ đăng ký đến lần lưu đầu tiên

1. `RegisterModal.handleSubmit` gọi `register`. Auth store gọi Supabase `signUp`, gửi tên trong metadata và xử lý trường hợp cần xác nhận email. Trigger trên `auth.users` tạo profile theo ID tài khoản. Migration tên tách các khóa tên cũ ra cột riêng và giữ các khóa sở thích khác. [RegisterModal.tsx:72](../../frontend/src/features/auth/components/RegisterModal.tsx#L72), [useAuthStore.ts:53](../../frontend/src/features/auth/store/useAuthStore.ts#L53), [canonical_baseline.sql:36](../../backend/alembic/sql/canonical_baseline.sql#L36), [backfill:12](../../backend/alembic/versions/20261130_profile_names_backfill.py#L12)
2. Khi có session, auth store đọc `preferences, first_name, last_name` trực tiếp từ Supabase, lọc khóa định danh cũ và đưa kết quả vào Zustand. `AppShell.OnboardingPrompt` dựa vào `onboardingComplete`. Các bước giữ bản nháp phía client. Bước cuối trim các trường cần thiết rồi gửi một lần bằng `savePreferences`. [useAuthStore.ts:101](../../frontend/src/features/auth/store/useAuthStore.ts#L101), [AppShell.tsx:26](../../frontend/src/app/AppShell.tsx#L26), [OnboardingModal.tsx:29](../../frontend/src/features/preferences/components/OnboardingModal.tsx#L29), [OnboardingModal.tsx:129](../../frontend/src/features/preferences/components/OnboardingModal.tsx#L129)
3. `savePreferences` tách tên khỏi JSON và gọi `PATCH /api/v1/profile` với `preferences_patch`. API dùng ID từ JWT, tra `ProfileRecord` trực tiếp qua SQLAlchemy, flush, validate view và commit. Supabase cấp SELECT/UPDATE cho `authenticated` và RLS áp dụng `auth.uid()` với từng profile. Schema DB là JSONB `NOT NULL DEFAULT '{}'`, không có schema phần tử sở thích trong JSON. [useAuthStore.ts:65](../../frontend/src/features/auth/store/useAuthStore.ts#L65), [auth.py:22](../../backend/app/api/auth.py#L22), [catalog.py:149](../../backend/app/api/catalog.py#L149), [models.py:29](../../backend/app/db/models.py#L29), [canonical_baseline.sql:377](../../backend/alembic/sql/canonical_baseline.sql#L377)

### Dữ liệu và validation hiện tại

Nhãn bên dưới là giá trị thực được lưu, kể cả khi giao diện dịch sang tiếng Việt. Kiểm tra bắt buộc của onboarding thuộc luồng hoàn thành biểu mẫu, nên CRUD hồ sơ sau đó có thể có nhóm trống.

| Nhóm | Kiểu và giá trị hiện tại | Vị trí code |
| --- | --- | --- |
| `travelStyle.companions`, `.budget`, `.splurges`, `.other` | Mảng `Solo`, `Couple`, `Family`, `Friends`. Budget là một trong `$ On a budget`, `$$ Sensibly priced`, `$$$ Upscale`, `$$$$ Luxury`. Splurges là mảng `Stay`, `Restaurants`, `Experiences`, `Other`. `.other` tối đa 500 ký tự, được trim khi chọn `Other`, còn lại lưu chuỗi rỗng. UI yêu cầu companions, budget, splurges, nhưng điều kiện Continue không buộc text cho splurge `Other`. | [TravelStyleStep.tsx:5](../../frontend/src/features/preferences/components/TravelStyleStep.tsx#L5), [OnboardingModal.tsx:39](../../frontend/src/features/preferences/components/OnboardingModal.tsx#L39) |
| `accommodation.styles`, `.loyaltyPrograms`, `.styleOther`, `.loyaltyOther` | Hai mảng chọn nhiều. Styles gồm `Luxury hotels`, `Boutique hotels`, `Bed & breakfasts`, `Budget-friendly hotels`, `Hostels`, `Campgrounds`, `Eco-lodges`, `Inns`, `Resorts`, `Motels`, `Short-term rentals`, `Other`. Loyalty gồm `Marriott Bonvoy`, `Hilton Honors`, `World of Hyatt`, `IHG One Rewards`, `Wyndham Rewards`, `Choice Privileges`, `Accor Live Limitless (ALL)`, `Best Western Rewards`, `GHA Discovery`, `Other`. UI yêu cầu lựa chọn ở cả hai nhóm và text ≤500 sau trim cho mỗi `Other` được chọn. Lưu chuỗi rỗng nếu bỏ marker. | [AccommodationStep.tsx:5](../../frontend/src/features/preferences/components/AccommodationStep.tsx#L5), [OnboardingModal.tsx:45](../../frontend/src/features/preferences/components/OnboardingModal.tsx#L45) |
| `foodPreferences.restaurants`, `.dietaryRestrictions`, `.restaurantOther`, `.dietaryOther` | Restaurants gồm `Fine dining & gourmet`, `Local street food`, `Cafes/bistros`, `Family restaurants`, `Vegetarian / vegan eateries`, `Food trucks`, `Ethnic cuisine`, `Farm-to-table`, `Fast casual`, `Pub / tavern food`, `Bakeries`, `Coffee shops`, `Other`. Dietary gồm `Gluten-free`, `Dairy-free`, `Vegetarian`, `Vegan`, `Pescatarian`, `Halal`, `Kosher`, `Other`. UI yêu cầu lựa chọn ở cả hai nhóm và text ≤500 sau trim cho `Other`. Lưu chuỗi rỗng nếu bỏ marker. | [FoodPreferencesStep.tsx:5](../../frontend/src/features/preferences/components/FoodPreferencesStep.tsx#L5), [OnboardingModal.tsx:49](../../frontend/src/features/preferences/components/OnboardingModal.tsx#L49) |
| `wrappingUp.activities`, `.other`, `.notes` | Mảng `Outdoors`, `Live music`, `Art & museums`, `Bars & nightlife`, `Sports games`, `Fitness`, `Shopping`, `Movies & theater`, `Comedy shows`, `Wellness & spa`, `Other`. UI yêu cầu ít nhất một lựa chọn, text `Other` ≤500 và notes tự do ≤2.000, đều trim khi lưu. Bỏ marker thì lưu `.other` rỗng. | [WrappingUpStep.tsx:5](../../frontend/src/features/preferences/components/WrappingUpStep.tsx#L5), [OnboardingModal.tsx:53](../../frontend/src/features/preferences/components/OnboardingModal.tsx#L53) |
| `places.visited`, `.wishlist` | Hai mảng tên địa danh do người dùng nhập, trim, giới hạn UI 120 ký tự, tránh trùng không phân biệt hoa thường trong từng danh sách. Không có PK catalog trong hợp đồng này. | [PlacesStep.tsx:4](../../frontend/src/features/preferences/components/PlacesStep.tsx#L4) |
| `nextTrip` | `hasTrip` boolean/null, mô tả ≤2.000, địa điểm/ngày dạng chuỗi, tùy chọn ngày linh hoạt, số người và thú cưng theo form. Có chuyến thì yêu cầu địa điểm hoặc mô tả và ngày kết thúc không trước ngày bắt đầu khi điền cả hai. Trả lời chưa có chuyến thì chỉ lưu `hasTrip`. | [NextTripStep.tsx:7](../../frontend/src/features/preferences/components/NextTripStep.tsx#L7), [OnboardingModal.tsx:42](../../frontend/src/features/preferences/components/OnboardingModal.tsx#L42), [OnboardingModal.tsx:131](../../frontend/src/features/preferences/components/OnboardingModal.tsx#L131) |
| Thông tin cơ bản và cấu hình | `personality` có `neutral`, `casual`, `professional`. `city` là nơi đang sống, được yêu cầu và trim cùng tên ở bước thông tin cơ bản. `website` và `assistantNotes` là text ngoài onboarding, `onboardingComplete` và `longTermMemory` là cờ theo UI. Tên dùng cột profile. Travel/food/lodging dùng checkbox với toggle theo giá trị. | [PersonalityStep.tsx:4](../../frontend/src/features/preferences/components/PersonalityStep.tsx#L4), [AssistantSetupModal.tsx:38](../../frontend/src/features/auth/components/AssistantSetupModal.tsx#L38), [AccountSettingsModal.tsx:46](../../frontend/src/features/auth/components/AccountSettingsModal.tsx#L46), [PersonalizationModal.tsx:25](../../frontend/src/features/auth/components/PersonalizationModal.tsx#L25) |
| `personalizationMemories` | Object theo nhãn hiển thị `Travel party`, `Accommodation`, `Budget`, `Food`, `Interests`, mỗi giá trị là danh sách chuỗi. Editor trim, yêu cầu chuỗi có nội dung, giới hạn textarea 2.000 ký tự, lưu cả mảng theo index. | [PersonalizationModal.tsx:60](../../frontend/src/features/auth/components/PersonalizationModal.tsx#L60), [PersonalizationModal.tsx:85](../../frontend/src/features/auth/components/PersonalizationModal.tsx#L85) |

### Hành vi hồ sơ và rủi ro tích hợp

- `PersonalizationModal` lấy snapshot từ auth store. Mỗi nhóm có các hàng diễn giải dữ liệu onboarding. Khi nhóm tương ứng trong `personalizationMemories` là mảng, modal hiển thị mảng ấy kể cả `[]`. Bấm Add/Edit/Delete lưu vào overlay này, kể cả thao tác bắt đầu từ hàng onboarding. Vì vậy xóa hàng trên UI có thể để lại nguyên giá trị cấu trúc trong profile. Nếu AI đọc trực tiếp các khóa onboarding, sở thích đã bị người dùng ẩn/xóa qua UI có thể xuất hiện lại. [PersonalizationModal.tsx:6](../../frontend/src/features/auth/components/PersonalizationModal.tsx#L6), [PersonalizationModal.tsx:27](../../frontend/src/features/auth/components/PersonalizationModal.tsx#L27), [PersonalizationModal.tsx:60](../../frontend/src/features/auth/components/PersonalizationModal.tsx#L60), [PersonalizationModal.tsx:85](../../frontend/src/features/auth/components/PersonalizationModal.tsx#L85)
- GET trả `preferences: dict`. PATCH nhận `dict` tự do, bác update rỗng hoặc kết hợp full replacement với patch, chỉ kiểm tra kiểu boolean của `longTermMemory` trong object. `jsonb ||` merge ở cấp khóa ngoài cùng. Hai writer đụng cùng group vẫn có thể ghi đè cả object con, còn `preferences` cho phép thay toàn bộ. JSONB có thể chứa mảng theo ORM, nên lỗi hình dạng dữ liệu cũ phải được xử lý khi đọc. Chưa có repository/service dùng chung cho CRUD preference. [catalog.py:149](../../backend/app/api/catalog.py#L149), [models.py:29](../../backend/app/db/models.py#L29)
- `updated_at` do trigger profile cập nhật cho mọi update. Giá trị này không chỉ ra preference nào đổi. Auth store thay snapshot sau khi tự lưu và khi nạp session. Modal giữ thêm state riêng, vì vậy thay đổi do Chat hoặc tab khác cần cơ chế đọc lại. RLS giới hạn quyền theo chủ sở hữu. Quyền UPDATE hiện tại vẫn cho phép client trực tiếp của chủ hồ sơ bỏ qua API và quy tắc ghi mới nếu giữ nguyên quyền trên cột preferences. [canonical_baseline.sql:36](../../backend/alembic/sql/canonical_baseline.sql#L36), [canonical_baseline.sql:377](../../backend/alembic/sql/canonical_baseline.sql#L377), [useAuthStore.ts:78](../../frontend/src/features/auth/store/useAuthStore.ts#L78), [PersonalizationModal.tsx:15](../../frontend/src/features/auth/components/PersonalizationModal.tsx#L15)

## 2. Audit chat, memory và lập lịch

| Thành phần | Hành vi hiện tại và khả năng tái sử dụng |
| --- | --- |
| Chat API và Context Manager | `send_message` xác thực chủ hội thoại, kiểm tra binding của câu hỏi/workflow, khóa lượt và replay receipt cho cùng input. Một nhánh gửi thẳng đến `graph.run_turn` khi resume/answer tương tác, nhánh thông thường nạp STM và gọi Orchestrator. `TurnContext.model_input` chiếu yêu cầu/form/câu hỏi/references của chuyến, chưa có projection sở thích hồ sơ. [chat.py:200](../../backend/app/api/chat.py#L200), [chat.py:357](../../backend/app/api/chat.py#L357), [chat_context.py:126](../../backend/app/services/chat_context.py#L126), [context.py:67](../../ai/orchestration/context.py#L67) |
| STM và Rolling Summary | Repository đọc cặp lượt hoàn tất theo conversation và `memory_seq`. 6 lượt gần, batch compact tối đa 3, ngưỡng 9 lượt. Summary 4.096 byte, tối đa 1.200 output tokens, lưu cùng cursor bằng CAS. `compact` gọi agent không có tool, phản hồi lỗi kiểm tra cùng agent tối đa một lần. Builder giữ input và dữ kiện nghiệp vụ bắt buộc, chọn cặp lượt/section dưới target 48 KiB và hard context/token limit. [chat_memory.py:6](../../ai/schemas/chat_memory.py#L6), [conversation_memory.py:64](../../backend/app/repositories/conversation_memory.py#L64), [rolling_summary.py:16](../../ai/orchestration/rolling_summary.py#L16), [context_builder.py:21](../../ai/orchestration/context_builder.py#L21) |
| Favorite Places | Registry có handler. `ChatFavorites.prepare` phân giải lựa chọn/list/đề xuất, `answer` kiểm tra receipt, revision và opt-out rồi ghi qua `SavedPlaces`. Chủ sở hữu đến từ server. `SavedPlaces.allowed` đọc `longTermMemory`, mặc định bật khi thiếu khóa trong object. Chat giữ receipt, tin nhắn và mutation trong giao dịch xác nhận. Đọc riêng cho Agent B dùng giao tập candidate IDs đủ điều kiện. Favorite Bonus chỉ tác động lựa chọn ứng viên tùy chọn, không thay score xuất ra. [saved_places.py:21](../../backend/app/repositories/saved_places.py#L21), [chat_favorites.py:50](../../backend/app/services/chat_favorites.py#L50), [chat_favorites.py:148](../../backend/app/services/chat_favorites.py#L148), [chat.py:497](../../backend/app/api/chat.py#L497), [Agent B:397](../../ai/agents/recommendation/agent.py#L397), [selection.py:74](../../ai/agents/recommendation/selection.py#L74) |
| Orchestrator, Tool Registry và Agent Harness | Orchestrator xây registry theo handler được lắp, có đường tiếp tục từ câu trả lời đã bind, dùng harness với tối đa 4 bước, 3 tool calls và một validation retry. `ChatToolPolicy` chặn nhiều lời gọi trong một batch, khóa tool retry và giới hạn writer lập lịch. Harness quản lý validation có cấu trúc, trace, cache cùng ID/tham số và budget. Registry hiện chưa đăng ký `manage_travel_preferences`. [llm_orchestrator.py:24](../../ai/orchestration/llm_orchestrator.py#L24), [registry.py:11](../../ai/tools/registry.py#L11), [harness.py:35](../../ai/agents/runtime/harness.py#L35), [tool_policy.py:6](../../ai/orchestration/tool_policy.py#L6) |
| Response Router và Composer | Router trả trực tiếp nhánh favorite và lỗi, phân luồng câu hỏi lập lịch và chỉ gọi Composer khi có dữ kiện phù hợp với mục đích. Composer chạy như agent riêng. Đây là mẫu cho response CRUD từ kết quả đã kiểm chứng và thông báo thất bại do server tạo. [response_router.py:118](../../ai/orchestration/response_router.py#L118), [response_router.py:165](../../ai/orchestration/response_router.py#L165), [composer.py:12](../../ai/orchestration/composer.py#L12) |
| TripRequest và constraint | `Preferences` theo chuyến có interests, pace, transport và `taxonomy_interests` có `is_hard`. `TripRequest.should_ask` và `ConstraintPlanner` dùng provenance, quyết định từ chối, default, trường theo ngày và điều kiện bắt buộc. Chèn profile vào các trường này có thể làm thay đổi hỏi đáp hoặc feasibility. Preferences trong workspace cũng thuộc chuyến. [contracts.py:270](../../shared/contracts.py#L270), [contracts.py:478](../../shared/contracts.py#L478), [constraint_planner.py:37](../../ai/planning/constraint_planner.py#L37), [constraint_planner.py:128](../../ai/planning/constraint_planner.py#L128), [workspace models:134](../../backend/app/models/workspace.py#L134), [workspace planning:76](../../backend/app/services/planning.py#L76) |
| Agent A và tư vấn | Agent A nhận TripRequest/context, giữ vùng đã phân giải và kiểm tập ứng viên hợp lệ trước khi xếp hạng. `recommend_destination` cũng có thể nhận ranking của Orchestrator qua luồng tư vấn. Cả hai đường xếp hạng hiện lấy dữ kiện của chuyến và catalog. Tư vấn dùng `DestinationConsultation` trước khi có workflow và có thể giữ draft cùng câu hỏi đã bind trong conversation. [destination/agent.py:146](../../ai/agents/destination/agent.py#L146), [destination/agent.py:219](../../ai/agents/destination/agent.py#L219), [plan_trip.py:29](../../ai/tools/itinerary/plan_trip.py#L29), [consultation.py:15](../../ai/workflows/destination/consultation.py#L15) |
| Agent B, Agent C và graph | B lập query theo taxonomy hoặc interests của chuyến và chọn ứng viên catalog, có nhánh nơi ở theo `trip.lodging_preferences`. C phân tích `request.preferences`, `budget.preferences`, lodging và giá để phân bổ rồi tạo đánh giá cho Handoff. Graph gọi A, Constraint Planner, B, C, Handoff và Validator. Cache phụ thuộc projection của request. API `/run` cũng gọi workflow. [search_plan.py:7](../../ai/agents/recommendation/search_plan.py#L7), [recommendation/agent.py:322](../../ai/agents/recommendation/agent.py#L322), [recommendation/agent.py:503](../../ai/agents/recommendation/agent.py#L503), [budget/agent.py:94](../../ai/agents/budget/agent.py#L94), [graph_workflow.py:1327](../../ai/workflows/planning/graph_workflow.py#L1327), [graph_workflow.py:925](../../ai/workflows/planning/graph_workflow.py#L925), [dependency_invalidation.py:53](../../ai/workflows/planning/dependency_invalidation.py#L53), [workflows.py:220](../../backend/app/api/workflows.py#L220) |

Trong các đường lập lịch đang có, cá nhân hóa trực tiếp đến từ yêu cầu chuyến đi và Favorite Bonus. Các đường đọc profile đã kiểm tra nằm ở auth/hồ sơ và công tắc Favorites. Chat Context, A/B/C và `/run` chưa đọc các trường phong cách, ăn uống hay lưu trú của profile để cá nhân hóa. Những trường tên profile dùng ở workspace phục vụ hiển thị thành viên. [chat.py:408](../../backend/app/api/chat.py#L408), [saved_places.py:26](../../backend/app/repositories/saved_places.py#L26), [workspace API:220](../../backend/app/api/workspace.py#L220), [workflows.py:220](../../backend/app/api/workflows.py#L220)

### Tương tác có cấu trúc, revision và điểm vào workflow

| Thành phần hiện có | Hành vi đã kiểm tra và phần dùng lại |
| --- | --- |
| Favorite Places Card | `FavoriteConfirmationCard` hiển thị tên, giá trị trước/sau, confirm/cancel, TTL và conflict theo checkpoint revision. `favoriteCardsByMessage` nhóm theo confirmation ID và chiếu trạng thái cuối lên tin gốc. `refreshChatSavedPlaces` invalidate query theo tài khoản. `ChatsHome.sendTurn` gửi `favorite_answer` tách khỏi `planning_answer`, giữ `input_id` và context khi retry. Dùng lại mẫu giao diện, submit, replay, invalidation. Card hiện tại chỉ xác nhận một mutation. Inventory có editor theo dòng là phần cần mở rộng. [FavoriteConfirmationCard.tsx](../../frontend/src/features/chat/components/FavoriteConfirmationCard.tsx#L15), [favoriteInteraction.ts](../../frontend/src/features/chat/services/favoriteInteraction.ts#L7), [ChatsHome.tsx](../../frontend/src/features/chat/components/ChatsHome.tsx#L202), [chatApi.ts](../../frontend/src/features/chat/services/chatApi.ts#L273) |
| Receipt và handler | `send_message` kiểm input payload khi replay, khóa conversation và xử lý Favorite answer ở nhánh không chạy graph. `ChatFavorites.answer` lấy proposal từ receipt thuộc conversation, kiểm revision, TTL, opt-out và bản ghi rồi lưu resolution. History chiếu cả card và resolution. Receipt JSONB thuộc conversation và có thể liên kết workflow. Nó phù hợp cho UI/replay nhưng vòng đời bị ràng buộc bởi conversation. [chat.py](../../backend/app/api/chat.py#L216), [chat.py](../../backend/app/api/chat.py#L377), [chat.py](../../backend/app/api/chat.py#L539), [chat_favorites.py](../../backend/app/services/chat_favorites.py#L148), [models.py](../../backend/app/db/models.py#L158) |
| Câu hỏi lập lịch | `PendingQuestion` có kind enum, ID, episode và vòng. `GraphRun` kiểm tối đa một câu hỏi mở khi có interaction. `InteractionAnswer.validate_for` kiểm revision/action/option với câu hỏi typed. `StateMachine.issue_question` và repository dùng quota hỏi bắt buộc. `_run_turn` xử lý planning answer trước khi chạy tiếp. Một edit không bind có thể supersede hoặc rebind câu hỏi. Dùng lại nguyên tắc binding và structured answer cho thẻ gợi ý tùy chọn, giữ quota hiện có cho câu hỏi nghiệp vụ. [contracts.py](../../shared/contracts.py#L1643), [interaction_contracts.py](../../ai/schemas/interaction_contracts.py#L397), [workflow_state.py](../../ai/workflows/planning/workflow_state.py#L144), [graph_workflow.py](../../ai/workflows/planning/graph_workflow.py#L193), [graph_workflow.py](../../ai/workflows/planning/graph_workflow.py#L1791) |
| Request Update | `PlanTripService.update` kiểm binding, gọi `apply_changes`, rồi rẽ sang `consult` hoặc `run`. `apply_changes` kiểm path/schema, giữ provenance per field và quan hệ giữa `interests`/`taxonomy_interests`. Graph `request_parser` tiếp tục `preserve_answers`, `accept_answer`, định tuyến destination, default và lưu kết quả. `_apply_request_edit` dùng semantic comparison, input revision và dependency invalidation đã có. Đây là đường áp dụng các mục đã xác nhận. [service.py](../../ai/workflows/planning/service.py#L74), [request_updates.py](../../ai/workflows/request_updates.py#L45), [graph_workflow.py](../../ai/workflows/planning/graph_workflow.py#L1077), [graph_workflow.py](../../ai/workflows/planning/graph_workflow.py#L1275) |
| Điểm chờ và persistence | Graph `_route` nhận run đã lưu và quyết định node tiếp theo. `_outcome` của `request_parser` gọi `_collect_trip_request` trước các node phụ thuộc. `prepare_turn` cấp/bind trip và workflow theo scope tài khoản. `finish_graph` persist graph snapshot, `ConversationWorkflowPersistence._stage_links` chiếu request và ID sang conversation/receipt. `/checkpoint` đọc graph hiện hành. Một trip có thể có nhiều workflow và mỗi workflow có thể chuyển episode, nên episode hoặc session chat không đủ để ngăn hỏi lặp theo trip. [graph_workflow.py](../../ai/workflows/planning/graph_workflow.py#L292), [graph_workflow.py](../../ai/workflows/planning/graph_workflow.py#L1664), [persistence.py](../../backend/app/services/persistence.py#L94), [persistence.py](../../backend/app/services/persistence.py#L436), [conversations.py](../../backend/app/services/conversations.py#L133), [chat.py](../../backend/app/api/chat.py#L692), [models.py](../../backend/app/db/models.py#L196) |

## 3. Phạm vi và nguồn dữ liệu chuẩn

**Profile Preference** là dữ liệu dài hạn của tài khoản trong `profiles.preferences`. **Trip Preference** thuộc TripRequest và các trường nghiệp vụ của một chuyến. Hai phạm vi có thể chứa giá trị giống hoặc khác nhau và có vòng đời độc lập. Onboarding, hồ sơ, Chat, Management Card và retrieval dùng cùng projection và validation theo tác vụ. Việc chọn dữ liệu hồ sơ cho một chuyến cần xác nhận và Request Update. Sửa chuyến hoặc lập lịch thành công giữ nguyên hồ sơ.

| Dữ liệu onboarding | CRUD hồ sơ/Chat | Suggestion Card | Tư vấn chuyến dự kiến |
| --- | --- | --- | --- |
| `travelStyle.*` | Toàn bộ | Companions, budget, splurges và Other tương ứng chỉ khi có mapping đã bật | — |
| `accommodation.*` | Toàn bộ | Styles, loyalty và Other tương ứng theo mapping | — |
| `foodPreferences.*` | Toàn bộ | Restaurants, dietary và Other tương ứng theo mapping | — |
| `wrappingUp.activities`, `wrappingUp.other` | Có | Theo mapping | — |
| `wrappingUp.notes` | Có | — | — |
| `nextTrip` | Có, theo object và cụm trường | — | Có, theo intent và xác nhận riêng |
| `places.visited`, `places.wishlist` | Chỉ onboarding giữ UI, giá trị và cách lưu hiện tại | — | — |
| Tên, `city`, `personality`, `onboardingComplete` | Ngoài tool. Tên và `city` là thông tin cơ bản của tài khoản, `personality` là cấu hình hội thoại và `onboardingComplete` là metadata | — | — |

`website`, `assistantNotes`, `longTermMemory`, overlay legacy và metadata revision nằm ngoài contract của tool. `city` là nơi đang sống ở bước thông tin cơ bản, không tự suy ra điểm xuất phát. Giữ `places` qua mọi phép ghi khác. Loại nhóm này khỏi cả hai thẻ, schema tool, retrieval, Context Builder, tư vấn và workflow. `saved_places` tiếp tục chứa địa điểm catalog theo ID, không nhập hay đồng bộ danh sách tên từ onboarding. [OnboardingModal.tsx](../../frontend/src/features/preferences/components/OnboardingModal.tsx#L131), [AccountSettingsModal.tsx](../../frontend/src/features/auth/components/AccountSettingsModal.tsx#L46), [AssistantSetupModal.tsx](../../frontend/src/features/auth/components/AssistantSetupModal.tsx#L38), [SavedPlaces](../../backend/app/repositories/saved_places.py#L21)

### Schema hiện tại của `nextTrip`

| Trường | Biểu diễn và validation từ biểu mẫu |
| --- | --- |
| `hasTrip` | Boolean hoặc `null` khi chưa chọn. Bước Continue cần `false` hoặc `true` với điểm đến hay mô tả có nội dung. Khi `false`, onboarding chỉ ghi `{hasTrip: false}`. CRUD phân biệt xóa cả object với trả lời “chưa có”. |
| `description` | Chuỗi tự do, tối đa 2.000 ký tự. Bản lưu hiện tại giữ chuỗi trong draft. Biểu mẫu chỉ dùng trim khi kiểm có nội dung. |
| `destination`, `destinations?` | Chuỗi hiển thị và danh sách tên tự nhập, không có ID catalog. WhereModal trim input mới và tránh trùng không phân biệt hoa thường. Khi lưu lựa chọn, `destination = destinations.join(', ')`. Bản cũ có thể chỉ có chuỗi. WhereModal hiện không đặt `maxLength`. |
| `dateMode?`, `startDate`, `endDate` | Mode `dates` hoặc `flexible`. Chuỗi ngày `YYYY-MM-DD` hoặc `''` khi trống. WhenModal khóa ngày quá khứ theo lịch local lúc mở, chọn cặp ngày theo thứ tự và yêu cầu đủ cặp khi lưu mode `dates`. Onboarding vẫn cho bỏ qua modal và kiểm thứ tự nếu cả hai ngày có mặt. Lưu mode `flexible` xóa hai chuỗi ngày. |
| `flexibleDays?`, `flexibleMonths?` | Số ngày mặc định hiển thị là 5, input clamp 1–365 nhưng không có kiểm tra nguyên riêng. Danh sách tháng `YYYY-MM`, sắp xếp, không trùng, rỗng nghĩa là không chọn tháng. Modal lưu cả hai trường kể cả trong mode `dates`. Chỉ mode đang hoạt động có ý nghĩa retrieval. |
| `adults`, `children`, `infants?`, `pets?` | Số đếm. Draft mặc định adults/children bằng 0 khi chưa mở WhoModal. Modal khởi tạo adults ít nhất 1, nhóm khác ít nhất 0, mỗi bộ đếm tối đa 99. Có thể lưu draft với adults bằng 0 do không đi qua WhoModal. Khi import không coi toàn bộ số 0 là xác nhận thành phần đoàn. |

[NextTripStep.tsx](../../frontend/src/features/preferences/components/NextTripStep.tsx#L7), [WhereModal.tsx](../../frontend/src/features/preferences/components/WhereModal.tsx#L20), [WhenModal.tsx](../../frontend/src/features/preferences/components/WhenModal.tsx#L14), [WhoModal.tsx](../../frontend/src/features/preferences/components/WhoModal.tsx#L6), [OnboardingModal.tsx](../../frontend/src/features/preferences/components/OnboardingModal.tsx#L39)

## 4. Data Model, CRUD và đồng bộ

- Giữ các key và kiểu onboarding. Dùng một descriptor theo path cho kiểu, giá trị, quan hệ Other và projection. Giữ nguyên khóa ngoài phạm vi và sibling keys khi cập nhật. Trong JSON hiện có, metadata nội bộ giữ ID/revision ổn định cho từng mục có thể sửa, revision cho object `nextTrip` và version inventory. ID cũ chưa có metadata lấy từ projection ổn định, cấp metadata khi ghi và cấp ID mới khi xóa rồi thêm lại. Chỉ chiếu ID/revision cần cho từng thao tác, không công bố metadata thô. Không bổ sung field sở thích, cấu trúc chi tiết hay taxonomy hồ sơ. Nhịp độ vẫn thuộc TripRequest. [models.py](../../backend/app/db/models.py#L29), [contracts.py](../../shared/contracts.py#L291)
- Đọc dữ liệu legacy theo kiểu thực. Thiếu field, nhóm trống, một điểm đến dạng chuỗi và records chưa có metadata vẫn đọc được. Sai kiểu, enum lạ hoặc không nhất quán giữ raw trong hồ sơ và báo cần rà soát ở UI, loại khỏi retrieval. Chỉ validate phần thay đổi và quan hệ liên quan, để lỗi một nhóm không chặn cập nhật nhóm độc lập. Onboarding dùng điều kiện hoàn thành form. CRUD chấp nhận xóa mục cuối của nhóm.
- Các trường Other ghép theo cặp `splurges/other`, `styles/styleOther`, `loyaltyPrograms/loyaltyOther`, `restaurants/restaurantOther`, `dietaryRestrictions/dietaryOther`, `activities/other`. Add Other gồm marker và text trong một thao tác, update text giữ marker, delete bỏ marker và xóa text cùng giao dịch. Trim, giới hạn 500 ký tự. UI onboarding hiện cho phép splurge Other thiếu text. Giữ marker legacy, chỉ chiếu giá trị dùng được sau khi người dùng điền và không đề xuất marker trống. `notes` là text riêng tối đa 2.000 ký tự. Xóa Other giữ notes. [OnboardingModal.tsx](../../frontend/src/features/preferences/components/OnboardingModal.tsx#L39)
- Với `nextTrip`, add cả object nếu chưa có, update phần có chỉ định, delete cả object hoặc xóa cụm trường tùy chọn. Dùng `destinations` khi có cấu trúc, duy trì chuỗi hiển thị cùng giao dịch. Giữ chuỗi legacy như một giá trị khi chưa được sửa, không tự split dấu phẩy. Cụm thời gian kiểm mode, ngày lịch hợp lệ và thứ tự, tháng hợp lệ và số ngày nguyên 1–365 cho ghi mới. Cụm người kiểm số nguyên trong giới hạn bộ đếm và cho phép draft chưa chọn. Kích hoạt `hasTrip=true` cần đích hoặc mô tả. Đổi sang `false` là thao tác có xác nhận kèm preview phần bị xóa, lưu dạng tối giản theo onboarding. Xóa thông tin làm mất cả đích và mô tả của một plan đang có cần chọn xóa object hoặc chuyển `hasTrip=false` rõ ràng. Dữ liệu đã qua ngày vẫn xem/sửa/xóa được.

### Chuyển tiếp overlay theo nhóm

Mảng `personalizationMemories[group]` che các giá trị cấu trúc cũ trong nhóm, kể cả khi mảng rỗng. Quy tắc áp dụng cho Travel party, Budget, Accommodation, Food và Interests. Chat liệt kê ghi chú đã lưu cùng các sở thích đang dùng. Nút sửa và xóa trên một ghi chú mở thẻ xác nhận cho chính dòng đó. Thao tác cập nhật nội dung ghi chú và giữ dữ liệu cấu trúc cũ trong nhóm. Với trường nhiều lựa chọn, người dùng có thể xác nhận thêm một mục từ Chat. Mục đó xuất hiện trong danh sách và có thể được dùng để gợi ý nếu có mapping. Việc chuyển ghi chú cũ thành giá trị cấu trúc vẫn thực hiện trong Personalization. [PersonalizationModal.tsx](../../frontend/src/features/auth/components/PersonalizationModal.tsx#L27)

### Quyền ghi, concurrency và đồng bộ UI

Backend lấy account ID từ principal. Khoá hàng profile và CAS ở mục/cụm cần cập nhật. Hai thao tác trên sibling hợp lệ đều được merge, stale cùng mục bị từ chối. Recheck opt-out dưới khoá cho lệnh Chat, và commit mutation, tin trả lời và receipt cùng giao dịch. Một add trùng trả `unchanged`. Replay cùng `input_id` và payload trả kết quả đã lưu, payload khác báo xung đột. Lỗi giữa chừng rollback cả ba. Không giữ khoá profile khi gọi model.

Dùng service chung cho onboarding, HTTP hồ sơ, Chat và retrieval. Chuyển các caller đang thay cả snapshot sang patch typed. Full replacement cũ chỉ giữ tương thích khi không thay dữ liệu đã quản lý, không xóa khóa onboarding ngoài tool và không chạm metadata. Kiểm caller Supabase và grants thực tế trước khi bật writer, thu hẹp quyền ghi trực tiếp cột `preferences` bằng quyền cấp cột hoặc hàng rào DB tương đương. Giữ các quyền đọc và cập nhật cột hồ sơ còn dùng. Nếu chưa chặn đường ghi bỏ qua CAS thì chưa bật writer Chat. [catalog.py](../../backend/app/api/catalog.py#L121), [canonical_baseline.sql](../../backend/alembic/sql/canonical_baseline.sql#L377)

Profile API trả projection committed. Sau commit Chat phát `travel_preferences_changed` cho tài khoản hiện tại để nạp lại auth store và inventory. Hồ sơ refetch khi mở lại/focus, giữ draft và revision cũ khi có xung đột. AI đọc snapshot mới ở tác vụ hợp lệ tiếp theo. Onboarding và editor hồ sơ vẫn hoạt động khi `longTermMemory=false`. Dùng bố cục và controls hiện có để hiện `nextTrip` và các trường đang thiếu trong editor hồ sơ. Khi bật capability mới, cập nhật mô tả của công tắc vốn đang chỉ nói về Saved Places. [useAuthStore.ts](../../frontend/src/features/auth/store/useAuthStore.ts#L65), [favoriteInteraction.ts](../../frontend/src/features/chat/services/favoriteInteraction.ts#L7), [PersonalizationModal.tsx](../../frontend/src/features/auth/components/PersonalizationModal.tsx#L84)

## 5. Business tool và Travel Preferences Management Card

Contract đề xuất dùng union strict theo `action` và path khai báo ở mục 3. Cấm extra keys. Backend cấp actor, context, clock, revision và binding. Selector dùng ID hợp lệ đã chiếu hoặc path cùng giá trị cũ typed, với scalar/object dùng path và revision. Mỗi lượt xử lý tối đa một thao tác ghi. Một cụm trường có quan hệ, chẳng hạn ngày đi/ngày về, là một thao tác nguyên tử.

| Action | Input nghiệp vụ | Hành vi |
| --- | --- | --- |
| `list` | `group?`, `cursor?`, `limit?` | Trả các nhóm, mục typed, `nextTrip` và trạng thái legacy. Sắp theo path/ID, mặc định 10, tối đa 20 mục một trang. Cursor bind tài khoản, filter và inventory revision. Một lượt hỏi riêng `nextTrip` chỉ đọc object đó. |
| `add` | `path`, `value` typed | Scalar trống nhận giá trị, danh sách thêm một enum hoặc Other có text, `nextTrip` nhận object. Trùng trả `unchanged`, khác giá trị tại scalar/object đã có trả `conflict`. |
| `update` | Selector, `value` hoặc patch typed theo cụm của `nextTrip` | Giữ sibling, kiểm mục tồn tại, không đổi path sang nhóm khác. Va chạm lựa chọn sẵn có trả conflict. Không tự merge hai mục. |
| `delete` | Selector | Xóa một mục, scalar, cụm tùy chọn hoặc cả `nextTrip`. Ghép xóa marker Other với text. |

Mỗi lệnh ghi từ model mang intent quản lý hồ sơ và evidence đã bind vào lượt hiện tại. Kết quả typed gồm `items`, `proposal` hoặc `status/error`. Các trạng thái chính là `needs_confirmation`, `applied`, `unchanged`, `not_found`, `needs_input`, `conflict`, `legacy_review_required`, `cancelled`, `expired`, `forbidden`, `memory_disabled`, `failed`. Handler model chuẩn bị đề xuất từ output terminal đã được kiểm tra. Chat ghi thay đổi khi người dùng xác nhận đề xuất. Router dựng phản hồi từ kết quả commit. [ToolExecutor](../../ai/agents/tools/__init__.py#L49), [tool_policy.py](../../ai/orchestration/tool_policy.py#L6), [response_router.py](../../ai/orchestration/response_router.py#L118)

### Extraction và Write Policy

| Ý định do Orchestrator nhận diện | Đường xử lý |
| --- | --- |
| “Nhớ là tôi thích ăn thức ăn đường phố” hoặc “Từ giờ tôi ưu tiên khách sạn giá rẻ” | Thêm lựa chọn enum đã hỗ trợ vào hồ sơ theo contract. |
| “Xóa sở thích tham quan bảo tàng của tôi” | Xác định mục hồ sơ và hiển thị xác nhận xóa. Nếu nhiều mục có thể khớp, hỏi chọn mục. |
| “Cập nhật chuyến đi dự kiến của tôi thành Phú Quốc” | Prepare patch điểm đến của `nextTrip`. Preview trước/sau, giữ phần còn lại và báo nếu thời gian hoặc dữ liệu mới có mâu thuẫn. |
| “Chuyến này tôi muốn ăn thức ăn đường phố”, “Lần này tôi muốn ở resort” | Request Update theo chuyến, không gọi writer hồ sơ. |
| Chưa rõ dài hạn hay theo chuyến, hoặc gộp nhiều mục đích | Hỏi phạm vi hoặc thao tác nào trước. Giữ nguyên binding nghiệp vụ đang mở. |

Chat mở thẻ xem trước cho mọi thao tác thêm, sửa và xóa làm thay đổi hồ sơ. Thẻ có nút Xác nhận và Hủy, với thời hạn 10 phút. Việc ghi dữ liệu yêu cầu xác nhận gắn với thẻ hiện hành. Khi lỗi kiểu, schema, mâu thuẫn nội bộ hoặc giới hạn, hệ thống giữ output gốc trong trace, dừng thực thi, gửi lỗi có cấu trúc cho chính agent tối đa một lần và kiểm tra kết quả mới. Hết lượt thử hoặc có lỗi thực thi thì Router báo lỗi và giữ dữ liệu đã lưu. [llm_orchestrator.py](../../ai/orchestration/llm_orchestrator.py#L24), [harness.py](../../ai/agents/runtime/harness.py#L35)

### Management Card

`TravelPreferencesManagementCard` hiển thị inventory theo nhóm, gồm các cụm đích/thời gian/người/mô tả của `nextTrip`. Dùng nút Thêm/Sửa/Xóa với enum, scalar, Other và controls object phù hợp, cùng kiểu trình bày card Chat hiện có. Hiện loading, empty, preview, success, error, expired, disabled và conflict. Refresh projection sau commit, giữ draft để sửa lại nếu stale.

Danh sách trong lịch sử Chat có thể mở lại để chỉnh sửa. Server đối chiếu mục được chọn với hồ sơ hiện tại trước khi tạo thẻ xác nhận mới. Nếu dữ liệu đã thay đổi, người dùng có thể nhắn “Xem sở thích của tôi” để mở danh sách mới.

`travel_preference_action` mang `card_id`, action typed, selector/value và revision. `travel_preference_answer` mang `proposal_id` và `confirm | cancel`. Backend kiểm hội thoại, owner, card/receipt, TTL, revision mục/cụm và `input_id`. Các payload structured loại trừ nhau. Chạy nhánh management riêng trước graph và giữ câu hỏi lập lịch đang mở. Khi tắt memory, chặn list/write/xác nhận qua Chat, ẩn inventory quản lý cũ khỏi projection hoạt động và loại khỏi STM. Hồ sơ trực tiếp giữ dữ liệu. [chat.py](../../backend/app/api/chat.py#L200), [chat_favorites.py](../../backend/app/services/chat_favorites.py#L148), [FavoriteConfirmationCard.tsx](../../frontend/src/features/chat/components/FavoriteConfirmationCard.tsx#L15)

## 6. Retrieval và Trip Preference Suggestion Card

### Khi nào truy xuất

Chỉ bật cho lượt Chat của tài khoản có quyền, bật memory, có yêu cầu lập lịch thực và có TripRequest đã validate đủ để đánh giá phạm vi. Lọc theo nhóm và mapping trước khi đọc projection, theo đúng chủ profile. Chào hỏi, xem kết quả, solve, `/run` hỗ trợ caller có cấu trúc, guest, replay và tư vấn điểm đến độc lập không đọc projection gợi ý sở thích. Khi lookup lỗi, tiếp tục luồng nghiệp vụ. Giới hạn đề xuất tối đa 5 mục mỗi offer, sort ổn định theo scope và thứ tự mapping, khử trùng theo đích. Chỉ đưa label và binding cần thiết lên card. Context Builder không nạp toàn bộ profile. Structured retrieval không cần thay đổi hệ thống embedding catalog. [context.py](../../ai/orchestration/context.py#L67), [context_builder.py](../../ai/orchestration/context_builder.py#L21), [workflows.py](../../backend/app/api/workflows.py#L220)

### Mapping đề xuất theo khả năng hiện có

Mapping dưới đây là thiết kế để kiểm bằng fixture catalog và stage inputs trước khi bật. Mọi lựa chọn về ăn uống/hoạt động sử dụng interest thường và taxonomy/service **đã có trong TripRequest** khi áp dụng. Dùng cùng text cho `preferences.interests` và `taxonomy_interests`, `origin=explicit` sau xác nhận, `is_hard=false`. Không tạo dietary guarantee, hard constraint, yêu cầu số lượng hay điều kiện ngân sách từ giá trị hồ sơ. [contracts.py](../../shared/contracts.py#L274), [taxonomy.py](../../shared/taxonomy.py#L6), [search_plan.py](../../ai/agents/recommendation/search_plan.py#L7)

| Nguồn hồ sơ | Đích hoặc quyết định | Điều kiện và căn cứ |
| --- | --- | --- |
| `travelStyle.companions` | CRUD | `travelers.adults/children` là số cụ thể. Solo/Couple/Family/Friends không cho đủ thành phần hay số người của chuyến. [contracts.py](../../shared/contracts.py#L216) |
| `travelStyle.budget`, `splurges`, `other` | CRUD ở giai đoạn đầu | `Budget.amount/scope/flexibility` có nghĩa nghiệp vụ riêng. C nhận `budget.preferences` dạng tự do nhưng chưa có hợp đồng ổn định cho các lựa chọn onboarding. Không suy số tiền, scope, tỷ lệ hoặc hard limit. [contracts.py](../../shared/contracts.py#L228), [budget/agent.py](../../ai/agents/budget/agent.py#L94) |
| `accommodation.styles` và `styleOther` | `trip.lodging_preferences` cho lựa chọn được provider hỗ trợ, ứng viên ban đầu `Budget-friendly hotels` và `Resorts` | Đề xuất dạng lựa chọn thay thế cho cùng scalar, tối đa một lựa chọn khi apply. Chỉ khi chuyến có nhu cầu lưu trú đang có hiệu lực, và fixture chứng minh provider/Agent B đọc được loại đó qua evidence hoặc semantic query hiện tại. Nếu thiếu coverage thì để CRUD. Các style còn lại và Other chỉ bật với mapping cụ thể đã kiểm. Không sinh `lodging_required`, số đêm, quota hay booking. [recommendation/agent.py](../../ai/agents/recommendation/agent.py#L497), [place_catalog.py](../../backend/app/repositories/place_catalog.py#L234) |
| `accommodation.loyaltyPrograms`, `loyaltyOther` | CRUD | Đường khách sạn hiện tại không có đích nghiệp vụ đã xác minh cho loyalty. |
| `foodPreferences.restaurants`, `restaurantOther` | `Local street food → local_food`, `Coffee shops → cafe` | Dùng canonical taxonomy/service có đường truy xuất. Hiển thị rõ đích sẽ dùng, ví dụ tìm món địa phương có truy vấn đồ ăn đường phố. Những nhãn còn lại, kể cả nhãn gộp như `Cafes/bistros`, chỉ bật sau khi chứng minh mapping giữ nghĩa. Other chỉ bật nếu toàn bộ giá trị khớp mapping đã duyệt, ví dụ thuật ngữ street food hiện có. [taxonomy.py](../../shared/taxonomy.py#L23), [search_plan.py](../../ai/agents/recommendation/search_plan.py#L28) |
| `foodPreferences.dietaryRestrictions`, `dietaryOther` | CRUD | Chưa có field chuyên biệt với bằng chứng catalog tương ứng cho từng chế độ. Tránh đổi thành service, taxonomy hay điều kiện an toàn thực phẩm. [contracts.py](../../shared/contracts.py#L323), [taxonomy.py](../../shared/taxonomy.py#L41) |
| `wrappingUp.activities`, `other` | `Shopping → shopping_market`. `Other` khớp trọn thuật ngữ có sẵn, ví dụ “bãi biển” → `beach` hoặc “bảo tàng” → `museum` | `Outdoors` chỉ bật nếu mapping giữ được nghĩa và được stage xác minh. Không đồng nhất mọi hoạt động ngoài trời với cảnh quan. `Art & museums` và các nhãn còn lại giữ CRUD cho đến khi có mapping phù hợp. Chuỗi free-text được B dùng trong một số truy vấn nhưng sự tồn tại của đường free-text chưa đủ bảo đảm hỗ trợ ý định. [taxonomy.py](../../shared/taxonomy.py#L23), [search_plan.py](../../ai/agents/recommendation/search_plan.py#L55) |

Giá trị ngoài bảng, `wrappingUp.notes`, `nextTrip`, `places` và mọi cấu hình tài khoản nằm ngoài Suggestion Card. Mapping chỉ diễn giải dữ liệu đã được lưu và chiếu cho người dùng trước xác nhận. Không sửa output của LLM. Nếu pipeline có ngữ cảnh hoặc provider không hỗ trợ mapping, kết quả là không có mục đề xuất.

### Đối chiếu và xử lý xung đột

- Đánh giá theo target scope và `RequestMeta.field_sources/field_decisions`, request hợp lệ, các câu đã trả lời, ràng buộc tương ứng và state theo trip. `UNASKED` hoặc default kỹ thuật có thể đủ điều kiện khi scope chưa bị người dùng chốt. `SPECIFIED` hoặc giá trị có nguồn user giữ nguyên dù giống hay khác hồ sơ. Danh sách rỗng có chủ ý và `DECLINED` với null hoặc default đều chặn. Với field ngoài `TRIP_COLLECTION_FIELDS` như lodging, dùng provenance, giá trị, binding và intent lưu trú hiện có. Không gán enum collection cho path ngoài schema. Giá trị inferred dựa trên yêu cầu rõ chặn đề xuất, inferred mơ hồ đi qua clarification. Snapshot cũ có giá trị thiếu provenance được giữ nếu không chứng minh là default. [contracts.py](../../shared/contracts.py#L73), [contracts.py](../../shared/contracts.py#L432), [contracts.py](../../shared/contracts.py#L529)
- Scope ăn uống/hoạt động kiểm cả interest gốc, taxonomy, meal requirements, ràng buộc và câu hỏi đã giải quyết. Ví dụ chỉ tham quan trong nhà chặn mapping ngoài trời. Nếu yêu cầu hiện có cùng scope (giống hoặc khác), giữ yêu cầu chuyến và không hỏi lại. Việc ghép các option được chọn vào field danh sách phải giữ các scope đã có và các cặp text/taxonomy tương ứng. Nếu không xác định scope của interest hiện có thì tiếp tục clarification. Nếu profile không có mục phù hợp, dùng TripRequest hiện tại.
- Khi hồ sơ có khách sạn giá rẻ và chuyến cần chỗ ở nhưng chưa có loại, đề xuất nếu đích đó đã đạt kiểm chứng. Nếu chuyến đã chọn resort, giữ resort. Từ chối chặn cùng khóa mapping logic trong chuyến dù source đổi revision hay bị xóa rồi thêm lại. Chỉnh hồ sơ và edit TripRequest là các hành động riêng.

### Contract và điểm chèn

View `trip_preference_suggestion_card` gồm `offer_id`, binding trip/workflow/episode/revision, trạng thái và `items[{option_id, label, group, target_scope, status}]`. UI hỗ trợ chọn từng mục, nhiều mục, chọn toàn bộ mục tương thích và bỏ qua toàn bộ. Với các lựa chọn loại trừ cùng scalar, UI biểu diễn chọn một. Backend xác nhận lại tập hợp. Payload `trip_preference_suggestion_answer` chỉ gồm `offer_id`, `apply | skip`, danh sách option IDs và binding envelope. Apply cần ít nhất một ID thật, duy nhất và thuộc offer. Skip cần danh sách rỗng. Source ID/revision và mapping version do server giữ. Kết quả `applied`, `partially_applied`, `skipped`, `stale`, `expired`, `no_longer_applicable` hoặc lỗi. Hiển thị thẻ không cấp quyền apply.

1. `PlanTripService.update` kiểm binding và Request Update trước. Chat lắp provider tùy chọn khi đủ quyền. Dùng một hàm eligibility trong module riêng và một điểm dừng điều phối trước các bước phụ thuộc. `_outcome` hiện gọi `_collect_trip_request` sau request parser và sau khi Agent A xác định đích. Đánh giá tại biên collection này sau các blocker về đích/ngày/người và trước khi phát **câu hỏi mới** về target đủ điều kiện, để câu hỏi interests tự sinh không loại hết khả năng đề xuất. Nếu A cần chạy trước để xác minh đích, A chạy với request sẵn có. Kiểm cùng guard ở biên resume trực tiếp từ Chat khi nhánh này bỏ qua request parser. [service.py](../../ai/workflows/planning/service.py#L74), [graph_workflow.py](../../ai/workflows/planning/graph_workflow.py#L1548), [graph_workflow.py](../../ai/workflows/planning/graph_workflow.py#L1664), [chat.py](../../backend/app/api/chat.py#L391)
2. Không chen vào câu hỏi nghiệp vụ đang chờ, câu hỏi mơ hồ hoặc checkpoint đã hoàn thành. Gate riêng và guard trong `_route` dừng tại checkpoint trước stage phụ thuộc, không tạo `PendingQuestion` thứ hai hay tăng quota. Lưu gate, request, receipt và trạng thái trip trong giao dịch phát offer. `TurnResult`, router và Chat chiếu đúng loại thẻ. [graph_workflow.py](../../ai/workflows/planning/graph_workflow.py#L295), [workflow_state.py](../../ai/workflows/planning/workflow_state.py#L144), [turns.py](../../ai/workflows/turns.py#L28)
3. Chat API kiểm payload riêng và revalidate toàn bộ mục được chọn. Tạo `RequestPatch` với provenance user và `SPECIFIED` cho đích được xác nhận, gọi `apply_changes` kết hợp đường semantic edit/invalidation hiện có, và resume từ request đã commit. Nếu chọn một phần, các mục không chọn được ghi nhận từ chối sau khi toàn bộ phần apply thành công. Skip đóng gate và tiếp tục hỏi/lập lịch theo request hiện tại. Nếu có stale, đóng offer đó, giữ request và chỉ đánh giá thẻ thay thế khi người dùng yêu cầu. [request_updates.py](../../ai/workflows/request_updates.py#L55), [graph_workflow.py](../../ai/workflows/planning/graph_workflow.py#L1275)

Agent A, Constraint Planner, Agent B, Agent C, Planning Handoff, Handoff Adapter, Planning Input Builder, Engine và Validator dùng input và logic hiện tại. Profile chưa xác nhận không đi vào các stage dưới dạng hint, điểm xếp hạng, bonus hay constraint. Thay đổi tích hợp giới hạn ở điều phối, projection, Request Update và persistence. Cùng TripRequest phải giữ cùng stage input, scoring, Favorite Bonus, ngân sách, time constraints, CP-SAT và kết quả validation. [graph_workflow.py](../../ai/workflows/planning/graph_workflow.py#L1327), [constraint_planner.py](../../ai/planning/constraint_planner.py#L37), [handoff_adapter.py](../../ai/planning/handoff_adapter.py#L119), [engine.py](../../ai/planning/engine.py#L44), [validator.py](../../ai/planning/validator.py#L40)

## 7. Truy xuất và xác nhận `nextTrip`

Khi Orchestrator nhận diện ý định bắt đầu một chuyến hoặc cần tư vấn điểm đến chưa biết, chẳng hạn “Tôi muốn đi du lịch mà chưa biết đi đâu”, kiểm guard sau Request Update và trước `consult`/catalog selection. Tận dụng hai điểm vào `recommend_destination` và `PlanTripService.update` với một helper ở lớp tư vấn. Dùng tín hiệu intent typed từ Orchestrator, kiểm sự phù hợp với hành động đã validate và binding đang mở. Xác nhận structured quay lại tư vấn/Request Update hiện có. Khi đã có đích hoặc kế hoạch khác, đang chỉnh lịch, đang hỏi lựa chọn đã bind, chỉ xem kết quả, guest hoặc memory tắt, bỏ qua lookup. Các yêu cầu chủ động xem/CRUD `nextTrip` dùng tool quản lý và không chịu điều kiện freshness của retrieval tự động. [recommend_destination.py](../../ai/tools/destination/recommend_destination.py#L11), [service.py](../../ai/workflows/planning/service.py#L74), [consultation.py](../../ai/workflows/destination/consultation.py#L15), [chat.py](../../backend/app/api/chat.py#L316)

### Eligibility và dữ kiện có thể chuyển

- Chỉ đọc object `nextTrip`. Cần `hasTrip=true`, có điểm đến hoặc mô tả hữu ích, không mâu thuẫn với TripRequest hiện tại. Dùng `current_date` và timezone của lượt như Chat. Với ngày cố định, nếu ngày bắt đầu đã qua thì không chủ động mời tiếp tục cả khoảng. Khoảng đã hết, ngày không hợp lệ hoặc thứ tự sai đều bị loại. Với mode linh hoạt, bỏ các tháng đã qua khỏi projection. Loại cả đề xuất khi danh sách vốn có tháng nhưng không còn tháng hiện hành/tương lai. Rỗng nghĩa là linh hoạt, không tự hết hạn. Với plan không có ngày, dùng mức liên quan và trạng thái scope, không lấy `profiles.updated_at` làm thời điểm của chuyến. Bỏ qua hoặc hỏi thêm nếu không xác nhận được tính phù hợp. [chat.py](../../backend/app/api/chat.py#L392), [WhenModal.tsx](../../frontend/src/features/preferences/components/WhenModal.tsx#L59)
- Hỏi bằng nội dung có căn cứ, ví dụ “Bạn có một chuyến đi dự kiến đến Phú Quốc. Bạn muốn tiếp tục kế hoạch này hay xem gợi ý điểm đến khác?” Preview nêu chính xác các dữ kiện sẽ dùng nếu chọn tiếp tục. Nếu chỉ có mô tả hoặc nhiều đích thì hiển thị mô tả rút gọn hoặc danh sách và hỏi lựa chọn trong luồng tư vấn. Kiểm quyền lựa chọn catalog và identity như các lựa chọn hiện có. Tên tự nhập chưa resolve không tự trở thành city hợp lệ hoặc vùng đã xác minh.

| Nguồn `nextTrip` | Dữ liệu có thể áp dụng sau xác nhận | Giới hạn |
| --- | --- | --- |
| `destination/destinations` | `destination.city/province/country` khi resolve và người dùng đã chọn rõ | Một điểm đến theo cơ chế xác minh hiện có. Với nhiều đích, hỏi lựa chọn. Không gộp thành một city hoặc tự chọn. [contracts.py](../../shared/contracts.py#L137), [consultation.py](../../ai/workflows/destination/consultation.py#L15) |
| Cặp ngày cố định | `trip.start_date/end_date` và duration theo quy tắc Request Update | Validate cặp ngày, ngày hiện tại, mâu thuẫn với request. Không suy timezone từ hồ sơ. [request_updates.py](../../ai/workflows/request_updates.py#L55), [contracts.py](../../shared/contracts.py#L170) |
| `flexibleDays/flexibleMonths` | `trip.duration_days` khi người dùng chấp thuận số ngày | Các tháng được hiển thị để hỏi chọn lịch. Không suy ngày cụ thể, không set `trip.timing_note` như quyết định defer lịch khi user chưa chọn. [contracts.py](../../shared/contracts.py#L523) |
| `adults/children` | `travelers.adults/children` khi số lượng thực sự đã chọn, được preview và chấp thuận | Không dùng mặc định 0 của draft làm số người xác nhận. Giữ các giá trị chuyến đã có. |
| `infants/pets/description/hasTrip` | Dữ kiện hiển thị để hỏi thêm | `Travelers` không có field riêng cho infants/pets. Xác nhận thành phần đoàn qua collection hiện có nếu ảnh hưởng lập lịch. Không mặc định cộng dồn, chuyển mô tả thành constraint hay dùng flag làm `itinerary_requested`. [contracts.py](../../shared/contracts.py#L216) |

### Structured answer và vòng đời

Thêm một proposal tư vấn typed `next_trip_offer` và envelope `next_trip_answer` với `offer_id`, `continue | decline` và revision/context hiện hành. Có thể dùng layout câu hỏi lựa chọn và cách chiếu `DestinationConsultation`/receipt hiện có. Dùng loại answer riêng vì ID tiếp tục chuyến dự kiến không phải `destination_option_id` của catalog. Khi có nhiều đích hoặc dữ kiện cần quyết định, câu hỏi tiếp theo dùng luồng hiện có. Khi phát, bind account, conversation, trip/workflow nếu đã có, episode tư vấn hoặc draft identity, request revision và `nextTrip` revision, TTL 10 phút đề xuất. Khôi phục trạng thái ở history/checkpoint. Trước khi continue, tái đọc `nextTrip`, revalidate freshness, profile revision và scope. Stale thì đóng proposal và tiếp tục tư vấn theo yêu cầu mới. [turns.py](../../ai/workflows/turns.py#L19), [chat_context.py](../../backend/app/services/chat_context.py#L117), [chat.py](../../backend/app/api/chat.py#L539)

Continue đưa phần đã preview và chấp thuận qua Request Update. Giữ giá trị chuyến đã xác định, hỏi phần còn thiếu và chỉ chạy planning khi có ý định lập lịch. Decline đi qua luồng tư vấn thông thường và ghi disposition theo đợt tư vấn để không hỏi lại trong cùng draft/episode. Khi đã có `trip_id`, rebind draft sang đúng chuyến qua persistence hiện có, không mang quyết định sang chuyến mới. Không tái kích hoạt chỉ vì reload. Trạng thái tư vấn tách khỏi ledger gợi ý sở thích. Cả continue, decline và việc lập lịch xong đều giữ nguyên object hồ sơ. [conversations.py](../../backend/app/services/conversations.py#L85), [conversations.py](../../backend/app/services/conversations.py#L133)

## 8. Trạng thái, lưu bền và cạnh tranh

| Trạng thái từng mục | Quy tắc |
| --- | --- |
| Chưa đề xuất | Xét khi đủ intent, scope và permission. Mục chưa có quyết định theo khóa logic có thể phát lần đầu. |
| Đang chờ | Một offer đang hoạt động mỗi trip, bind conversation/workflow/episode, request revision và source revision. Reload hoặc replay phục hồi card cũ. |
| Đã chấp thuận | Chỉ các mục đã apply có mặt trong TripRequest. Người dùng có thể sửa chuyến sau đó bằng Request Update thường. |
| Đã từ chối | Skip hoặc mục không chọn trong lần apply thành công. Persist theo trip và khóa logic ổn định gồm target scope và mã mapping. Giữ qua lần đổi source ID hoặc revision. |
| Không còn phù hợp | Source đổi/xóa, opt-out, hết hạn, đổi mapping, scope hoặc request binding. Đóng proposal cũ, giữ quyết định đã có. Có thể yêu cầu đánh giá lại mục chưa bị từ chối. |

### Có cần thêm cột vào `trips`?

| Nơi lưu hiện có | Khả năng và giới hạn |
| --- | --- |
| Conversation draft và turn receipt | Hỗ trợ history, idempotency và `nextTrip` tư vấn trước khi có workflow. `conversations.trip_id` có thể trỏ cùng một trip từ nhiều conversation. Receipt cascade khi xóa conversation. Không dùng làm khóa chống lặp toàn trip. [models.py](../../backend/app/db/models.py#L113), [models.py](../../backend/app/db/models.py#L158), [chat.py](../../backend/app/api/chat.py#L914) |
| Graph snapshot và interaction state | Giữ gate/resume tuyệt đối theo workflow, nhưng nhiều request row có thể cùng `trip_id`. `closed_question_bases` theo workflow và episode. Workflow/binding thay đổi làm thiếu căn cứ quyết định ở phạm vi trip nếu chỉ đọc checkpoint đang hoạt động. [models.py](../../backend/app/db/models.py#L196), [workflow_state.py](../../ai/workflows/planning/workflow_state.py#L55) |
| `trips.workspace` | Có cùng vòng đời trip nhưng là JSON nghiệp vụ chỉnh tay, có revision riêng và được ghi theo hợp đồng workspace. Nhúng state vào đây yêu cầu đổi hợp đồng ghi và phối hợp mọi writer workspace để không mất state. [models.py](../../backend/app/db/models.py#L42), [workspace.py](../../backend/app/models/workspace.py#L131) |

Với yêu cầu giữ từ chối qua thay workflow/conversation kể cả khi conversation cũ bị xóa, các cơ chế trên chưa có state nội bộ cùng vòng đời với trip. Đề xuất ở giai đoạn 3 một cột JSONB nullable trên `trips` cho ID offer hoạt động, binding tối thiểu, trạng thái theo mã logic và thông tin resume tối thiểu. Cột thuộc workflow, scope theo owner và `trip_id`, không sao chép inventory. Trip/checkpoint cũ thiếu dữ liệu được coi là chưa có offer. Giữ chi tiết UI trong receipt và trạng thái chờ trong graph. Trước migration, kiểm quyền cột vì baseline cấp quyền CRUD `trips` trực tiếp cho `authenticated`. Backend là writer của ledger và client không thể sửa trạng thái nội bộ. Nghiệm thu bằng hai conversation cùng trip, xóa conversation phát thẻ, thay workflow và tạo trip mới. Nếu xác minh được một nơi lưu nội bộ hiện có thỏa cả bốn ca thì ưu tiên tái sử dụng nơi đó. [canonical_baseline.sql](../../backend/alembic/sql/canonical_baseline.sql#L377), [persistence.py](../../backend/app/services/persistence.py#L94)

### Giao dịch và resume

- Phát offer trong giao dịch checkpoint/receipt. Thứ tự khóa conversation → workflow → trip → profile khi cần. Một offer active trên trip, TTL 10 phút đề xuất. Giữ khóa ở đoạn kiểm và ghi. Tách khỏi phần downstream có thể gọi LLM. Khi nhận answer, xác thực principal, account memory, lease/TTL, nguồn, request và binding. Validate cả tập trước khi áp dụng. Edit mới đóng offer cũ nếu scope/binding đổi và giữ câu hỏi nghiệp vụ. Sau opt-out, có thể đóng gate mà không đọc inventory. Continue/apply bị chặn.
- Với apply hoặc continue, stage patch đã validate, trạng thái/tombstone, receipt theo `input_id` và marker tiếp tục trong một commit trước downstream. Dùng claim/replay hiện có làm tiền lệ, thêm loại operation riêng để phân biệt với supplemental search. Nếu đã commit rồi timeout, retry đọc request và marker đã lưu rồi resume một lần theo claim. Không chạy lại mutation. Nếu chưa commit, rollback. Skip/decline commit disposition và cho phép resume. GET history/checkpoint chỉ đọc. Tách retry cùng input khỏi input cạnh tranh có revision cũ. Input cùng ID khác payload bị từ chối. [chat.py](../../backend/app/api/chat.py#L213), [persistence.py](../../backend/app/services/persistence.py#L61), [conversations.py](../../backend/app/services/conversations.py#L133)
- History của UI chiếu card và resolution, còn STM/rolling summary loại lượt CRUD và payload profile chưa xác nhận khỏi model projection. Nếu lượt offer cũng có dữ kiện chuyến, giữ dữ kiện chuyến đã validate và lọc phần proposal. Lượt xác nhận chỉ chiếu Request Update hoặc disposition phù hợp. Snapshot/receipt giữ trạng thái thật kể cả khi compact. Đổi hồ sơ, xem thẻ và skip không lập lại lịch đã accept. [conversation_memory.py](../../backend/app/repositories/conversation_memory.py#L69), [chat_context.py](../../backend/app/services/chat_context.py#L152)

### Tương thích Favorite Places

Giữ nguyên Tool Contract và CRUD, `saved_places`, repository/service, Favorite Places Card, handler, structured interaction, confirmation, receipt, quyền/revision/idempotency, memory switch, truy xuất theo candidate IDs, Favorite Bonus và tích hợp Agent B. Chia sẻ hạ tầng registry, router, Context Builder và UI interaction khi tương thích ngược. Giữ nguyên các test và tiêu chí nghiệm thu hiện có của Favorites. Regression phải kiểm cả card và điểm xuất ra. [LONG_TERM_MEMORY.md](LONG_TERM_MEMORY.md), [chat_favorites.py](../../backend/app/services/chat_favorites.py#L148), [selection.py](../../ai/agents/recommendation/selection.py#L74), [test_chat_favorites.py](../../backend/tests/test_chat_favorites.py)

## 9. Sơ đồ Mermaid

### Onboarding, hồ sơ và CRUD từ Chat

```mermaid
flowchart LR
    O[Onboarding] --> P[Profile API]
    F[Editor hồ sơ] <--> P
    T[Chat text] --> L[Orchestrator kiểm contract]
    M[Management Card] --> C[Chat adapter và binding]
    L -->|Đọc hoặc chuẩn bị ghi| C
    C -->|Xác nhận nếu cần| W[Kiểm revision và commit receipt]
    C -->|List| S[Service theo path]
    W --> S
    P <--> S
    S <--> D[(profiles.preferences)]
    W -->|Sau commit| R[Refresh hồ sơ và Management Card]
```

### Write Policy và xử lý xung đột của Management Card

```mermaid
flowchart TD
    T[Chat text] --> I{Ý định quản lý hồ sơ rõ ràng}
    I -->|Mơ hồ| Q[Hỏi lại phạm vi hoặc mục]
    I -->|Theo chuyến| R[Request Update]
    I -->|Hồ sơ| V[Kiểm schema đầu ra]
    V -->|Lỗi lần đầu| H[Gửi lỗi structured cho cùng agent]
    H --> V
    V -->|Hết retry| E[Router báo lỗi]
    V -->|Hợp lệ| P[Chuẩn bị thao tác]
    U[Editor trên Management Card] --> P
    P -->|Cần xác nhận| C[Hiện trước và sau]
    C -->|Hủy hoặc hết hạn| X[Chiếu resolution]
    C -->|Xác nhận| B[Kiểm quyền, revision và receipt]
    P -->|Ghi trực tiếp| B
    B -->|Stale| S[Hiện xung đột và cho tải lại]
    B -->|Hợp lệ| W[Commit và refresh]
```

### Retrieval, xác nhận và resume lập lịch

```mermaid
flowchart TD
    R[TripRequest đã validate] --> G{Đủ ngữ cảnh và đúng quyền}
    G -->|Chưa| Q[Clarification hoặc route hiện tại]
    G -->|Có| P[Lookup subset theo mapping]
    P --> S{Target scope còn thiếu và đủ điều kiện}
    S -->|Không| Q
    S -->|Có| C[Checkpoint gate và Suggestion Card]
    C -->|Chọn và áp dụng| V[Kiểm binding revision và mapping]
    V -->|Stale| Z[Đóng thẻ và giữ request]
    V -->|Hợp lệ| U[Commit Request Update và quyết định]
    C -->|Bỏ qua| X[Lưu từ chối và đóng gate]
    U --> W[Resume workflow hiện tại]
    X --> W
```

### Bắt đầu chuyến đi từ `nextTrip`

```mermaid
flowchart TD
    A[Ý định bắt đầu chuyến] --> C{Chưa xác định đích và đủ quyền}
    C -->|Không| R[Route nghiệp vụ hiện tại]
    C -->|Có| N[Đọc nextTrip và kiểm freshness]
    N -->|Không phù hợp| D[Tư vấn điểm đến]
    N -->|Phù hợp| Q[Câu hỏi tiếp tục kế hoạch hoặc xem đích khác]
    Q -->|Từ chối| D
    Q -->|Tiếp tục| V[Kiểm lại nguồn binding và dữ kiện đã chọn]
    V -->|Stale| D
    V -->|Hợp lệ| U[Request Update và câu hỏi còn thiếu]
    U --> R
```

### Vòng đời từng mục gợi ý sở thích

```mermaid
stateDiagram-v2
    [*] --> ChuaDeXuat
    ChuaDeXuat --> DangCho: Phát offer cho trip
    DangCho --> ChapNhan: Apply hợp lệ
    DangCho --> TuChoi: Skip hoặc không được chọn
    DangCho --> KhongPhuHop: Stale, hết hạn hoặc tắt memory
    KhongPhuHop --> DangCho: Yêu cầu xem lại và còn hợp lệ
    ChapNhan --> [*]
    TuChoi --> [*]
```

## 10. Roadmap triển khai

Module ghi “mới” là vị trí dự kiến. Các mã test tham chiếu mục 11.

| Giai đoạn / Task | Mục tiêu và công việc | File/module và phần tái sử dụng | Dependency | Acceptance Criteria / Test |
| --- | --- | --- | --- | --- |
| 1 / TP-01 | Chuẩn hóa path typed, enum/Other, schema đầy đủ `nextTrip`, projection theo tác vụ và fixtures legacy | Mới `shared/travel_preferences.py`. Dùng các bước onboarding và raw JSON hiện tại | Audit | Tất cả dữ liệu onboarding đọc được, ngoài allowlist được bảo toàn, overlay che đúng. U01–U03 |
| 1 / TP-02 | CRUD theo kiểu, merge, metadata, CAS, khóa và quyền | Mới `backend/app/repositories/profile_preferences.py`, `backend/app/services/travel_preferences.py`. Dùng `ProfileRecord`, principal, DB session. Kiểm grants trước rollout | TP-01 | Thêm/sửa/xóa đúng kiểu và nguồn, không mất sibling, cross-owner/stale bị chặn. U02, D01–D02 |
| 1 / TP-03 | Dùng chung service cho onboarding/hồ sơ. Projection và rà soát legacy. Refetch | `catalog.py`, auth store, OnboardingModal, PersonalizationModal. Giữ pattern controls và lưu hiện tại | TP-02 | Profile API/UI phản ánh commit, places chỉ onboarding, draft xung đột được giữ. I01, E01 |
| 2 / TP-04 | Tool, extraction, contract strict, terminal prepare và retry | Mới `ai/schemas/travel_preferences.py` và handler. Dùng registry, Orchestrator, tool policy, harness và Router | TP-01–02 | Bốn action, đủ `nextTrip`, command mơ hồ hỏi lại, validation retry tối đa một. U04, I02 |
| 2 / TP-05 | Nhánh structured Chat và Management Card, invalidation và STM filter | Mới `backend/app/services/chat_travel_preferences.py` và Management Card. Mở rộng `chat.py`, `turns.py`, `chatApi.ts`, `ChatsHome.tsx`, `useChatTurn.ts`, conversation memory. Dùng pattern Favorites | TP-03–04 | CRUD text/card, confirm/cancel/refresh, giữ câu hỏi đang mở, replay đúng. I03, D03, E01 |
| 3 / TP-06 | Mapping registry và eligibility scoped, cap và revalidation | Mới `ai/workflows/planning/travel_preference_suggestions.py`, provider server lắp từ Chat Context. Dùng TripRequest, taxonomy, catalog logic và provenance | TP-02 | Chỉ bốn nhóm và mapping hỗ trợ. Default, explicit, declined và scope mơ hồ đúng. U05–U06, I04 |
| 3 / TP-07 | Gate/checkpoint, Suggestion Card, apply/skip và ledger theo trip nếu audit persistence giữ kết luận | `planning/service.py`, tối thiểu `graph_workflow.py`, `persistence.py`, `conversations.py`, `models.py`, migration quyền/cột khi cần, `chat.py`, UI card mới. Dùng Request Update, invalidation, claim, receipt | TP-05–06 | Resume đúng trên hai lối vào, từ chối bền qua workflow/conversation, chỉ apply mục chọn, không có input ngoài request. I05–I07, D04–D05, E02–E03 |
| 3 / TP-08 | Tra `nextTrip` theo intent/freshness, structured continue/decline và fallback tư vấn | Mới helper trong `ai/workflows/destination/`. Mở rộng `recommend_destination.py`, `planning/service.py`, `turns.py`, Chat API, UI tương tác. Dùng DestinationConsultation, Request Update và resolver catalog | TP-02, TP-05 | Không trộn với Suggestion Card, resolve lại trước continue, decline giữ hồ sơ, reload/retry đúng. U07, I08, D05, E03 |
| 4 / TP-09 | Regression, acceptance và DB/E2E offline | `ai/tests`, `backend/tests`, Vitest UI. Dùng suites Favorite, STM, workflow, recommendation, budget, hotel và interaction DB hiện có | TP-01–08 | Regression đạt, diff stage inputs và lịch accept đúng. Cập nhật architecture khi ownership thực sự đổi. I09–I11, E04 |

## 11. Acceptance Criteria và ma trận kiểm thử

| ID | Tầng | Ca và điều kiện đạt |
| --- | --- | --- |
| U01 | Unit | Fixtures mọi enum, Other, trống, Unicode, sai kiểu và khóa ngoài scope. Đọc dữ liệu cũ và giữ `places` nguyên vẹn. Schema tool không có `places`, thông tin định danh hay field minh họa mới. |
| U02 | Unit | CRUD scalar, từng phần tử, Other/marker theo cặp, notes và object/cụm `nextTrip`. Duplicate/no-op, conflicting scalar, delete cuối danh sách, recreate stale revision. Kiểm cặp ngày, flexible mode, destination legacy, số người và chuyển `hasTrip=false`. |
| U03 | Unit | Overlay có hoặc rỗng che đúng nhóm, không resurrect item ẩn/xóa, người dùng chỉ khôi phục mục được chọn, giữ raw legacy và sibling. |
| U04 | Unit | Bốn action strict, path/extra keys sai, binding/evidence cũ, option giả, mixed intent, retry đúng agent một lần và trace giữ output gốc. |
| U05 | Unit | Request chưa có/default/explicit giống/explicit khác/declined/inferred mơ hồ. List rỗng có chủ ý. Constraints đối nghịch và path lodging ngoài collection. |
| U06 | Unit | Mọi nguồn trong bảng mapping, provider không hỗ trợ, mất semantic inventory, giới hạn offer, dedup/loại trừ và Other đúng scope. `nextTrip`, notes và `places` không còn đường vào card. |
| U07 | Unit | `nextTrip` không có, false, ngày hiện hành/lỗi thời, timezone ngày hiện tại, các tháng linh hoạt có tháng còn hạn hoặc đều quá hạn, không tháng, nhiều đích, draft đoàn toàn 0 và field không có đích. |
| I01 | Integration | Onboarding → GET → list. Profile edit/delete và nạp lại trên Chat. PATCH thông tin cơ bản/metadata ngoài scope còn tương thích. Nơi duy nhất có places là onboarding. |
| I02 | Integration fake LLM | CRUD đủ nhóm từ text, gồm add/list/update/delete `nextTrip`. Câu tạm thời vào TripRequest, câu mơ hồ hỏi lại, lần retry fail giữ trạng thái. |
| I03 | Integration | Management Card chỉnh scalar/mảng/Other/object, confirm/cancel/TTL/conflict, refresh editor, guest/opt-out. Pending question lập lịch nguyên vẹn. |
| I04 | Integration | Retrieval đúng intent, scope, chỉ bốn nhóm và mapping. Chào hỏi, xem lịch, guest, flag off và `/run` không nhận profile. Không lookup toàn profile ở mọi lượt. |
| I05 | Integration | Gate sau binding và trước stage phụ thuộc ở Chat thường và direct resume. Nếu còn câu nghiệp vụ thì giữ question/quota. Assert chưa xác nhận không có dữ liệu profile trong A/B/C. |
| I06 | Integration | Apply một, nhiều, toàn bộ mục tương thích hoặc skip. ID giả/trùng, hai lựa chọn cùng scalar, stale một mục làm fail cả tập. Chỉ selected patch đúng provenance. Snapshot hồ sơ giữ nguyên. |
| I07 | Integration | Sửa/xóa nguồn, tắt memory, đổi scope hoặc mapping khi card chờ. Kiểm stale sau reload, từ chối không hiện lại, yêu cầu chuyến đổi trực tiếp vẫn hợp lệ. |
| I08 | Integration | Bắt đầu chuyến chưa đích lookup đúng lúc, chuyến khác/đang edit bỏ qua, kế hoạch quá hạn bỏ qua, continue dùng phần preview, decline về tư vấn, resolve nhiều đích bình thường, không ghi hồ sơ sau lập lịch. |
| I09 | Regression | STM/compaction/Context Builder và pending question qua `test_chat_memory`, `test_chat_context_budget`, `test_conversation_memory`. Không biến card pending thành dữ kiện chuyến. |
| I10 | Regression | Toàn bộ Favorites CRUD/Card, structured confirmation, receipt, opt-out, quyền, Agent B retrieval và Favorite Bonus qua `test_chat_favorites`, suite recommendation và UI hiện hành. |
| I11 | Regression | `test_graph_workflow`, `test_interaction_graph`, `test_recommendation_graph_integration`, `test_budget_acceptance`, `test_hotel_workflow`. Cùng request giữ stage inputs/score/giá/Handoff/Engine/Validator. Lịch accept giữ nguyên khi đổi profile, list, skip hoặc replay. |
| D01 | PostgreSQL | Hai tài khoản/guest và role authenticated, thử đọc/ghi chéo và bypass API đối với profile, receipt, ledger. Onboarding và hồ sơ trực tiếp còn quyền cần thiết. |
| D02 | PostgreSQL | Ghi cạnh tranh cùng mục và khác mục, xóa/thêm lại, tắt memory khi đang ghi. Sibling còn nguyên và conflict đúng. |
| D03 | PostgreSQL | Lỗi giữa ghi profile, tin nhắn và receipt hoặc tại commit. Rollback nhất quán, retry cùng input có tối đa một mutation đã commit. |
| D04 | PostgreSQL | Hai conversation cùng trip và answer cạnh tranh. Một offer active, binding chéo bị chặn. Từ chối tồn tại sau đổi workflow/xóa conversation, trip mới có thể thấy sở thích mới nhất. |
| D05 | PostgreSQL | Confirm stale source, lỗi sau commit và trước resume với cả hai luồng. Ledger/draft, patch và receipt nhất quán, retry không chạy patch lần hai. |
| E01 | E2E offline | Từ đăng ký đến profile/Chat đồng bộ, list/add/update/delete qua text và thẻ, editor `nextTrip`, state tải/thành công/xung đột và draft. |
| E02 | E2E offline | Chuyến thiếu/giống/khác sở thích, chọn phần/toàn bộ/skip, kiểm request và lịch, từ chối qua episode mới cùng trip. |
| E03 | E2E offline | Reload/relogin/resume/compaction, hai conversation cùng trip, guest, opt-out và bật lại, continue/decline/stale `nextTrip`. |
| E04 | E2E offline | Chỉnh hồ sơ sau khi lịch được accept, chỉnh Trip Preference trực tiếp, Favorite Places Card và Favorite Bonus giữ hành vi. |
| L01 | Live, cần phê duyệt riêng | Nếu cần đo extraction, dùng dữ liệu/tài khoản giả, 12 mẫu intent giới hạn, một retry, đề xuất cap 1.200 output tokens mỗi lượt thử. Đạt khi mọi args thực thi qua schema, không có ghi nhầm trip-only hoặc xác nhận giả. Chưa chạy trong giai đoạn thiết kế. |

Nghiệm thu theo thứ tự unit, integration fake LLM, PostgreSQL cô lập rồi E2E offline. So sánh profile snapshot, TripRequest, input IDs/receipt, checkpoint và input thực nhận của các node. Khi có run cần điều tra, bắt đầu bằng `python -B -m ai.trace_view --run-id <run_id> --mode summary`, thu hẹp bằng `--step` hoặc `--agent` và giữ event sequence/payload path. Kết quả thực tế được ghi trong [báo cáo nghiệm thu](TRAVEL_PREFERENCES_MEMORY_ACCEPTANCE.md).
