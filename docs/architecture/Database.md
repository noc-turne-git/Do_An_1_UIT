# Database

`places.supported_meals` là mảng `breakfast/lunch/dinner`; `dish_types` là mảng
loại món ăn. `null` nghĩa là chưa đủ thông tin, `[]` nghĩa là không có dịch vụ
tương ứng. `meal_service_evidence` lưu nguồn và cơ sở ước lượng. Migration
`20261221_meal_services` thêm ba cột này. Dữ liệu bổ sung từ tên catalog được
ghi rõ là ước lượng, không được coi là menu đã xác minh. Solver dùng
`experience_type` để phạt lặp trải nghiệm, dùng taxonomy khi cột này null, và dùng
`dish_types` để phạt lặp món ở quán chuyên một món.

`places.experience_type` là một mã trong danh sách đóng của `shared/experience_types.py`
(ví dụ `bridge`, `beach`, `museum`). `null` nghĩa là chưa phân loại được.
`experience_evidence` (JSONB) lưu phương pháp và cơ sở gắn nhãn. Migration
`20261228_experience_type` thêm hai cột và CHECK tương ứng. Nhãn được suy từ tên,
taxonomy và `data/experience_type_review.json`, chưa đối chiếu nguồn bên ngoài.
Chạy `python -B scripts/backfill_experience_types.py --target local` để xem trước,
thêm `--apply` để ghi. Cần chạy lại sau khi nhập địa điểm mới.

## Phạm vi hiện tại

Supabase và database local cùng ở revision `20261228_experience_type` (kiểm tra ngày
28/12/2026). Tài liệu đối chiếu [ORM](../../backend/app/db/models.py),
[SQL](../../backend/alembic/sql) và [migration](../../backend/alembic/versions).

### Nguồn catalog và đồng bộ

Môi trường phát triển dùng một DB local cho Frontend, Backend và AI. Bản đồ, ô tìm kiếm và màn chi tiết
đọc `/api/v1/places`, cùng bảng `public.places` mà AI truy vấn. Supabase chỉ còn được dùng để đăng nhập.
Sửa dữ liệu địa điểm trực tiếp ở local; `npm run dev:all` tạo lại vector cho nội dung đã đổi.

`dev:all` không đọc dữ liệu từ Supabase. Ngoại lệ duy nhất là khi bảng `places` ở local đang trống:
catalog được chép về một lần. Các lệnh sau chỉ chạy khi được gọi và không ghi lên Supabase:

```powershell
.venv/Scripts/python.exe -X utf8 -B scripts/sync_catalog.py check   # kiểm tra local, thống kê khác biệt với Supabase
.venv/Scripts/python.exe -X utf8 -B scripts/sync_catalog.py pull    # chỉ thêm địa điểm local chưa có
```

`pull --overwrite-local` thay các dòng đã sửa ở local bằng bản Supabase. Giá trị cũ được lưu vào
`logs/catalog-sync/` trước khi ghi.

Khi đăng nhập trên DB local, Backend tạo hồ sơ trống cho tài khoản đã được Supabase Auth xác minh.
Chuyến đi, hội thoại và sở thích cũ trên Supabase không được chép về.

Khi khởi động, API ghi lỗi nếu thiếu cột hoặc vector khác model truy vấn
(`backend/app/db/compatibility.py`). `npm run dev:all` từ chối mở backend trong các trường hợp này.

ORM mô tả bảng ứng dụng; CHECK, trigger, RLS, embedding và một số bảng kỹ thuật
được định nghĩa bằng SQL. Không dùng `create_all()` để thay thế schema SQL.

Migration `20261221_chat_memory` thêm `messages.memory_seq` và chỉ mục theo
`(conversation_id, memory_seq)`. `conversations.rolling_summary` (JSONB) và
`summary_upto_seq` lưu cùng nhau; cursor bằng 0 khi chưa có summary. Receipt có thể
giữ metadata bằng chứng catalog cho một assistant message. Xem [Short-term Memory](../ai/SHORT_TERM_MEMORY.md).

Revision `20261223_merge_memory_solver` nối `20261222_trip_pref_ledger` và
`20261223_optional_dates`. Dùng `alembic upgrade canonical@head` để áp dụng các
migration còn thiếu trên nhánh canonical. Nhánh prototype `0001` lưu lịch sử riêng.

### Chuẩn hóa chất lượng catalog

`data/catalog_quality_review.json` lưu các giá trị đã duyệt cùng nguồn: giá vé theo đối tượng, quán ăn sáng,
khách sạn, phân loại và tọa độ. Script chỉ ghi vào database local, mỗi nhóm một transaction:

```powershell
.venv/Scripts/python.exe -X utf8 -B scripts/apply_catalog_quality.py all           # xem trước
.venv/Scripts/python.exe -X utf8 -B scripts/apply_catalog_quality.py all --apply   # ghi và lưu giá trị cũ
.venv/Scripts/python.exe -X utf8 -B scripts/apply_catalog_gaps.py all [--apply]      # phần bổ sung, chạy sau script trên
.venv/Scripts/python.exe -X utf8 -B scripts/agent_b_qwen_local.py prepare          # tạo embedding cho dòng mới hoặc đã đổi
.venv/Scripts/python.exe -X utf8 -B scripts/catalog_quality.py measure <thư mục>   # đo độ đầy đủ, chỉ đọc
```

- `data/catalog_gap_review.json` lưu phần bổ sung: giá còn thiếu, rating, giờ mở cửa, hồ sơ khách sạn và kết quả đối chiếu tọa độ.
- `price.room_profile` của khách sạn ghi loại phòng, giá/đêm, sức chứa, giờ nhận/trả phòng và chính sách trẻ em.
  Mỗi mục có trạng thái `VERIFIED`, `ESTIMATED` hoặc `UNKNOWN`. Agent C vẫn tính theo `hotel_budget`.
- `price.min`, `price.max` và `price.price_status` luôn khớp với `price.agent_c_budget.default_rate`.
- `conditional_rates[].audience` ghi vé áp dụng cho ai: `adult`, `child` hoặc `everyone`, kèm giới hạn tuổi
  (tính cả hai đầu) hoặc chiều cao. Vé trẻ em bắt buộc có giới hạn.
- `price.review` ghi ngày duyệt, nguồn và mức bằng chứng. Không có nguồn thì giữ `UNKNOWN`.
- `price.hotel_budget.policy_status` ghi rõ chính sách nào của khách sạn chưa biết. `UNKNOWN` không có nghĩa là miễn phí.
- `pull --overwrite-local` thay các chỉnh sửa này bằng bản Supabase. Chạy lại script để khôi phục.

## Quan hệ chính

```mermaid
erDiagram
    auth_users ||--|| profiles : profile
    profiles ||--o{ trips : owns
    profiles ||--o{ saved_places : saves
    places ||--o{ saved_places : saved
    profiles ||--o{ trip_members : joins
    trips ||--o{ trip_members : members
    trips ||--o{ notifications : events
    profiles ||--o{ notifications : receives
    trips ||--o{ trip_links : shares
    profiles o|--o{ conversations : account_chat
    anonymous_sessions o|--o{ conversations : guest_chat
    trips o|--o{ conversations : linked_chat
    conversations ||--o{ messages : messages
    conversations ||--o{ conversation_turns : receipts
    trips ||--o{ workflow_requests : workflows
    workflow_requests ||--o{ destination_episodes : episodes
    destination_episodes ||--o{ clarification_questions : questions
    clarification_questions ||--o{ clarification_answers : answers
    workflow_requests ||--o{ workflow_artifacts : artifacts
    workflow_requests ||--o{ request_place_candidates : candidates
    places ||--o{ request_place_candidates : catalog
    workflow_requests ||--o{ itineraries : results
    itineraries ||--o{ itinerary_days : days
    itinerary_days ||--o{ itinerary_activities : activities
    places ||--o{ itinerary_activities : visits
    itineraries ||--o{ validation_results : validation
    validation_results ||--o{ validation_issues : issues
```

Sơ đồ thể hiện các quan hệ chính, không liệt kê mọi FK. `auth_users` trong sơ đồ là
`auth.users` của Supabase; các bảng ứng dụng nằm trong `public`.
Conversation có thể chưa gắn trip. Nhiều conversation có thể cùng gắn một trip.
`conversations.request_id` trỏ workflow đang liên kết; không đồng nhất conversation, trip và request.

## Hồ sơ và sở thích

`profiles.id` là UUID của `auth.users.id`. Các cột định danh gồm `first_name`,
`last_name`, `full_name`, `avatar_url`; `preferences` là JSONB object, mặc định `{}`.
Trigger tạo profile và hỗ trợ điền tên/ảnh từ metadata tài khoản.

| Khóa trong `profiles.preferences` | Nội dung |
| --- | --- |
| `city` | Thành phố đang sống. |
| `personality` | Phong cách trò chuyện: casual, neutral, professional. |
| `places.visited`, `places.wishlist` | Tên nơi đã đến/muốn đến nhập tự do. |
| `travelStyle.companions` | Nhóm thường đi cùng: Solo, Couple, Family, Friends. |
| `travelStyle.budget` | Mức chi tiêu thường chọn; là nhãn, không phải số tiền. |
| `travelStyle.splurges`, `travelStyle.other` | Khoản sẵn sàng chi thêm và nội dung Other. |
| `accommodation` | styles, styleOther, loyaltyPrograms, loyaltyOther. |
| `foodPreferences` | restaurants, restaurantOther, dietaryRestrictions, dietaryOther. |
| `wrappingUp` | activities, other, notes. |
| `nextTrip` | hasTrip, description, destination/destinations, ngày cụ thể/linh hoạt, adults, children, infants, pets. Khi không chọn Có, chỉ giữ hasTrip. |
| `onboardingComplete` | Đánh dấu hoàn thành thiết lập. |

```json
{
  "travelStyle": {
    "companions": ["Family"],
    "budget": "$$$ Upscale",
    "splurges": ["Restaurants", "Experiences", "Other"],
    "other": "giải trí"
  }
}
```

Nhãn giao diện được Việt hóa; khóa và giá trị JSON giữ tương thích dữ liệu cũ.
`useAuthStore.savePreferences` gửi PATCH `/api/v1/profile`, giữ revision hồ sơ khi
lưu onboarding. HTTP profile và Chat dùng chung service typed, khóa hàng profile
khi ghi và giữ sibling keys. `GET /profile` trả inventory với ID và revision từng
mục. Full replacement chỉ tương thích khi các nhóm được quản lý giữ nguyên.

Metadata server `_travel_preferences` trong JSONB giữ identity, revision, version
và bản ghi các nhóm legacy đã rà soát. Migration `20261222_profile_preferences`
thu hẹp quyền UPDATE của role authenticated xuống các cột định danh hồ sơ.
`places` phục vụ onboarding, và `nextTrip` được đọc theo luồng xác nhận riêng.
Sở thích chuyến chỉ được cập nhật sau khi xác nhận dữ liệu phù hợp.

## Chuyến đi và cộng tác

| Bảng | Dữ liệu và quy tắc |
| --- | --- |
| `trips` | UUID `trip_id`, chủ sở hữu `user_id`, title, destination, start_date/end_date, budget BIGINT không âm, currency mặc định VND, travelers TEXT[], cover_url, archived_at, created_at/updated_at, `is_chat_draft` đánh dấu bản nháp do Chat tạo, `saved_itinerary_id` trỏ đến lịch đã lưu. Ngày có thể thiếu khi đang lên kế hoạch; end_date không trước start_date. |
| `trips.workspace` | JSONB chứa ideas, notes, preferences, activities do người dùng chỉnh tay; `workspace_revision` là số phiên bản để tránh ghi đè đồng thời. |
| `trips.preference_ledger` | JSONB nullable do backend quản lý, chứa offer đang chờ, disposition theo mã mapping và marker resume. Migration `20261222_trip_pref_ledger` hạn chế INSERT/UPDATE trực tiếp cột này. |
| `saved_places` | PK ghép user_id/place_id. `saved_at` ghi ngày lưu, `note` có thể null, `updated_at` và `revision` hỗ trợ cập nhật cạnh tranh. `place_id` phải tồn tại trong catalog. |
| `trip_members` | PK ghép trip_id/user_id và joined_at; thành viên có thể sửa workspace theo quyền API. |
| `notifications` | Mỗi thông báo thuộc một tài khoản và một chuyến. Backend ghi sự kiện mời và thay đổi thành viên, lưu thời điểm đọc vào read_at. Xóa chuyến sẽ xóa thông báo liên quan. |
| `trip_links` | link_id, trip_id, token_hash duy nhất, kind=view/invite, created_at/expires_at. Chỉ lưu SHA-256; token thô trả một lần. |

Workspace giữ dữ liệu chỉnh tay riêng với artifact AI. Chưa có khóa `activities`
thì dùng lịch gốc; `activities: []` là lịch thủ công rỗng; `reset_activities` trong API
quay về lịch gốc. Mỗi phần tử có UUID ổn định. Bình luận thuộc nội dung chung của nhóm.
Workspace preferences là sở thích của chuyến, không tự sao chép `profiles.preferences`.
Chi tiết payload và xử lý revision 409 nằm ở [WORKSPACE.md](../api/WORKSPACE.md).

## Hội thoại

| Bảng | Vai trò |
| --- | --- |
| `anonymous_sessions` | anonymous_session_id, created_at, expires_at, last_seen_at; danh tính chat khách. |
| `conversations` | UUID, chủ tài khoản hoặc anonymous_session_id, trip_id tùy chọn, title TEXT (API tối đa 250 ký tự), request_id, trip_details JSONB lưu các lựa chọn trong Chats, trip_request JSONB, guest_graph_snapshot, active_episode_id, revision và timestamps. |
| `messages` | message_id, conversation_id, role, content, created_at; trip_id nullable để tương thích. Tin nhắn mới dùng conversation_id. |
| `conversation_turns` | input_id, conversation_id, input_payload, response_payload, request_id, message_id; receipt dùng trả lại kết quả của retry đã commit. |

Khách không sở hữu trip. `revision` của conversation khác `workspace_revision` của trip.
Các identity conversation/workflow/episode/question giúp từ chối câu trả lời lạc ngữ cảnh.
Xem [CHAT.md](../api/CHAT.md) cho request/response và idempotency.

## Workflow AI và artifact

| Bảng | Vai trò |
| --- | --- |
| `workflow_requests` | request_id, trip_id, schema_version, status/current_step, các counter, active_episode_id và graph_snapshot JSONB. Không có cột state/revision kiểu skeleton cũ. |
| `destination_episodes` | Vòng chọn điểm đến: budget, selection_policy, status, final_resolve_id/status/result. |
| `clarification_questions` | question_id, request_id, episode_id, counter_group, round, kind/status và payload snapshot đầy đủ của câu hỏi/options. |
| `clarification_answers` | answer_id, đúng request/episode/question, payload câu trả lời; không dựng selection chỉ từ raw option ID. |
| `workflow_artifacts` | artifact_id, request_id, artifact_type, schema_version, payload, parent_artifact_id, is_latest và created_at. |
| `pending_items` | Projection câu hỏi/field cho UI; không phải nguồn phát lại câu hỏi canonical. |
| `clarification_rounds` | Lịch sử tương thích: round/kind, asked_fields, question, answer_raw, resolved_fields, declared_unknown_fields. |
| `workflow_errors` | step, code, message, retryable và thời điểm lỗi theo request. |
| `solver_attempts` | attempt_no, step, random_seed, time_limit_seconds, result, violations, itinerary_id và validation_result_id. |

Episode/question/answer là dữ liệu canonical. Snapshot phục vụ nạp lại graph và phải
khớp các bản ghi đó. Unique (episode_id, counter_group, round) bảo vệ lượt hỏi;
retry cùng identity không tiêu thêm budget. final_resolve giữ claim/result của cơ chế
tương thích; luồng tư vấn hiện tại không dùng chúng để tự chọn khi hết lượt thông tin.

Artifact chứa output theo bước: TripRequest, DestinationResult, TimeConstraints,
candidates, budget, PlanningHandoff/PlanningInput, Itinerary và ValidationResult.
Payload là object có schema_version; danh sách candidates dùng envelope.
Partial unique index cho phép tối đa một latest mỗi request/loại. Tạo phiên bản mới
với parent_artifact_id, không sửa payload cũ. Artifact và projection của node được
ghi trong savepoint; lỗi DB rollback transaction. Quy tắc hỏi lại ở
[CLARIFICATION_POLICY.md](../ai/CLARIFICATION_POLICY.md).

## Kết quả lập lịch

| Bảng | Dữ liệu |
| --- | --- |
| `itineraries` | Kết quả theo request và attempt: status, currency, tổng chi phí min/max, price_status, tổng di chuyển/số điểm, objective_value, solver_status, optimality_proven, unsatisfied_constraints, summary_message. |
| `itinerary_days` | Ngày thứ mấy, date (nullable khi chưa cung cấp ngày cụ thể), chi phí min/max và price_status theo itinerary. |
| `itinerary_activities` | Thứ tự seq, place_id, arrival/start/departure, phút di chuyển từ điểm trước, chi phí và price_status theo ngày. |
| `itinerary_dropped_places` | Điểm bị bỏ và lý do. |
| `relaxation_suggestions` | constraint_type, description, payload và chosen_by_user; không tự áp thay đổi hard constraint. |
| `validation_results` | request/trip/itinerary, is_valid, suggested_action, checked_rules, recomputed và phiên bản. |
| `validation_issues` | kind, severity, rule/type, day/place, actual, expected_or_limit và message. |

Itinerary và validation result dùng cùng UUID với artifact tương ứng. FK ghép giữ
request của dòng con khớp kết quả cha. Phiên bản mới tạo ID mới; kết quả công bố
không sửa trực tiếp. SQL chưa ngăn toàn bộ việc thêm dòng con sau khi công bố,
nên backend phải hoàn tất projection trong cùng transaction.

### Snapshot giá và định tuyến

Artifact Itinerary giữ `price_snapshots`, `routing_estimate` và phạm vi
`budget_cost_categories` khi có. Snapshot giữ bằng chứng và giá dùng khi lập lịch;
API đọc artifact đã lưu để thay đổi catalog không đổi dữ kiện của lịch đã công bố.
Lịch cũ có thể thiếu các trường snapshot.

Trạng thái giá nguồn và chi phí dự toán là hai lớp riêng; xem
[Planning contracts](../ai/PLANNING_CONTRACTS.md#bằng-chứng-giá-nguồn-và-chi-phí-của-chuyến-đi).
Migration `20261218_estimated_free_cost` bổ sung `ESTIMATED_FREE` cho chi phí
ước tính bằng 0; không gán nhãn giá đã xác minh cho khoản ước tính này.

## Catalog và dữ liệu di chuyển

`places` dùng place_id TEXT, google_place_id duy nhất nếu có; chứa tên/mô tả,
taxonomy/category/types, area, Maps URL, rating, tọa độ/địa chỉ/timezone, trạng thái
kinh doanh, reservation/accessibility, source và mốc xác minh. JSONB gồm
opening_hours, photos, visit_duration, price.

SQL còn có `embedding vector(1024)`, embedding_model, embedding_hash, embedded_at
và index HNSW phục vụ tìm kiếm. Các cột embedding không được khai báo trong ORM
PlaceRecord; repository truy vấn SQL khi cần.

| Bảng | Vai trò |
| --- | --- |
| `request_place_candidates` | Điểm/giá theo request: place_id, score_places, matched_interests, reason, cluster_id, source_type, original_name, candidate_status, price_min/max/status/confidence và admission_price_raw. Unique request_id/place_id. |
| `travel_time_cache` | Cache cặp điểm có hướng, transport_mode, departure_bucket, duration_minutes, distance_meters, source, expires_at và schema_version. |
| `google_maps_requests` | Bảng kỹ thuật SQL giữ reserved_at để điều tiết số request giữa worker. |
| `google_maps_trip_usage` | Bảng kỹ thuật SQL: trip_id UUID PK, used, request_limit. trip_id ở đây không khai báo FK trong SQL. |

Catalog dùng chung; điểm phù hợp và giá cho một yêu cầu nằm ở candidate/artifact,
không ghi đè catalog bằng lựa chọn của một user.

## Kiểu dữ liệu, quyền và bất biến

- ID tài khoản/trip/request/artifact/kết quả là UUID; place/location ID là TEXT.
  JSON biểu diễn UUID bằng chuỗi. trip_id và request_id là hai identity riêng.
- Tiền là số nguyên; `UNKNOWN` giữ giá null; `VERIFIED_FREE` và
  `ESTIMATED_FREE` có min=max=0, phân biệt đã xác minh và dự toán.
  `ESTIMATED` có min≥0, max>0 và max≥min. Không suy nguồn từ giá 0. Contract kiểm tra
  thêm shape/provenance; SQL CHECK không thay thế Pydantic hoặc Validator.
- Timestamps dùng TIMESTAMPTZ; ngày chuyến là DATE theo múi giờ địa phương.
  Giờ hoạt động là TIME trong một ngày; hoạt động qua nửa đêm cần tách ngày.
- RLS bật trên các bảng ứng dụng. Profile chỉ thuộc tài khoản đó; catalog có
  quyền đọc chung. Client không trực tiếp ghi artifact, solver hoặc validation.
  saved_places và trip_members cho phép đọc theo policy; trip_links do backend quản lý.
- Backend xác minh token qua Auth, rồi repository kiểm tra user_id/quyền chuyến
  kể cả kết nối DB bypass RLS. Token chưa được SET thành JWT context của SQLAlchemy.
  Role runtime cần grants/policy phù hợp, không dùng tài khoản owner để vận hành.
- Trigger chặn sửa payload/xóa trực tiếp artifact và kết quả; hạ cờ latest là ngoại lệ.
  Xóa cha theo quy tắc cascade vẫn có thể xóa kết quả. Lưu trữ trip bằng archived_at
  khác xóa trip. API giới hạn quyền đọc artifact/chạy workflow cho chủ chuyến.

Đọc [Architecture.md](Architecture.md) cho ranh giới graph/persistence; đọc
[WORKSPACE.md](../api/WORKSPACE.md) và [CHAT.md](../api/CHAT.md) cho quyền theo endpoint.
