# Thông tin du lịch cập nhật

Orchestrator dùng `get_travel_information` khi cần dự báo thời tiết, sự kiện/lễ hội
sắp diễn ra hoặc thông tin web hiện tại. Kiến thức chung và thông tin đã có trong
context được trả trực tiếp qua `reply`. History, rolling summary, compaction và
Context Builder của Orchestrator giữ nguyên cơ chế hiện có.

Với câu hỏi thời tiết đơn cho một ngày bằng tiếng Việt, Orchestrator có thể chọn
`response_mode=brief_weather` ngay trong tool call. Schema chỉ cho phép mode này
với weather có start_date=end_date. Tool thành công kết thúc Harness ngay; Router
render template Markdown từ facts, không gọi lại Orchestrator hay Composer.
Template hiển thị địa điểm/ngày, mô tả WMO theo tài liệu Open-Meteo, nhiệt độ,
xác suất mưa, nguồn và lưu ý ngắn. Dữ liệu null được ghi là chưa có; mã lạ không
được suy đoán. Code không đọc câu người dùng để chọn mode và không sửa output LLM.
So sánh, nhiều câu/ngày, lời khuyên, ngôn ngữ hoặc định dạng riêng dùng `compose`
(mặc định). Web search vẫn dùng Composer vì cần tổng hợp bằng chứng nguồn.

Tool không ghi workflow. Input `kind=weather` dùng `city` (và `country_code` nếu cần)
hoặc `place: PlaceSelector`, kèm `start_date/end_date` tường minh. Địa điểm catalog
dùng lại PlaceDetailsTool và resolver. 14 thành phố trong AREA_CITIES dùng tọa độ cố định
từ GeoNames (`AREA_COORDINATES`) khi `country_code` là null hoặc VN và ghi nguồn GeoNames;
thành phố khác được geocode qua Open-Meteo. Không tự chọn một kết quả gần đúng hoặc nhiều địa danh cùng tên.
Khoảng dự báo hỗ trợ hôm nay đến 15 ngày tới; ngoài khoảng trả lỗi, không cắt ngày.
`kind=web_search` nhận query đầy đủ địa điểm, thời gian và phạm vi.

Kết quả COMPLETED có facts với sources, retrieved_at, dữ liệu nguồn và warnings.
Sau tool thành công, Orchestrator kết thúc bằng compose_results cùng
response_instruction đầy đủ yêu cầu nội dung và cách trình bày. Không có lượt model
riêng để tạo instruction. Composer chỉ nhận đúng năm trường purpose,
response_instruction, status, facts, warnings; phải dẫn nguồn cạnh dữ kiện.
Nhánh catalog chuyển answer_focus thành response_instruction và giữ thẻ hiện có.

Timeout toàn tool mặc định 12 giây. Lỗi HTTP 402/429/432/433 trả QUOTA_EXCEEDED;
lỗi kết nối/provider, payload không hợp lệ, dữ liệu thiếu và vị trí chưa xác định
được trả riêng. Các lỗi nguồn kết thúc bằng thông báo code, không gọi Composer
để suy đoán. Validation tham số/tham chiếu đi qua feedback cùng Harness, tối đa một
lần; raw output vẫn được trace theo runtime hiện có.

## Cấu hình miễn phí

- Open-Meteo dùng cố định api.open-meteo.com và geocoding-api.open-meteo.com,
  không API key và không chuyển sang customer endpoint. API miễn phí dành cho
  phi thương mại, giới hạn theo nhà cung cấp. Luôn ghi nguồn Open-Meteo.
- Tavily dùng TAVILY_API_KEY của tài khoản Free. Quản trị viên phải tắt
  pay-as-you-go/automatic recharge trên dashboard; ứng dụng không thể xác minh
  loại gói chỉ từ API key. Search cố định basic, auto_parameters=false,
  max_results=5, include_answer=false, include_raw_content=false. Hết quota thì dừng;
  không retry provider, không chuyển gói hoặc nhà cung cấp.
- Không thêm dependency, Agent, database, embedding hoặc thay đổi UI.

Tham khảo: [Open-Meteo API](https://open-meteo.com/en/docs),
[Open-Meteo pricing](https://open-meteo.com/en/pricing),
[Tavily search](https://docs.tavily.com/documentation/api-reference/endpoint/search),
[Tavily search cost controls](https://docs.tavily.com/documentation/best-practices/best-practices-search).

Baseline cũ: [llm_orchestrator_version1.md](llm_orchestrator_version1.md).
