# Đợt 6: Validator và Replan, 28/12/2026

## Thay đổi

- **Lặp quán cần người dùng cho phép.** Mỗi quán phục vụ một bữa trong cả chuyến. CP-SAT, route search và Validator dùng chung `trip_meal_limit`. Khi thiếu quán, Agent B tìm bù trước. Nếu vẫn thiếu, chat hỏi người dùng có đồng ý ăn lại quán không.
- **Validator ghi nguyên nhân.** Thêm cảnh báo ngày trống, ngày lệch, ngày thiếu điểm và chưa đạt 90% ngân sách. Validator tự tính lại chi phí kỳ vọng rồi đối chiếu với Engine.
- **Nguyên nhân thiếu ngân sách có bốn loại:** thiếu ứng viên, khoảng giá, ràng buộc, giới hạn tìm nghiệm. Engine tính thêm cận khi bỏ trần ngân sách để tách "thiếu ứng viên" khỏi "khoảng giá".
- **Replan về đúng nơi xử lý.** Agent B tìm bù, Agent C đánh giá lại khi có ứng viên mới, Engine chạy lại khi còn lựa chọn chưa dùng. Bảng ánh xạ nằm trong [chính sách xếp lịch](../ai/PLANNING_SCHEDULING_POLICY.md).
- **Có giới hạn.** Tối đa hai vòng mỗi lượt chat, mỗi nơi chỉ được gọi lại vì chất lượng một lần, trong hạn 300 giây của `plan_trip`.
- **Giữ lịch tốt nhất.** Lịch mới phải nhiều bữa hơn, hoặc cùng số bữa và giá trị cao hơn. Nếu vòng sau lỗi, hết giờ hoặc kém hơn, chat công bố lịch đã đạt.

Trần ngân sách, trọng số utility và giới hạn 30 giây của Engine không đổi.

## Replay 8 ca, 3 seed

"Đã cho lặp quán" giả định người dùng trả lời Có ở Phú Quốc và Sa Pa.

| Chỉ số | Trước | Sau, chưa hỏi | Sau, đã cho lặp quán |
|---|---:|---:|---:|
| Lịch được chấp nhận ngay | 24/24 | 18/24 | 24/24 |
| Lịch chờ người dùng quyết định | 0 | 6 | 0 |
| Bữa ăn đã xếp | 189/189 | 177/189 | 189/189 |
| Lượt lặp quán, tổng | 15 | 0 | 15 |
| Lượt lặp địa điểm tham quan | 0 | 0 | 0 |
| Lượt lặp món vượt mức ưu tiên | 16 | 6 | 15 |
| Chi phí kỳ vọng / ngân sách | 68,8% | 69,2% | 69,7% |
| Chi phí cận trên / ngân sách | 81,3% | 82,0% | 82,3% |
| Chênh lệch số điểm giữa các ngày | 0,46 | 0,71 | 0,42 |
| Điểm tham quan mỗi ngày | 3,21 | 3,18 | 3,22 |
| Độ đa dạng trải nghiệm | 0,811 | 0,816 | 0,819 |
| Giá trị theo mục tiêu của Engine | −0,517 | −0,519 | −0,513 |
| Phút di chuyển | 115 | 110 | 119 |
| Thời gian chạy trung bình (giây) | 29,6 | 30,9 | 30,9 |
| Thời gian chạy dài nhất (giây) | 30,5 | 60,5 | 60,5 |

Không ca nào vượt trần ngân sách. Chênh lệch giá trị giữa các cột nhỏ hơn dao động giữa các seed.

Số "trước" lấy từ đợt 5. Riêng Huế, bản cũ và bản mới được chạy lại song song, vì số cũ đo khi máy ở tải khác. Các ca khác chạy hai tiến trình cùng lúc. Sau replay có một chỉnh sửa nhỏ, bỏ ràng buộc trùng trong ngày ở CP-SAT. Chỉ Huế được chạy lại với bản cuối.

### Nguyên nhân chưa đạt 90%

| Ca | Mức dùng | Nguyên nhân |
|---|---:|---|
| Huế | 63–67% | Thiếu ứng viên đủ mức giá |
| Đà Nẵng, Hà Nội, Ninh Bình | 49%, 66%, 82% | Khoảng giá: cận trên chạm trần trước |
| Đà Lạt, Nha Trang, Phú Quốc, Sa Pa | 86%, 74%, 45%, 87% | Chưa tìm được trong thời gian cho phép, chưa chứng minh là không thể |

### Khi nào chạy lại Engine

Trong 8 lần chạy thêm 30 giây từ lịch tốt nhất, chỉ 2 lần có lợi, cao nhất 0,012 giá trị. Vì vậy thiếu ngân sách do giới hạn tìm nghiệm chỉ được ghi nhận. Trong replay chính thức, Engine chạy lại một lần (Nha Trang, lịch 2-4-2), kết quả không tốt hơn nên lịch đầu được giữ.

## Kiểm chứng

- 1.605 test offline của AI và backend đạt.
- Chưa chạy: 116 test backend đã loại (PostgreSQL hoặc live), 2 test AI đã loại, chat với LLM thật, định tuyến đường bộ thật.
- Vòng Agent B chỉ được kiểm bằng test với dữ liệu giả lập, vì input đóng băng không có catalog.
- Lệnh replay: `python -B scripts/pipeline_baseline.py solve <thư mục> --inputs agent_results/phase4_20261228/after/inputs --jobs 1 --seed 42 --replan`. Thêm `--allow-repeats` để giả định người dùng đồng ý.

## Tồn đọng

1. Phú Quốc chỉ có 2 quán sáng cho 4 ngày. Cần bổ sung catalog, nếu không chuyến dài luôn phải hỏi người dùng.
2. Sa Pa với 3,5 triệu không đủ tiền cho 9 quán khác nhau sau tiền phòng. Khi thiếu 2 bữa tối, ngày 2 cũng chỉ còn 1 điểm tham quan.
3. Mức dùng ngân sách trung bình vẫn khoảng 69%. Đạt 90% cần thêm ứng viên giá cao có chất lượng, hoặc đổi cách tính mục tiêu.
4. Nha Trang và Phú Quốc còn ngày ít điểm dù có điểm chưa dùng, do Engine cân nhắc quãng đường và mức phù hợp.
5. Tìm bù quán chưa lọc theo số tiền còn lại, nên ca thiếu ngân sách như Sa Pa có thể nhận quán vẫn quá giá.
