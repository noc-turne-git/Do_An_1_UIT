# Chuẩn hóa chất lượng catalog, đợt 2 (28/12/2026)

Phạm vi: 1.039 địa điểm có khu vực trong database local, thêm 8 quán mới. Supabase không bị ghi.
Giá trị đã duyệt và nguồn nằm trong `data/catalog_quality_review.json`.

## Trước và sau

| Nhóm | Chỉ số | Trước | Sau |
| --- | --- | ---: | ---: |
| Tham quan | Xếp lịch được | 487/675 | 548/673 |
| Tham quan | Agent C đọc được giá cho 2 người lớn | 510 | 572 |
| Tham quan | Có giá trẻ em hoặc giá chung dạng cấu trúc | 0 | 78 |
| Tham quan | Giá hiển thị lệch với giá Agent C | 466 | 0 |
| Tham quan | Có experience_type | 652 | 669 |
| Ăn uống | Xếp lịch được | 253/289 | 264/299 |
| Ăn uống | Phục vụ được bữa sáng | 100 | 110 |
| Ăn uống | Bữa sáng ở Ninh Bình / Sa Pa | 0 / 0 | 4 / 4 |
| Ăn uống | Giá hiển thị lệch với giá Agent C | 207 | 0 |
| Khách sạn | Có giá | 72/75 | 73/75 |
| Tọa độ | Đã sửa theo OpenStreetMap | | 282, trong đó 180 lệch hơn 1 km |

Hai quán cà phê được chuyển từ nhóm tham quan sang ăn uống nên tổng số đổi.

Baseline 12 chuyến đi, không gọi LLM, thời gian di chuyển ước tính theo đường chim bay: số lịch được chấp nhận
tăng từ 10 lên 12, độ phủ bữa ăn từ 0,926 lên 1,0. Hai ca mới đạt là Ninh Bình và Sa Pa. Bốn ca `trace_*` dùng
input cũ đã đóng băng nên không phản ánh dữ liệu mới.

## Dữ liệu còn thiếu trước lần bổ sung

- Giá: 22 điểm tham quan (20 ở Đà Lạt) và 18 quán ở Đà Lạt; khách sạn White Star và La Pente.
- Khách sạn: chính sách trẻ em và giường phụ chưa có ở cả 73 khách sạn có giá; thuế chưa rõ ở 72; sức chứa là giả định ở 72.
- Rating thiếu ở 80 địa điểm, giờ mở cửa thiếu ở 53 địa điểm Đà Lạt.
- Tọa độ của 616 địa điểm chưa đối chiếu được với OSM. Rủi ro cao nhất là 161 dòng `candidate-*` chỉ có địa chỉ cấp thành phố.
- Miễn phí ở 21 điểm công cộng Đà Lạt là ước tính theo địa điểm cùng loại.
- Tám quán mới chưa được xác nhận trực tiếp. Giá của hai quán lấy theo quán cùng món; ba quán có tọa độ theo tên đường hoặc theo Wanderlog.
- 13 điểm tham quan và 2 quán có bằng chứng giá mâu thuẫn nên vẫn bị loại.

## Bổ sung dữ liệu còn thiếu

Nguồn và trạng thái từng giá trị nằm trong `data/catalog_gap_review.json`. Script: `scripts/apply_catalog_gaps.py`.

| Nhóm | Chỉ số | Trước | Sau |
| --- | --- | ---: | ---: |
| Tham quan | Xếp lịch được | 548/673 | 563/673 |
| Tham quan | Có giá | 651 | 661 |
| Tham quan | Có giá trẻ em hoặc giá chung dạng cấu trúc | 78 | 92 |
| Tham quan | Bằng chứng giá mâu thuẫn | 13 | 5 |
| Tham quan | Có experience_type | 669 | 673 |
| Ăn uống | Xếp lịch được | 264/299 | 272/299 |
| Ăn uống | Có giá | 281 | 298 |
| Ăn uống | Có dish_types | 265 | 276 |
| Khách sạn | Có giá | 73/75 | 74/75 |
| Khách sạn | Hồ sơ đủ cả 5 thông tin | 0/75 | 55/75 |
| Tất cả | Thiếu rating | 80 | 63 |
| Tọa độ | Chưa đối chiếu | 622 | 398 |

Tọa độ: 55 điểm được sửa (33 dòng `candidate-*`), 169 điểm khớp nguồn trong phạm vi 300 m.

Baseline 12 chuyến đi sau lần bổ sung: 11 lịch được chấp nhận, độ phủ bữa ăn 0,989, thấp hơn mức 12 và 1,0 ở trên.
Ca giảm là Sa Pa tiết kiệm, thiếu một bữa tối. Chạy riêng ca này thêm ba lần thì một lần đạt đủ bữa. Tăng thời gian
giải lên 90 giây vẫn thiếu bữa, vì hàm mục tiêu cho điểm lịch thiếu bữa (-1,18) cao hơn lịch đủ bữa (-1,59).
Input của ca này có sáu quán vừa được sửa tọa độ, rating hoặc giờ mở cửa. Chưa tách được thay đổi nào gây ra khác biệt.

### Vẫn còn thiếu

- Giá: 12 điểm tham quan, quán Brew and Breakfast và khách sạn La Pente. Lý do từng điểm nằm trong khóa `unresolved`.
- Sáu nơi còn mâu thuẫn giá: Vườn cò Thới Lai, Vườn hoa Mini Đà Lạt, Hòn Khô, Bảo tàng Sinh vật biển Phú Quốc,
  Nhà hàng Hải sản Bé Mặn, Thác Tà Lâm.
- 21 điểm miễn phí ước tính không có nguồn nào nêu đích danh, nên vẫn là `ESTIMATED_FREE`.
- Giá mới của các quán ở Đà Lạt đều là ước tính; phần lớn lấy theo quán cùng loại trong thành phố.
- Khách sạn: 19 nơi chưa có loại phòng và sức chứa. Sức chứa của 53 nơi suy ra từ số giường. Chỉ 8 nơi nêu tuổi trẻ
  em ở miễn phí; 50 nơi chỉ ghi có nhận trẻ em và có thể thu thêm phí.
- Giá White Star lấy từ kết quả tìm kiếm, trang gốc không tải được.
- Rating thiếu ở 63 nơi. Giờ mở cửa thiếu ở 34 điểm tham quan, 5 quán và 8 khách sạn, đều ở Đà Lạt.
- Ba quán chưa có `dish_types`: Đại Dương, Yến Hải, Bãi Sao. 22 quán cà phê và tráng miệng để trống bữa chính là đúng.
- Tọa độ: 398 điểm chưa đối chiếu được, trong đó 126 dòng `candidate-*`.
- Quán mới: Bún chả Toàn hiện mang tên Bún Chả 734 trên OSM. Phở Tùng và Bún mọc Biển Hà chưa có nguồn thứ hai về giờ mở cửa.
- Wanderlog ghi Cút Kít Đà Lạt và Nhà hàng Cổ Ngư tạm đóng cửa; trạng thái trong catalog chưa đổi.

## Chuyển sang đợt 3

1. Mô hình vé dùng chung: 65 điểm tham quan bị loại vì chung vé.
2. Thời gian đi tàu ra đảo: 6 đảo chưa xếp lịch được. Thêm bến tàu mà không tính thời gian tàu sẽ tạo lịch sai.
3. Vé trẻ em theo chiều cao: đã lưu, nhưng chuyến đi chưa hỏi chiều cao nên vẫn ước tính theo giá người lớn.
4. Vé theo quốc tịch, ngày trong tuần và ngày lễ đang gộp thành một khoảng giá.
5. 22 điểm cần chọn gói dịch vụ trước khi tính giá.
6. Solver có thể bỏ một bữa chính dù có lịch đủ bữa (ca Sa Pa tiết kiệm ở baseline).

## Khôi phục

Bản sao lưu: `logs/db-backups/20261228-before-phase2/local-full.dump` và, trước lần bổ sung,
`logs/db-backups/20261228-before-phase2b/local-full.dump` (dùng `pg_restore`).
Giá trị cũ của từng dòng: `logs/catalog-quality/*-applied-*.json`.
