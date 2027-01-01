# Tối ưu ngân sách lập lịch Travelio

## Luồng dữ liệu

Trước thay đổi, Agent C phân bổ dựa trên trọng số nhóm và ưu tiên, rồi đánh giá từng dịch vụ theo giá tham chiếu. Handoff mặc định của profile thông thường dùng điểm địa điểm. Adapter đưa vào Engine điểm này và các giá đã chuẩn hóa. Engine tìm coverage bữa và utility trước, sau đó dùng thời gian còn lại để tối ưu chênh lệch ngân sách trong mô hình khóa khách sạn và số điểm tham quan từng ngày.

Sau thay đổi, Agent C dùng số lượng theo vai trò từ nhu cầu chuyến đi và giá có thể so sánh của pool để điều chỉnh trọng số nhóm. Agent C xuất khoảng mục tiêu toàn chuyến tính theo nhóm, tham chiếu mềm theo danh mục tính theo người, và khoảng theo vai trò với đơn vị giá và số lượng dưới, trong, trên khoảng hoặc thiếu giá. Bằng chứng giá giữ ở các trường hiện có. Handoff lưu guidance cùng BudgetEvaluation. Adapter chiếu guidance sang PlanningInput và dùng điểm chất lượng độc lập với budget score theo cấu hình Chat mặc định. Caller cấu hình trọng số riêng vẫn dùng contract điểm hiện có.

```mermaid
flowchart TD
    R[TripRequest và cửa sổ theo ngày] --> C[Agent C]
    B[Agent B và candidate pool] --> C
    C --> G[Profile, khoảng mục tiêu, tham chiếu và thống kê cung]
    C --> H[Planning Handoff]
    G --> H
    H --> A[Adapter cùng Routing Matrix]
    A --> M[CP-SAT ưu tiên coverage bữa]
    M --> Q[CP-SAT tìm toàn chuyến với utility và chênh lệch ngân sách]
    Q --> E[Pha cải thiện chính xác trong thời gian còn lại]
    E --> V[Validator độc lập]
    Q --> V
    V -->|Thiếu điều kiện đã xác định, còn quota| B
```

## Agent C và điểm ngân sách

Gọi `B` là ngân sách toàn chuyến sau chuẩn hóa theo số người và số ngày. Profile thông thường đặt khoảng mềm `[ceil(0,9 × B), B]`. Profile tiết kiệm dùng khoảng tham chiếu `[0, B]` và Solver ưu tiên chi ít qua utility. Nếu người dùng chưa cung cấp số tiền, khoảng mục tiêu để trống.

Trước thay đổi, trọng số nhóm bằng cấu hình nền nhân hệ số ưu tiên. Nay, khi mọi nhóm có nhu cầu đều có giá so sánh được cho mỗi vai trò, nhân thêm `Σ số_lượt_vai_trò × median(midpoint_vai_trò)`. Trung vị này chỉ tính các midpoint lớn hơn 0. Nếu cả nhóm miễn phí thì giá trị là 0. Trường hợp thiếu giá hoặc tổng trọng số theo giá bằng 0 dùng lại trọng số nền và ưu tiên. Phân bổ trong nhóm dựa trên số lượt và trọng số vai trò đã kiểm tra. Khoảng theo vai trò lấy đầu dưới bằng midpoint trung vị dưới được chặn tại tham chiếu, đầu trên bằng giá tham chiếu. Thống kê cung dựa trên tập ứng viên có thể dùng theo dữ kiện Agent C và đếm từng vai trò. Một quán có thể xuất hiện ở nhiều vai trò và một thống kê đủ số lượng chưa chứng minh có thể xếp toàn bộ lịch.

Với khoảng giá chuẩn hóa `[L,H]`, tham chiếu `R` và độ tin cậy `c`, trước thay đổi mọi profile dùng cùng công thức:

```text
raw = 100                               nếu R ≥ H
raw = 60 + 40 × (R−L)/(H−L)              nếu L ≤ R < H
raw = 60 × R/L                          nếu R < L
fit = max(0, raw − 10 × (1−c))
```

Profile thông thường giữ plateau của `fit`, nên giá thấp hoặc miễn phí vẫn đạt cùng mức phù hợp khi độ tin cậy như nhau. Điểm của profile tiết kiệm bằng `max(0, fit − 20 × min(1, (L+H)/(2R)))` khi `R>0`. Mức trừ bổ sung bằng 0 khi `R=0`. Thiếu giá so sánh được hoặc thiếu tham chiếu thì điểm để trống. Điểm địa điểm và điểm ngân sách lưu riêng. Các khoảng theo danh mục và vai trò chỉ định hướng và thống kê.

Agent C đọc nhu cầu, thời lượng và trọng số đã có sau kiểm tra của luồng hiện hành. Các phép tính trên tạo dữ liệu nghiệp vụ dẫn xuất. Giá nguồn, đơn vị, trạng thái, tiền phòng và giới hạn giá theo dịch vụ tiếp tục đi qua các hợp đồng hiện có.

## Objective và deadline của Engine

Gọi `U` là utility hiện có tính từ điểm địa điểm, thời gian di chuyển, pace, sở thích, thời gian rảnh, bữa ăn và các thành phần khác theo profile. Validator tái tính `U` độc lập từ tuyến và bằng chứng giá. Profile thông thường và profile thiếu mục tiêu bỏ thành phần chi phí trong `U`. Profile tiết kiệm giữ `−γ × C_total`. Caller legacy với mục tiêu điểm `target_budget_percent` giữ sai lệch tuyệt đối theo mục tiêu đó.

- Cận trên hạch toán được kiểm theo trần đã xác nhận. Giới hạn cứng giữ quy tắc làm tròn và phần vượt trần đã được người dùng cho phép nếu có.
- `E` dùng midpoint giá nhóm của mỗi hoạt động và midpoint room rate nguồn cho khách sạn nếu có. Midpoint hạch toán là trung bình hai cận xuất ra trên lịch. Hai giá trị có thể khác nhau khi cận cao room rate được dùng làm tiền phòng hạch toán.
- `gap = max(0, ceil(0,9 × B) − E) / B`. Hệ số của gap bằng 0 về tác động biên từ đầu band trở lên.
- Tìm bữa trước với `(số_slot + 1) × số_bữa − số_lượt_lặp_quán`. Với pool lớn, bản sao giới hạn chỉ dùng tìm seed. Seed giữ các ứng viên điểm cao và có thể giữ thêm các lựa chọn theo sở thích, bữa và phân khúc từ guidance.
- Pha chính profile thông thường tối đa hóa `U − 0,25 × gap_rounded − 0,45 × tỷ_lệ_sở_thích_mềm_chưa_đáp_ứng − 0,60 × tỷ_lệ_thời_gian_di_chuyển`. Gap được làm tròn lên với bước xấp xỉ 1‰ ngân sách. Hệ số nguyên được làm tròn trên thang utility. Nếu seed đã xếp đủ bữa và đạt mức lặp tối ưu, pha này giữ sàn coverage sở thích mềm của seed.
- Mọi pha và mọi vòng tìm đường xếp hạng lịch bằng một thước đo: đủ bữa và ít lặp quán trước, sau đó tới giá trị của mục tiêu trên (`objectives.search_value`). Mỗi 1% ngân sách còn thiếu dưới mức 90% có giá 0,0025 utility. Lịch chi nhiều hơn chỉ được chọn khi phần chất lượng giảm nhỏ hơn mức giá đó. Trên 90%, chi thêm không được cộng điểm.
- Route search thử ngắn tối đa 6 khách sạn, giữ 2, rồi tập trung vào 1. Khi một bước làm chi phí cận trên vượt trần, bước đó hạ giá các dịch vụ khác cho tới khi vừa trần, hoặc bị bỏ.
- Trong route search, một bữa thiếu luôn nặng hơn mọi lần lặp quán, cùng thứ tự với pha tìm bữa của CP-SAT.
- Ca từ 100 node dùng nghiệm route search đã được CP-SAT xếp giờ. Ca từ 50 đến 99 node dành 40% thời gian cho route search, rồi CP-SAT tìm tiếp từ nghiệm đó trên mô hình đầy đủ. Không có nghiệm route search thì các pha CP-SAT chạy như cũ. Trong nhánh này, profile tiết kiệm vẫn giữ các biên chất lượng của lịch đối chiếu.
- Khách sạn đắt hơn một khách sạn có cùng điểm, dịch vụ và tuyến bị loại ở cả CP-SAT và route search.
- Khi ngân sách còn đủ mua vé sau khi trừ khách sạn rẻ nhất và giá trung vị của các bữa, lịch từ 2 ngày được ưu tiên ghé ít nhất một điểm vui chơi lớn: điểm có vé, từ 180 phút, thuộc `theme_park`, `water_park`, `hot_spring`, `cable_car` hoặc `wildlife` (`scheduling_policy.major_attractions`). Thiếu điểm này bị trừ `MAJOR_ATTRACTION_WEIGHT` trong `U`, và Validator tái tính cùng số hạng `P_major`. Đây là ưu tiên mềm, không áp dụng cho profile tiết kiệm.
- Khi sửa lịch với thiết lập mới cho cả ngày (`baseline.adaptable_days`), Engine dùng cùng mức giá cho ngân sách còn thiếu như lịch mới. Engine lấy khách sạn cũ làm gợi ý và thử trước một nghiệm có điểm vui chơi lớn, giữ đủ bữa, chỉ đổi sang quán rẻ hơn. Sửa từng điểm lẻ không kích hoạt phần này.
- Khi khách tăng ngân sách của một lịch đã có, `baseline.spending_target_vnd` đặt mức chi kỳ vọng mới bằng chi phí kỳ vọng cũ nhân tỷ lệ tăng, tối đa 90% ngân sách mới. Engine tìm trước mức chi mà các ứng viên thật sự cho phép, tối đa bằng mục tiêu, rồi đặt sàn cứng bằng 90% mức đó (`spending_floor`) và không thấp hơn chi phí các điểm đã có. Trong phần còn lại, lịch được chọn theo chất lượng như bình thường. Nếu không tìm được mức chi nào, engine quay về cách sửa lịch thông thường. Trần ngân sách và các phần khách yêu cầu giữ vẫn là ràng buộc cứng. Mục tiêu không đặt khi số người, số ngày hoặc loại chi phí thay đổi, và không có tác dụng với profile tiết kiệm.
- Khi còn thời gian, pha cải thiện giảm gap chính xác rồi giảm độ lệch chi linh hoạt theo cơ hội giữa các ngày, với cùng cách xây dựng biên từ incumbent. Với các khách sạn có cùng điểm, dịch vụ và ma trận tuyến tương đương, hóa đơn thấp hơn có thể loại lựa chọn đắt hơn khi ràng buộc định danh và giá cho phép.
- Các pha dùng cùng Routing Matrix, cùng deadline và hint từ nghiệm khả thi trước đó. Ca dày dùng thời gian còn lại cho pha chính. Pha cải thiện chạy nếu pha chính trả về sớm. Với ca nhỏ, tối đa 16% thời gian còn lại được dành cho bước cải thiện. Khi pha sau hết hạn, Engine giữ nghiệm khả thi đã có.

Trần cứng tính theo cận trên của giá, còn mục tiêu 90% tính theo trung điểm. Khi khoảng giá rộng, lịch có thể chạm trần ở cận trên trong khi chi phí kỳ vọng còn dưới 90%. Engine tính cận trên của chi phí kỳ vọng khi đủ bữa và không lặp quán. Khi người dùng đã cho phép ăn lại quán và không thể đủ bữa với các quán khác nhau, cận này cho phép lặp quán giữa các ngày (`repeat_ceiling_below_target`). Nếu cận vẫn dưới mục tiêu khi bỏ trần ngân sách, nguyên nhân là thiếu ứng viên (`candidate_ceiling_below_target`). `budget_optimization.upper_percent` ghi tỷ lệ theo cận trên.

Cân bằng linh hoạt dùng cùng trọng số cơ hội và loại giá phòng, khoản đã bind bắt buộc và chi phí di chuyển legacy khỏi phép cân. Thống kê pha ghi trạng thái, thời gian và nguyên nhân chưa đạt band. Engine so sánh cận chi phí lạc quan theo pool và cận theo giới hạn số hoạt động. Hai cận xét cửa sổ ngày hiện hành. Nghiệm tối ưu của pha có guardrail chỉ xác nhận kết quả trong các biên của incumbent. Nếu tìm kiếm dừng trước khi có kết luận, mã chẩn đoán ghi tìm kiếm chưa hoàn tất.

Validator tiếp tục xác định khả thi từ các điều kiện độc lập về giá, bữa ăn, trùng lặp, thời gian và tuyến. Chẩn đoán dưới band chỉ phục vụ telemetry và artifact. Replan tiếp tục dùng các thiếu hụt cụ thể của Validator hoặc Solver và quota có sẵn.

## Trọng số điểm ứng viên

Điểm gộp mặc định dùng 1 cho Agent B và 0 cho độ phù hợp ngân sách. Giá không còn làm giảm điểm chất lượng
của từng địa điểm. Mục tiêu 90%, trần ngân sách và phân bổ theo nhóm vẫn do Agent C và Solver xử lý.

## Suất ăn của trẻ em

Trẻ dưới 5 tuổi không tính tiền ăn uống, từ 5 tuổi tính như người lớn. `Travelers.meal_payers` là số suất
tính phí, `party_size` vẫn là số khách thực tế. Agent C ghi tổng tiền ở `booking_total_vnd`, mức bình quân
ở `price_min/max` và giá một suất ở `per_diner_max_vnd` để kiểm tra trần giá. Giá theo bàn giữ nguyên.
Lưu trú giữ chính sách cũ.

Khi vé tham quan có giá người lớn nhưng thiếu giá trẻ em, Agent C tính trẻ em theo giá người lớn. Kết quả
có trạng thái `ESTIMATED`, độ tin cậy tối đa 0,7 và cảnh báo `child_fare_estimated_from_adult`. Điểm miễn phí
vẫn miễn phí. Tool `estimate_place_cost` dùng cùng ước tính và
cùng quy tắc suất ăn cho trẻ dưới 5 tuổi. Khi giá phụ thuộc tuổi chưa biết, tool chỉ tính người lớn và hỏi tuổi. Chạy lại kiểm chứng bằng `python -B scripts/replay_child_meals.py`.

Nếu nguồn có giá riêng theo tuổi, catalog lưu trong `conditional_rates[].audience` và Agent C tính đúng vé của từng
người. Mỗi trẻ phải khớp đúng một vé. Vé theo chiều cao áp dụng khi khách tự nêu `Travelers.children_heights_cm`;
thiếu chiều cao hoặc tuổi thì giá trẻ em ước tính theo giá người lớn. Travelio không hỏi chiều cao.

## Metadata giá, vé chung và khách sạn

Ngoại lệ theo địa điểm hoặc loại vé nằm trong `data/price_planning_rules.json`, đọc qua
`ai/agents/budget/price_rules.py`. File ghi phạm vi vé chung, số ngày hiệu lực, giá trẻ em, giá theo loại ngày và
cách tiếp cận bằng tàu. Phần gắn với bằng chứng chỉ áp dụng khi `evidence_version` khớp phiên bản của giá.

Các điểm cùng một vé chung nhận một mức giá, lấy từ bằng chứng mạnh nhất. Vé chưa có trong metadata vẫn cần khách
xác nhận. Điểm phải đi tàu có giá nhưng mang cảnh báo `boat_transit_time_unknown` và không được xếp lịch.

Giá khách sạn tính theo số phòng nhân số đêm, mỗi phòng ở sức chứa chuẩn. Khi khách yêu cầu phòng đông hơn và khách
sạn có phòng đủ lớn nhưng không có giá riêng, chi phí được ước tính bằng số phòng chuẩn tương đương, kèm cảnh báo
`hotel_large_room_estimated`.

## Thiếu hụt nguồn cung

`BudgetEvaluation.supply_gaps` nêu nhóm, vai trò, số cần, số đang có, số thiếu, khoảng giá mỗi người và ID cần loại
trừ khi tìm bổ sung. Có ba lý do: `MISSING_CANDIDATES`, `MISSING_PRICES` và `BELOW_SPENDING_TARGET`. Đây là điều
kiện cần, không thay cho việc xếp lịch.

Mỗi phiên bản yêu cầu có tối đa một lượt tìm bổ sung cho `supply_gaps`, tối đa 3 mục tiêu và 20 ứng viên mới. Lượt
này có hạn mức riêng, chạy sau các lượt tìm bắt buộc và không chạy khi chi phí bắt buộc đã vượt ngân sách. Khoảng
giá đặt mức sàn, nên điểm miễn phí không lấp được khoản chi còn thiếu. Sàn không vượt quá giá điển hình của vai trò đó
trong danh sách hiện có, vì phần chia ngân sách có thể cao hơn mọi giá trong khu vực. Nơi giá cao hơn được đọc trước, và
mỗi mục tiêu nhận địa điểm riêng. Khách sạn không được tìm lại vì lượt đầu đã
đọc hết khu vực. Thiếu hụt còn lại xuất hiện trong cảnh báo `supply_gap:<lý do>:<vai trò>:<số thiếu hoặc số tiền>`
của Handoff và không chặn việc xếp lịch.
