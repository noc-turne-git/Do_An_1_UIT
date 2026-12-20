# Chính sách lập lịch và kiểm định thời gian

`ai/planning/scheduling_policy.py` sở hữu các default đã duyệt. Constraint Planner
chiếu TripRequest sang TimeConstraints; `handoff_adapter.py` giữ nguyên evidence
ứng viên, giá, giờ mở cửa và truyền các trường thời điểm/chính sách khách sạn.
Chỉ có một `CPSATPlanningEngine`, một model tại `solvers/cp_sat.py` và Validator
tính lại độc lập. Không dùng LLM để tối ưu hoặc sửa output sau khi solve.

## Hard constraints và ưu tiên mềm

- `TimeDay.availability` là khung khả dụng cứng, tách khỏi `activity_window`
  mong muốn. Mặc định 08:00–22:00 khi user không chỉ định. Giờ user, đến/rời
  chuyến và bữa có giờ bắt buộc được ưu tiên; không đặt giờ kết thúc tối thiểu.
- Khởi hành sớm/đến muộn tường minh có thể mở ngoại lệ ngoài default, nhưng
  không vượt ngày địa phương hoặc giờ đến/rời. Đến từ 06:00 không mặc nhiên
  cho phép tham quan trước 08:00. Ràng buộc xung đột dừng với lỗi có cấu trúc.
- `departure_time` là biến Solver cho đầu ngày có tọa độ. Chặng đầu và mọi
  chặng sau, kể cả quay về, dùng ma trận có hướng. Đầu mở giữ thời gian chưa
  biết, không biến thành bằng chứng di chuyển 0 phút.
  Khi lập lịch từ handoff, đặt phòng chỉ xác định điểm cuối ngày lưu trú và
  điểm đầu sáng hôm sau. Điểm đến trước nhận phòng và điểm đi sau trả phòng
  để mở nếu người dùng chưa chỉ định.
- Check-in đúng ngày, không trước giờ nhận và không sau `check_in_until` nếu
  có. Checkout đúng ngày, không sau hạn và không trước `check_out_from` nếu có.
  Source/basis từ catalog được giữ; default lập lịch không trở thành chính sách
  khách sạn đã xác minh. Nhận phòng có thể đứng giữa ngày. Visit/meal được phép
  trước/sau các dịch vụ phòng; ăn sáng được bao gồm vẫn phải trước checkout.
- Giờ mở cửa, thời lượng, ngân sách max, điểm bắt buộc/loại trừ và các yêu cầu
  có cấu trúc vẫn được kiểm tra. Không sửa giá/score/taxonomy do A/B/C cung cấp.

## Bữa ăn, pace và hoạt động tối

| Bữa | Khoảng cho phép mặc định | Khoảng mong muốn mềm |
|---|---|---|
| Sáng | 07:00–10:00 | 08:00–09:00 |
| Trưa | 11:30–14:00 | 12:00–13:00 |
| Tối | 18:00–21:00 | 18:30–20:00 |

`MealRequirement.earliest_start/latest_end` cho phép chỉ có giờ bắt đầu.
Khi đó ưu tiên mềm nhắm giờ bắt đầu đó, còn yêu cầu
hard đặt cận dưới cho giờ bắt đầu. Thời lượng phục vụ vẫn lấy từ địa điểm và
khung bữa ăn. Không bổ sung giờ kết thúc vào yêu cầu gốc.
Khi có đủ hai mốc, yêu cầu hard thay khung mặc định. Nhiều khung
hard cùng vai trò/ngày phải giao nhau; yêu cầu soft tạo khoảng mong muốn.
Không phân tích lại câu người dùng bằng code. Bữa hard vẫn bắt buộc theo scope;
không tự bắt buộc mọi bữa chỉ để lấp lịch. Giá/thời lượng bữa lấy từ input.

| Pace có cấu trúc | Target visit mềm | Max visit mong muốn mềm | Busy mong muốn | Nghỉ mềm |
|---|---|---|---|---|
| relaxed | 2 | 3 | 360 phút | 90 phút |
| balanced | 3 | 4 | 480 phút | 60 phút |
| active | 4 | 6 | 600 phút | 45 phút |

Các nhãn đã có `thư thả`, `cân bằng`, `khám phá nhiều` tra cùng profile tương ứng;
giá trị request được giữ nguyên, không thay nhãn hoặc diễn giải câu tự do.

Tham số tường minh theo ngày được ưu tiên. Visit không gồm bữa ăn và dịch vụ
phòng; các cận count hard cũ vẫn đếm theo contract hiện có. Target pace chỉ
phạt quá tải, không phạt thiếu để ép thêm điểm. Không nhận diện pace bằng văn
bản tự do hoặc đổi giá trị LLM; mã không được hỗ trợ cần làm rõ.

Giờ mở muộn, sở thích/taxonomy và `suitable_time_slots` có sẵn được đưa vào
quyết định chọn điểm/thời điểm. Không có quota hoạt động tối, thưởng về muộn
hoặc mục tiêu đủ 22:00. Visit không khớp sở thích có cấu trúc chịu phạt mềm;
điểm bắt buộc vẫn giữ nguyên tính bắt buộc. Không tự tạo địa điểm, suy lại loại
cafe/chợ từ tên hay tự thêm giờ mở cửa/độ phù hợp chưa có bằng chứng.

## Nghỉ, chờ và thời gian tự do

Solver có thể dành thời gian nghỉ sau nhận phòng, ăn sáng tại khách sạn hoặc
sau một lượt tham quan khi điểm đó còn mở cửa. Thời gian nghỉ nằm trước
chặng di chuyển kế tiếp. Mỗi khoảng nghỉ có tối thiểu 15 phút, hoặc toàn
bộ yêu cầu nếu yêu cầu nhỏ hơn 15; tổng không vượt phút nghỉ yêu cầu. Cận hard
được áp dụng khi có hoạt động, ngày hoàn toàn tự do không bị ép thêm hoạt động
để tạo nghỉ. Không tự tính cả khoảng chờ/ban đêm thành rest.

`ItineraryDay.time_blocks` tách `rest` và `free_time` khỏi Activity có place_id.
Extraction đọc biến rest của Solver, xuất phần chờ chưa dùng thành free time;
không dời giờ, đổi tuyến hoặc thêm venue. Đuôi ngày có thể là free time từ giờ
về điểm cuối, `end_time=null`, không đặt kết thúc giả lúc 22:00. Với chặng cuối
chưa biết không công bố giờ đã về để tạo block tự do giả.

Itinerary và Calendar chỉ hiển thị hoạt động. Các khoảng nghỉ và thời gian tự do
vẫn có trong dữ liệu lịch. Chat lưu bảng lịch đã kiểm định riêng với lời giới thiệu
của Composer trong cùng lượt.

## Objective và kiểm định

```text
U = alpha*S_places - beta*T_travel - gamma*C_total
    - delta*(P_soft + P_pace + P_time + P_fit)
    - 0.12*W_idle - 1*M_missing - 0.2*M_repeat
```

Hai thành phần bữa ăn cuối chỉ áp dụng khi `prefer_meals=true`.

- S tách 75% visit, 20% meal, 5% hotel với mẫu số cố định từ pool/slot input,
  tránh cộng bữa/khách sạn làm bão hòa toàn bộ điểm trải nghiệm.
- T là phút di chuyển trong phạm vi mô hình; C mặc định là midpoint chi phí
  trong phạm vi/ngân sách. Không tự đặt mục tiêu tiêu 90% ngân sách. Trường
  spending target tường minh vẫn được hỗ trợ bởi optimization hiện có.
- P_soft giữ các cận mềm, target CLI tường minh, thiếu nghỉ được phân bổ,
  overrun và thiếu bao phủ sở thích. P_pace kiểm quá target/max visit và tải busy
  gồm dịch vụ, hoạt động, bữa ăn và di chuyển. Ngày có ít nhất 3 lượt tham quan
  và khung giờ phủ 10:00–16:00 được ưu tiên có một lượt trước trưa.
  P_time áp dụng giờ ăn ưu tiên khi đủ thời lượng phục vụ. P_fit tính độ phù hợp,
  số lần lặp nhóm trong ngày và ưu tiên điểm phù hợp buổi tối nếu có bằng chứng.
- W_idle cộng số phút trống trong lịch với 4 lần phần vượt ngưỡng của khoảng
  trống dài nhất mỗi ngày, rồi chia cho tổng thời lượng khung giờ. Ngưỡng là
  60, 45 và 30 phút theo nhịp độ thư thả, cân bằng và khám phá nhiều.
  Validator cảnh báo khi có khoảng trống trên 90 phút.
- Hệ số hữu tỷ dùng LCM; không còn tie-break tổng giờ bắt đầu, không thưởng
  giờ bắt đầu sớm hoặc giờ kết thúc muộn. Một lần solve, không thêm heuristic.

Validator kiểm độc lập operational bounds, departure, từng cạnh OSRM, arrival,
opening/service/meal windows, entitlement, rest/free blocks và toàn bộ chi phí,
utility, metrics từng ngày. Kiểm thử âm cố ý làm hỏng output chỉ phục vụ test;
production không sửa output để vượt Validator.

## Regression

`scripts/benchmark_planning_quality.py` chỉ gọi Engine hiện có. `--prepare` đóng
băng fixture có nhãn kiểm thử và ma trận OSRM; `--phase before/after --repeats 5`
kiểm hash input trước mỗi lần, giữ seed 42, 4 workers và deadline 30 giây.
Không gọi lại OSRM/LLM/catalog giữa hai phía; không chọn bỏ lần chạy xấu.
Lưu input, model, objective, constraint/solver logs, nghiệm, output, Validator,
metrics và comparison trong `logs/planning engine/`. Ca NoSegment được giữ làm
lỗi routing riêng; không đổi tọa độ/ứng viên hoặc fallback Haversine.
