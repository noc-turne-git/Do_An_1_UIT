# Long-term Memory và `manage_favorite_places`

**Thiết kế triển khai.** Baseline là Travelio tại commit `e97e36a2786075d6c31c2661ddd72a49db6ae290` sau ST1–ST8. Giai đoạn này bao gồm quản lý địa điểm yêu thích qua chat, truy xuất theo tài khoản và sử dụng tín hiệu yêu thích trong Agent B. `manage_travel_preferences`, ký ức chuyến đi và việc suy ra sở thích từ hội thoại thuộc các giai đoạn sau.

## 1. Đối chiếu source và tài liệu

| Nguồn | Kết quả đối chiếu và quyết định triển khai |
| --- | --- |
| [Thiết kế 12 Business Tools](../tools/Travelio_Thiet_ke_12_Business_Tools%20%281%29.pdf), tr. 12, 14–15 | Giữ bốn action, cập nhật ghi chú, phân quyền bằng principal, xác nhận ghi bằng thẻ, trả kết quả theo tool và dùng favorite như sở thích mềm. Mốc Short-term Memory trong PDF đã được thay bằng [ST1–ST8](SHORT_TERM_MEMORY.md). |
| [Audit kiến trúc 21/12](../reports/AI_ARCHITECTURE_REFACTOR_20261221.md) | Audit xác định Saved Places API, identity và catalog là các thành phần nền. Bản kế hoạch 19 task gốc chưa tìm thấy trong tài liệu, tệp kế hoạch và lịch sử Git đã rà soát. Roadmap bên dưới tái lập 19 task từ audit có trong repo, đặc tả PDF và source hiện tại. Số thứ tự là mã của bản cập nhật này. |
| `backend/app/api/catalog.py`, `backend/app/db/models.py`, `backend/alembic/sql/20261216_workspace.sql` | Bảng có PK `(user_id, place_id)`, FK về profile/catalog, `saved_at`, index theo tài khoản và RLS đọc theo `auth.uid()`. API có GET phân trang và PUT/DELETE idempotent. Cần bổ sung dữ liệu ghi chú và PATCH. Backend phải lọc theo principal ngay cả khi kết nối DB có quyền service. |
| `backend/app/api/chat.py`, `backend/app/services/chat_context.py` | `send_message` tải STM sau xác thực, khóa, kiểm tra revision và replay. `load_chat_context` là helper khác và hiện chưa phải điểm lắp bộ nhớ cho đường gửi chat. Resume interaction có thể vào graph trực tiếp. |
| `ai/orchestration/context.py`, `context_builder.py`, `llm_orchestrator.py`, `response_router.py` | `TurnContext` mang `MemorySnapshot` theo conversation. Orchestrator hiện chỉ áp builder khi có snapshot. Router có nhánh terminal riêng cho `get_place_details`. Favorite tool dùng chính registry, harness, builder và router này. |
| `frontend/src/features/auth/components/PersonalizationModal.tsx`, `useAuthStore.ts` | Switch đã đọc và lưu `preferences.longTermMemory` qua Supabase. Store hiện đọc rồi ghi lại cả JSON preferences. AI chưa dùng cờ. Hai đường gửi chat thực tế là `ChatsHome.tsx` và `useChatTurn.ts` qua `useTripConversations.ts`. |
| Nhóm 34 tại `D:/uit/SE373 - Kỹ thuật xây dựng hệ thống Agentic AI/Project/nhom-34` | `agent/src/customer_memory/service.py` xác thực binding người dùng và conversation, tách inventory chủ động khỏi truy xuất tự động, lấy tập ứng viên tối đa 5 lần giới hạn 5 mục, xếp hạng theo độ trùng chủ đề và loại trùng. `agent/src/loop/agent.py` tải theo ngữ cảnh, còn `agent/src/context.py` dùng ngân sách cho dữ kiện tham chiếu. Travelio áp dụng gating, truy vấn tập nhỏ và phân quyền. Khóa khớp ở đây là `place_id`, `area_id` và ứng viên đã qua lọc, nên truy vấn SQL có thể chọn trực tiếp. |

## 2. Kiến trúc và quyền sở hữu

```mermaid
flowchart LR
    UI[Saved Places và Explore] --> API[Saved Places API]
    Switch[Switch Personalization] --> ProfileAPI[Profile API]
    ProfileAPI --> Profile[(profiles.preferences)]
    Chat[Chat API và principal] --> CM[Chat Context Manager]
    CM --> TC[TurnContext]
    STM[(Messages, receipts, summary và cursor)] --> CM
    TC --> CB[Context Builder]
    CB --> LLM[Orchestrator và Agent Harness]
    LLM --> Tool[manage_favorite_places]
    Tool --> Repo[Repository Saved Places]
    API --> Repo
    Repo --> Saved[(saved_places theo user_id)]
    Repo --> Catalog[(places)]
    Profile --> CM
    Profile --> Repo
    Tool --> Router[Response Router và receipt]
    Router --> Chat
    Chat -->|Mutation đã commit| UI
    Chat -->|Lập lịch hoặc resume hiện hành| Graph[Planning Graph]
    Graph --> B[Agent B]
    B -->|Kiểm tra favorite trong tập ứng viên hợp lệ| Repo
```

- `saved_places` là nguồn sự thật của danh sách và ghi chú. Mọi thao tác dùng `user_id` từ JWT đã xác thực. Chat còn kiểm tra quyền conversation qua `ConversationRepository`. Tài khoản dùng được favorites từ mọi conversation của mình. Guest dùng STM như hiện tại và không có đường đọc/ghi favorites tài khoản.
- Backend truyền vào AI một adapter đã gắn principal, qua interface gọi trong cùng tiến trình. Saved Places API và adapter dùng chung repository. Tool không gọi HTTP vòng lại backend. Context Manager quản lý dữ liệu theo lượt, repository quản lý truy vấn, Context Builder áp ngân sách, Agent B chọn ứng viên lập lịch.
- Bổ sung theo migration canonical sau head của STM: `note TEXT NULL`, `updated_at TIMESTAMPTZ NOT NULL`, `revision UUID NOT NULL`. Backfill `updated_at = saved_at`, sinh revision cho bản ghi cũ. `saved_at` giữ ngày lưu ban đầu. Revision ngẫu nhiên đổi khi ghi chú đổi và khi hàng được tạo lại, tránh áp bản sửa của hàng cũ sau khi xóa rồi thêm lại. Giữ PK, FK, index, role grants và RLS hiện hành. Dữ liệu ghi chú tối đa 500 ký tự và 2.000 byte UTF-8, kiểm tra ở schema và DB.
- `add` trùng PK trả `already_saved` và giữ ghi chú hiện tại, kể cả khi đề xuất add chứa ghi chú. Muốn sửa dùng `update`. `update` yêu cầu hàng tồn tại, dùng điều kiện revision và tạo revision mới chỉ khi giá trị đổi. `delete` gỡ liên kết favorite của tài khoản. PUT/DELETE HTTP hiện có vẫn tương thích; DELETE trực tiếp từ Saved Places giữ tính idempotent. PUT và DELETE hiện có vẫn trả 204.
- GET hiện tại bổ sung `note`, `updated_at`, `revision`. Thêm `PATCH /api/v1/saved-places/{place_id}` với body `{note, expected_revision}`, trả `SavedPlaceView`; note có mặt và `null` nghĩa là xóa ghi chú. Dùng 404 cho hàng không thuộc người dùng/không tồn tại, 409 cho revision cũ trên hàng của chính họ. Giữ các bộ lọc, sort `saved_at DESC, place_id ASC` và hợp đồng phân trang của GET.

### Công tắc tài khoản

| Điều kiện | Chat CRUD và context yêu thích | Agent B | Saved Places UI/API |
| --- | --- | --- | --- |
| Có tài khoản, tính năng bật, `longTermMemory=true` hoặc hồ sơ hợp lệ chưa có key | Cho phép | Có thể dùng tín hiệu | Hoạt động |
| `longTermMemory=false` | Chặn đọc/ghi qua AI và bỏ context favorite | Bỏ tín hiệu | Hoạt động |
| Guest, hồ sơ thiếu/không hợp lệ, hoặc cờ backend tắt | Guest không đăng ký tool. Hồ sơ thiếu/sai hoặc backend tắt không cấp quyền truy xuất hay ghi. | Bỏ tín hiệu | Giữ quyền truy cập hiện hành theo tài khoản |

Mặc định thiếu key là bật để khớp switch hiện có. Chỉ chấp nhận Boolean chính xác cho key này. AI đọc trạng thái từ DB ở lần sử dụng với scope đã xác thực. Với chat mutation, khóa hàng profile và kiểm tra công tắc trong giao dịch ghi, rồi kiểm tra revision trên favorite. Lần tắt công tắc đã commit trước lúc lần xác nhận lấy khóa profile thì mutation bị chặn; hai thao tác đồng thời được sắp thứ tự theo khóa profile. Một truy vấn đã hoàn tất trước khi tắt có thể đã cung cấp dữ liệu cho request đang chạy. Việc tắt giữ nguyên favorites trong tài khoản.

Bổ sung `preferences_patch` vào `PATCH /api/v1/profile` để merge các key gửi lên bằng một cập nhật atomic, có strict Boolean cho `longTermMemory`. Giữ tương thích trường `preferences` hiện có và từ chối gửi cả hai trong cùng một request. Chuyển đường cập nhật `savePreferences` của web sang hợp đồng patch, giữ hành vi tên hồ sơ và kiểm tra tài khoản ở thời điểm cập nhật store. Việc chuyển cả đường cập nhật này tránh thao tác Personalization khác ghi đè lại cờ từ snapshot cũ. Dùng đúng switch, layout và thông báo lưu hiện có. Mô tả của switch giới hạn vào phạm vi Saved Places đang hỗ trợ.

## 3. Hợp đồng tool và luồng CRUD

### Input gửi từ Orchestrator

Discriminated union theo `action`, mọi nhánh dùng `extra='forbid'`. `target` nhận đúng một trong `{place_id}`, `{name, area_id?}`, `{reference_id}`. ID và reference được kiểm tra với dữ liệu có thẩm quyền của lượt và scope tương ứng. `place_id` là PK catalog chính thức đã được cung cấp qua dữ liệu đã xác minh; dùng `name` khi chỉ có tên. `reference_id` chỉ thuộc danh sách tham chiếu đã cấp cho lượt/câu hỏi hiện hành. Tái sử dụng resolver và catalog reader hiện có, với truy vấn lookup phía tài khoản cho update/delete. Tên trùng hoặc danh tính chưa rõ trả câu hỏi, không chốt theo điểm tìm kiếm.

| Action | Input riêng | Hành vi |
| --- | --- | --- |
| `add` | `target`, `note?: string \| null` | Xác minh điểm trong catalog; nếu đã lưu trả `already_saved`, nếu chưa thì đề nghị xác nhận thêm. |
| `list` | `filter?: {q?, area_id?, category?}`, `limit=5` (1–10), `offset=0` (số nguyên ≥ 0) | Truy vấn đúng tài khoản, giới hạn bằng `limit + 1` để cấp `next_offset`. Tìm tiếng Việt theo hành vi catalog hiện có; giữ nguyên filter khi sang trang theo lượt. |
| `update` | `target`, `note: string \| null` bắt buộc có trường | Cập nhật ghi chú của một favorite. `null` xóa ghi chú, chuỗi toàn khoảng trắng hoặc vượt giới hạn bị từ chối. |
| `delete` | `target` | Đề nghị gỡ đúng một favorite đã xác minh. Không có action xóa hàng loạt. |

Principal, revision dùng để ghi, trạng thái xác nhận và ID xác nhận do server cấp. Schema của model không nhận các trường này. Backend giữ nguyên ghi chú hợp lệ. Với tham số vi phạm schema, tham chiếu ngoài danh sách đang mở hoặc mâu thuẫn giữa trường, giữ output gốc trong trace, chặn thực thi và gửi lỗi có cấu trúc về chính Orchestrator tối đa một lần. Mơ hồ của kết quả phân giải tên là `NEEDS_INPUT`. Hết retry hoặc lỗi thực thi thì Router thông báo và giữ trạng thái đã lưu.

### Output của handler

Hợp đồng `FavoriteResult` là discriminated union theo `status`. `FavoriteItem = {place_id, name, area_id, category, saved_at, updated_at, revision, note}`, dùng ID catalog, ngày ISO 8601 có múi giờ UTC, các trường area/category/note có thể null. ID revision thuộc dữ kiện nghiệp vụ, lượt model sau không cần nhận giá trị này.

| Status | Payload | Router |
| --- | --- | --- |
| `LISTED` | `{items, filter, limit, next_offset}`. | Render trực tiếp trang, trạng thái rỗng hoặc hướng dẫn xem tiếp. |
| `UNCHANGED` | `{outcome: already_saved \| unchanged, place_name}`. | Thông báo hàng hay ghi chú đã có giá trị đó. |
| `NEEDS_INPUT` | Tối đa năm `choices` gồm `{reference_id, place_id, name, area_id}`, cùng `saved_only`. | Hỏi tên/khu vực hoặc hiển thị lựa chọn và đề nghị nhắc lại thao tác. |
| `NEEDS_CONFIRMATION` | Proposal nội bộ gồm `place_id`, revision hàng và card `{confirmation_id, action, place_name, current_note, proposed_note, revision, expires_at, status}`. | Dựng thẻ Lưu/Cập nhật/Xóa và Hủy tương ứng với action. |
| `FAILED` | `{error_code, validation_error?}`. | Khi tham chiếu không hợp lệ, cho Orchestrator sửa tham số tối đa một lần. Khi có lỗi nghiệp vụ, dùng thông báo xác định. |

Router render dưới dạng văn bản đã escape theo renderer hiện hành; note là dữ liệu do người dùng cung cấp. Cả favorite list và write đều terminal trong Harness. Không gửi kết quả chứa note vào vòng model tiếp theo hoặc Composer. Nhánh favorite dựng `TurnResult` với TripRequest, graph và consultation hiện hành để tiếp tục hiển thị câu hỏi lập lịch đang mở. Trả thêm `saved_places_changed: boolean` trên `ChatTurnView` khi ghi thực sự thay đổi hàng. Receipt cũ thiếu trường này tương đương `false`.

### Xác nhận, giao dịch và replay

```mermaid
sequenceDiagram
    participant U as Người dùng
    participant C as Chat API
    participant O as Orchestrator
    participant F as Favorite tool
    participant D as PostgreSQL
    U->>C: Yêu cầu CRUD
    C->>C: Xác thực, khóa conversation, đối chiếu input và revision
    C->>O: Lượt văn bản hợp lệ
    O->>F: Action và tham số có cấu trúc
    F->>D: Kiểm tra cờ, phân giải và truy vấn theo principal
    alt List
        F-->>U: Router hiển thị trang kết quả
    else Cần chọn đối tượng
        F-->>U: Router hiển thị các lựa chọn cho lượt tiếp theo
    else Thao tác ghi đã có đủ thông tin
        F-->>U: Hiển thị đề nghị và ID xác nhận lưu trong receipt
        U->>C: Nút trên thẻ gửi favorite_answer
        C->>D: Kiểm tra lại và ghi favorite, assistant, receipt trong một giao dịch
        D-->>C: Commit
        C-->>U: Kết quả và tín hiệu làm mới Saved Places
    end
```

1. Mọi thay đổi đi qua thẻ xác nhận. Server tạo UUID, lưu proposal và revision hội thoại trong receipt có sẵn, hạn 10 phút. Receipt chỉ gắn với conversation đã xác thực. Draft chứa ghi chú mới và revision bản ghi. Add trùng và update cùng giá trị có thể trả ngay.
2. Nút thẻ gửi `favorite_answer={confirmation_id, decision}` với decision `confirm` hoặc `cancel` qua cùng POST messages, input ID và expected revision của chat. Request thẻ favorite loại trừ binding planning/destination. Backend xác minh hội thoại, actor, đề nghị riêng, hạn và revision khi xử lý. Lượt xác nhận không gọi LLM hoặc Planning Graph và không trả lời câu hỏi lập lịch đang mở.
3. Kiểm tra cờ dưới khóa profile rồi áp điều kiện `user_id + place_id + revision` cho update/delete. Add dùng PK và `ON CONFLICT DO NOTHING`; nếu nơi khác vừa lưu, giữ hàng hiện tại. Nhấn Hủy lưu `cancelled` và không sửa favorites. Hết hạn trả `expired`. Phiên bản cũ, đối tượng mất hoặc công tắc tắt khi xác nhận trả `conflict`. `ChatToolPolicy` dừng lượt khi có kết quả favorite và chặn luồng favorite sau một thao tác ghi lịch trong cùng input.
4. Cùng một giao dịch cho favorite, assistant message, response receipt và trạng thái thẻ. Hoàn tất commit trước phản hồi xác nhận. Replay cùng `input_id` và payload lấy receipt cũ; nhấn lại cùng thẻ với input ID mới chỉ đọc kết quả đã xử lý. Khi reload, history chiếu trạng thái từ receipt và revision/expiry đang có. `saved_places_changed` chỉ báo thay đổi thật, dùng để làm mới cả hai giao diện sau commit.

## 4. Truy xuất theo ngữ cảnh và ngân sách

```mermaid
flowchart TD
    Turn[Lượt xác thực và kiểm tra revision] --> Gate{Nhu cầu dùng favorites}
    Gate -->|List chủ động| Page[Saved Places query có filter và limit]
    Page --> Render[Router render trực tiếp]
    Gate -->|Câu hỏi chọn favorite đang mở| Check[DB kiểm tra cờ và tối đa năm lựa chọn còn hợp lệ]
    Check --> TC[TurnContext.favorite_places]
    TC --> Budget[Context Builder chọn mục vừa budget]
    Budget --> O[Orchestrator xử lý tham chiếu]
    Gate -->|Agent B thực sự chọn ứng viên| B[Đối chiếu ID ứng viên hợp lệ theo vùng và tài khoản]
    B --> Rank[Tín hiệu mềm trong chọn ứng viên]
    Gate -->|Chat thường, guest, replay hoặc cờ tắt| Skip[Bỏ truy xuất tự động]
```

| Consumer | Khi nào đọc | Đầu ra |
| --- | --- | --- |
| Tool `list` | Orchestrator chọn action list cho yêu cầu xem Saved Places hiện tại | Một trang tối đa 10 mục, render xác định. Không tải list vào mọi prompt. |
| Chat Context Manager | Lượt văn bản tiếp sau receipt `NEEDS_CHOICE` hoặc trang list có kết quả tiếp theo, có scope hợp lệ và công tắc bật. Các lựa chọn update/delete đối chiếu lại theo tài khoản. Add đối chiếu catalog. Không nạp lựa chọn tự động khi đã có binding câu trả lời lập lịch, khi đang xác nhận bằng thẻ, hoặc khi câu hỏi lập lịch hiện hành tranh quyền tham chiếu. | `FavoriteContext { source: 'favorite_place_choice', items: tuple[FavoriteContextItem, ...] }` trên `TurnContext`. Mỗi item gồm `{reference_id, place_id, name, area_id, category}`. Chỉ đối chiếu tối đa năm ID đã cấp. Khi có trang kế, Context Builder có thể gửi `favorite_next_page` chứa action, filter, limit và offset của trang đó. |
| Agent B | Khi B chạy cho planning chat của tài khoản và đã có vùng được xác minh cùng tập ứng viên tùy chọn hợp lệ | Một truy vấn ID giao giữa favorites của tài khoản và tập ứng viên tùy chọn đã qua lọc vùng/điều kiện. Không lấy hàng ngoài tập này và không đặt giới hạn tổng favorites. Không truyền ghi chú hoặc profile vào Agent B. |

Context Builder xử lý `favorite_places` như phần tùy chọn để trường mới không vô tình rơi vào nhóm bắt buộc. Priority khi phải rút bớt: system/schema/tin hiện tại/tham chiếu và ngữ cảnh nghiệp vụ đang có/tool exchange/feedback → lượt có bằng chứng nghiệp vụ → summary theo thứ tự ST hiện hành → các lượt recent → từng mục favorite đã xác minh. Ưu tiên yêu cầu hiện tại và workflow đã xác thực trước dữ liệu sở thích. Giữ nguyên full request nếu vừa ngân sách. Khi thiếu chỗ cho mọi mục favorite thì bỏ toàn bộ phần này; người dùng có thể cung cấp lại tên/khu vực và thao tác. Danh sách ID dùng để xác thực câu hỏi luôn là tập server đã cấp và vừa đối chiếu với DB. Model chỉ thấy tập con của danh sách.

| Giới hạn đề xuất | Giá trị và cách đo |
| --- | --- |
| Favorite Context gửi model | Tối đa 5 mục và 1.536 byte UTF-8 cho cả envelope đã serialize; chọn mục nguyên vẹn, bỏ mục không vừa. Không có note, user ID, revision, nội dung profile hoặc lịch sử Saved Places. |
| Request tổng | Dùng soft target 48 KiB, hard limit Harness 256 KiB mặc định và model window của `CHAT_MODEL_CONTEXT_TOKENS` sau phần output reserve. Áp dụng kể cả khi STM tắt bằng đường builder xử lý history hiện có và optional favorites. |
| Compaction | Giữ chính sách ST1–ST8. Tính áp lực compaction theo request nền trước khi thêm favorite; favorite tự nhường ngân sách. Composer và Summarizer không nhận FavoriteContext. |
| Truy xuất | Một truy vấn favorite theo chủ đích đã xác thực, mỗi lần chạy B tối đa một truy vấn giao tập đã có; query đi từ scope tài khoản và tập ID giới hạn sẵn. Khi lookup tùy chọn lỗi thì tiếp tục với context hiện có; list/mutation thất bại cần trả lỗi. |

**Ngăn dữ liệu cũ trở lại prompt.** Đánh dấu receipt nội bộ nếu lượt xử lý tool favorite, xác nhận, lựa chọn hoặc có cung cấp FavoriteContext cho model. Dùng cùng binding `conversation_id` và đúng cặp user/assistant như repository STM để loại cặp này khỏi recent, important, batch Summarizer và history fallback khi STM tắt. Làm trước khi áp limit cho cửa sổ STM, để lượt favorite không chiếm chỗ của lượt thường. Cursor vẫn tiến đến assistant cuối của batch hợp lệ, có thể đi qua sequence của cặp đã loại; nếu chưa có batch đủ điều kiện thì giữ cursor. Các nguồn catalog đã xác minh và tool receipts khác giữ nguyên. API history và replay vẫn hiển thị bản ghi hội thoại lịch sử cho chủ conversation. Xóa favorite hoặc tắt cờ có hiệu lực với truy xuất lại và suy luận ở lượt mới; tin nhắn do người dùng tự nhập, kết quả lịch trình đã lưu và trace lịch sử vẫn theo vòng đời hiện có. Cơ chế này áp dụng từ lúc bật tính năng, không suy diễn ghi chú hoặc xóa nội dung khỏi summary cũ.

### Agent B

- Dùng adapter truy xuất yêu thích đã gắn principal từ Chat API cho instance graph/Agent B của request. Gắn trước khi phân nhánh Orchestrator hoặc `graph.run_turn` trực tiếp. Callback chỉ chạy khi Agent B thực sự đến bước chọn ứng viên catalog, sau các kiểm tra vùng, availability, avoid list, điều kiện giá và ràng buộc áp dụng của B. API lập lịch có cấu trúc, guest, workflow độc lập và đường provider ngoài catalog tiếp tục dùng hành vi hiện hành.
- Candidate Selection dùng điểm ưu tiên `place_score + PLACE_SCORE_FAVORITE_BONUS` cho favorite tùy chọn. Mặc định bonus 0,05 trên thang điểm cơ sở 0–1, cấu hình trong khoảng 0–1. Giữ score xuất ra, reserved IDs, `must_visit`, hạn mức, quota và số lượng ứng viên. Repository chỉ truy vấn giao tập có đủ điều kiện của lượt. Nhánh catalog áp dụng ưu tiên vào ứng viên hoạt động, ăn uống và lưu trú tùy chọn.
- Chỉ đối chiếu tập ứng viên đã đủ điều kiện. Không mở rộng khu vực, truy vấn thêm ứng viên chỉ vì đã lưu, đổi điểm số hay truyền thông tin vào TripRequest, Solver hoặc Validator. Agent B có thể giữ một favorite trong pool, nhưng lịch cuối vẫn phụ thuộc điều kiện chuyến đi, Agent C và Solver. Không có LLM call bổ sung.
- Callback, tập ID và cờ consent chỉ sống trong request. Kết quả workflow đã lưu vẫn là snapshot tại thời điểm lập lịch. Resume hay lượt sau truy vấn mới nếu graph thực sự chạy lại B; thêm/xóa favorite ngoài chat không tự động invalidate lịch hoặc checkpoint đã chấp nhận.

### Đồng bộ giao diện

API và Chat cùng đọc/ghi một nguồn. Sau phản hồi chat thành công và `saved_places_changed=true`, cả `ChatsHome.tsx` và `useChatTurn.ts` dùng chung thao tác invalidate `['places', 'saved', userId]` với ID được chụp lúc gửi và còn khớp tài khoản đang đăng nhập. Dùng tín hiệu từ receipt ngay cả khi retry để UI phục hồi sau lỗi mạng. Invalidation gọi lại GET và không tự sửa cache bằng text hội thoại. Lượt list, proposal, lỗi và mutation không đổi hàng không phát tín hiệu. Với tab khác, dùng refetch khi focus/remount theo React Query. Truyền ghi chú qua adapter của danh sách đã lưu đến `PlaceCard` từ `SavedPlacesView`; hiển thị text theo kiểu sẵn có khi có ghi chú, không chèn chỗ trống khi thiếu. Giữ thao tác lưu/gỡ hiện tại qua PUT/DELETE. Sửa ghi chú qua chat hoặc PATCH trong giai đoạn này. Hai giao diện chat cùng render thẻ `FavoriteConfirmationCard`.

## 5. File dự kiến và cấu hình

| Trách nhiệm | File triển khai dự kiến |
| --- | --- |
| Storage/HTTP | `backend/app/db/models.py`, migration canonical mới trong `backend/alembic/versions/`, repository mới `backend/app/repositories/saved_places.py`, `backend/app/api/catalog.py`. Giữ `backend/app/api/auth.py` và `place_catalog.py` làm nguồn identity/catalog để tái sử dụng. |
| Principal, adapter, xác nhận và receipts | `backend/app/api/chat.py`, `backend/app/services/chat_context.py`, `backend/app/repositories/conversation_memory.py`. Tái sử dụng `ConversationTurnRecord`, transaction và lock hiện hành; chỉ thêm payload nội bộ. Tái sử dụng `backend/app/services/place_identity_resolver.py` và `catalog_place_reader.py` để phân giải catalog. |
| Tool, schemas và response | Schema `ai/schemas/favorite_places.py`, handler principal-bound trong `backend/app/services/chat_favorites.py`; sửa `ai/tools/registry.py`, `ai/orchestration/llm_orchestrator.py`, `tool_policy.py`, `response_router.py` và `ai/workflows/turns.py`. |
| Context và budget | `ai/orchestration/context.py`, `context_builder.py`, nhánh chuẩn bị request ở `llm_orchestrator.py`. Tận dụng `ai/interface.py:run_turn` để truyền adapter/context với tham số hiện hành hoặc tham số tùy chọn có kiểu. |
| Agent B | `backend/app/services/workflow_factory.py` cho vòng đời graph theo request, `backend/app/api/chat.py` để bind adapter, `ai/agents/recommendation/agent.py` và `selection.py` cho Favorite Bonus. `graph_workflow.py` tiếp tục gọi B qua entry point hiện có. |
| Web | `frontend/src/features/auth/store/useAuthStore.ts`, `components/PersonalizationModal.tsx` thuộc feature auth, `frontend/src/features/chat/services/chatApi.ts`, `useChatTurn.ts`, `frontend/src/features/chat/components/ChatsHome.tsx`. Trong feature place: `hooks/usePlaces.ts`, `services/placeService.ts`, `services/catalogAdapters.ts`, `types.ts`, `components/SavedPlacesView.tsx`, `components/PlaceCard.tsx`. |
| Test và docs khi triển khai | `backend/tests/test_workspace.py`, `test_conversation_memory.py`, `test_checkpoint_batch.py`, một module test cho favorite chat; `ai/tests/test_chat_context_budget.py`, `test_place_recommendation.py`, `test_recommendation_graph_integration.py`; test frontend theo suite hiện có. Cập nhật `docs/api/CHAT.md`, `WORKSPACE.md` và tài liệu kiến trúc/schema ở thời điểm behavior đã được triển khai. |

Bộ nhớ dài hạn mặc định bật trong `ai/config.py`. Đặt `CHAT_LONG_TERM_MEMORY_ENABLED=false` để tắt tính năng AI và giữ dữ liệu cùng API Saved Places. Cờ độc lập với `CHAT_MEMORY_ENABLED`. Giới hạn note, số mục, byte, thời hạn xác nhận và limit list là hằng số hợp đồng. Favorite tool dùng timeout đề xuất 5 giây theo helper timeout hiện có, giới hạn truy vấn tùy chọn ngắn hơn và rollback savepoint nếu truy vấn gây lỗi giao dịch. Triển khai migration trước backend có mapping cột mới.

Trace giữ raw payload theo chính sách hiện hành. Event mới của favorite ghi action, lý do skip, kết quả, số mục và thời gian; `chat.context_budget` ghi byte/mục favorite ứng viên và được chọn. Không lặp note, token xác nhận hoặc profile trong trường metrics. Phân biệt đề nghị, mutation đã stage và commit của transaction. Điều tra run theo `X-Trace-Run-ID` bằng `python -B -m ai.trace_view --run-id <run_id> --mode summary`, sau đó lọc step liên quan.

## 6. Roadmap cập nhật gồm 19 task

| Task | Phụ thuộc | Phạm vi và điều kiện hoàn thành |
| --- | --- | --- |
| LTM01 | ST1–ST8 | Chốt baseline và phạm vi, trạng thái switch, note, thẻ xác nhận thao tác ghi, chính sách lịch sử và Favorite Bonus. |
| LTM02 | 01 | Thêm mapping/migration note, updated_at, revision. Backfill giữ PK, ngày lưu, RLS và dữ liệu cũ. |
| LTM03 | 02 | Tách repository Saved Places dùng chung, lọc principal, list phân trang, add idempotent, update/delete có CAS khi gọi từ chat. |
| LTM04 | 03 | Giữ GET/PUT/DELETE hiện có, mở rộng response, thêm PATCH ghi chú và test HTTP 401/404/409/422. |
| LTM05 | 01 | Nối switch với PATCH profile atomic theo key, read consent tại backend, khóa khi ghi và cấu hình rollout. |
| LTM06 | 01 | Định nghĩa input/output discriminated union, schema choice, error codes, giới hạn và metadata receipt. |
| LTM07 | 03, 06 | Tái sử dụng catalog resolver cho add, scope saved-place lookup cho update/delete, trả tối đa năm lựa chọn đã xác minh. |
| LTM08 | 05–07 | Dựng handler qua adapter principal-bound, revalidate consent, list và đề nghị ghi. |
| LTM09 | 03, 05, 08 | Binding thẻ ở Chat API/Context Manager, hết hạn, hủy, chống stale, replay đúng input và commit cùng assistant/receipt. |
| LTM10 | 08–09 | Đăng ký ToolDefinition thật, cập nhật prompt/policy và retry một lần; cưỡng chế một writer cho favorite turn. |
| LTM11 | 09–10 | Router render kết quả xác định, giữ workflow/pending question, công bố `saved_places_changed` khi đủ điều kiện. |
| LTM12 | 07, 09, 11 | Nối Context Manager và TurnContext, revalidate tối đa năm lựa chọn theo scope. |
| LTM13 | 11–12 | Budget FavoriteContext trong builder, kể cả STM tắt, không kích hoạt thêm compaction vì favorite; đo bytes và số mục. |
| LTM14 | 09, 12 | Loại lượt có receipt favorite từ projection STM/fallback, giữ raw, check cursor, important turns, CAS và replay. |
| LTM15 | 03, 05, 08 | Nối adapter request-local vào B và tính Favorite Bonus trên giao các ứng viên đủ điều kiện, kể cả resume. |
| LTM16 | 04, 05, 09, 11 | Nối thẻ vào hai giao diện chat, đồng bộ cache, test account switch, retry và thao tác ngược từ Saved Places UI. |
| LTM17 | 11–16 | Chạy offline schema, routing, CRUD, role/consent, cạnh tranh, rollback và các ca xuyên conversation trên DB test. |
| LTM18 | 13–17 | Chạy offline regression ST1–ST8, checkpoint/resume, lookup, Agent B/C, solver/validator và frontend. Đối chiếu trace với từng ca từ ma trận nghiệm thu. |
| LTM19 | 17–18 | Bàn giao cấu hình, migration, checklist rollout, tài liệu API và test report. Chuẩn bị ca live riêng sau khi được phép. |

Thứ tự rollout đề xuất: storage/API và profile → CRUD chat phía sau feature flag → truy xuất context/Agent B → hồi quy offline → bật theo môi trường. Các bước LTM05 và LTM06 có thể thực hiện cùng giai đoạn storage. [Báo cáo triển khai và nghiệm thu](../reports/LONG_TERM_MEMORY_IMPLEMENTATION.md).

## 7. Nghiệm thu

| Nhóm | Điều kiện đạt bằng test offline |
| --- | --- |
| Schema, migration và tương thích | Bản ghi cũ có note null, updated_at đúng và revision hợp lệ. GET/PUT/DELETE cũ, phân trang 250 mục của web, filter, RLS và FK cascade đạt. Validation test cho extra fields, Boolean, Unicode, rỗng/giới hạn note, xác nhận và offset/limit. |
| CRUD qua chat | Tạo qua tên rõ và tham chiếu catalog, hiển thị tên trùng để chọn, xác nhận đúng đối tượng, add hai lần giữ note, list theo area/category với trang rỗng và trang kế, cập nhật/xóa note với null, xóa favorite và giữ catalog. Tool output/invalid output và số lượt retry có assertions qua Harness với provider giả lập. |
| Phân quyền và xuyên hội thoại | A thêm ở conversation 1 rồi list/sửa ở conversation 2. B và guest không đọc/ghi hàng của A kể cả biết place ID, choice hoặc ID xác nhận. Conversation ngoài scope bị từ chối; xóa conversation không xóa favorite. |
| Consistency và replay | Hai conversation cùng cập nhật cho kết quả một commit và một conflict. Test xóa rồi thêm lại, race với UI, stale revision, ID hết hạn, ID sai, hủy và nhấn lặp, replay đúng ID, đổi payload cùng ID và rollback sau stage lỗi. Không hồi sinh note cũ hay báo thành công trước commit. |
| Công tắc | Tắt ở UI rồi lượt mới không dùng/ghi favorite qua AI; Saved Places UI vẫn sửa được. Bật lại đọc bản ghi hiện hành. Key vắng và key sai kiểu theo policy. Test cập nhật preference khác cùng lúc, tắt cờ sau proposal và backend flag off khi STM vẫn bật. |
| Truy xuất và budget | Greeting/generic chat không đọc bảng favorite. List trả một trang. Choice chỉ đọc ID đã cấp, bỏ mục xóa/không còn quyền, giữ tối đa 5 mục/1.536 byte cả với Unicode. Context Builder giữ current request, business context, tool/feedback và giới hạn cứng trước provider. Nhánh không có STM vẫn kiểm tra size. Favorite không tạo thêm lượt Summarizer. Note không xuất hiện trong request mới qua history, summary, Composer hoặc fallback; raw history/replay vẫn theo quyền. |
| Agent B | Favorite đủ điều kiện có thể thắng khi chênh score nhỏ hơn bonus. Kiểm tra opt-out, bonus bằng 0, score gốc, quota và tập ứng viên hợp lệ ở tài khoản có hàng trăm favorites. Không phát sinh `must_visit`, candidate injection hoặc lần gọi LLM. Test cả chat planning mới và resume khi B thực sự chạy. Graph đã lưu và API /run không tự đổi. |
| Đồng bộ và hồi quy | Cả trang Chats và chat trong Trip invalidate đúng key sau commit, kể cả replay; không chạm cache tài khoản mới sau logout/login. UI ghi/xóa rồi chat list phản ánh bản mới. Hồi quy ST kiểm tra compaction nhiều batch, cursor, provenance, conflict, replay, guest, fallback và pending planning question. Chạy suite backend, AI và frontend theo hướng dẫn STM hiện hành. |

Kiểm thử dùng provider giả lập và PostgreSQL test cục bộ. Production và LLM live nằm ngoài phạm vi.
