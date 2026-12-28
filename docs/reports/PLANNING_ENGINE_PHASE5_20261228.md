# Đợt 5: Planning Engine, 28/12/2026

## Nguyên nhân gốc

1. **Tiền không có giá trị trong route search.** Vòng cuối chỉ nhận lịch chi nhiều hơn khi chất lượng tăng và quãng đường, khách sạn, bữa ăn đều không kém đi. Bước thay dịch vụ "kém giá trị" còn hạ chi tiêu trở lại. CP-SAT cũng so nghiệm bằng utility, bỏ qua phần ngân sách còn thiếu.
2. **Trần và mục tiêu dùng hai mức giá.** Trần cứng tính theo cận trên, mục tiêu 90% tính theo trung điểm. Lịch có thể dùng hết trần khi chi phí kỳ vọng mới khoảng 80%.
3. **Sa Pa thiếu bữa.** Route search phạt hai lần lặp quán gần bằng một bữa thiếu, trái với thứ tự ưu tiên của CP-SAT. Chín quán khác nhau tốn ít nhất 2,73 triệu, sau tiền phòng chỉ còn 1,99 triệu, nên đủ bữa buộc phải lặp quán.
4. **Tìm kiếm dễ kẹt.** Kết quả phụ thuộc khách sạn chọn ban đầu. Đổi sang dịch vụ đắt hơn cần hạ giá nhiều dịch vụ khác cùng lúc, trong khi mỗi bước chỉ đổi một thứ.

## Thay đổi

- Mọi pha dùng chung một thước đo, với mức quy đổi 0,25 đã có từ trước. Không đổi trọng số utility, ràng buộc cứng hay giới hạn 30 giây.
- Bữa thiếu luôn nặng hơn mọi lần lặp quán.
- Route search thử ngắn nhiều khách sạn rồi loại dần, và tự hạ giá dịch vụ khác khi một bước vượt trần.
- Ca từ 50 đến 99 node dùng route search làm điểm xuất phát cho CP-SAT. Ca nhỏ hơn và ca không được hỗ trợ vẫn chạy CP-SAT.
- Chẩn đoán ghi thêm tỷ lệ theo cận trên và tính được cận khi buộc phải lặp quán.

Validator giữ nguyên vì công thức utility không đổi. Không thêm Replan.

## Có thể đạt 90–100% không

Kiểm tra trên mô hình đầy đủ ràng buộc. Cận trên áp dụng cho chi phí kỳ vọng khi đủ bữa và không lặp quán. Phú Quốc và Sa Pa cho phép lặp quán giữa các ngày vì không thể đủ bữa nếu cấm lặp.

| Ca | Cận trên | Trước | Sau | Kết luận về mức 90% |
|---|---:|---:|---:|---|
| Đà Lạt | 0,905 | 0,628 | 0,867 | Có lịch hợp lệ, chất lượng tìm được kém hơn nhiều |
| Đà Nẵng | 0,830 | 0,476 | 0,492 | Đã chứng minh không thể |
| Hà Nội | 0,829 | 0,438 | 0,657 | Đã chứng minh không thể |
| Huế | 0,733 | 0,660 | 0,649 | Đã chứng minh không thể |
| Nha Trang | 0,816 | 0,540 | 0,712 | Đã chứng minh không thể |
| Ninh Bình | 0,878 | 0,796 | 0,819 | Đã chứng minh không thể |
| Phú Quốc | 0,913 | 0,294 | 0,452 | Chưa kết luận sau 45 giây |
| Sa Pa, tiết kiệm | 0,971 | 0,892 | 0,899 | Có lịch hợp lệ, chất lượng tìm được kém hơn nhiều |

Lịch đối chứng của Đà Lạt và Sa Pa chỉ chứng minh sự tồn tại, chưa được tối ưu chất lượng.

## Replay 8 ca, 3 seed

| Chỉ số trung bình | Trước | Sau |
|---|---:|---:|
| Lịch được chấp nhận | 21/24 | 24/24 |
| Bữa ăn đã xếp | 185/189 | 189/189 |
| Mức dùng ngân sách, cách tính đợt 4 | 61,8% | 72,5% |
| Chi phí kỳ vọng / ngân sách | 59,1% | 69,3% |
| Chi phí cận trên / ngân sách | 70,7% | 81,8% |
| Utility | −0,520 | −0,421 |
| Giá trị theo mục tiêu của Engine | −0,643 | −0,515 |
| Chênh lệch số điểm giữa các ngày | 0,67 | 0,46 |
| Điểm tham quan mỗi ngày | 3,16 | 3,21 |
| Độ đa dạng | 0,830 | 0,832 |
| Số lần lặp quán mỗi chuyến | 0,38 | 0,63 |
| Phút di chuyển | 124 | 116 |
| Tổng thời gian chạy (giây) | 29,7 | 29,6 |

Cùng input đợt 4, cùng seed và giới hạn 30 giây. Hai phiên bản chạy đồng thời trên một máy. Riêng Huế sau thay đổi được chạy lại sau khi nâng ngưỡng route search từ 20 lên 50 node, vì ngưỡng cũ làm ca này kém đi. Cách tính đợt 4 lấy giá phòng cao nhất, chi phí kỳ vọng lấy trung điểm giá phòng.

Kiểm chứng: `python -B scripts/pipeline_baseline.py solve <thư mục> --inputs agent_results/phase4_20261228/after/inputs --jobs 1 --seed 42`.

Kiểm chứng cận trên và nghiệm 90%: `python -B agent_results/phase5_20261228/proof/budget_feasibility.py <ca>`.

Kiểm thử: 837 test Planning, workflow và API liên quan đều đạt. Chưa chạy test PostgreSQL, chat với LLM thật và định tuyến đường bộ thật.

## Tồn đọng

1. Mức dùng trung bình chưa đạt 90%. Muốn cao hơn cần chọn một trong hai: tính mục tiêu theo cận trên như trần cứng, hoặc chấp nhận giảm chất lượng nhiều hơn. Đây là quyết định sản phẩm.
2. Đà Nẵng dừng ở 0,492. Muốn chi thêm chủ yếu phải chọn khách sạn 12,6 triệu có cùng điểm với khách sạn 5 triệu.
3. Phú Quốc có số điểm mỗi ngày chưa đều (có lượt 2, 1, 4, 2) và luôn lặp 2 quán sáng vì chỉ có 2 quán.
4. Sa Pa đủ bữa nhưng lặp quán 3 lần vì ngân sách.
5. Cận trên tính trong Engine chỉ có 0,15 giây nên lỏng hơn bảng trên. Ví dụ, Nha Trang được báo là chưa chứng minh.
6. Yêu cầu sửa lịch, yêu cầu tham quan có kiểu, số lần quay lại và giá theo km vẫn dùng CP-SAT, chưa mở rộng route search.
