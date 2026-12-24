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

Trước thay đổi, trọng số nhóm bằng cấu hình nền nhân hệ số ưu tiên. Nay, khi mọi nhóm có nhu cầu đều có giá so sánh được cho mỗi vai trò, nhân thêm `Σ số_lượt_vai_trò × median(midpoint_vai_trò)`. Trường hợp thiếu giá hoặc tổng trọng số theo giá bằng 0 dùng lại trọng số nền và ưu tiên. Phân bổ trong nhóm dựa trên số lượt và trọng số vai trò đã kiểm tra. Khoảng theo vai trò lấy đầu dưới bằng midpoint trung vị dưới được chặn tại tham chiếu, đầu trên bằng giá tham chiếu. Thống kê cung dựa trên tập ứng viên có thể dùng theo dữ kiện Agent C và đếm từng vai trò. Một quán có thể xuất hiện ở nhiều vai trò và một thống kê đủ số lượng chưa chứng minh có thể xếp toàn bộ lịch.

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
- Với ca dày còn ít nhất 12 giây sau khi có nghiệm bữa, dùng 36% thời gian còn lại để tìm một lịch đối chiếu theo utility, độ phủ sở thích và thời gian di chuyển. Giữ sàn utility, điểm visit và bữa, số bữa theo slot và các sở thích của lịch đối chiếu. Chi kỳ vọng cao hơn lịch đối chiếu đòi hỏi utility cao hơn. Pha chính tiếp tục tìm toàn chuyến và được đổi khách sạn, đổi visit trong các biên đó. Giữ tổng phút và khoảng cách trong cận của lịch đối chiếu, mức lệch số visit so với pace và tải ngày trong cận pace hoặc mức đã đạt.
- Khi còn thời gian, pha cải thiện giảm gap chính xác rồi giảm độ lệch chi linh hoạt theo cơ hội giữa các ngày, với cùng cách xây dựng biên từ incumbent. Với các khách sạn có cùng điểm, dịch vụ và ma trận tuyến tương đương, hóa đơn thấp hơn có thể loại lựa chọn đắt hơn khi ràng buộc định danh và giá cho phép.
- Các pha dùng cùng Routing Matrix, cùng deadline và hint từ nghiệm khả thi trước đó. Ca dày dùng thời gian còn lại cho pha chính. Pha cải thiện chạy nếu pha chính trả về sớm. Với ca nhỏ, tối đa 16% thời gian còn lại được dành cho bước cải thiện. Khi pha sau hết hạn, Engine giữ nghiệm khả thi đã có.

Cân bằng linh hoạt dùng cùng trọng số cơ hội và loại giá phòng, khoản đã bind bắt buộc và chi phí di chuyển legacy khỏi phép cân. Thống kê pha ghi trạng thái, thời gian và nguyên nhân chưa đạt band. Engine so sánh cận chi phí lạc quan theo pool và cận theo giới hạn số hoạt động. Hai cận xét cửa sổ ngày hiện hành. Nghiệm tối ưu của pha có guardrail chỉ xác nhận kết quả trong các biên của incumbent. Nếu tìm kiếm dừng trước khi có kết luận, mã chẩn đoán ghi tìm kiếm chưa hoàn tất.

Validator tiếp tục xác định khả thi từ các điều kiện độc lập về giá, bữa ăn, trùng lặp, thời gian và tuyến. Chẩn đoán dưới band chỉ phục vụ telemetry và artifact. Replan tiếp tục dùng các thiếu hụt cụ thể của Validator hoặc Solver và quota có sẵn.

## Suất ăn của trẻ em

Trẻ dưới 5 tuổi không tính tiền ăn uống, từ 5 tuổi tính như người lớn. `Travelers.meal_payers` là số suất
tính phí, `party_size` vẫn là số khách thực tế. Agent C ghi tổng tiền ở `booking_total_vnd`, mức bình quân
ở `price_min/max` và giá một suất ở `per_diner_max_vnd` để kiểm tra trần giá. Giá theo bàn giữ nguyên.
Vé tham quan và lưu trú giữ chính sách cũ. Chạy lại kiểm chứng bằng `python -B scripts/replay_child_meals.py`.
