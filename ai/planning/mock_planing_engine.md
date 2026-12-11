# Planning Engine Mock Dataset

## 1. Tổng quan bộ dữ liệu

30 địa điểm giả lập tại Đà Nẵng: 16 tham quan, 8 quán ăn, 2 cà phê,
4 Hotel Mock. Mọi tọa độ, giá, score và giờ đều là dữ liệu kiểm thử,
không dùng để đưa ra quyết định du lịch thực tế. File này là nguồn duy nhất
CLI đọc; các JSON trong logs chỉ là snapshot từng lần chạy.

## 2. Nguồn gốc các thuộc tính

| Nhóm | Nguồn contract | Các trường được giữ |
|---|---|---|
| B | PlaceCandidate | place_id, name, category, types, location.latitude/longitude, opening_hours, visit_duration.typical_minutes, suitability.score_places, cluster_id |
| C | CostedPlaceCandidate | price_status, price_confidence_score, estimated_total_cost.min/max/currency, score_budget |
| Hotel Mock | PlanningHotel | vị trí, score, nightly_cost, currency, giờ check-in/out và chính sách bữa sáng |

Không nhân bản ID/tên giữa B và C. Bỏ ảnh, URL, rating, provenance trình bày,
recommendation và suitable_time_slots vì objective chưa dùng chúng. score_budget
là giá trị mock nhập tay, chỉ để quan sát; theo thiết kế mục 7.3, nó không đi
vào PlanningPlace/objective. Không có công thức Agent C mới.

## 3. Quy ước dữ liệu

Múi giờ: Asia/Ho_Chi_Minh. weekday ISO 1=thứ Hai, 7=Chủ nhật.
Ô nhiều giá trị dùng dấu phẩy, không có dấu phẩy trong tên địa điểm.
Các bảng được nhận diện bằng tên cột; không đổi tên cột khi chỉnh sửa dữ liệu.
Chi phí là VND cho **một nhóm kiểm thử cố định**, mỗi lần sử dụng hoạt động;
không nhân số người. Giá phòng cho một phòng/đêm. Không hỗ trợ đổi tiền.
Giờ mở cửa và taxonomy được giả định đủ để xác định bữa ăn; chưa xác minh menu.
Khách sạn nghỉ từ cuối ngày 1, liên tiếp N đêm, checkout ngày N+1.
Check-in và check-out dành mỗi lần 15 phút do Engine cấu hình.

## 4. Địa điểm tham quan A–P

| place_id | name | category | types | latitude | longitude | typical_minutes | score_places | cluster_id |
|---|---|---|---|---:|---:|---:|---:|---:|
| A | Bãi biển Mỹ Khê | beach | beach,tourist_attraction | 16.0544 | 108.2470 | 60 | 88 | 1 |
| B | Công viên Biển Đông | nature_scenery | nature_scenery,park | 16.0678 | 108.2455 | 45 | 74 | 1 |
| C | Bảo tàng Điêu khắc Chăm | museum | museum,culture_history | 16.0600 | 108.2230 | 90 | 92 | 2 |
| D | Cầu Rồng | photo_spot | photo_spot,tourist_attraction | 16.0611 | 108.2274 | 30 | 80 | 2 |
| E | Chợ Hàn | shopping_market | shopping_market,market | 16.0670 | 108.2240 | 60 | 78 | 2 |
| F | Nhà thờ Con Gà | culture_history | culture_history,church | 16.0660 | 108.2220 | 30 | 67 | 2 |
| G | Chợ Cồn | shopping_market | shopping_market,market | 16.0674 | 108.2130 | 60 | 75 | 2 |
| H | Công viên APEC | photo_spot | photo_spot,park | 16.0580 | 108.2235 | 30 | 60 | 2 |
| I | Bảo tàng Đà Nẵng | museum | museum,culture_history | 16.0780 | 108.2210 | 90 | 85 | 2 |
| J | Chùa Linh Ứng | temple_religious | temple_religious,tourist_attraction | 16.1000 | 108.2770 | 90 | 94 | 3 |
| K | Đỉnh Bàn Cờ | nature_scenery | nature_scenery,tourist_attraction | 16.1200 | 108.2750 | 120 | 96 | 3 |
| L | Bãi Bụt | beach | beach,tourist_attraction | 16.0950 | 108.2730 | 60 | 82 | 3 |
| M | Ngũ Hành Sơn | culture_history | culture_history,tourist_attraction | 16.0040 | 108.2630 | 120 | 93 | 4 |
| N | Bãi biển Non Nước | beach | beach,tourist_attraction | 16.0030 | 108.2710 | 60 | 77 | 4 |
| O | Phố cổ Hội An | culture_history | culture_history,tourist_attraction | 15.8800 | 108.3300 | 240 | 98 | 5 |
| P | Bà Nà Hills | theme_park_entertainment | theme_park_entertainment,tourist_attraction | 15.9960 | 107.9960 | 360 | 100 | 6 |

## 5. Quán ăn Q–X

| place_id | name | category | types | latitude | longitude | typical_minutes | score_places | cluster_id |
|---|---|---|---|---:|---:|---:|---:|---:|
| Q | Quán Mì Quảng | local_food | local_food,restaurant | 16.0630 | 108.2210 | 30 | 84 | 2 |
| R | Quán Bún Bò | local_food | local_food,restaurant | 16.0610 | 108.2440 | 30 | 82 | 1 |
| S | Quán Cơm Gà | restaurant | restaurant,food | 16.0640 | 108.2220 | 45 | 86 | 2 |
| T | Quán Cơm Gia Đình | restaurant | restaurant,food | 16.0900 | 108.2650 | 45 | 80 | 3 |
| U | Quán Bánh Mì | street_food | street_food,food | 16.0070 | 108.2590 | 30 | 72 | 4 |
| V | Nhà hàng Đặc Sản | local_food | local_food,restaurant | 15.8820 | 108.3280 | 60 | 89 | 5 |
| W | Nhà hàng Buffet | restaurant | restaurant,food | 15.9980 | 108.0000 | 60 | 90 | 6 |
| X | Nhà hàng Hải Sản | seafood_dining | seafood_dining,restaurant | 16.0530 | 108.2460 | 60 | 95 | 1 |

### Chi phí Agent C projection cho A–Z

| place_id | price_status | price_confidence_score | min | max | currency | score_budget |
|---|---|---:|---:|---:|---|---:|
| A | VERIFIED_FREE | 1 | 0 | 0 | VND | 98 |
| B | VERIFIED_FREE | 1 | 0 | 0 | VND | 96 |
| C | ESTIMATED | 0.9 | 60000 | 80000 | VND | 88 |
| D | VERIFIED_FREE | 1 | 0 | 0 | VND | 98 |
| E | ESTIMATED | 0.7 | 20000 | 60000 | VND | 82 |
| F | VERIFIED_FREE | 1 | 0 | 0 | VND | 95 |
| G | ESTIMATED | 0.7 | 20000 | 50000 | VND | 85 |
| H | VERIFIED_FREE | 1 | 0 | 0 | VND | 99 |
| I | ESTIMATED | 0.8 | 30000 | 50000 | VND | 90 |
| J | VERIFIED_FREE | 1 | 0 | 0 | VND | 96 |
| K | ESTIMATED | 0.7 | 20000 | 40000 | VND | 82 |
| L | ESTIMATED | 0.7 | 10000 | 30000 | VND | 89 |
| M | ESTIMATED | 0.9 | 40000 | 60000 | VND | 90 |
| N | VERIFIED_FREE | 1 | 0 | 0 | VND | 98 |
| O | ESTIMATED | 0.9 | 120000 | 180000 | VND | 76 |
| P | ESTIMATED | 0.9 | 900000 | 1100000 | VND | 35 |
| Q | ESTIMATED | 0.8 | 30000 | 50000 | VND | 92 |
| R | ESTIMATED | 0.8 | 35000 | 55000 | VND | 91 |
| S | ESTIMATED | 0.8 | 50000 | 70000 | VND | 88 |
| T | ESTIMATED | 0.8 | 60000 | 100000 | VND | 84 |
| U | ESTIMATED | 0.8 | 20000 | 30000 | VND | 96 |
| V | ESTIMATED | 0.8 | 100000 | 160000 | VND | 72 |
| W | ESTIMATED | 0.8 | 250000 | 350000 | VND | 50 |
| X | ESTIMATED | 0.8 | 200000 | 400000 | VND | 45 |
| Y | ESTIMATED | 0.8 | 40000 | 70000 | VND | 86 |
| Z | ESTIMATED | 0.8 | 25000 | 45000 | VND | 93 |

## 6. Quán cà phê Y–Z

| place_id | name | category | types | latitude | longitude | typical_minutes | score_places | cluster_id |
|---|---|---|---|---:|---:|---:|---:|---:|
| Y | Cafe Ven Biển | scenic_cafe | scenic_cafe,cafe | 16.0560 | 108.2450 | 60 | 88 | 1 |
| Z | Cafe Trung Tâm | cafe | cafe | 16.0650 | 108.2200 | 45 | 79 | 2 |

## 7. Khách sạn H1–H4

Hotel Mock riêng, không phải output Agent B/C. Giá là một phòng/đêm, không có thuế/phụ phí khác.

| place_id | name | latitude | longitude | score | nightly_cost | currency |
|---|---|---:|---:|---:|---:|---|
| H1 | Hotel Central | 16.0640 | 108.2230 | 85 | 450000 | VND |
| H2 | Hotel Ocean | 16.0600 | 108.2450 | 95 | 650000 | VND |
| H3 | Hotel Son Tra | 16.0920 | 108.2650 | 80 | 350000 | VND |
| H4 | Hotel South | 16.0080 | 108.2600 | 90 | 550000 | VND |

| place_id | check_in | check_out | breakfast_included | breakfast_start | breakfast_end | breakfast_duration_minutes |
|---|---|---|---|---|---|---:|
| H1 | 14:00 | 12:00 | false | 06:30 | 09:00 | 30 |
| H2 | 14:00 | 12:00 | true | 06:30 | 09:00 | 30 |
| H3 | 14:00 | 12:00 | false | 06:30 | 09:00 | 30 |
| H4 | 14:00 | 12:00 | true | 06:30 | 09:00 | 30 |

## 8. Lịch mở cửa chi tiết

Các hàng cùng place_id được hợp lại; hai hàng cùng weekday là hai khung mở cửa.
Thiếu weekday nghĩa là đóng cửa ngày đó. Special hours ghi đè toàn bộ ngày.

| place_id | weekdays | open | close |
|---|---|---|---|
| A | 1,2,3,4,5,6,7 | 06:00 | 21:00 |
| B | 1,2,3,4,5,6,7 | 06:00 | 21:00 |
| C | 1,2,3,4,5,6,7 | 08:00 | 17:00 |
| D | 1,2,3,4,5,6,7 | 17:00 | 22:30 |
| E | 1,2,3,4,5,6,7 | 06:00 | 12:00 |
| F | 1,2,3,4,5,6,7 | 14:00 | 17:00 |
| G | 1,2,3,4,5,6,7 | 08:00 | 11:30 |
| G | 1,2,3,4,5,6,7 | 15:00 | 19:00 |
| H | 1,2,3,4,5,6,7 | 06:00 | 22:00 |
| I | 2,3,4,5,6,7 | 08:00 | 11:00 |
| I | 2,3,4,5,6,7 | 14:00 | 17:00 |
| J | 1,2,3,4,5,6,7 | 06:00 | 18:00 |
| K | 1,2,3,4,5,6,7 | 06:00 | 16:00 |
| L | 1,2,3,4,5,6,7 | 08:00 | 17:00 |
| M | 1,2,3,4,5,6,7 | 07:00 | 17:30 |
| N | 1,2,3,4,5,6,7 | 06:00 | 20:00 |
| O | 1,2,3,4,5,6,7 | 09:00 | 22:00 |
| P | 1,2,3,4,5,6,7 | 08:00 | 18:00 |
| Q | 1,2,3,4,5,6,7 | 06:00 | 10:00 |
| R | 1,2,3,4,5,6,7 | 06:00 | 11:00 |
| S | 1,2,3,4,5,6,7 | 10:00 | 21:00 |
| T | 1,2,3,4,5,6,7 | 10:00 | 21:00 |
| U | 1,2,3,4,5,6,7 | 06:00 | 20:00 |
| V | 1,2,3,4,5,6,7 | 10:00 | 22:00 |
| W | 1,2,3,4,5,6,7 | 11:00 | 14:00 |
| X | 1,2,3,4,5,6,7 | 11:00 | 22:00 |
| Y | 1,2,3,4,5,6,7 | 07:00 | 22:00 |
| Z | 1,2,3,4,5,6,7 | 07:00 | 21:00 |

| place_id | date | open | close | is_closed | note |
|---|---|---|---|---|---|
| C | 2026-12-25 | null | null | true | Mock holiday closure |
| F | 2026-12-25 | 15:00 | 17:00 | false | Mock shortened opening |

## 9. Cấu hình dữ liệu di chuyển

Một block JSON cấu hình; dữ liệu địa điểm vẫn nằm trong các bảng phía trên.

```json
{
  "timezone": "Asia/Ho_Chi_Minh",
  "mode": "motorbike",
  "speed_kmh": 25,
  "road_factor": 1.3,
  "cost_per_km": 2000,
  "overrides": {
    "A->B": {"minutes": 5, "meters": 1800},
    "B->A": {"minutes": 5, "meters": 1800},
    "A->C": {"minutes": 20, "meters": 6500},
    "C->A": {"minutes": 20, "meters": 6500},
    "B->C": {"minutes": 18, "meters": 6000},
    "C->B": {"minutes": 18, "meters": 6000}
  }
}
```

Khoảng cách = ceil(Haversine mét × road_factor); thời gian =
max(1, ceil(khoảng cách × 60 / (speed_kmh × 1000))). Override có hướng được
ưu tiên; không tự mirror. Chi phí mỗi cạnh = ceil(mét × cost_per_km / 1000)
VND, giả lập cho cả nhóm, không phải giá Agent C. Cạnh cùng vị trí bằng 0.
Cạnh virtual là cạnh toán học bằng 0; di chuyển thực tế đầu/cuối chưa biết.
Ma trận chỉ xây từ các ID đã chọn và node virtual, không từ kho đầy đủ.

## 10. Các tình huống đặc biệt phục vụ kiểm thử

A B C: 6 hoán vị, tổng di chuyển nhỏ nhất 23 phút (A B C hoặc C B A).
E/G buổi sáng đối lập F buổi chiều; G/I có hai ca; I đóng thứ Hai.
P score cao nhưng 6 giờ và giá cao; O 4 giờ và xa; H score thấp nhưng thuận tiện.
Q/R phục vụ sáng, S/T phục vụ trưa/tối. Quán có thể lặp theo bữa/ngày.
Hotel Ocean/South có sáng miễn phí từ ngày sau check-in; ngày đến chưa được hưởng.
Sửa ô cost, duration hoặc opening rồi chạy lại để kiểm chứng CLI đọc đúng file.
