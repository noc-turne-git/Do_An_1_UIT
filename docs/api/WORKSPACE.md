# API hồ sơ, catalog, chuyến đi và workspace

Cấu trúc bảng, dữ liệu sở thích và quyền lưu trữ nằm ở [Database.md](../architecture/Database.md).

Các đường dẫn dưới đây có tiền tố `/api/v1`. Swagger ở `/docs` mô tả kiểu dữ liệu. Trừ đọc danh mục địa điểm, xem link và các API chat hỗ trợ khách, client gửi `Authorization: Bearer <Supabase access token>`. Backend lấy tài khoản từ Supabase Auth. ID ngoài quyền truy cập trả 404. Các thao tác xóa và lưu địa điểm trả 204, không có JSON.

## Tài khoản, danh mục, chat

| Phương thức và đường dẫn | Hành vi |
|---|---|
| GET /notifications | Trả items theo thời gian giảm dần và unread_count của tài khoản. Hỗ trợ unread=true, limit và offset. |
| PATCH /notifications/{id}/read | Đánh dấu đã đọc, trả 204. Gọi lại giữ nguyên thời điểm đọc đầu tiên. |
| GET, PATCH /profile | Đọc hoặc sửa tên, avatar và preferences. Dùng `preferences_patch` để gộp các key cấp một trong một cập nhật DB. `longTermMemory` nhận Boolean. Client cũ vẫn có thể gửi `preferences` để thay cả object. Mỗi request chỉ gửi một trong hai trường. |
| GET /places | Tìm theo q trong tên hoặc địa chỉ, lọc category, area_id, min_rating. Bỏ địa điểm đóng cửa vĩnh viễn và nguồn mock. |
| GET /places/{place_id} | Đọc chi tiết, tọa độ, ảnh, giờ mở cửa và giá. |
| GET /saved-places | Lọc q, category, area_id. Sắp xếp mới lưu trước. Mỗi mục có `note`, `saved_at`, `updated_at` và `revision`. |
| PUT, DELETE /saved-places/{place_id} | Lưu hoặc bỏ lưu. Gọi lặp lại cho cùng kết quả. |
| PATCH /saved-places/{place_id} | Gửi `{note, expected_revision}` để đổi ghi chú. `null` xóa ghi chú. API trả mục mới, 404 nếu tài khoản không có mục, hoặc 409 nếu revision đã đổi. |
| GET, POST /chat/conversations | Liệt kê với bộ lọc trip_id hoặc tạo chat với title và trip_id tùy chọn. Khách chỉ tạo chat độc lập. |
| PATCH, DELETE /chat/conversations/{id} | Sửa title hoặc xóa cuộc trò chuyện và tin nhắn. Giữ lại chuyến và kết quả lập lịch. |
| POST /chat/messages | Trả thêm trip_id khi chat liên kết với chuyến của tài khoản. Xem [hợp đồng chat](CHAT.md). |

Danh sách chuyến, request, chat, tin nhắn và địa điểm có `limit` và `offset`. Tối đa 250 địa điểm hoặc 100 bản ghi cho các danh sách khác.

## Chuyến đi và nội dung chỉnh sửa

| Phương thức và đường dẫn | Hành vi |
|---|---|
| GET, POST /trips | Liệt kê hoặc tạo chuyến. Dùng `scope=library` để lấy chuyến tạo thủ công, chuyến đã lưu và chuyến được mời, trừ bản nháp tự tạo bởi Chat. `scope=shared` chỉ lấy chuyến được mời. `archived=true` lấy chuyến lưu trữ. |
| GET, PATCH, DELETE /trips/{id} | Đọc, sửa từng trường hoặc xóa chuyến. cover_url nhận URL HTTP(S) hoặc data URL ảnh PNG, JPEG, WebP tối đa 256 KiB sau giải mã. Chủ chuyến có thể gửi archived=true hoặc false để lưu trữ hoặc khôi phục. |
| GET /trips/{id}/requests | Danh sách workflow của chủ chuyến. |
| POST /trips/{id}/duplicate | Sao chép thông tin và nội dung hiển thị. Chat, workflow, thành viên và link thuộc chuyến gốc. |
| GET /trips/{id}/export | Tải JSON thông tin chuyến và nội dung chỉnh sửa. |
| GET, PATCH /trips/{id}/workspace | Đọc và thay thế từng danh sách ideas, notes, preferences, activities. Chủ chuyến và thành viên đều được sửa. |
| GET /trips/{id}/map | Tọa độ từ catalog theo place_id của ý tưởng và lịch trình, thứ tự hoạt động và danh sách thiếu tọa độ. place_details chứa rating và minutes từ catalog kể cả khi thiếu tọa độ. |
| GET /trips/{id}/itinerary | Kết quả gốc có tên địa điểm dành cho chủ chuyến. |

Ví dụ PATCH workspace lần đầu

```json
{
  "expected_revision": 0,
  "ideas": [{"name": "Chợ đêm", "category": "Ăn uống", "favorite": true}],
  "notes": [{"text": "Mang áo mưa"}],
  "preferences": [{"text": "Ưu tiên đi bộ", "status": "accepted"}],
  "activities": [{
    "day": 1, "name": "Ăn tối", "start_time": "18:00", "end_time": "19:00",
    "comments": [{"text": "Hẹn ở cửa chính"}]
  }]
}
```

Giữ lại các UUID `id` do server trả khi sửa phần tử. Để xóa, gửi lại danh sách đã bỏ phần tử đó. Bỏ qua khóa để giữ nguyên danh sách. `expected_revision` lấy từ `revision` lần đọc gần nhất. Nếu nhận 409, tải lại trước khi gộp thay đổi. Các trường trong JSON là dữ liệu chung của nhóm, bao gồm bình luận. Các thành viên đều có thể sửa chúng. Gắn `place_id` thật cho ý tưởng và hoạt động để đưa lên bản đồ. Không gửi cả hai giờ để đánh dấu hoạt động cả ngày. Trạng thái tùy chọn là `suggested`, `accepted`, `dismissed`.

Khi chưa chỉnh `activities`, workspace ưu tiên lịch người dùng đã lưu vào chuyến. Phản hồi có `has_activity_overrides` để phân biệt lịch chỉnh tay với lịch gốc; giá trị vẫn là `true` khi lịch chỉnh tay trống. Lập lịch lại trong Chat giữ nguyên lịch này đến khi chủ chuyến lưu bản mới. Gửi `activities: []` để để trống lịch thủ công hoặc `reset_activities: true` để quay về lịch gốc. Dữ liệu chỉnh tay không làm thay đổi artifact và không tự chạy lại AI.

Chủ chuyến mở bản đã lưu và chỉnh sửa ngay trong từng tab bằng nút Edit riêng; không cần chuyển chế độ workspace. Thành viên mở thẳng workspace. Calendar và Itinerary cùng đọc `GET /trips/{id}/workspace`. Calendar mặc định chỉ xem; Edit tạo bản nháp, Cancel bỏ bản nháp, Save gửi riêng `activities` và `expected_revision`. Sau khi server xác nhận, cả hai dùng phản hồi mới, kể cả sau khi tải lại trang. Lỗi lưu giữ bản nháp; 409 yêu cầu bỏ bản nháp và tải lại trước khi sửa tiếp. Hoạt động cả ngày vẫn được giữ khi lưu các hoạt động có giờ.

Các chuyến mẫu ở frontend chưa có UUID trong DB. Save lần đầu tạo chuyến trong tài khoản đang đăng nhập, lưu hoạt động rồi chuyển đến URL UUID của chuyến thật; danh sách chuyến đọc thêm các chuyến đã lưu từ API. Calendar của chuyến mẫu và Itinerary dùng chung danh sách hoạt động ban đầu.

## Chia sẻ

Chủ chuyến gọi POST `/trips/{id}/links` với `{"kind":"view","expires_in_hours":168}` hoặc `kind=invite`. Hạn dùng từ 1 đến 720 giờ. Backend trả token đúng một lần. Giao diện tạo link xem tại `/shared-trips/:token` và link mời tại `/trips/:id#invite=:token`. Trang nhận gửi `{"token":"..."}` trong body.

- POST `/shared-trips/view` cho phép người có token view xem tên, điểm đến, ngày, ảnh bìa và hoạt động. Không trả thông tin cá nhân, ghi chú, ngân sách, bình luận hoặc chat.
- POST `/shared-trips/join` cần đăng nhập. Token invite dùng một lần và cấp quyền đọc thông tin chuyến, sửa workspace và xem thành viên.
- GET `/trips/{id}/links` liệt kê link còn lưu. DELETE `/trips/{id}/links/{link_id}` thu hồi link.
- GET `/trips/{id}/invite-candidates` cho chủ chuyến tìm hồ sơ theo tên bằng `q` và phân trang với `limit`, `offset`. Kết quả gồm ID, tên và ảnh đại diện của các hồ sơ có tên chưa tham gia chuyến.
- POST `/trips/{id}/members` nhận `{"user_id":"..."}`. Chủ chuyến cấp quyền thành viên ngay và người được mời nhận thông báo trong app có nút mở chuyến. Gửi lại yêu cầu cho cùng một thành viên không tạo thông báo mới.
- GET `/trips/{id}/members` liệt kê nhóm. DELETE `/trips/{id}/members/{member_id}` cho chủ chuyến gỡ thành viên hoặc thành viên tự rời.

## Từ yêu cầu AI đến lịch trình

Backend dùng `LLM_PROVIDER=openai`, `OPENAI_MODEL`, `OPENAI_API_KEY` hoặc bộ khóa LLM tương ứng cùng catalog PostgreSQL, dữ liệu giá và dịch vụ embedding đã cấu hình. Khi bỏ trống biến PLACE_RECOMMENDATION_ENABLED, backend dùng catalog. Đặt rõ false sẽ tắt các API chạy AI. Không có endpoint mock trong ứng dụng.

1. Gọi POST `/trips/{id}/requests` rồi POST `/requests/{request_id}/run` với `trip_request` đúng contract. Với [chat tương tác](CHAT.md#planning-interaction), tiếp tục bằng tin nhắn có phiên bản hiện hành. Các bước dưới đây mô tả API có cấu trúc. GET `/requests/{request_id}/run` đọc trạng thái. Khi có câu hỏi, gửi câu trả lời gắn đúng episode_id, question_id và expected_transitions.
2. Khi graph trả `PlanningHandoff`, xem `outputs.planning_input_builder` để kiểm tra blockers, conflicts và danh sách địa điểm. Backend giữ nguyên artifact của bước này. Cần giải quyết thiếu dữ liệu hoặc xung đột trước khi lập lịch.
3. Gọi POST `/requests/{request_id}/solve` với `handoff_id` từ `state.artifacts.planning_input_id`, `place_ids`, `endpoints` gồm start_location_id và end_location_id cho từng ngày, `travel_time_matrix`, `travel_distance_matrix`, `travel_cost_per_km`. Hai ma trận có cùng danh sách locations theo thứ tự, mode và mảng values vuông. Đơn vị lần lượt là minutes và m. Dùng `null` ở cùng vị trí trong cả hai ma trận để chặn một chặng. Đường chéo bằng 0 cho tọa độ hợp lệ hoặc `null` cho địa điểm không có tọa độ định tuyến. Cần dữ liệu di chuyển từ phía gọi. Có thể gửi `interest_types` để ánh xạ sở thích sang loại địa điểm khi catalog chưa đủ thông tin.
4. API dùng chung `build_planning_input` với Chat. Bộ chuyển đổi kiểm tra giá, giới hạn theo dịch vụ, yêu cầu bữa ăn và lưu trú trên handoff, sau đó giữ tập địa điểm hợp lệ đã chọn. Phải có ngân sách nhóm bằng VND và số người. Chọn tối đa 100 địa điểm và 31 ngày, số ngày nhân bình phương số điểm tối đa 100.000. CP-SAT dùng một worker, 15 giây mỗi lần, tối đa một lần thử lại. Trọng số điểm địa điểm, di chuyển, chi phí và phạt mềm lần lượt 0,55, 0,15, 0,15, 0,15.
5. GET `/requests/{request_id}/result` trả kết quả khi trạng thái completed. GET `/requests/{request_id}/artifacts/{artifact_type}` đọc dữ liệu từng bước. Solver và validator thuộc gói AI hiện có. Backend đảm nhiệm ghép dữ liệu, kiểm tra quyền, gọi graph và lưu kết quả.
