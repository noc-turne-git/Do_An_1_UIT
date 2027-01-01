# Các phần đã sửa sau evals v2 (run full-v2-20261231)

Ngày sửa: 31/12/2026. Nhánh: `feat/improve-business-tools`. Chưa commit.

## Tóm tắt

| Lỗi | Lượt bị ảnh hưởng | Đã sửa | Trạng thái |
|---|---|---|---|
| 1. Composer bị cắt ở 10 giây | 13 lượt | Nâng giới hạn chung lên 30 giây | Có test, đạt với model thật ở 13 lượt từng lỗi; lần chạy 01/01/2027 có 1 lượt khác (VN-10 T1) quá 30 giây |
| 2. `web_search` bị thừa trường | DL-02 T1, VN-05 T2, VN-07 T2, VN-11 T2 | Ghi rõ trong prompt và mô tả trường | Đạt với model thật |
| 3. Chọn nhầm `web_search` | VN-05 T2, VN-11 T2 | Thêm quy tắc ưu tiên `recommend_destination` | Đạt với model thật |
| 4. Không nhận ra Hà Nội khi hỏi thời tiết | VN-08 T1 | Tọa độ cố định cho 14 thành phố | Có test, đạt với model thật |
| 5. Không kết thúc lịch trước 18h được | VN-04 T3 | Nêu bữa bị vướng và hỏi khách chọn | Có test, đạt với model thật (VN-04 T3–T6, 01/01/2027) |

## Chi tiết

### Lỗi 1: thời gian chờ của Composer
- `ai/config.py`: `composer_timeout_seconds` từ 10 lên 30.
- `ai/orchestration/composer.py`: bỏ nhánh riêng cho phân tích lịch và giá web. Mọi câu trả lời dùng chung một giới hạn, kể cả kết quả gộp từ nhiều tool.
- `docs/api/CHAT.md`: cập nhật giá trị mặc định. `.env.example` không nhắc giá trị này nên giữ nguyên.

### Lỗi 2: tham số của `web_search`
- `ai/prompts/orchestrator.py`: `city`, `country_code`, `place`, `start_date`, `end_date` phải là null; địa điểm và ngày viết trong `query`.
- `ai/schemas/travel_information.py`: thêm mô tả cho từng trường. Bộ kiểm tra giữ nguyên.

### Lỗi 3: chọn công cụ
- `ai/prompts/orchestrator.py`: khi chưa chốt điểm đến mà khách so sánh hoặc bổ sung sở thích, ngày, ngân sách thì dùng `recommend_destination` (refine) và đưa dữ kiện mới vào `changes`, kể cả khi có hỏi sự kiện. Câu chỉ hỏi sự kiện vẫn dùng `web_search`.

### Lỗi 4: tọa độ thành phố
- `ai/agents/destination/catalog.py`: thêm `AREA_COORDINATES`, gồm mã GeoNames và tọa độ của 14 thành phố. GeoNames hiện ghi thành phố Ninh Bình là "Hoa Lư" (mã 1571968).
- `ai/tools/travel_information.py`: dùng tọa độ này khi `country_code` là null hoặc VN và ghi nguồn GeoNames. Trường hợp khác vẫn geocode qua Open-Meteo như cũ.

### Lỗi 5: bữa ăn bắt buộc không vừa khung giờ
- `ai/planning/constraint_planner.py`: lỗi có thêm ngày, bữa, khung giờ ăn và giờ hoạt động bị vướng.
- `ai/workflows/planning/planning_response.py`: `meal_conflict_text` tạo câu giải thích và các lựa chọn. Ví dụ: "Bữa tối ngày 1, 2, 3 cần 40 phút trong khung 18:00–21:00, nhưng lịch kết thúc lúc 18:00. Bạn muốn bỏ bữa tối khỏi lịch, hay kết thúc muộn hơn (từ 18:40 trở đi)?"
- `ai/workflows/planning/graph_workflow.py`: `_ask_about_meal_times` dùng câu hỏi đang mở loại `trip_request`. Lịch cũ được giữ tới khi khách chọn. Hết lượt hỏi thì giữ lịch cũ và nêu đúng lý do.
- `clarification_questions.py`, `workflow_state.py` (trong `ai/workflows/`): cờ `resolves_conflict` cho phép hỏi lại trường khách đã trả lời khi các câu trả lời mâu thuẫn.
- `ai/prompts/orchestrator.py`: hướng dẫn model ghi lựa chọn của khách.

Phần sửa kèm: trước đây `keep`/`replace` gửi lúc câu hỏi của lượt sửa đang mở sẽ bị mất. Nay các yêu cầu này được giữ lại, vì lỗi 5 khiến tình huống đó dễ gặp hơn (ví dụ VN-04 T5).

Tài liệu cập nhật thêm: `docs/architecture/Architecture.md`, `docs/ai/TRAVEL_INFORMATION.md`.

## Kiểm chứng

Chạy toàn bộ test của `ai/tests`, `backend/tests` và `evals/v2`: 1.792 passed, 1 failed, 118 skipped.

- Test fail: `evals/v2/test_v2_dataset.py::test_approved_shape_and_v1_preserved`. Test này đã fail từ trước do CRLF ở `v1/dataset.json`, không liên quan đến các phần sửa.
- 117 test backend bị bỏ qua, chủ yếu là test cần PostgreSQL. Vì vậy việc lưu câu hỏi của lỗi 5 vào cơ sở dữ liệu thật chưa được kiểm tra; mới kiểm tra lưu và đọc lại trạng thái dạng JSON.
- Test mới nằm trong `test_itinerary_modification.py`, `test_travel_information.py`, `test_parallel_tool_plan.py` (thư mục `ai/tests/`).
- Lỗi 5 đã thử với bộ xếp lịch thật và model giả lập: hỏi khách, bỏ bữa, kết thúc muộn hơn, thay điểm khi câu hỏi đang mở, hết lượt hỏi.

### Chạy lại bằng model thật
Batch `rerun-fixes-v2-20261231`, 7 kịch bản, chạy 34/35 lượt. Mỗi kịch bản chạy một lần. Số liệu ở `evals/v2/report.md`.

- Lỗi 1–4: không còn xuất hiện ở các lượt từng bị ảnh hưởng trong 7 kịch bản này.
- Lỗi 5: VN-04 T3 hỏi đúng xung đột bữa tối và giữ lịch cũ. Sang T4, API trả `409 stale_turn` nên T5 không chạy.
- Nguyên nhân lỗi 409: `_load_graph` trong `backend/app/services/persistence.py` đóng các câu hỏi có trường đã được trả lời. Cờ `resolves_conflict` không được lưu cùng câu hỏi nên câu hỏi về bữa ăn bị đóng nhầm khi nạp lại. Đã sửa ngày 2027-01-01: cờ được lưu cùng câu hỏi và `_load_graph` giữ câu hỏi có cờ này. Đã có test lưu và nạp lại trên PostgreSQL. Lần chạy VN-04 bằng model thật ngày 01/01/2027 không còn lỗi này.

### Chạy lại toàn bộ bằng model thật ngày 01/01/2027
Đủ 11 kịch bản, 59/59 lượt, trên cùng một bản code chưa commit. Số liệu và vấn đề còn lại ở `evals/v2/report.md`. Điểm là chấm nháp, chờ người duyệt. Số liệu ghép từ 4 batch vì lần chạy đầu bị ngắt do hết hạn mức model và mất mạng.

- Lỗi 1: VN-10 T1 vẫn quá 30 giây nên câu trả lời chỉ có câu xác nhận chung; lịch vẫn được lưu. Các lượt khác có câu trả lời đầy đủ hoặc câu hỏi của hệ thống.
- Lỗi 2, 3, 4: không xuất hiện lại.
- Lỗi 5: VN-04 T3 hỏi đúng xung đột. T4, khách chọn bỏ bữa tối và có lịch mới kết thúc trước 18h. T5 và T6 chạy được, không còn lỗi 409.
- VN-04 T6: giữ nguyên ngày 1 và 3; không thay được điểm ngày 2 vì bảo tàng khách chọn đã nằm ở ngày 3, và câu trả lời nêu rõ lý do.
- Test tự động trước khi chạy: 1 test lỗi đã biết do CRLF (`test_approved_shape_and_v1_preserved`). 49 test ban đầu không chạy được vì không có quyền ghi thư mục tạm của pytest; chạy lại với thư mục tạm khác thì đạt, trừ 1 test bị bỏ qua.

### Chưa kiểm chứng
- Khách chọn kết thúc muộn hơn thay vì bỏ bữa: dataset không có lượt này.
- Thay được điểm ngày 2 trong khi giữ ngày 1 và 3: VN-04 T6 không thay được vì điểm trùng ngày đang giữ.

## Đầu ra LLM

Code không sửa, thay thế hay ghi đè đầu ra LLM. Bộ kiểm tra không bị nới. Với lỗi 5, code không tự bỏ bữa và không tự đổi giờ.
