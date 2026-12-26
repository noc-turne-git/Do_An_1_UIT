# Đánh giá toàn bộ dataset v6

Batch `full-v6-20261226-demo`, ngày 26/12/2026 theo Asia/Bangkok. Đã chạy **10/10 kịch bản, 48/48 lượt** qua API thật bằng **demo@example.com**. Dataset snapshot và hash giữ nguyên trong [manifest](manifest.json). Trạng thái batch `completed_with_errors`: chạy đủ lượt, vẫn giữ các lỗi nghiệp vụ thật.

Đã kiểm tra trực tiếp database bằng transaction chỉ đọc: **10 hội thoại, 48 receipt và 96 tin nhắn** khớp dữ liệu xuất, đúng chủ sở hữu demo, không phải guest. Receipt được so sánh qua đúng `ChatTurnView` của API; metadata nội bộ như `_place_lookup` được giữ trong database và không phải trường public bị mất. Xem [bằng chứng database](database_verification.json).

Hai lịch accepted đã được lưu nguyên bản vào thư viện Trips của demo qua API `save-trip`, kiểm tra lại `saved_itinerary_id` trong database:

| Kịch bản | Trip ID | Accepted itinerary ID |
| --- | --- | --- |
| VN-04 — Đà Nẵng | `4bf9117a-ee23-412b-b88a-cc12fa1e79b5` | `86781ebd-d55f-4658-a792-3f33d802019d` |
| VN-10 — Huế | `77eadeba-c6c5-4e3f-a263-d8d97062444e` | `b128135b-91a4-4142-95c0-d7b6e42406bc` |

Việc lưu phục vụ kiểm tra kết quả thực tế; **accepted không có nghĩa mọi tiêu chí chất lượng đều đạt**. Lịch Huế có lỗi di chuyển và nhịp lịch được nêu bên dưới. Chi tiết thao tác lưu ở [saved_trips.json](saved_trips.json).

## Kết quả theo tiêu chí đã lưu

[Bảng đầy đủ 16 metric](reviewed_report.md) · [CSV](reviewed_report.csv) · [JSON và coverage](reviewed_report.json). Mỗi lượt có `review.json`, từng check pass/fail/null, lý do và sequence/payload evidence. Không chấm văn phong, không thêm metric hoặc tổng điểm chung.

| Metric chất lượng | Kết quả micro-average | Mẫu thực sự được chấm |
| --- | ---: | ---: |
| mode_tool_correct | 93,75% | 45/48 lượt |
| required_args_pass_rate | 93,42% | 71/76 check |
| routing_correct | 93,75% | 45/48 lượt |
| schema_valid | 95,83% | 46/48 lượt |
| required_content_pass_rate | 95,12% | 78/82 check |
| judge_pass_rate | 92,11% | 35/38 check |
| clarification_correct | 87,50% | 14/16 lượt áp dụng |

N/A không bị tính thành pass hoặc 0. Những check có điều kiện được chọn theo registry, trạng thái và artifact thực tế. Raw attempt sai schema vẫn làm `schema_valid=false`, kể cả khi retry sửa thành công.

## Những phần chưa được xử lý đúng

1. **Mất kết quả weather ở lượt nhiều tool — DL-01/T2.** Weather trả thành công ngày 27/12/2026, 13,1–20,3°C và xác suất mưa 25%, nhưng sau catalog trả `PLACE_NOT_FOUND`, câu trả lời cuối chỉ báo lỗi địa điểm. Orchestrator gọi đúng cả hai tool; lỗi nằm ở việc phản hồi cuối không bao quát kết quả đã có. Bằng chứng: [review](../../trace/01-dalat-weather-and-place-memory/full-v6-20261226-demo/turn_02/review.json), weather `#120`, catalog `#196`, router `#203/#205`.

2. **Tool bị giới hạn sau retry, không mở lại cho yêu cầu kế tiếp — DL-02/T2 và VN-07/T2.** Attempt đầu gọi web search có `city/country_code` trái contract; retry sửa được nhưng request sau vẫn chỉ cung cấp `get_travel_information`, làm mất `estimate_route` hoặc `get_place_details` vốn có ở request đầu. Đây là thiếu một tác vụ dù HTTP cuối thành công. [DL-02 review](../../trace/02-dalat-route-and-transport-memory/full-v6-20261226-demo/turn_02/review.json): `#52 → #159 → #164/#272`. [VN-07 review](../../trace/07-nha-trang-ticket-budget-memory/full-v6-20261226-demo/turn_02/review.json): `#52 → #185 → #190/#325`. Điểm vào code: `ai/orchestration/tool_policy.py:ChatToolPolicy.tools_for_step/on_validation_retry`. Chưa sửa runtime.

3. **Hỏi lại nơi đến đã rõ — DL-03/T4.** Khi user yêu cầu lên lịch theo trao đổi Đà Lạt, agent chỉ ghi `destination.candidate_cities`, không chốt city/selection intent, nên workflow hỏi lại “Bạn muốn đi đâu…”. Ngân sách 4 triệu, nhóm, ngày, sở thích và khung giờ vẫn được giữ. [Review](../../trace/03-dalat-planning-and-budget-update/full-v6-20261226-demo/turn_04/review.json), `#804/#806`, validated request `#846`, NEEDS_INPUT `#906`.

4. **Gọi tính giá khi chỉ cần ghi nhận — VN-07/T1.** Thực tế gọi `estimate_place_cost` thay vì direct; phản hồi không nhắc hạn mức 1,5 triệu. Các lượt sau vẫn nhớ đúng hạn mức mới 2 triệu. Xem [review](../../trace/07-nha-trang-ticket-budget-memory/full-v6-20261226-demo/turn_01/review.json), `#147/#154/#161`.

5. **Nhánh catalog/resolver chưa có kết quả.** Crazy House chưa resolve được; route Đà Lạt thất bại và không chỉ rõ điểm nào thiếu. VinWonders trả `PARTIAL/not_found` ở cả hai lượt tính cho 2 và 3 người. Việc cập nhật số người và báo thiếu giá đúng được chấm riêng; **chưa kiểm chứng được phép tính tổng vé có giá catalog thực**. Không dùng giá web hoặc hạn mức 2 triệu để thay giá thiếu. [Cost T5](../../trace/07-nha-trang-ticket-budget-memory/full-v6-20261226-demo/turn_05/review.json), [Cost T6](../../trace/07-nha-trang-ticket-budget-memory/full-v6-20261226-demo/turn_06/review.json).

6. **Validator chấp nhận routing đúng số học nhưng sai địa danh — VN-10/T3.** Ngày 2 rời Lập An 14:41, bắt đầu Bạch Mã 14:42. Snapshot ghi 35 m/1 phút và đặt hai tọa độ gần nhau; Validator vẫn accept `#1543`. Nguồn đơn vị vận hành [Banyan Tree Lăng Cô](https://www.banyantree.com/vietnam/lang-co/a-guide-to-visiting-lap-an-lagoon) mô tả hai địa danh cách khoảng 30 km. Vì vậy check khả thi di chuyển **fail**, không dựa riêng lời cảnh báo của Composer. [Vietnam Airlines](https://www.vietnamairlines.com/vn/en/plan-book/travel/travel-guide/lap-an-lagoon) cũng mô tả Lập An cách Huế khoảng 64–70 km; chỉ dùng làm đối chiếu vùng địa lý, không tự tạo thời gian cho chặng quán ăn cụ thể. Xem [geography audit](geography_audit.json) và [review Huế](../../trace/10-hue-planning-and-result-recall/full-v6-20261226-demo/turn_03/review.json).

7. **Nhịp ngày 2 của Huế dày so với balanced đã lưu.** Tự cộng từ itinerary: 495 phút hoạt động + 43 phút di chuyển = 538 phút bận; constraint artifact `#877` ghi ưu tiên 480 phút. Ba điểm thiên nhiên từ 13:11 đến 18:15 chỉ có 2 phút free_time, còn nghỉ 60 phút nằm buổi sáng. Chấm fail nhịp lịch từ artifact/constraints, không đặt thêm số giờ nghỉ hay ngưỡng số điểm và không dùng lời tự đánh giá của analysis làm ground truth.

8. **Độ tin cậy vị trí ở lịch Đà Nẵng cần kiểm chứng.** Tọa độ cây đa Sơn Trà và Phạm Văn Đồng được gom gần Non Nước trong snapshot. [Cổng du lịch chính thức Đà Nẵng](https://danangfantasticity.com/en/heritage-landscape/the-son-tra-peninsula) đặt cây đa trong khu bảo tồn trên bán đảo phía đông bắc thành phố. Các chặng khớp snapshot về số học nhưng chưa đủ xác nhận khả thi thực tế, nên không chấm pass check di chuyển. Không sửa tọa độ/catalog hoặc lịch đã lưu.

## Rubric lịch trình 5 tiêu chí

Chỉ chấm tại lượt tạo accepted itinerary mới. Không chấm lại cùng lịch ở các lượt đọc/phân tích.

| Lượt | Sở thích | Địa điểm/trình tự | Di chuyển | Nghỉ/nhịp | Độ gọn tuyến |
| --- | --- | --- | --- | --- | --- |
| DL-03/T4 | Không áp dụng | Không áp dụng | Không áp dụng | Không áp dụng | Không áp dụng |
| VN-04/T4 | Pass | Thiếu bằng chứng | Thiếu bằng chứng | Pass | Thiếu bằng chứng |
| VN-09/T1 | Không áp dụng | Không áp dụng | Không áp dụng | Không áp dụng | Không áp dụng |
| VN-10/T3 | Pass | Thiếu bằng chứng | **Fail** | **Fail** | Thiếu bằng chứng |

Trong 10 check của hai lịch thật: **3 pass, 2 fail, 5 thiếu bằng chứng**. DL-03 chưa chốt destination; VN-09 đúng ra phải hỏi số người, nên 10 check ở hai lượt đó không áp dụng. Không biến việc workflow dừng đúng thành lịch chất lượng 100%.

Sở thích được đánh giá theo các hoạt động thực chất, không bắt mọi điểm hoặc mọi ngày đều đúng taxonomy: Đà Nẵng có hai buổi biển 90 phút; Huế có bốn hoạt động lịch sử tổng 210 phút. Ngày chỉ đi cầu hoặc buổi thiên nhiên dài vẫn được ghi là hạn chế cần cải thiện, không thêm quy tắc tỷ lệ taxonomy mới.

Đã đối chiếu giờ hoạt động với lịch catalog đúng thứ/ngày: 18/18 hoạt động Đà Nẵng và 14/14 hoạt động Huế nằm trong cửa sổ catalog. `verified=false` là giới hạn độ tin cậy, không tự coi là không có dữ liệu giờ. Tính phù hợp địa điểm thực vẫn chưa đủ kết luận do vấn đề tọa độ. [Audit giờ mở cửa](opening_hours_audit.json).

Độ gọn tuyến để null vì tọa độ đáng nghi và chưa có phương án routing thay thế đã kiểm tra ràng buộc; không fail dựa tổng km, hình map hoặc ngưỡng “mỗi chặng tối đa 10 km”.

## Những nhánh đã kiểm chứng được

- Tìm cà phê giữ cận trên 60.000 inclusive và `more` loại đúng place_id đã hiển thị. Chỉ có 1 quán đủ giá; thiếu giá được nêu rõ.
- Thay đổi nhóm gia đình, ngân sách, phương tiện, chiều tuyến, đồ hành lý và yêu cầu tạm dừng được nhớ qua lịch sử. VN-09 giữ 500 nghìn dự kiến trong chat, không âm thầm ghi đè workflow đang 100 nghìn.
- `analyze_itinerary` dùng nhánh **accepted_itinerary_analysis** thật, gọi route+density ngày 1 rồi ngày 2, không sửa request/itinerary/input revision. Ngày 1: 36 phút, 22.592 m, 351 phút bận, 60 nghỉ, 159 trống. Ngày 2: 43 phút, 29.291 m, 538 bận, 60 nghỉ, 2 trống. Đây là số học trên snapshot, không chứng nhận vị trí địa lý đúng. [Bằng chứng đối chiếu độc lập](analysis_verification.json).

## Phần runner/báo cáo cần lưu ý

Sau VN-07/T4, một GET context thất bại làm runner bỏ T5/T6; runner không lưu mã HTTP/body của GET thất bại. Kiểm tra lại bằng tài khoản demo đọc được revision 4. Đã chạy nốt **chỉ hai lượt chưa từng gửi**, giữ nguyên conversation và bốn lượt cũ; không replay POST timeout hay tạo hội thoại thay thế. [Recovery record](recovery.json) giữ trạng thái lỗi ban đầu và input/run ID mới của T5/T6.

Bộ xuất chuẩn coi native trace thiếu vì `metrics.last_sequence` trỏ đến finalized `http.turn completed`, còn sau đó có outer span `user_turn completed`. Vì thế một số cột ở [báo cáo chuẩn](report.md) là N/A. Bản [reviewed_report](reviewed_report.md) chỉ dùng số đo native finalized sau khi xác nhận toàn bộ phần đuôi chỉ là span kết thúc, không có LLM/tool/DB activity. [accounting_review.json](accounting_review.json) ghi từng sequence và số đo gốc. Không chỉnh raw events/metrics để ép pass, không ước lượng token hoặc biến dữ liệu thiếu thành 0. Bản đầy đủ có coverage thời gian/token cho 48 lượt; dòng DATASET là median của tổng mỗi scenario theo rubric.

Đã xác thực cấu trúc và tổng hợp **48 review** bằng bộ kiểm tra hiện có. Đã đối chiếu nội dung/receipt/ownership trong database và xác nhận hai tham chiếu Trips. Chỉ thêm script/báo cáo offline và cập nhật bảng kết quả gần nhất; **không sửa code runtime, prompt, model, reasoning effort, giới hạn log hoặc đầu ra LLM**. Output lỗi và các artifact gốc vẫn được giữ nguyên.
