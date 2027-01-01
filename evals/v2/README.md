# Eval v2

Dataset [revision 2](dataset.json) gồm **11 kịch bản / 59 lượt user**. Revision 2 thêm bốn lượt khách
trả lời câu hỏi của chatbot: DL-03/T2, VN-04/T4, VN-07/T5 và VN-08/T3. Các lượt phía sau được đánh số
lại, nên không so sánh trực tiếp theo số lượt với batch của revision 1 (55 lượt). Batch cũ vẫn dùng
`reports/<batch>/dataset.json` riêng.
Đúng 3 kịch bản chỉ ở Đà Lạt. Có 8 kịch bản yêu cầu tạo hoặc tiếp tục lập lịch.
VN-04 và VN-10 phải tạo lịch ngay từ lượt đầu. DL-03 yêu cầu lịch ở T1 nhưng chưa nói phạm vi ngân
sách, nên lịch được tạo ở T2.

| Scenario | Nội dung | Lượt |
| --- | --- | ---: |
| DL-01 | Thời tiết, Crazy House, tìm cà phê và làm rõ mức tăng giá | 5 |
| DL-02 | Giờ mở cửa Ga Đà Lạt, đổi phương tiện, thêm điểm và tính vé | 4 |
| DL-03 | Trả lời phạm vi ngân sách rồi tạo lịch Đà Lạt, phân tích chi phí, đổi ngân sách/phương tiện | 6 |
| VN-04 | Lịch gia đình Đà Nẵng, thêm người, rút giờ, bỏ bữa tối và sửa riêng ngày 2 | 6 |
| VN-05 | Tư vấn biển có ảnh/sự kiện, chọn Đà Nẵng rồi lập lịch | 5 |
| VN-06 | Mỹ Khê–Hội An, tìm quán xen giữa, đảo chiều và thêm Ngũ Hành Sơn | 5 |
| VN-07 | Vé VinWonders, thêm người, trả lời về sở thích, lập lịch có điểm bắt buộc | 6 |
| VN-08 | Thời tiết/bảo tàng Hà Nội, trả lời phạm vi ngân sách, lập lịch rồi kết thúc sớm | 5 |
| VN-09 | Thiếu số người, tìm điểm miễn phí, bổ sung và tiếp tục | 5 |
| VN-10 | Huế, phân tích từng ngày, giữ ngày 1 khi sửa và đọc lịch mới nhất | 6 |
| VN-11 | Tư vấn Đà Nẵng–TP.HCM, ủy quyền Agent A rồi lập lịch | 6 |

## Chạy từ thư mục gốc

Chuẩn bị snapshot và báo cáo chưa chạy, không đăng nhập, không gọi API/model.

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m evals.v2.run --prepare --batch preview-v2
```

Khi được yêu cầu chạy thật và backend/catalog/model đã sẵn sàng, runner dùng tài
khoản demo mặc định theo cơ chế của v1. Không tạo tài khoản, đổi mật khẩu hoặc
chuyển sang guest khi đăng nhập lỗi. Token chỉ ở bộ nhớ. Có thể chỉ định
`--token-env`, `--anonymous`, `--base-url`, `--timeout`, `--source-trace-root` nếu
muốn ghi đè rõ ràng.

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m evals.v2.run --batch run-001 --scenario DL-03
.\.venv\Scripts\python.exe -X utf8 -B -m evals.v2.run --report run-001
```

Mỗi lần chạy dùng batch mới và conversation mới cho từng scenario. Gửi nguyên
văn `turns[].user` theo thứ tự, giữ lịch sử thật và binding server. Chỉ user text
được gửi vào chat; expected/rubric không được đưa vào model. Runner không tự sinh
câu trả lời cho câu hỏi ngoài kịch bản, không tự xác nhận và không seed lịch.
Lỗi HTTP/timeout dừng scenario bị ảnh hưởng; lỗi nghiệp vụ giữ nguyên trong trace.

Các ngày 01/2027 là dữ kiện tuyệt đối đã duyệt, không tự đổi năm khi chạy lại.
`{{tomorrow}}` chỉ là ký hiệu trong rubric, được reviewer quy đổi theo `run_date`
đầu scenario, múi giờ Asia/Bangkok. User vẫn gửi nguyên câu “ngày mai”.

## Chấm và kiểm tra bằng chứng

Giữ nguyên **16 metric** của v1, gồm 9 metric thời gian/token và 7 metric chất
lượng chấm offline. Chưa chấm hoặc thiếu bằng chứng giữ `null`. Runner v2 và
exporter được cố định từ v1 để giữ riêng khả năng tái lập; không sửa runner,
dataset, trace hoặc báo cáo của v1.

- Các lượt `planning_intent=create/modify/resume` phải có accepted itinerary mới
  để đạt mục nội dung hoàn thành lịch. Một tool call, câu xác nhận, checkpoint hay
  artifact cũ chưa đáp ứng mục này. Reviewer đối chiếu artifact và Validator.
- Hỏi đúng dữ kiện còn thiếu có thể đạt `clarification_correct` riêng. Nếu chưa
  tạo được lịch, không đổi cách chấm để biến việc hỏi thành tạo lịch thành công.
- `requires_accepted_itinerary` đánh dấu lượt cần lịch thật để sửa/đọc/phân tích.
  Runner chỉ ghi `operation_evidence` về ID artifact và trạng thái công khai.
  Đây là quan sát cấu trúc hỗ trợ reviewer, chưa tự chứng minh chất lượng lịch.
- Khi thiếu lịch, vẫn giữ nguyên script và phản hồi thật. Ghi
  `missing_itinerary` trong evidence; không báo `NO_ITINERARY` như đã kiểm chứng
  phân tích hoặc sửa lịch thành công. Không tự miễn mục nội dung cần lịch.
- Report có bảng số lượng quan sát artifact mới và artifact trước lượt xử lý.
  Các số lượng này là bằng chứng/coverage, không thêm metric thứ 17 và không tạo
  điểm tổng. Review semantic vẫn do người/judge offline.
- Tư vấn chỉ được dùng ảnh và sự kiện có nguồn phù hợp. Không bắt buộc bịa sự
  kiện khi nguồn thiếu; ghi rõ phần coverage chưa có dữ liệu.
- DL-01/T4 chưa có trần giá mới. Mức 80 nghìn chỉ được user xác định ở T5.

`expected.json`, `review.json`, request/response, native events và payloads được
lưu theo từng lượt tại `trace/<slug>/<batch>/turn_NN`. Snapshot dataset, manifest,
report JSON/CSV/Markdown ở `reports/<batch>`. `report.md` tại v2 trỏ batch mới
nhất. Không ghi đè batch cũ. Dùng lệnh sau để điều tra một lượt cụ thể.

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m ai.trace_view --run-id <run_id> --mode summary
```

Kiểm thử offline không gọi API/model.

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m pytest evals/v2 -q
```
