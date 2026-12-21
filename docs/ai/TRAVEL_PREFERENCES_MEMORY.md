# Long-term Memory cho sở thích du lịch của Travelio

Đây là tài liệu audit và thiết kế trước khi triển khai `manage_travel_preferences`. Nguồn chuẩn đề xuất là `public.profiles.preferences`. Onboarding, hồ sơ và chat dùng chung quy tắc đọc/ghi. `manage_favorite_places` tiếp tục quản lý địa điểm cụ thể theo ID catalog trong `saved_places`. Sở thích hồ sơ được dùng như tín hiệu mềm cho lập lịch.

Audit tĩnh trên working tree hiện tại. Các đường dẫn và vị trí dưới đây dẫn đến code đã đọc, gồm cả những thay đổi đang có sẵn trong working tree. Tài liệu tham chiếu [Thiết kế 12 Business Tools](../tools/Travelio_Thiet_ke_12_Business_Tools%20%281%29.pdf), trang 13 (Tool 12) và 14 (Memory System), cùng [bản đồ kiến trúc](../architecture/Architecture.md), [schema](../architecture/Database.md), [Short-term Memory](SHORT_TERM_MEMORY.md) và [Long-term Memory](LONG_TERM_MEMORY.md). Các nhận định về hiện trạng dựa trên source. Các phần từ mục 4 trở đi là đề xuất.

## 1. Audit onboarding, hồ sơ và persistence

### Từ đăng ký đến lần lưu đầu tiên

1. `RegisterModal.handleSubmit` gọi `register`. Auth store gọi Supabase `signUp`, gửi tên trong metadata và xử lý trường hợp cần xác nhận email. Trigger trên `auth.users` tạo profile theo ID tài khoản. Migration tên tách các khóa tên cũ ra cột riêng và giữ các khóa sở thích khác. [RegisterModal.tsx:72](../../frontend/src/features/auth/components/RegisterModal.tsx#L72), [useAuthStore.ts:53](../../frontend/src/features/auth/store/useAuthStore.ts#L53), [canonical_baseline.sql:36](../../backend/alembic/sql/canonical_baseline.sql#L36), [backfill:12](../../backend/alembic/versions/20261130_profile_names_backfill.py#L12)
2. Khi có session, auth store đọc `preferences, first_name, last_name` trực tiếp từ Supabase, lọc khóa định danh cũ và đưa kết quả vào Zustand. `AppShell.OnboardingPrompt` dựa vào `onboardingComplete`. Các bước giữ bản nháp phía client. Bước cuối trim các trường cần thiết rồi gửi một lần bằng `savePreferences`. [useAuthStore.ts:101](../../frontend/src/features/auth/store/useAuthStore.ts#L101), [AppShell.tsx:26](../../frontend/src/app/AppShell.tsx#L26), [OnboardingModal.tsx:29](../../frontend/src/features/preferences/components/OnboardingModal.tsx#L29), [OnboardingModal.tsx:129](../../frontend/src/features/preferences/components/OnboardingModal.tsx#L129)
3. `savePreferences` tách tên khỏi JSON và gọi `PATCH /api/v1/profile` với `preferences_patch`. API dùng ID từ JWT, tra `ProfileRecord` trực tiếp qua SQLAlchemy, flush, validate view và commit. Supabase cấp SELECT/UPDATE cho `authenticated` và RLS áp dụng `auth.uid()` với từng profile. Schema DB là JSONB `NOT NULL DEFAULT '{}'`, không có schema phần tử sở thích trong JSON. [useAuthStore.ts:65](../../frontend/src/features/auth/store/useAuthStore.ts#L65), [auth.py:22](../../backend/app/api/auth.py#L22), [catalog.py:126](../../backend/app/api/catalog.py#L126), [models.py:29](../../backend/app/db/models.py#L29), [canonical_baseline.sql:377](../../backend/alembic/sql/canonical_baseline.sql#L377)

### Dữ liệu và validation hiện tại

Nhãn bên dưới là giá trị thực được lưu, kể cả khi giao diện dịch sang tiếng Việt. Kiểm tra bắt buộc của onboarding thuộc luồng hoàn thành biểu mẫu, nên CRUD hồ sơ sau đó có thể có nhóm trống.

| Nhóm | Kiểu và giá trị hiện tại | Vị trí code |
| --- | --- | --- |
| `travelStyle.companions`, `.budget`, `.splurges`, `.other` | Mảng `Solo`, `Couple`, `Family`, `Friends`. Budget là một trong `$ On a budget`, `$$ Sensibly priced`, `$$$ Upscale`, `$$$$ Luxury`. Splurges là mảng `Stay`, `Restaurants`, `Experiences`, `Other`. `.other` tối đa 500 ký tự, được lưu nếu chọn `Other`. UI yêu cầu companions, budget, splurges, nhưng điều kiện Continue không buộc text cho splurge `Other`. | [TravelStyleStep.tsx:5](../../frontend/src/features/preferences/components/TravelStyleStep.tsx#L5), [OnboardingModal.tsx:39](../../frontend/src/features/preferences/components/OnboardingModal.tsx#L39) |
| `accommodation.styles`, `.loyaltyPrograms`, `.styleOther`, `.loyaltyOther` | Hai mảng chọn nhiều. Styles gồm `Luxury hotels`, `Boutique hotels`, `Bed & breakfasts`, `Budget-friendly hotels`, `Hostels`, `Campgrounds`, `Eco-lodges`, `Inns`, `Resorts`, `Motels`, `Short-term rentals`, `Other`. Loyalty gồm `Marriott Bonvoy`, `Hilton Honors`, `World of Hyatt`, `IHG One Rewards`, `Wyndham Rewards`, `Choice Privileges`, `Accor Live Limitless (ALL)`, `Best Western Rewards`, `GHA Discovery`, `Other`. UI yêu cầu lựa chọn ở cả hai nhóm và text ≤500 cho mỗi `Other` được chọn. | [AccommodationStep.tsx:5](../../frontend/src/features/preferences/components/AccommodationStep.tsx#L5), [OnboardingModal.tsx:45](../../frontend/src/features/preferences/components/OnboardingModal.tsx#L45) |
| `foodPreferences.restaurants`, `.dietaryRestrictions`, `.restaurantOther`, `.dietaryOther` | Restaurants gồm `Fine dining & gourmet`, `Local street food`, `Cafes/bistros`, `Family restaurants`, `Vegetarian / vegan eateries`, `Food trucks`, `Ethnic cuisine`, `Farm-to-table`, `Fast casual`, `Pub / tavern food`, `Bakeries`, `Coffee shops`, `Other`. Dietary gồm `Gluten-free`, `Dairy-free`, `Vegetarian`, `Vegan`, `Pescatarian`, `Halal`, `Kosher`, `Other`. UI yêu cầu lựa chọn ở cả hai nhóm và text ≤500 cho `Other`. | [FoodPreferencesStep.tsx:5](../../frontend/src/features/preferences/components/FoodPreferencesStep.tsx#L5), [OnboardingModal.tsx:49](../../frontend/src/features/preferences/components/OnboardingModal.tsx#L49) |
| `wrappingUp.activities`, `.other`, `.notes` | Mảng `Outdoors`, `Live music`, `Art & museums`, `Bars & nightlife`, `Sports games`, `Fitness`, `Shopping`, `Movies & theater`, `Comedy shows`, `Wellness & spa`, `Other`. UI yêu cầu ít nhất một lựa chọn, text `Other` ≤500 và notes tự do ≤2.000. | [WrappingUpStep.tsx:5](../../frontend/src/features/preferences/components/WrappingUpStep.tsx#L5), [OnboardingModal.tsx:53](../../frontend/src/features/preferences/components/OnboardingModal.tsx#L53) |
| `places.visited`, `.wishlist` | Hai mảng tên địa danh do người dùng nhập, trim, giới hạn UI 120 ký tự, tránh trùng không phân biệt hoa thường trong từng danh sách. Không có PK catalog trong hợp đồng này. | [PlacesStep.tsx:4](../../frontend/src/features/preferences/components/PlacesStep.tsx#L4) |
| `nextTrip` | `hasTrip` boolean/null, mô tả ≤2.000, địa điểm/ngày dạng chuỗi, tùy chọn ngày linh hoạt, số người và thú cưng theo form. Có chuyến thì yêu cầu địa điểm hoặc mô tả và ngày kết thúc không trước ngày bắt đầu khi điền cả hai. Trả lời chưa có chuyến thì chỉ lưu `hasTrip`. | [NextTripStep.tsx:7](../../frontend/src/features/preferences/components/NextTripStep.tsx#L7), [OnboardingModal.tsx:42](../../frontend/src/features/preferences/components/OnboardingModal.tsx#L42), [OnboardingModal.tsx:131](../../frontend/src/features/preferences/components/OnboardingModal.tsx#L131) |
| Cấu hình/ghi chú khác | `personality` có `neutral`, `casual`, `professional`. `city`, `website` và `assistantNotes` là text, `onboardingComplete` và `longTermMemory` là cờ theo UI. Tên dùng cột profile. Travel/food/lodging dùng checkbox với toggle theo giá trị. | [PersonalityStep.tsx:4](../../frontend/src/features/preferences/components/PersonalityStep.tsx#L4), [AssistantSetupModal.tsx:38](../../frontend/src/features/auth/components/AssistantSetupModal.tsx#L38), [AccountSettingsModal.tsx:46](../../frontend/src/features/auth/components/AccountSettingsModal.tsx#L46), [PersonalizationModal.tsx:25](../../frontend/src/features/auth/components/PersonalizationModal.tsx#L25) |
| `personalizationMemories` | Object theo nhãn hiển thị `Travel party`, `Accommodation`, `Budget`, `Food`, `Interests`, mỗi giá trị là danh sách chuỗi. Editor trim, yêu cầu chuỗi có nội dung, giới hạn textarea 2.000 ký tự, lưu cả mảng theo index. | [PersonalizationModal.tsx:60](../../frontend/src/features/auth/components/PersonalizationModal.tsx#L60), [PersonalizationModal.tsx:85](../../frontend/src/features/auth/components/PersonalizationModal.tsx#L85) |

### Hành vi hồ sơ và rủi ro tích hợp

- `PersonalizationModal` lấy snapshot từ auth store. Mỗi nhóm có các hàng diễn giải dữ liệu onboarding. Khi nhóm tương ứng trong `personalizationMemories` là mảng, modal hiển thị mảng ấy kể cả `[]`. Bấm Add/Edit/Delete lưu vào overlay này, kể cả thao tác bắt đầu từ hàng onboarding. Vì vậy xóa hàng trên UI có thể để lại nguyên giá trị cấu trúc trong profile. Nếu AI đọc trực tiếp các khóa onboarding, sở thích đã bị người dùng ẩn/xóa qua UI có thể xuất hiện lại. [PersonalizationModal.tsx:6](../../frontend/src/features/auth/components/PersonalizationModal.tsx#L6), [PersonalizationModal.tsx:27](../../frontend/src/features/auth/components/PersonalizationModal.tsx#L27), [PersonalizationModal.tsx:60](../../frontend/src/features/auth/components/PersonalizationModal.tsx#L60), [PersonalizationModal.tsx:85](../../frontend/src/features/auth/components/PersonalizationModal.tsx#L85)
- GET trả `preferences: dict`. PATCH nhận `dict` tự do, bác update rỗng hoặc kết hợp full replacement với patch, chỉ kiểm tra kiểu boolean của `longTermMemory` trong object. `jsonb ||` merge ở cấp khóa ngoài cùng. Hai writer đụng cùng group vẫn có thể ghi đè cả object con, còn `preferences` cho phép thay toàn bộ. JSONB có thể chứa mảng theo ORM, nên lỗi hình dạng dữ liệu cũ phải được xử lý khi đọc. Chưa có repository/service dùng chung cho CRUD preference. [catalog.py:126](../../backend/app/api/catalog.py#L126), [models.py:29](../../backend/app/db/models.py#L29)
- `updated_at` do trigger profile cập nhật cho mọi update. Giá trị này không chỉ ra preference nào đổi. Auth store thay snapshot sau khi tự lưu và khi nạp session. Modal giữ thêm state riêng, vì vậy thay đổi do Chat hoặc tab khác cần cơ chế đọc lại. RLS giới hạn quyền theo chủ sở hữu. Quyền UPDATE hiện tại vẫn cho phép client trực tiếp của chủ hồ sơ bỏ qua API và quy tắc ghi mới nếu giữ nguyên quyền trên cột preferences. [canonical_baseline.sql:36](../../backend/alembic/sql/canonical_baseline.sql#L36), [canonical_baseline.sql:377](../../backend/alembic/sql/canonical_baseline.sql#L377), [useAuthStore.ts:78](../../frontend/src/features/auth/store/useAuthStore.ts#L78), [PersonalizationModal.tsx:15](../../frontend/src/features/auth/components/PersonalizationModal.tsx#L15)

## 2. Audit chat, memory và lập lịch

| Thành phần | Hành vi hiện tại và khả năng tái sử dụng |
| --- | --- |
| Chat API và Context Manager | `send_message` xác thực chủ hội thoại, kiểm tra binding của câu hỏi/workflow, khóa lượt và replay receipt cho cùng input. Một nhánh gửi thẳng đến `graph.run_turn` khi resume/answer tương tác, nhánh thông thường nạp STM và gọi Orchestrator. `TurnContext.model_input` chiếu yêu cầu/form/câu hỏi/references của chuyến, chưa có projection sở thích hồ sơ. [chat.py:200](../../backend/app/api/chat.py#L200), [chat.py:357](../../backend/app/api/chat.py#L357), [chat_context.py:126](../../backend/app/services/chat_context.py#L126), [context.py:67](../../ai/orchestration/context.py#L67) |
| STM và Rolling Summary | Repository đọc cặp lượt hoàn tất theo conversation và `memory_seq`; 6 lượt gần, batch compact tối đa 3, ngưỡng 9 lượt. Summary 4.096 byte, tối đa 1.200 output tokens, lưu cùng cursor bằng CAS. `compact` gọi agent không có tool, phản hồi lỗi kiểm tra cùng agent tối đa một lần. Builder giữ input và dữ kiện nghiệp vụ bắt buộc, chọn cặp lượt/section dưới target 48 KiB và hard context/token limit. [chat_memory.py:6](../../ai/schemas/chat_memory.py#L6), [conversation_memory.py:64](../../backend/app/repositories/conversation_memory.py#L64), [rolling_summary.py:16](../../ai/orchestration/rolling_summary.py#L16), [context_builder.py:21](../../ai/orchestration/context_builder.py#L21) |
| Favorite Places | Registry có handler; `ChatFavorites.prepare` phân giải lựa chọn/list/đề xuất, `answer` kiểm tra receipt, revision và opt-out rồi ghi qua `SavedPlaces`. Chủ sở hữu đến từ server. `SavedPlaces.allowed` đọc `longTermMemory`, mặc định bật khi thiếu khóa trong object. Chat giữ receipt, tin nhắn và mutation trong giao dịch xác nhận. Đọc riêng cho Agent B dùng giao tập candidate IDs đủ điều kiện. Favorite Bonus chỉ tác động lựa chọn ứng viên tùy chọn, không thay score xuất ra. [saved_places.py:21](../../backend/app/repositories/saved_places.py#L21), [chat_favorites.py:50](../../backend/app/services/chat_favorites.py#L50), [chat_favorites.py:148](../../backend/app/services/chat_favorites.py#L148), [chat.py:497](../../backend/app/api/chat.py#L497), [agent B:397](../../ai/agents/recommendation/agent.py#L397), [selection.py:74](../../ai/agents/recommendation/selection.py#L74) |
| Orchestrator, Tool Registry và Agent Harness | Orchestrator xây registry theo handler được lắp, có đường tiếp tục từ câu trả lời đã bind, dùng harness với tối đa 4 bước, 3 tool calls và một validation retry. `ChatToolPolicy` chặn nhiều lời gọi trong một batch, khóa tool retry và giới hạn writer lập lịch. Harness quản lý validation có cấu trúc, trace, cache cùng ID/tham số và budget. Registry hiện chưa đăng ký `manage_travel_preferences`. [llm_orchestrator.py:24](../../ai/orchestration/llm_orchestrator.py#L24), [registry.py:11](../../ai/tools/registry.py#L11), [harness.py:35](../../ai/agents/runtime/harness.py#L35), [tool_policy.py:6](../../ai/orchestration/tool_policy.py#L6) |
| Response Router và Composer | Router trả trực tiếp nhánh favorite và lỗi, phân luồng câu hỏi lập lịch và chỉ gọi Composer khi có dữ kiện phù hợp với mục đích. Composer chạy như agent riêng. Đây là mẫu cho response CRUD từ kết quả đã kiểm chứng và thông báo thất bại do server tạo. [response_router.py:118](../../ai/orchestration/response_router.py#L118), [response_router.py:165](../../ai/orchestration/response_router.py#L165), [composer.py:12](../../ai/orchestration/composer.py#L12) |
| TripRequest và constraint | `Preferences` theo chuyến có interests, pace, transport và `taxonomy_interests` có `is_hard`. `TripRequest.should_ask` và `ConstraintPlanner` dùng provenance, quyết định từ chối, default, trường theo ngày và điều kiện bắt buộc. Chèn profile vào các trường này có thể làm thay đổi hỏi đáp hoặc feasibility. Preferences trong workspace cũng thuộc chuyến. [contracts.py:270](../../shared/contracts.py#L270), [contracts.py:478](../../shared/contracts.py#L478), [constraint_planner.py:37](../../ai/planning/constraint_planner.py#L37), [constraint_planner.py:128](../../ai/planning/constraint_planner.py#L128), [workspace models:134](../../backend/app/models/workspace.py#L134), [workspace planning:76](../../backend/app/services/planning.py#L76) |
| Agent A và tư vấn | Agent A nhận TripRequest/context, giữ vùng đã phân giải và kiểm tập ứng viên hợp lệ trước khi xếp hạng. `recommend_destination` cũng có thể nhận ranking của Orchestrator qua luồng tư vấn. Cần bao phủ cả ranking Orchestrator và ranking được ủy quyền. [destination/agent.py:146](../../ai/agents/destination/agent.py#L146), [destination/agent.py:219](../../ai/agents/destination/agent.py#L219), [plan_trip.py:29](../../ai/tools/itinerary/plan_trip.py#L29), [consultation.py:15](../../ai/workflows/destination/consultation.py#L15) |
| Agent B, Agent C và graph | B lập query theo taxonomy hoặc interests của chuyến và chọn ứng viên catalog, có nhánh nơi ở theo `trip.lodging_preferences`. C phân tích `request.preferences`, `budget.preferences`, lodging và giá để phân bổ rồi tạo đánh giá cho Handoff. Graph gọi A, Constraint Planner, B, C, Handoff và Validator; cache phụ thuộc projection của request. API `/run` cũng gọi workflow. [search_plan.py:7](../../ai/agents/recommendation/search_plan.py#L7), [recommendation/agent.py:322](../../ai/agents/recommendation/agent.py#L322), [recommendation/agent.py:503](../../ai/agents/recommendation/agent.py#L503), [budget/agent.py:94](../../ai/agents/budget/agent.py#L94), [graph_workflow.py:1327](../../ai/workflows/planning/graph_workflow.py#L1327), [graph_workflow.py:925](../../ai/workflows/planning/graph_workflow.py#L925), [dependency_invalidation.py:53](../../ai/workflows/planning/dependency_invalidation.py#L53), [workflows.py:220](../../backend/app/api/workflows.py#L220) |

Trong các đường lập lịch đang có, cá nhân hóa trực tiếp đến từ yêu cầu chuyến đi và Favorite Bonus. Các đường đọc profile đã kiểm tra nằm ở auth/hồ sơ và công tắc Favorites. Chat Context, A/B/C và `/run` chưa đọc các trường phong cách, ăn uống hay lưu trú của profile để cá nhân hóa. Những trường tên profile dùng ở workspace phục vụ hiển thị thành viên. [chat.py:408](../../backend/app/api/chat.py#L408), [saved_places.py:26](../../backend/app/repositories/saved_places.py#L26), [workspace API:220](../../backend/app/api/workspace.py#L220), [workflows.py:220](../../backend/app/api/workflows.py#L220)

## 3. Tham khảo SE373

Các path trong bảng tính từ checkout `D:/uit/SE373 - Kỹ thuật xây dựng hệ thống Agentic AI/Project/nhom-34`.

| Kỹ thuật | Bằng chứng và áp dụng cho Travelio |
| --- | --- |
| Bộ nhớ theo tài khoản và phiên | `app/src/db/migrations/0003_customer_memory.up.sql:2–26` tạo binding workspace/user/customer và pending actions. `agent/src/customer_memory/repository.py:58–94,114–124,142–174` xác thực binding, dùng read snapshot hoặc khóa khi ghi, scope query theo customer. `agent/src/memory.py:22–31,42–76,350–419` lưu STM và compaction theo conversation. Travelio có sẵn principal và RLS profile, nên tái sử dụng scope tài khoản và scope conversation của mình. |
| Nhận diện và extraction | `agent/src/tools/customer_memory_tools.py:5–49` định nghĩa tool với mô tả đề xuất save/update/delete theo yêu cầu khách. `agent/src/customer_memory/service.py:135–170,216–245,270–289` dùng allowlist và validation trước khi lập đề xuất. `relevance.py:36–72` và `preference_removal.py:16–37` dùng từ khóa/từ ngữ thu hồi trong nghiệp vụ hỗ trợ khách. Áp dụng tách ý định của model khỏi kiểm tra của server. Travelio giao diễn giải ngôn ngữ cho Orchestrator theo `AGENTS.md`. |
| Xác nhận, thay thế và thu hồi | `agent/src/customer_memory/confirmation.py:11–49` và `repository.py:176–214,252–344` kiểm mục đang hoạt động, khóa action, áp dụng rồi kết thúc đề xuất; đường replace lưu dấu vết và xử lý dữ liệu summary có liên quan. `service.py:369–400` chỉ resolve qua host UI. Travelio dùng receipt/card và expected revision đã có tiền lệ ở Favorites. Erasure audit, TTL tài khoản và xử lý lịch sử toàn hệ thống của SE373 dành cho yêu cầu xóa dữ liệu rộng hơn. |
| Retrieval và budget | `repository.py:148–174` dùng PostgreSQL full-text, scope trước khi xếp hạng. `service.py:15,251–267,291–367` giới hạn truy xuất tự động mặc định 5 mục, có lọc chủ đề và dedup. `agent/src/loop/agent.py:1097–1118` ràng buộc context loader và budget tool. `agent/src/context.py:93–141,184–193,320–365` kiểm toàn request và gắn dữ kiện khách hàng dưới dạng tham chiếu không đáng tin cậy về mặt chỉ dẫn. Travelio giữ top-k, ngân sách và provenance, dùng đường dẫn JSON/enum vì miền dữ liệu nhỏ và có cấu trúc. |
| Kiểm thử | `agent/tests/test_customer_memory.py:15,71` kiểm allowlist khi đọc/ghi. `app/tests/test_customer_identity.py:38` kiểm relogin và cách ly. `agent/tests/test_memory_forgetting.py:149` kiểm history/context/replay sau xóa. `agent/tests/test_memory_replacement.py:105,172,272,288` kiểm phiên bản, xung đột, rollback và race. `eval/run_offline.py` và `eval/README.md` là điểm vào đánh giá offline. Tái sử dụng cách kiểm cả trạng thái lưu và dữ kiện model thực nhận, chạy trên fixture tài khoản/hội thoại tách biệt. |

## 4. Gap Analysis và kiến trúc đề xuất

| Gap so với Tool 12 và Memory System | Phương án |
| --- | --- |
| JSON hiện hữu chứa đủ phần lớn nhóm nhưng thiếu schema CRUD, ID mục, provenance và revision. | Giữ các khóa onboarding làm dữ liệu chuẩn, thêm projection theo từng mục và metadata nhỏ trong cùng JSONB. Dùng một service và một repository cho mọi nguồn ghi. |
| Overlay của UI có thể che cả dữ liệu onboarding đã bị xóa hoặc sửa. | Tôn trọng overlay khi đọc dữ liệu cũ. Rà soát từng nhóm có overlay trước khi mở khóa cá nhân hóa và thao tác typed của nhóm đó. |
| Profile đọc ở frontend và Favorites, planner chưa có tín hiệu account. | Adapter theo principal đọc snapshot hiện tại. Context Builder lọc theo mục đích. Tín hiệu theo lượt đi bên cạnh TripRequest và có lineage cho stage thực sự dùng. |
| Chat thiếu contract, write policy và đồng bộ với hồ sơ. | Tool contract giới hạn action/path/value. Chat ghi qua giao dịch dùng chung với receipt. Profile UI gọi API và nạp lại khi có thay đổi đã commit. |
| Full replacement, shallow patch và direct writes có thể bỏ qua revision. | Chuyển writer đang hoạt động sang thao tác có scope. Giữ phần sở thích được quản lý khỏi đường ghi toàn bộ và chốt quyền DB trước khi bật Chat write. |

`TravelPreferencesService` đề xuất chịu trách nhiệm chuẩn hóa projection, validation dùng chung, CRUD và đọc soft hints. `ProfilePreferencesRepository` đọc theo `ProfileRecord.id`, khóa profile cho thao tác ghi và thực thi trong session của caller. Profile API xử lý identity/tên như hiện tại và ủy quyền nhóm preference. Adapter chat xử lý intent có cấu trúc, đề xuất và receipt. Context Builder sở hữu selection/budget, còn A/B/C sở hữu cách dùng tín hiệu. Tách cờ rollout CRUD và cờ rollout personalization để thử nghiệm độc lập, đồng thời áp dụng công tắc tài khoản `longTermMemory` cho hai nhánh chat sau khi chốt nội dung công tắc. Hồ sơ và onboarding tiếp tục truy cập thông tin khi tắt.

## 5. Data Model và Tool Contract

### Projection từ `profiles.preferences`

| Loại mục | Biểu diễn đề xuất |
| --- | --- |
| Enum chọn nhiều | Dùng path + mã giá trị ổn định từ allowlist. Ví dụ `wrappingUp.activities:Outdoors`. Đổi một mục là thao tác nguyên tử remove/add trong cùng danh sách, không thay giá trị khác. |
| Scalar enum | Dùng ID theo path, ví dụ `travelStyle.budget`. Add vào vị trí đã có giá trị khác trả `conflict` để người dùng chọn update. |
| Text đi kèm `Other` | Một mục theo path con, liên kết với marker `Other` trong mảng. Validate liên kết và sửa/xóa đồng thời hai trường. `Other` không mang ý nghĩa riêng cho retrieval. |
| Nội dung tự do có cấu trúc | Đề xuất thêm khóa tùy chọn `travelPreferenceDetails` trong JSONB cho `activity` và `lodging_feature`, mỗi mục có ID UUID, nhóm và `value` giữ nguyên ý người dùng. Trần đề xuất 20 mục mỗi tài khoản, 200 ký tự và 800 byte UTF-8 mỗi mục. Dùng cho trường hợp cần nhiều giá trị cụ thể như biển, leo núi và hồ bơi bên cạnh các lựa chọn onboarding. Các trường `Other` hiện có chỉ chứa một chuỗi cho mỗi nhóm nên không đủ cho xóa/cập nhật từng giá trị độc lập. |
| Metadata | Khóa tùy chọn `travelPreferenceMeta` giữ version schema, revision nhóm cho inventory/phân trang và revision theo mục cho update/delete. Metadata do server sinh gồm `source` (`onboarding`, `profile`, `chat`, `legacy`) và `updated_at`. Legacy có `updated_at: null` khi không biết thời điểm thực. Cấp revision mới khi thay đổi trạng thái thực, kể cả tạo lại cùng ID. Dữ liệu legacy chưa có metadata dùng snapshot baseline, chỉ cấp revision lưu bền khi chạm dữ liệu. Profile `updated_at` giữ ý nghĩa hiện tại. |

MVP quản lý nhóm `travelStyle`, `accommodation`, `foodPreferences`, `wrappingUp.activities` và các trường `Other` liên kết. `wrappingUp.notes` và `assistantNotes` vẫn là ghi chú hồ sơ, không tự tạo sở thích. `places.visited/wishlist`, personality, city, cấu hình memory và `nextTrip` nằm ngoài phạm vi tool. Chỉ các trường trong danh sách cho phép mới được chiếu sang tool hoặc agent. Ví dụ `Family` không sinh số khách, `Luxury` không sinh số tiền, `Gluten-free` không thành điều kiện an toàn thực phẩm được xác minh.

Xử lý dữ liệu cũ theo đường đọc tương thích, giữ khóa chưa biết. Chuỗi lạ, sai kiểu, marker `Other` thiếu text hoặc entry vượt giới hạn giữ nguyên trong dữ liệu gốc và gắn trạng thái cần rà soát. Các toán tử mới kiểm dữ liệu được chạm; tránh làm hỏng patch tên hay nhóm hợp lệ do lỗi ở nhóm khác. Khi có overlay, chỉ các hàng legacy hiện hữu được hiển thị trong nhóm đó; `[]` vẫn cho nhóm rỗng. Liên hệ cố định với nhóm UI hiện tại, gồm `Budget` → budget/splurges, `Travel party` → companions, `Accommodation` → lodging/loyalty, `Food` → food, `Interests` → activities. Những hàng mô tả do UI tạo hoặc người dùng gõ có thể chứa nhiều ý, nên hiển thị để rà soát như văn bản, không đưa vào planning. Typed CRUD cho nhóm bị che trả `legacy_review_required`. Người dùng xác nhận giữ/bỏ các mục typed cụ thể hoặc chuyển văn bản thành mục rõ nghĩa trước khi gỡ overlay qua cùng một giao dịch. Nếu chưa duyệt trải nghiệm rà soát thì giữ nhóm ở trạng thái tương thích và vẫn cho quản lý hàng văn bản trong hồ sơ. Dùng test dữ liệu thực tế đã ẩn danh trước khi chọn triển khai chuyển đổi.

### Giao dịch, đồng bộ và quyền ghi

- Onboarding gửi payload hiện có qua service, ghi rõ originating operation đã được server kiểm tra, cùng kiến trúc save tên và preferences một lần. Profile editor dùng thao tác theo mục hoặc nhóm có expected revision, thay projection theo kết quả server. Giữ bố cục, nút và tương tác hiện tại. Khi chỉnh text trong modal, giá trị enum phải khớp lựa chọn chuẩn hoặc dùng nhóm chi tiết đã hỗ trợ. Trường hợp mơ hồ giữ bản nháp và báo lỗi xác định. Không diễn giải lại văn bản cũ để tự ghi vào profile.
- Khi `PATCH /profile` dùng patch lồng, repository khóa hàng, đọc bản hiện tại, kiểm revision mục hoặc nhóm bị tác động, giữ sibling keys và chỉ ghi phần thay đổi. Với full replacement legacy, giữ tương thích với khóa ngoài nhóm quản lý như test `lang`. Request không version mà có khả năng thay/xóa dữ liệu quản lý như bản snapshot cũ trả conflict và yêu cầu tải lại. Chỉ cho phép initialization có kiểm tra nhóm/onboarding chưa được khởi tạo. Không cho client sửa metadata server. Trước khi bật writer chat, kiểm caller dùng `.from('profiles').update`, turn test với role `authenticated` và thu hẹp quyền UPDATE trên `preferences` hoặc áp quy tắc tương đương tại DB; giữ SELECT hiện tại. [Test hợp đồng hiện tại:230](../../backend/tests/test_workspace.py#L230)
- Add trùng trả `unchanged` và giữ metadata. Update/delete dùng ID và expected revision do server đã chiếu hoặc bind. Với request mới gặp mục đã xóa trả `not_found`, còn replay cùng input/confirmation nhận đúng kết quả cũ, không thực thi lại. Dedup enum theo mã chính xác, chi tiết dùng khóa so sánh Unicode NFC/casefold và khoảng trắng thống nhất chỉ để đối chiếu, giữ nguyên `value`. Không hợp nhất hai cách diễn đạt chỉ vì chúng có vẻ đồng nghĩa. CAS theo mục chặn ghi đè trên cùng mục, lock + merge giữ hai cập nhật khác mục khi cả hai binding còn hợp lệ.
- Chat sử dụng `input_id` và receipt hiện hành, gắn payload đề xuất với principal, conversation, assistant message, revision và TTL đề xuất 10 phút. Giữ thứ tự khóa conversation → profile. Nhánh ghi tái đọc opt-out dưới khóa, cập nhật dữ liệu và staged receipt/phản hồi trong cùng giao dịch. Bypass graph cho xác nhận nên không đi qua các commit checkpoint trung gian. Retry sau lỗi commit có thể áp dụng lại một lần nếu giao dịch trước đã rollback; khi đã commit, replay receipt. Profile dùng CAS, thao tác add cùng giá trị idempotent và khi kết quả HTTP không rõ thì GET lại trước khi gửi patch mới.
- Chat trả `travel_preferences_changed` sau commit để invalidate profile theo user ID, theo mẫu invalidation Favorites. Personalization refetch khi mở lại/focus và sau event thay đổi trong cùng tab. Nếu đang có draft, giữ draft với revision cũ để server phát hiện xung đột. Profile → AI lấy snapshot mới ở next input, qua các conversation. Tab chuyển tài khoản bỏ kết quả fetch cũ theo ID đã bind. [favoriteInteraction.ts:20](../../frontend/src/features/chat/services/favoriteInteraction.ts#L20), [useAuthStore.ts:92](../../frontend/src/features/auth/store/useAuthStore.ts#L92)

### Contract `manage_travel_preferences` đề xuất

Một discriminated union theo `action`, strict types, cấm khóa ngoài schema. `category` suy ra từ path ở server. Dùng tên kiểu riêng cho selector mà model đã thấy. Mỗi lượt có tối đa một thao tác ghi. Hỏi người dùng chọn thứ tự nếu có nhiều thay đổi độc lập trong một câu.

| Action | Input model | Kiểm tra và kết quả |
| --- | --- | --- |
| `list` | `action`, `group?`, `cursor?`, `limit?` mặc định 10, tối đa 20 | Cursor opaque do server phát hành, bind user + filter + inventory revision. Sort path rồi ID ổn định. Trả `items`, `next_cursor?`, `warnings`. Nếu inventory đổi, yêu cầu bắt đầu lại phân trang. |
| `add` | `action`, `path`, `value`, `intent: explicit_long_term`, `evidence` | Enum/raw text tùy path; kiểm allowlist, giới hạn và opt-out. Trùng trả `unchanged`, scalar đang có giá trị khác trả `conflict`, còn lại trả `created` hoặc `needs_confirmation` với chi tiết mới. |
| `update` | `action`, `preference_id` hoặc selector `path + old_value`, `value`, `intent`, `evidence` | Kiểm mục thực sự tồn tại trong profile, đúng nhóm và khác giá trị đích đã có. Server bind revision, trả `unchanged`, `needs_confirmation`, `conflict`, `not_found` hoặc `needs_input`. Không dùng update để đổi nhóm. |
| `delete` | `action`, `preference_id` hoặc selector `path + old_value`, `intent`, `evidence` | Chỉ xóa một mục có binding chính xác, trả `needs_confirmation`, `not_found` hoặc `needs_input`. Xóa/cancel/resume đọc trạng thái cuối qua receipt. |

`evidence` ghi ID của tin người dùng hiện tại và đoạn trích tối đa 240 ký tự nếu cần. Server có thể kiểm đoạn trích là substring của tin đã bind, đây là validation tham chiếu và giới hạn. Model chịu trách nhiệm diễn giải ý định. Model chỉ được chọn `preference_id` từ danh sách hiện hành đã chiếu hoặc dùng selector định kiểu. Server tự thêm principal, revision, source, thời gian và khóa idempotency. Xác nhận qua `travel_preference_answer {proposal_id, decision}` và conversation revision trong request của người dùng, loại trừ trường answer của planning và Favorites. Không nhận `confirmed`, IDs account, số revision do model tự tạo hoặc nội dung do Composer sinh làm thẩm quyền ghi.

Kết quả typed gồm `status`, `item?` hoặc `items?`, `next_cursor?`, `warnings?`, `proposal?` và `error?`. Mỗi item có `id`, `category`, `path`, `value`, `source`, `updated_at`, `revision` khi có binding. Phân biệt `needs_input`, `unsupported`, `legacy_review_required`, `memory_disabled`, `forbidden`, `conflict`, `failed`, `cancelled`, `expired` và `applied`. Người dùng nhận lý do hoặc cách tiếp tục từ Router. Composer chỉ có thể diễn đạt kết quả đã validate khi có nhu cầu cụ thể. CRUD mặc định dùng câu trả lời xác định dựa trên dữ liệu đã commit.

## 6. Memory Extraction, Write Policy và Retrieval

### Quyết định ghi

Orchestrator đọc tin hiện tại cùng ngữ cảnh chuyến/câu hỏi đang mở và phân biệt `explicit_long_term`, yêu cầu của chuyến và trường hợp mơ hồ. Prompt mô tả allowlist, ý định và ví dụ. Metadata do user/LLM nhập chỉ là dữ kiện. Không chạy extraction hậu kỳ trên toàn bộ lịch sử. Code kiểm schema, binding/sự phù hợp giữa trường và giới hạn; không dùng regex hoặc bộ phân loại thứ hai để chấm lại cách LLM hiểu câu người dùng. Giữ output gốc trong trace. Output sai dừng thực thi, gửi lỗi có cấu trúc, mã giá trị hợp lệ và ngữ cảnh liên quan cho chính Orchestrator tối đa một lần. Retry chỉ có tool preference, không ghi gì trước khi validate lại. Hết retry hoặc lỗi thực thi thì Router báo lỗi và giữ trạng thái đã lưu. Các lỗi concurrency và quyền là kết quả nghiệp vụ, không retry model để thay revision hay lách điều kiện.

| Tin người dùng | Quyết định dự kiến |
| --- | --- |
| “Tôi có những sở thích du lịch nào?” | `list` từ DB. Dùng phân trang, giải thích nhóm chưa chuẩn hóa nếu có cảnh báo. |
| “Từ giờ ưu tiên các hoạt động ngoài trời.” | `add` enum `wrappingUp.activities:Outdoors`, ghi trực tiếp nếu schema, group và quyền hợp lệ. Nếu có sẵn, trả `unchanged`. |
| “Nhớ là tôi thích du lịch biển.” | Đề xuất detail `activity` với giá trị cụ thể và hiển thị để xác nhận. `Outdoors` rộng hơn ý định này. Chỉ dùng taxonomy `beach` làm ánh xạ retrieval khi quy tắc đã được duyệt. |
| “Từ giờ ưu tiên khách sạn có hồ bơi.” | Đề xuất detail `lodging_feature`, xác nhận trước khi thêm. Không coi `Resorts` tương đương với có hồ bơi. |
| “Chuyến này tôi muốn đi biển” hoặc “Lần này tôi muốn đi xe máy.” | Đi theo luồng chuyến hiện tại. Giữ profile nguyên trạng, kể cả khi cuộc hội thoại kết thúc hoặc được compact. |
| “Tôi thích leo núi.” | Nếu đang trả lời câu hỏi của chuyến, chỉ dùng cho chuyến. Nếu đang trả lời câu hỏi hỏi rõ về ghi nhớ, tiếp tục flow xác nhận nếu binding còn hiệu lực. Nếu thiếu phạm vi, hỏi có muốn ghi cho những lần sau không. |
| “Tôi không còn thích leo núi nữa.” hoặc “Xóa sở thích du lịch mạo hiểm của tôi.” | Bind mục hiện hành chính xác và đề xuất xóa. Nếu có nhiều khả năng, hiển thị lựa chọn. Nếu mục vắng, báo không tìm thấy. Xóa sở thích tích cực khác với ghi một điều cần tránh lâu dài. |
| “Nhớ sở thích X” với path ngoài schema, dữ liệu riêng tư ngoài nghiệp vụ hoặc giá trị mơ hồ | Trả `unsupported` hoặc hỏi ý định cụ thể. Đề xuất đưa vào nhóm detail chỉ khi ý nghĩa và phạm vi phù hợp. |

MVP cho ghi trực tiếp add enum rõ ràng, còn custom add, update và delete dùng xác nhận. Nếu một lượt vừa muốn quản lý profile vừa lập lịch, yêu cầu phân thứ tự hoặc kết thúc luồng CRUD trước và ghi nhận rằng yêu cầu còn lại cần lượt kế. Tool Policy khóa loại tác vụ và dừng ở mọi kết quả preference terminal. Card không tiêu thụ hoặc đình chỉ câu hỏi planning đang mở. Câu trả lời đã bind sang planning tiếp tục đi nhánh hiện có; xác nhận preference có trường riêng. Guest và tài khoản tắt memory nhận thông báo phù hợp, inventory/profile account không xuất hiện trong model context của các lượt ấy.

### Chính sách đọc

| Cách truy xuất | Đánh giá |
| --- | --- |
| Structured | Một lookup profile theo ID, lọc theo tác vụ, nhóm, path và enum. Có thể kiểm revision/xóa, giải thích được vì sao chọn. Chọn cho MVP. Mapping tái sử dụng ID có sẵn trong [shared/taxonomy.py:5](../../shared/taxonomy.py#L5) và vocab catalog khi có bằng chứng. |
| Semantic qua embedding | Có thể hữu ích khi inventory text lớn và cần ngữ nghĩa ngoài mapping. MVP có item cap, scope hẹp và cần kiểm trạng thái hiện hành. Embedding tăng chi phí, đường lưu và nghĩa vụ đồng bộ xóa. |
| Hybrid | Có thể bổ sung xếp hạng semantic sau lọc scope nếu bộ kiểm thử có đủ ca hụt recall. Trước mắt dùng tag/schema và ánh xạ chính xác đã review cho một số detail; detail chưa có mapping vẫn quản lý được qua CRUD. |

Đọc theo stage cần dùng và principal đã bind. `list` gọi riêng và trả inventory hiện hành. Với planning, xác định nhóm cần đọc từ action/stage và request có cấu trúc, lấy snapshot nhỏ một lần cho input, reuse trong cùng lần chạy. Khi Orchestrator chưa biết tác vụ, phần sở thích trong prompt đầu ra chỉ dựa vào context planning có binding rõ và nằm trong budget. Với lượt mới chưa có binding, đọc tại handler sau khi action rõ. Nếu Orchestrator đã gửi sẵn ranking tư vấn mà chưa có căn cứ profile, dùng nhánh ủy quyền xếp hạng hiện có khi người dùng yêu cầu tư vấn cá nhân hóa. Khi đó Agent A nhận soft hints từ handler và ranking do A tạo, Orchestrator contract phải cho phép ủy quyền rõ ràng. Bỏ qua lookup tự động ở greeting, CRUD và trả lời thông tin thông thường.

Giữ tối đa 8 mục trong snapshot theo tác vụ, tối đa 4 mục mỗi stage A/B/C và toàn bộ block đưa vào một request tối đa 1.024 byte UTF-8 hoặc 512 token ước lượng, lấy giới hạn đến trước. Ưu tiên giá trị khớp miền tác vụ và có mapping hoặc bằng chứng catalog. Tie-break ổn định theo path/ID. Kiểm trên toàn bộ request, gồm tool schema và output reserve, qua `ContextBuilder.fits`. Chèn sau context bắt buộc, câu hỏi đang mở và dữ kiện/ref đã được chọn. Cùng tồn tại với Favorites theo budget, bỏ dần mục ít liên quan và bỏ cả block nếu cần. Đọc lỗi thì tiếp tục planning cơ sở và trace mã lỗi, còn `list` báo lỗi đọc. Bổ sung test đi qua nhánh STM tắt và nhánh server-bound continuation.

Đọc profile mới ở mỗi input thực thi, gồm các đường resume trực tiếp khi lập lại một stage mềm. Chỉ giữ snapshot của một lần thực thi; lượt mới rà lại phần tín hiệu thật sự liên quan. Không cấp lại từ cache, Rolling Summary, kết quả list cũ, card, lịch sử chat, checkpoint hay replay receipt. Projection cho STM loại các lượt CRUD, đề xuất/xác nhận và phần kết quả/hint. Tóm tắt cũ hoặc lời người dùng trong lịch sử vẫn có thể chứa câu nhắc sở thích. Đánh dấu history/summary là dữ kiện hội thoại và ưu tiên danh mục mới có kiểm chứng; model chỉ sử dụng profile hints từ kênh typed hiện hành. Thiếu tín hiệu hiện hành không cho phép khôi phục sở thích đã xóa. Tin nhắn người dùng hiện tại vẫn có thể diễn đạt yêu cầu mới. Giữ lịch sử và raw trace theo policy hiện có, phân biệt truy xuất để cá nhân hóa với xóa dữ liệu khỏi lịch sử.

## 7. Tích hợp với Context Builder và workflow

| Thành phần | Tín hiệu, thời điểm và hiệu ứng |
| --- | --- |
| Chat Context / Orchestrator | Nhận capability đã bind quyền và các enum có thể dùng. Dùng snapshot tùy mục đích như mục 6, trình bày nguồn là `stored_profile_preference`. Prompt cho biết mức ưu tiên và cấm lấy history làm bằng chứng memory hiện hành. Xử lý CRUD qua adapter/Router. |
| PlanTripService / TripRequest | Dùng kiểu `TravelPreferenceHints` riêng ở biên thực thi graph/agent, giữ ID và revision của mục đã dùng trong lineage. Áp hint sau khi request hiện tại và câu trả lời đang mở đã được validate. Không gán hint vào `preferences.interests`, `taxonomy_interests`, `trip.lodging_preferences`, `budget.preferences`, trường form, source `user` hoặc quyết định hỏi đáp. `ConstraintPlanner`, Solver và Validator giữ đầu vào và quy tắc hiện tại. |
| Agent A / recommend_destination | Dùng hoạt động có mapping và loại môi trường như biển/bảo tàng để phân hạng trong tập vùng hợp lệ khi người dùng đang tìm gợi ý. Giữ vùng khóa, ngày, ngân sách, avoid và giới hạn catalog. Chỉ ưu tiên nếu có dữ kiện vùng phù hợp, kể cả khi Orchestrator ủy quyền cho A. `companions` chỉ là ngữ cảnh tùy chọn khi phù hợp yêu cầu hiện tại và có bằng chứng. |
| Agent B | Dùng `activities`/detail đã map để định hướng một phần slot tìm ứng viên tùy chọn trong demand hiện có, giữ baseline queries và cap. Dùng `accommodation.styles`, detail tiện nghi và `foodPreferences.restaurants` để ưu tiên ứng viên cùng nhóm khi có bằng chứng catalog. Dietary hỗ trợ gợi ý từ dữ kiện đã xác minh, không bảo đảm an toàn hoặc thay điều kiện rõ ràng của chuyến. Loyalty chỉ dùng khi catalog có trường đáng tin cậy. Chỉ áp sau filter và reservation của chuyến. Có thể dùng tiêu chí phụ trong các ứng viên ngang điểm tại stage hiện tại, không cộng bonus memory vào `place_score` hay score Solver. Mục đã nhận thứ tự từ Favorite Bonus giữ thứ tự Favorites, không được hưởng thêm ưu tiên phụ từ cùng tín hiệu. |
| Agent C | Chỉ dùng `budget`/`splurges` cho thứ tự gợi ý giữa các phương án giá đã đủ điều kiện, khi chuyến không có ưu tiên chi rõ ràng. Giai đoạn đầu giữ ở mức tie-break trên phương án khả thi, bỏ qua nếu chưa có vị trí an toàn để tích hợp. Không suy ra tiền, thay budget cap, phạm vi, cận giá, coverage hay kết quả validate do model sinh. Không tăng số lượt gọi C. |
| Workflow, checkpoint và API | Lắp provider tại backend chat trước cả hai nhánh Orchestrator và `graph.run_turn` trực tiếp. Đưa hint liên quan vào projection của stage A/B/C đã tiêu thụ, so sánh effective hint IDs/revisions đã chọn khi planning thực sự chạy lại. Không invalidate stage vì đổi khóa không liên quan. Khi hint đổi/xóa, tính lại từ stage bị ảnh hưởng và các dependency hiện có với request chưa hoàn tất. Stage A đã bind vùng giữ binding. Lượt CRUD và lịch đã chấp nhận không khởi động lại graph. Replay receipt trả ảnh lịch sử; lần chạy/replan mới đọc hiện hành. MVP rollout cho AI Chat, API `/run` có cấu trúc giữ hành vi hiện tại. Theo dõi parity để quyết định mở rộng. |

Giải quyết xung đột theo phạm vi cụ thể của yêu cầu. Điều kiện đã xác minh và yêu cầu hiện tại ở cấp toàn chuyến, dịch vụ hoặc ngày thắng profile ở đúng phạm vi đó. Ví dụ chọn bảo tàng cho ngày 2 vẫn cho phép sở thích ngoài trời ảnh hưởng slot tự do ngày khác, còn “chuyến này chỉ đi trong nhà” loại toàn bộ hint `Outdoors`. Nếu constraint chưa rõ, giữ câu hỏi hiện hành hoặc bỏ hint cho phần chưa xác định. Profile vẫn giữ giá trị người dùng đã lưu từ trước. Việc sửa chuyến không gọi writer profile.

## 8. Sơ đồ luồng

### 8.1 Đăng ký và thiết lập ban đầu

```mermaid
flowchart LR
    R[RegisterModal] -->|Email và metadata tên| A[Supabase Auth]
    A -->|Trigger auth.users| P[(Profile theo tài khoản)]
    A -->|Phiên đăng nhập| Z[Auth store]
    P -->|Profile và onboardingComplete| Z
    Z --> O[OnboardingModal kiểm tra form]
    O -->|Tên và preferences_patch| H[Profile API]
    H -->|Khởi tạo và commit| P
    H -->|Profile đã lưu| Z
```

Luồng hiện tại đi trực tiếp từ Profile API đến ORM. Khi áp dụng thiết kế, cạnh ghi đi qua service/repository chung ở sơ đồ 8.2.

### 8.2 CRUD từ hồ sơ và AI Chat

```mermaid
flowchart TD
    UI[Personalization UI] -->|Đọc hoặc thao tác có revision| API[Profile API và principal]
    U[Người dùng chat] -->|Tin hoặc câu trả lời có binding| Chat[Chat API và receipt]
    Chat -->|Tin thường| O[Orchestrator và Tool Policy]
    O -->|Action đã validate| T[Travel Preferences Adapter]
    Chat -->|Xác nhận đã bind| T
    API --> S[TravelPreferencesService]
    T -->|Đọc hoặc áp dụng thay đổi được phép| S
    S --> R[Repository theo profile ID]
    R --> DB[(profiles.preferences)]
    S -->|Kết quả typed| Router[Response Router]
    T -->|Đề xuất cần xác nhận| Router
    Router -->|Card hoặc trạng thái| U
    S -->|Profile đã commit| UI
    Router -->|Invalidation sau commit| UI
```

### 8.3 Extraction và ghi nhớ

```mermaid
flowchart TD
    I[Tin mới và phạm vi chuyến] --> O[Orchestrator xác định ý định]
    O -->|Theo chuyến| P[Luồng TripRequest]
    O -->|Mơ hồ| Q[Hỏi người dùng về phạm vi hoặc mục]
    O -->|Ghi nhớ rõ ràng| V[Validate contract và binding]
    V -->|Sai schema hoặc giới hạn| E[Feedback cho Orchestrator tối đa một lần]
    E -->|Hết lượt hoặc lỗi| N[Router báo lỗi]
    E -->|Kết quả mới| V
    V -->|Add enum hợp lệ| S[Service kiểm quyền và revision]
    V -->|Sửa xóa hoặc thêm chi tiết| C[Receipt đề xuất và card]
    C -->|Xác nhận từ người dùng| S
    C -->|Hủy hoặc hết hạn| N
    S -->|Áp dụng trong giao dịch chat| DB[(Profile và receipt)]
```

### 8.4 Retrieval và Context Builder

```mermaid
flowchart LR
    C[Chat Context Manager] -->|Principal và tác vụ đã bind| G{Có quyền và cần memory}
    G -->|Có| R[Đọc profile hiện hành]
    R --> P[Chiếu các item phù hợp theo stage]
    P --> B[Context Builder áp item cap và budget]
    G -->|Không| B
    M[TripRequest câu hỏi STM] --> B
    F[Favorite references có binding] --> B
    B -->|Request bắt buộc và hint tùy chọn| O[Orchestrator hoặc planning adapter]
```

### 8.5 Dùng sở thích trong lập lịch

```mermaid
flowchart TD
    U[TripRequest hiện tại] --> A[Agent A trong vùng hợp lệ]
    H[Hints đã lọc theo lượt và stage] -.-> A
    A --> P[Constraint Planner]
    P --> B[Agent B tìm và chọn ứng viên hợp lệ]
    H -.-> B
    F[Favorite Lookup] -.-> B
    B --> C[Agent C xác minh và đánh giá giá]
    H -.->|Ưu tiên chi mềm nếu có ích| C
    C --> D[Handoff và Solver]
    D --> V[Validator]
    V --> L[Lịch đã chấp nhận]
```

### 8.6 Xung đột với yêu cầu hiện tại

```mermaid
flowchart TD
    U[Yêu cầu hiện tại và scope] --> K{Cùng scope với hint}
    H[Sở thích từ profile] --> K
    K -->|Khác scope| S[Chỉ xem xét trong scope còn phù hợp]
    K -->|Cùng scope| Q{Tương thích điều kiện và ý định chuyến}
    Q -->|Có| S
    Q -->|Xung đột hoặc thiếu căn cứ| R[Giữ yêu cầu chuyến và bỏ hint ở scope này]
    S --> B[Xếp hạng mềm trong tập hợp lệ]
    R --> B
```

## 9. Roadmap triển khai

Các module ghi “mới” là tên dự kiến. Các test ID dẫn đến ma trận mục 10. Mỗi bước có thể nghiệm thu offline trước khi mở cờ cho bước sau.

| Task | Mục tiêu và công việc | File dự kiến và phần tái sử dụng | Dependency | Acceptance và test |
| --- | --- | --- | --- | --- |
| TP-01 | Chốt allowlist, nhóm triển khai, payload onboarding, fixtures profile legacy hợp lệ/sai kiểu/overlay rỗng. Định nghĩa projection read-only và cách xử lý `Other`. | Mới `shared/travel_preferences.py`, `backend/tests/fixtures/travel_preferences/`. Dùng constants của các `*Step.tsx`, `ProfileRecord`, `shared/taxonomy.py`. | Duyệt mục 11 về scope và legacy | Cùng payload onboarding đọc được thành item, giữ dữ liệu cũ, không suy diễn overlay. U01–U03. |
| TP-02 | Xây repository/service chuẩn hóa CRUD; lock profile, merge lồng, CAS, idempotency, metadata và bảo vệ phạm vi ghi. Kiểm kê quyền/caller write trực tiếp trước khi thay quyền. | Mới `backend/app/repositories/profile_preferences.py`, `backend/app/services/travel_preferences.py`. Dùng SQLAlchemy session, RLS baseline, cách bind principal của `SavedPlaces`. Migration quyền cột chỉ khi đã kiểm caller và được duyệt. | TP-01 | Hai writer khác mục cùng giữ được kết quả, stale mutation bị chặn, ghi lỗi hoàn tác và replay an toàn. U04, D01–D04. |
| TP-03 | Route Onboarding và Profile qua service. Dùng thao tác theo mục và bản mới từ server trong modal, giữ layout. Chốt trải nghiệm rà soát overlay, cập nhật store theo user. | `api/catalog.py`, `useAuthStore.ts`, `OnboardingModal.tsx`, `PersonalizationModal.tsx`; giữ API GET/PATCH và component/controls hiện tại. | TP-02 | Hợp đồng onboarding/hồ sơ cũ tương thích theo policy, từng mục typed cập nhật đúng field; chưa rà soát không hiện lại dữ liệu bị che. I01, E01. |
| TP-04 | Định nghĩa args/result và schema ID hợp lệ, thiết kế prompt extraction, xử lý mixed intent, opt-out, confirmation và structured feedback. | Mới `ai/schemas/travel_preferences.py`; sửa `ai/prompts/orchestrator.py`, `ai/orchestration/tool_policy.py`. Tái sử dụng pattern `favorite_places.py`, registry và harness. | TP-01 | Tool schema phân nhánh theo action. Sử dụng fixture model có đúng intent và output lỗi, giữ trace output gốc và tối đa một retry. U05, I02. |
| TP-05 | Cài adapter CRUD, receipt/card xác nhận, route trả kết quả và invalidation profile UI. Lắp registry có điều kiện, scope principal/flag, dừng terminal. | Mới `backend/app/services/chat_travel_preferences.py`, `ai/tools/travel_preferences.py` nếu cần adapter độc lập. Sửa `api/chat.py`, `llm_orchestrator.py`, `registry.py`, `response_router.py`, `turns.py`, `chatApi.ts`, `useChatTurn.ts`. Tái sử dụng transactional receipt, card và replay của Favorites. | TP-02, TP-03, TP-04 | CRUD xuyên chat, transaction profile + response, idempotency và pending questions, không chạy A/B/C. I02–I04, D03–D04, E02. |
| TP-06 | Xây structured retrieval theo action/scope, caps, opt-out và tách khỏi STM. Bật profile hints có kiểm ngân sách, gắn nguồn vào trace. | `app/services/chat_context.py`, `app/repositories/conversation_memory.py`, `ai/orchestration/context.py`, `context_builder.py`, `llm_orchestrator.py`, prompt summarizer khi cần. Dùng lại `LLMRequest`, memory projection, cửa sổ STM. | TP-02, TP-05 | Context không có giá trị đã xóa/tắt, dữ kiện bắt buộc và cửa sổ STM giữ hành vi. U06, I05–I06, E03. |
| TP-07 | Xây soft hints ở biên PlanTripService/graph. Tích hợp tư vấn/ranking A và B theo catalog; thêm C chỉ khi xác định được điểm tie-break an toàn. Làm dependency projection theo stage và test resume. | `ai/workflows/planning/service.py`, `graph_workflow.py`, `dependency_invalidation.py`, `ai/workflows/destination/consultation.py`, `ai/agents/destination/agent.py`, `ai/agents/recommendation/search_plan.py`, `agent.py`, `selection.py`, có thể `ai/agents/budget/agent.py`. Dùng taxonomy, candidate selection, Validator, graph projection và Favorite Bonus hiện có. | TP-06 | Fixture có chỗ phân hạng mềm thì kết quả đổi đúng hướng; yêu cầu rõ thắng, checkpoints hợp lệ, cùng constraints và validation. U07, I07–I08, E04. |
| TP-08 | Nghiệm thu offline, so sánh traces và kết quả fixture trước/sau. Chạy DB test cô lập, E2E, chuẩn bị rollout theo cờ. Chỉ chạy live khi được phép riêng. | `backend/tests/test_chat_travel_preferences.py` mới, `ai/tests/test_travel_preferences.py` mới, test hiện có của STM/Favorites/workflow, Vitest và UI smoke. Cập nhật bản đồ kiến trúc khi triển khai thực tế làm đổi ownership. | TP-01 đến TP-07 | Mọi test P0 bên dưới đạt, có số liệu A/B theo fixture và biên bản quyết định rollout. L01 tùy phê duyệt. |

## 10. Kế hoạch kiểm thử và tiêu chí nghiệm thu

| ID | Tầng | Tình huống và kết quả cần kiểm |
| --- | --- | --- |
| U01 | Unit | Payload các bước onboarding → projection có enum, scalar, `Other` đúng. Thiếu nhóm, mảng rỗng, legacy `{}`, `null` trong nhóm hoặc sai shape đọc an toàn. Giữ `nextTrip`, identity và personal settings ngoài tool. |
| U02 | Unit | Cover mỗi giá trị UI, kiểm `Other` đi cùng text, literal `Other` không match planning, ký tự Unicode và trần byte. Drift test giữa allowlist và options frontend, kể cả budget một lựa chọn. |
| U03 | Unit | Overlay có mảng text, có đè sửa/xóa và `[]` trên profile cũ. Projection nhìn thấy đúng hàng legacy, không khôi phục preference ẩn. Review nguyên tử giữ đúng các item đã chọn. |
| U04 | Unit | Add trùng, scalar đã tồn tại khác giá trị, update đích đã có, xóa mục, update cùng giá trị, dedup Unicode không sửa `value` gốc. So sánh no-op, revision và metadata trước/sau. |
| U05 | Unit | Schema từng action, enum và path sai, selector/stale ref, key ngoài schema, pseudo-confirmation, bindings điều kiện, vượt cap, evidence từ tin cũ. Raw output giữ nguyên và lỗi có cấu trúc. |
| U06 | Unit | Retrieval lọc stage/scope, thứ tự ổn định, top 8, 4/stage, budget cả UTF-8 và output reserve. Test block quá lớn, STM tắt, favorite refs và active question có mặt. |
| U07 | Unit | Chỉ hint liên quan ảnh hưởng projection stage, scope ngày/dịch vụ đúng, decline/explicit thắng, pace/transport và hard constraints giữ nguyên. Một ứng viên favorite không nhận ưu tiên lặp. |
| I01 | Integration | Profile API với onboarding fixture, edit theo mục và reload. Điều chỉnh khóa hồ sơ ngoài phạm vi đi đường hợp lệ, legacy replacement có khả năng mất dữ liệu quản lý trả conflict. |
| I02 | Integration | Harness dùng fake LLM đi hết list/add/update/delete. Kiểm explicit dài hạn, câu tạm thời, câu chưa rõ, hai intent, unsupported, tool schema sai sửa được một lần, sai lần hai Router báo lỗi. Assert không có graph/composer trong CRUD mặc định, không phát sinh ghi từ STM. |
| I03 | Integration | Xác nhận đúng/sai card, cancel/expire, binding sang conversation khác, guest, opt-out giữa proposal và confirm, câu hỏi planning vẫn giữ binding. Same-call-id với args khác bị từ chối. |
| I04 | Integration | Chat write có kết quả rồi profile GET thấy giá trị, profile PATCH rồi Chat list thấy giá trị. Guest/flag off không được thấy inventory. Receipt list cũ chỉ dùng replay hiển thị, cursor cũ bị từ chối khi revision đổi. |
| I05 | Integration | Với history, summary, receipt, snapshot còn giá trị đã xóa, spy model request và stage input để xác nhận không phát lại như memory hiện hành. Lỗi lookup không làm hỏng lịch; CRUD list báo lỗi. |
| I06 | Integration | STM compaction qua nhiều batch và cursor CAS, active question, place refs, Favorite CRUD/Bonus và phân trang giữ hành vi. Chạy `test_chat_memory`, `test_chat_context_budget`, `test_conversation_memory`, `test_chat_favorites`. |
| I07 | Integration | Cố định catalog/routing/giá và fake agent. So sánh cùng TripRequest với memory on/off, profile biển khi chưa chọn vùng, preference ngoài trời vs điều kiện trong nhà, hồ bơi có/không có bằng chứng, ưu tiên Stay với ngân sách rõ. Assert A/B/C chỉ nhận phần phù hợp, Validator chấp nhận, giá và giới hạn giống hợp đồng. |
| I08 | Integration | Resume đường interaction trực tiếp, checkpoint chưa hoàn thành sau sửa/xóa profile, retry cùng input, lịch đã accept, `/run` cấu trúc và replan. Chỉ invalidate stage phụ thuộc, giữ binding vùng và artifact đã accept. Chạy `test_graph_workflow`, `test_recommendation_graph_integration`, `test_budget_acceptance` và `backend/tests/test_hotel_workflow.py`. |
| D01 | Database | Dùng PostgreSQL test cô lập. Profile A/B và guest, quyền authenticated trực tiếp, RLS lẫn scope session backend. Thử body/cursor/card tham chiếu chéo tài khoản. Verify trigger tạo profile, dữ liệu legacy và JSONB chưa biết không mất. |
| D02 | Database | Hai transaction song song sửa mục khác trong cùng nhóm, sửa cùng mục, xóa rồi thêm lại và xác nhận cũ, toggle off cạnh tranh một mutation. Verify lock order và revision thực tế. |
| D03 | Database | Cưỡng bức lỗi giữa ghi profile và lưu receipt/assistant hoặc lỗi commit. Kiểm cả hai bảng rollback. Retry sau rollback thực thi một lần, receipt replay sau commit không ghi lần hai. |
| D04 | Database | Hai conversation cùng tài khoản và hai thao tác confirm cùng proposal. Một kết quả commit, nhánh stale báo conflict, profile PATCH cạnh tranh không ghi đè state. |
| E01 | End-to-end | Đăng ký/xác nhận đăng nhập, hoàn tất onboarding, mở Personalization rồi sửa và đọc lại. Fixture overlay rỗng giữ nhóm rỗng và UI giữ bố cục. |
| E02 | End-to-end | Chat list/add/update/delete, mở lại hồ sơ thấy giá trị, đang edit thì giữ draft và báo stale nếu cạnh tranh. Profile update → chat mới thấy dữ liệu. Guest và tài khoản khác không nhìn thấy. |
| E03 | End-to-end | Qua ít nhất hai conversation và relogin. Xóa ở profile, reload/tab focus và tiếp tục chat dài đã compact. Sở thích đã xóa vắng khỏi inventory hiện tại và gợi ý. |
| E04 | End-to-end | Cặp chuyến tương đương với memory bật/tắt, tác vụ chỉ sửa lịch, mixed Favorites và Preferences. So sánh pools, lựa chọn và itinerary hợp lệ, cả constraints lẫn budget vẫn được xác minh. |
| L01 | Live LLM, chỉ sau khi duyệt | Bộ dữ liệu giả gồm 12 lượt khởi đầu độc lập, bao phủ explicit, trip-only, mơ hồ, unsupported, list và xung đột. Tối đa 1 validation retry/lượt, tổng 24 calls, 256 output token/call, trần tổng đề xuất 80.000 input và 6.144 output tokens, dừng nếu chạm trần. Dùng intent/action/snapshot chuẩn, đòi 0 false-positive account write, ≥11/12 quyết định đúng và tất cả args thực thi qua schema. Không gọi lại toàn graph hay Composer trong đợt live này. |

Ưu tiên unit và integration dùng fake adapter, rồi DB cô lập và E2E. Nghiệm thu bắt buộc không có ghi trái scope, ghi nhầm yêu cầu tạm thời, sai quyền hoặc mất dữ liệu cạnh tranh trong toàn bộ fixture offline. Trên fixture cá nhân hóa, ghi lại input constraint, IDs ứng viên, favorite score/order và kết quả Validator trước/sau. Khi đánh giá trace theo một run, bắt đầu bằng `python -B -m ai.trace_view --run-id <run_id> --mode summary`, thu hẹp theo `--step` hoặc `--agent`, lưu event sequence và payload path. Trace nghiệp vụ ghi lý do chọn/bỏ, số mục, giới hạn, revision và kết quả, giữ raw output LLM theo cơ chế trace hiện có.

## 11. Rủi ro và quyết định cần xác nhận

| Quyết định | Đề xuất mặc định và tiêu chí chốt |
| --- | --- |
| Legacy overlay và UI | Ưu tiên giữ hiệu lực hàng người dùng nhìn thấy, kể cả `[]`. Phê duyệt cách rà soát và nâng cấp từng nhóm; kiểm fixture có edit/delete một dòng được tạo từ nhiều giá trị onboarding. |
| Phạm vi mới trong JSONB | Duyệt `travelPreferenceDetails` và `travelPreferenceMeta`, cap 20 detail và hai nhóm ban đầu. Nếu hoãn mở rộng, các ví dụ biển/hồ bơi chỉ có thể đi qua trường `Other` đã được người dùng chọn rõ, hoặc báo giới hạn. |
| Bảo vệ writer và client cũ | Duyệt điều chỉnh quyền cột hoặc DB guard sau khi rà soát caller và role triển khai. API giữ phần hợp đồng ngoài nhóm managed. Chỉ bật chat writer khi override mất dữ liệu đã được chặn xuyên các đường ghi. |
| Consent và lifecycle | Duyệt add enum trực tiếp, xác nhận cho custom/update/delete, TTL 10 phút và nội dung công tắc chung. Việc tắt memory dừng truy xuất/CRUD qua chat, giữ dữ liệu để người dùng tiếp tục quản lý từ hồ sơ. Xóa từng preference dừng dùng trong tương lai. Nếu cần xóa khỏi transcript/trace, thiết kế thêm phạm vi, retention và quyền riêng. |
| Mức độ cá nhân hóa | Duyệt mapping `beach`/hoạt động/tiện nghi có chứng cứ, cách đánh giá memory khi user nói theo ngày hoặc dịch vụ, và ngưỡng không làm chìm ứng viên baseline. Bật A/B trước, cân nhắc C theo kiểm thử giá. |
| Phạm vi rollout lập lịch | Mặc định Chat trước, bao gồm nhánh resume trực tiếp. Xác nhận khi nào bật `/run` và chính sách cho workflow chưa hoàn tất. So sánh lineage của artifacts trước/sau bằng fixture. |

Giai đoạn này kiểm tra source và tài liệu. Các test, migration quyền và cuộc gọi live ở roadmap đều là công việc dự kiến.
