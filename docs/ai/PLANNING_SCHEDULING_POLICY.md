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
    - 0.18*W_idle - beta*D_road
    - 2*M_missing - 0.65*M_repeat - 0.65*M_dish_repeat - 0.50*M_dish_within
    - 0.25*M_related
```

Các thành phần bữa ăn chỉ áp dụng khi `prefer_meals=true`. Khi đó, với ô tô,
`D_road` bằng tổng ba khoản sau chia cho tổng số phút khả dụng.

- 16 lần số km đường bộ toàn chuyến.
- 60 lần số km vượt 15 km của từng ngày, gồm cả chặng đầu và cuối đã biết.
- 40 lần số km vượt 6 km của từng chặng giữa hai hoạt động.

Hai ngưỡng này là ưu tiên mềm. Thời gian và khoảng cách hiển thị vẫn lấy từ ma trận.

- S tách 75% visit, 20% meal, 5% hotel với mẫu số cố định từ pool/slot input,
  tránh cộng bữa/khách sạn làm bão hòa toàn bộ điểm trải nghiệm.
- T là phút di chuyển trong phạm vi mô hình; C mặc định là midpoint chi phí
  trong phạm vi/ngân sách. Không tự đặt mục tiêu tiêu 90% ngân sách. Trường
  spending target tường minh vẫn được hỗ trợ bởi optimization hiện có.
- P_soft giữ các cận mềm, target CLI tường minh, thiếu nghỉ được phân bổ,
  overrun và thiếu bao phủ sở thích. Với ngày phủ 10:00–16:00 và ưu tiên bữa ăn,
  P_pace tính cả thiếu và vượt số lượt theo nhịp độ khi không có mục tiêu riêng.
  Nếu số ứng viên ngoài nhóm ăn uống đủ cho tổng mục tiêu theo ngày, phần
  thiếu lượt chịu hệ số 3 để tránh bỏ điểm chỉ vì muốn đi gần.
  Các ngày ngắn chỉ phạt phần vượt. P_pace cũng kiểm mức tối đa và tải busy
  gồm dịch vụ, hoạt động, bữa ăn và di chuyển. Ngày có ít nhất 3 lượt tham quan
  và khung giờ phủ 10:00–16:00 được ưu tiên có một lượt trước trưa.
  P_time áp dụng giờ ăn ưu tiên khi đủ thời lượng phục vụ. P_fit tính độ phù hợp,
  số lần lặp nhóm trong ngày và ưu tiên điểm phù hợp buổi tối nếu có bằng chứng.
- W_idle tính 2 lần số phút trống sau khi trừ nghỉ, cộng 3 lần phần vượt
  ngưỡng của từng khoảng và thêm 6 lần phần vượt 60 phút, rồi chia cho tổng
  thời lượng khung giờ. Ngưỡng là 60, 30 và 20 phút theo nhịp độ thư thả,
  cân bằng và khám phá nhiều. Validator cảnh báo khi có khoảng trống trên 60 phút.
- Hệ số hữu tỷ dùng LCM; không còn tie-break tổng giờ bắt đầu, không thưởng
  giờ bắt đầu sớm hoặc giờ kết thúc muộn.

Với lịch ưu tiên bữa ăn có ít nhất 2 ngày, 60 nút ứng viên, 4 worker và
15 giây tìm kiếm, Solver dùng 50% thời gian để giải toàn chuyến ô tô và
75% với phương tiện khác. Khi có nghiệm khả thi chưa chứng minh tối ưu,
Solver thử cải thiện lịch trong thời gian còn lại. Chỉ nhận nghiệm có điểm
toàn chuyến cao hơn và thỏa mọi ràng buộc cứng ban đầu.

Với ô tô, Solver dùng một nửa thời gian còn lại để thử đổi điểm giữa các ngày
trên bản sao mô hình. Lần thử này giới hạn 15 km/ngày, 6 km/chặng nội bộ,
75 phút trống mỗi khoảng và một điểm mua sắm mỗi ngày. Mục tiêu là đủ lượt
tham quan ngày dài, đủ bữa, khác quán toàn chuyến và khác nhóm món mỗi ngày.
Khi số món chuyên biệt khác nhau cộng số quán chưa có món đại diện đủ số bữa,
lần thử cũng tránh trùng món chuyên biệt toàn chuyến. Nếu không tìm được lịch
tốt hơn trong phạm vi này, Solver giữ nghiệm trước đó.

Thời gian còn lại dành cho từng ngày, ưu tiên ngày trống lâu nhất. Mỗi lần
thử giữ lịch các ngày khác. Khi khoảng trống vượt 60 phút, các bữa đã chọn ở quán riêng và không trùng
món trong ngày được giữ quán nhưng có thể đổi giờ. Kết quả tối ưu của một
ngày không chứng minh tối ưu toàn chuyến.

Validator kiểm độc lập operational bounds, departure, từng cạnh OSRM, arrival,
opening/service/meal windows, entitlement, rest/free blocks và toàn bộ chi phí,
utility, metrics từng ngày. Kiểm thử âm cố ý làm hỏng output chỉ phục vụ test;
production không sửa output để vượt Validator.

## Regression

### Đa dạng trải nghiệm và món ăn

Loại trải nghiệm lấy từ `experience_type`. Mua sắm luôn là một nhóm chung. Điểm chưa có
`experience_type` dùng taxonomy với công thức cũ ở đoạn dưới.

Với loại có `experience_type`, `repeat_rules` đặt mức ưu tiên theo nguồn cung: số ngày tối đa là
`max(ceil(D/3), tỷ lệ của loại trong pool × D)`, số lượt trong ngày là 1 và tăng khi pool có ít loại hơn
số lượt mục tiêu. Phần k lượt vượt mức trong ngày bị phạt `300*k + 75*k*(k-1)`. Loại trùng sở thích
chỉ bị phạt `150*k`. Phạt toàn chuyến giữ công thức bên dưới. Điểm bắt buộc vẫn được xếp.
Engine, tìm kiếm tuyến và Validator dùng chung `repeat_rules`.

Solver phạt lặp taxonomy trong ngày với hệ số 540 cho nhóm mua sắm và 300
cho các nhóm khác. Trong toàn chuyến đi D ngày,
mỗi loại trải nghiệm được ưu tiên xuất hiện tối đa `ceil(D/3)` ngày. Phần vượt
mức k có phạt `(240*k + 60*k*(k-1)) / visit_den`, nhân trọng số `delta`.
Với loại trùng trực tiếp với sở thích có cấu trúc, chỉ phạt `60*k / visit_den`.
Điểm ngoài sở thích bị trừ 80, nhóm văn hóa 55, nhóm ngoài trời liên quan 45
và mua sắm ngoài sở thích 220,
trước bước chia cho visit_den và nhân delta.
Đây là ưu tiên mềm, yêu cầu bắt buộc vẫn được thực thi khi phải lặp.

Quán chuyên một loại món được gắn nhãn từ `PlanningPlace.dish_types`.
Với D ngày, món đó được ưu tiên xuất hiện tối đa `ceil(D/2)` bữa. Mỗi bữa vượt
mức bị trừ `0.65 / (3*D)`. Các món gần nhau như bún cá và bánh canh thuộc
cùng nhóm món nước. Mỗi bữa trong nhóm vượt `ceil(D/3)` bữa toàn chuyến
bị trừ thêm `0.25 / (3*D)`. Cộng với phạt lặp quán 0.65, mức phạt biên
tối đa 1.55 vẫn nhỏ hơn mức phạt bỏ bữa 2.0 trước khi chuẩn hóa.
Không suy đoán món đã gọi ở quán nhiều món hoặc khi dữ liệu món chưa biết.
Validator tính lại độc lập các thành phần này.

Ví dụ 2 ngày ưu tiên tối đa 1 ngày cho một loại trải nghiệm và 1 bữa cho một
món chuyên biệt. Với 4 ngày, hai mức này đều là 2. Độ dài chuyến đi được lấy
từ số ngày trong TimeConstraints, không đọc lại câu người dùng.

Riêng cùng một ngày, lặp món vẫn bị phạt dù toàn chuyến chưa vượt hạn mức.
Với mỗi món, lấy phần lớn hơn giữa số bữa vượt hạn mức toàn chuyến và tổng
số bữa lặp trong ngày. Hai khoản không cộng chồng, giữ mức phạt biên 0.65.
Mỗi lần lặp còn lại trong hạn mức có trọng số 0.50 để ưu tiên món mới khi có lựa chọn.

`scripts/benchmark_planning_quality.py` chỉ gọi Engine hiện có. `--prepare` đóng
băng fixture có nhãn kiểm thử và ma trận OSRM; `--phase before/after --repeats 5`
kiểm hash input trước mỗi lần, giữ seed 42, 4 workers và deadline 30 giây.
Không gọi lại OSRM/LLM/catalog giữa hai phía; không chọn bỏ lần chạy xấu.
Lưu input, model, objective, constraint/solver logs, nghiệm, output, Validator,
metrics và comparison trong `logs/planning engine/`. Ca NoSegment được giữ làm
lỗi routing riêng; không đổi tọa độ/ứng viên hoặc fallback Haversine.

## Lặp quán, kiểm tra chất lượng và lập lịch lại

Mỗi quán chỉ phục vụ một bữa trong cả chuyến. `meal_requirements.trip_meal_limit` là quy tắc
chung của CP-SAT, route search và Validator. Giới hạn được nới khi người dùng đồng ý
(`TripRequest.allow_restaurant_repeats`), yêu cầu quay lại, nêu tên quán cho nhiều bữa, hoặc khi lịch
đã chấp nhận trước đó có lặp. Điểm tham quan không lặp nếu không có yêu cầu quay lại.
Lặp món và loại trải nghiệm vẫn là điều kiện mềm.

Validator ghi nguyên nhân vào trường `expected` của cảnh báo:

| Rule | Nguyên nhân | Nơi xử lý |
|---|---|---|
| `meal_coverage` | `no_eligible_provider`, `repeat_not_allowed` | Agent B tìm quán khác, sau đó hỏi người dùng |
| `meal_coverage` | `combination_not_found` | Engine chạy lại với seed khác |
| `empty_day`, `day_balance` | `no_eligible_candidate` / `unused_candidates` | Agent B / Engine |
| `visit_shortage` | `no_eligible_candidate` / `unused_candidates` | Agent B / chỉ ghi nhận |
| `budget_target` | `candidates` | Agent B, nếu còn lượt tìm bù |
| `budget_target` | `price_range`, `constraints`, `search_limit` | Chỉ ghi nhận |

Lịch đã đạt chỉ được chạy lại khi còn đủ thời gian cho một lượt Engine. Lịch mới thay lịch cũ khi
có nhiều bữa hơn, hoặc cùng số bữa và giá trị cao hơn theo thước đo của Engine (`quality.itinerary_rank`).
Khi sửa lịch đã chấp nhận, hệ thống không chạy lại để cải thiện chất lượng.
