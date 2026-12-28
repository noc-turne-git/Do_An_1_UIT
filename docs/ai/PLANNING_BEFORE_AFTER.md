# Luồng lập lịch Travelio trước và sau đợt 0–6

Ngày tổng hợp: 28/12/2026. Nguồn: báo cáo đợt 0–6, Git diff so với commit `51c1fef7`, và file kết quả gốc trong `agent_results/`.
Các bảng chỉ số ở mục 3 được tính lại từ file kết quả gốc. Không chạy lại Engine hay test khi viết báo cáo này.

## 1. Kết luận

- **Lịch đầy đủ hơn.** Trên 8 chuyến mẫu, cùng seed 42, số lịch được chấp nhận tăng từ 6/8 lên 8/8, số bữa ăn từ 56/63 lên 63/63. Kết quả "sau" giả định người dùng đồng ý ăn lại quán ở Phú Quốc và Sa Pa.
- **Dùng ngân sách tốt hơn nhưng chưa đạt mục tiêu.** Chi phí kỳ vọng tăng từ 50,7% lên 70,6% ngân sách. Không lần chạy nào đạt 90%.
- **Hai đợt tạo khác biệt rõ nhất:** đợt 2 bổ sung quán ăn sáng ở Ninh Bình và Sa Pa; đợt 5 cho Engine tính giá trị của phần ngân sách chưa dùng.
- **Lặp quán không còn diễn ra ngầm.** Khi không đủ quán, hệ thống tìm bù rồi hỏi người dùng.
- **Chưa kiểm chứng trong điều kiện thật:** chat với LLM, định tuyến đường bộ và vòng Replan qua Agent B với catalog thật.

### Hai mốc "trước"

| Mốc | Là gì | Dùng ở đâu |
|---|---|---|
| Commit `51c1fef7` | Code đã commit gần nhất | Phần mô tả logic "trước" ở mục 4 |
| Baseline đợt 0 | Code đang làm dở khi bắt đầu đợt 0, sau khi đồng bộ DB | Số liệu "trước" ở mục 3 |

Hai mốc này khác nhau. Các thay đổi đánh dấu **†** đã có trong code chưa commit trước đợt 0, theo bản sao lưu `logs/db-backups/20261228-before-sync/worktree.patch`.
Chúng nằm trong diff nhưng cũng nằm trong baseline, nên **tác động của chúng chưa được đo**.

## 2. Sơ đồ luồng end-to-end

### Trước

```mermaid
flowchart TD
    U[Người dùng] --> O[Orchestrator và Agent A]
    SB[(Supabase)] --> MAP[Bản đồ Frontend]
    DB[(DB local<br/>thiếu cột và địa điểm)] --> B
    O --> B[Agent B<br/>tìm kiếm, chấm điểm, chọn]
    B --> C[Agent C<br/>giá và phân bổ ngân sách]
    C --> H[Handoff và Adapter<br/>loại điểm dùng vé chung]
    H --> R[Ma trận di chuyển]
    R --> E{Từ 100 node?}
    E -- Có --> RS[Route search<br/>nhiều thước đo theo vòng]
    E -- Không --> CP[CP-SAT nhiều pha]
    RS --> V[Validator]
    CP --> V
    V -- Hợp lệ, đủ bữa --> P[Công bố lịch]
    V -- Thiếu bữa --> B
    V -- Vẫn thiếu bữa --> Q[Hỏi bỏ bữa]
    V -- Vi phạm sửa được --> X[Bước sở hữu lỗi<br/>B, C, bộ lập ràng buộc hoặc Engine]
```

### Sau

```mermaid
flowchart TD
    U[Người dùng] --> O[Orchestrator và Agent A<br/>tách nhu cầu, chặn hỏi lặp, báo mâu thuẫn]
    DB[(DB local chung<br/>1.047 địa điểm có khu vực)] --> MAP[Bản đồ Frontend]
    DB --> B
    O --> B[Agent B<br/>điểm theo chất lượng và nhu cầu, pool đa dạng]
    B --> C[Agent C<br/>giá theo tuổi, vé chung, phòng]
    C -- supply_gaps, tối đa 1 lượt --> B
    C --> H[Handoff và Adapter<br/>shared_passes, lý do loại]
    H --> R[Ma trận di chuyển<br/>kèm độ tin cậy]
    R --> E{Số node}
    E -- Từ 100 --> RS[Route search, CP-SAT xếp giờ]
    E -- 50 đến 99 --> SEED[Route search 40% thời gian<br/>rồi CP-SAT đi tiếp]
    E -- Dưới 50 --> CP[CP-SAT]
    RS --> V[Validator<br/>ghi nguyên nhân]
    SEED --> V
    CP --> V
    V --> K[Giữ lịch tốt nhất]
    K -- Thiếu ứng viên --> B
    K -- Còn lựa chọn chưa dùng --> E
    K -- Không cần hoặc hết lượt --> D{Đủ bữa?}
    D -- Có --> P[Công bố lịch]
    D -- Không --> Q[Hỏi cho ăn lại quán hoặc bỏ bữa]
    V -- Vi phạm sửa được --> X[Bước sở hữu lỗi<br/>B, C, bộ lập ràng buộc hoặc Engine]
```

Hai sơ đồ lược bỏ các nhánh lỗi và câu hỏi làm rõ. Replan có tối đa 2 vòng mỗi lượt chat.

## 3. So sánh chỉ số

### 3.1 Từ đầu đến cuối: 8 chuyến, seed 42, giới hạn Engine 30 giây

Yêu cầu chuyến đi giống nhau. Catalog, giá và pool ứng viên khác nhau, vì đó là một phần của cải tiến.

| Chỉ số | Baseline đợt 0 | Sau đợt 6, chưa hỏi | Sau đợt 6, đã cho lặp quán |
|---|---:|---:|---:|
| Lịch được chấp nhận ngay | 6/8 | 6/8 | 8/8 |
| Bữa ăn đã xếp | 56/63 | 59/63 | 63/63 |
| Lượt lặp quán | 3 | 0 | 5 |
| Chi phí kỳ vọng / ngân sách | 50,7% | 70,1% | 70,6% |
| Chi phí cận trên / ngân sách | 61,8% | 83,0% | 83,2% |
| Số ca đạt 90% theo chi phí kỳ vọng | 0 | 0 | 0 |
| Điểm tham quan mỗi ngày | 2,95 | 3,14 | 3,19 |
| Chênh lệch số điểm giữa các ngày | 0,75 | 0,75 | 0,38 |
| Độ đa dạng trải nghiệm | 0,803 | 0,847 | 0,849 |
| Phút di chuyển | 111 | 109 | 118 |

- Baseline chỉ có một lần chạy nên không đo được dao động. Với seed 42, 7, 2026, cột cuối cho 24/24 lịch, 189/189 bữa và 69,7% ngân sách.
- Ở baseline, hai ca bị từ chối là Ninh Bình (4/6 bữa) và Sa Pa (4/9 bữa).
- Cột "chưa hỏi" vẫn là 6/8, nhưng hai ca chờ là Phú Quốc và Sa Pa. Lý do là quy tắc lặp quán chặt hơn, không phải Engine kém đi.
- Không so sánh utility giữa hai mốc, vì điểm này được chuẩn hóa theo pool ứng viên.

Mức dùng ngân sách theo từng ca (chi phí kỳ vọng; cột cuối là trung bình 3 seed, đã cho lặp quán):

| Ca | Baseline | Sau đợt 4 | Sau đợt 6 |
|---|---:|---:|---:|
| Đà Lạt | 40,4% | 59,0% | 85,9% |
| Đà Nẵng | 43,2% | 47,6% | 49,2% |
| Hà Nội | 44,8% | 44,9% | 65,7% |
| Huế | 40,7% | 60,0% | 65,3% |
| Nha Trang | 49,6% | 71,0% | 73,5% |
| Ninh Bình | 78,9% | 74,9% | 81,9% |
| Phú Quốc | 21,3% | 23,2% | 45,9% |
| Sa Pa, tiết kiệm | 86,5% | 89,1% | 89,9% |

### 3.2 Riêng Engine và Validator: cùng input đóng băng, 8 ca × 3 seed

Đây là phép so sánh chặt nhất, vì input giống hệt nhau (`phase4_20261228/after/inputs`).

| Chỉ số | Trước đợt 5 | Sau đợt 5 | Sau đợt 6, chưa hỏi | Sau đợt 6, đã cho lặp quán |
|---|---:|---:|---:|---:|
| Lịch được chấp nhận | 21/24 | 24/24 | 18/24 | 24/24 |
| Bữa ăn đã xếp | 185/189 | 189/189 | 177/189 | 189/189 |
| Lượt lặp quán | 9 | 15 | 0 | 15 |
| Chi phí kỳ vọng / ngân sách | 59,1% | 69,3% | 69,2% | 69,7% |
| Chi phí cận trên / ngân sách | 70,7% | 81,8% | 82,0% | 82,3% |
| Giá trị theo mục tiêu của Engine | −0,643 | −0,515 | −0,519 | −0,513 |
| Utility | −0,520 | −0,421 | −0,427 | −0,421 |
| Độ đa dạng | 0,830 | 0,832 | 0,816 | 0,819 |
| Điểm tham quan mỗi ngày | 3,16 | 3,21 | 3,17 | 3,22 |
| Chênh lệch số điểm giữa các ngày | 0,67 | 0,46 | 0,71 | 0,42 |
| Phút di chuyển | 124 | 116 | 110 | 119 |

Đợt 5 tạo phần lớn mức tăng chất lượng. Đợt 6 chủ yếu đổi chính sách và khả năng giải thích; chênh lệch giá trị nhỏ hơn dao động giữa các seed.

### 3.3 Pool ứng viên: trung bình 8 chuyến

| Chỉ số | Baseline | Sau đợt 2 | Sau đợt 3 | Sau đợt 4 |
|---|---:|---:|---:|---:|
| Điểm tham quan dùng được | 12,9 | 13,8 | 17,3 | 18,0 |
| Quán ăn dùng được | 11,0 | 11,9 | 12,1 | 12,1 |
| Tỷ lệ ứng viên có giá | 85,0% | 88,3% | 98,0% | 98,1% |
| Số loại trải nghiệm | 7,8 | 8,6 | 9,6 | 10,4 |

Cột đợt 2 chụp trước lần bổ sung dữ liệu cuối của đợt đó; phần bổ sung được tính vào cột đợt 3. Điểm địa điểm trung bình (0,826 → 0,800) không so sánh được vì trọng số đã đổi ở đợt 4.

## 4. Thay đổi theo thành phần

### 4.1 Database và catalog (đợt 0–2)

**Trước.** Bản đồ đọc Supabase, còn Backend và AI đọc DB local. DB local thiếu 8 cột và 81 địa điểm, nên AI không truy vấn được khu vực nào trong 14 khu vực. Giá hiển thị và giá Agent C dùng là hai giá trị có thể lệch nhau.

**Sau.** Frontend, Backend và AI dùng chung DB local. Supabase chỉ còn dùng để đăng nhập. API kiểm tra cột và model embedding khi khởi động. Giá hiển thị luôn khớp với giá Agent C.

| Thay đổi | Lý do |
|---|---|
| Đồng bộ một lần, chuyển bản đồ sang `/api/v1/places` | Bỏ hai nguồn dữ liệu lệch nhau |
| Dùng Qwen3 cho cả dữ liệu và truy vấn | Bản miễn phí của Nemotron không còn dùng được qua OpenRouter |
| Chuẩn hóa giá, thêm 8 quán, sửa tọa độ, hồ sơ khách sạn | Ninh Bình và Sa Pa không có quán sáng; nhiều điểm không xếp được lịch |
| Thêm cột `experience_type` † | Taxonomy quá rộng để phân biệt trải nghiệm |

**Kết quả** (từ đầu đợt 2 đến sau lần bổ sung):

| Chỉ số | Trước | Sau |
|---|---:|---:|
| Khu vực AI truy vấn được (đợt 0–1) | 0/14 | 14/14 |
| Điểm tham quan xếp lịch được | 487/675 | 563/673 |
| Quán ăn xếp lịch được | 253/289 | 272/299 |
| Quán sáng ở Ninh Bình / Sa Pa | 0 / 0 | 4 / 4 |
| Điểm tham quan có giá hiển thị lệch giá Agent C | 466 | 0 |

**Ảnh hưởng.** Agent B có thêm ứng viên, Agent C đọc được nhiều giá hơn, Engine đủ quán sáng ở hai ca từng thiếu.

**Hạn chế.** 398 tọa độ chưa đối chiếu được. Một số giá là ước tính. Phú Quốc chỉ có 2 quán sáng trong pool cho 4 ngày. Supabase chưa nhận các chỉnh sửa này.

### 4.2 Orchestrator và Agent A (đợt 3)

**Trước.** Agent A nhận nguyên TripRequest và tự phân biệt yêu cầu bắt buộc với sở thích. Không có kiểm tra khi agent hỏi lại điều người dùng đã trả lời.

**Sau.** [needs.py](../../ai/agents/destination/needs.py) tạo bản chỉ đọc, tách yêu cầu bắt buộc, sở thích, bữa ăn, đoàn khách và lưu trú. Nếu agent hỏi lại trường đã có, lỗi được trả về cho chính agent. `plan_trip` trả lỗi cho model khi các trường mâu thuẫn.

**Lý do.** Giảm câu hỏi thừa và phát hiện mâu thuẫn trước khi chạy các bước tốn thời gian.

**Ảnh hưởng.** TripRequest có thêm chiều cao trẻ em (chỉ ghi khi người dùng tự nêu) cho Agent C, và `allow_restaurant_repeats` cho Engine. Code chỉ kiểm tra và trả lỗi, không sửa đầu ra của LLM.

**Kết quả và hạn chế.** Test offline đạt. **Chưa thử prompt mới với LLM thật**, nên chưa biết số câu hỏi thừa giảm bao nhiêu.

### 4.3 Agent B: tìm kiếm, scoring, lựa chọn, bổ sung (đợt 4)

**Trước.**
- Trọng số chất lượng / độ nổi tiếng / nhu cầu / thời gian mở cửa là 0,45 / 0,25 / 0,10 / 0,20.
- Khi có độ tương đồng ngữ nghĩa, sở thích đã khai báo bị bỏ qua trong điểm nhu cầu.
- Điểm chưa có rating nhận chất lượng 0,3 và độ nổi tiếng 0.
- Điểm gộp gồm 60% điểm địa điểm và 40% độ phù hợp ngân sách.
- Tìm bổ sung khi thiếu ứng viên, thiếu giá, giá vượt mức tham chiếu hoặc Solver thiếu. Chưa có mục tiêu nâng mức chi.

**Sau.**
- Trọng số là 0,40 / 0,20 / 0,25 / 0,15. Sở thích khai báo và ngữ nghĩa có vai trò ngang nhau.
- Điểm chưa có rating nhận 0,7 và 0,3, vì thiếu dữ liệu không có nghĩa là kém.
- Điểm gộp là 100% điểm địa điểm †. Engine quyết định việc chi tiêu.
- Đọc nhiều ứng viên hơn mức cần rồi giới hạn số điểm cùng loại trải nghiệm †. Đợt 4 áp dụng cơ chế này cho quán ăn theo họ món.
- Nhận `supply_gaps` từ Agent C và tìm bù tối đa một lượt cho mỗi phiên bản yêu cầu, tối đa 3 mục tiêu và 20 ứng viên mới, với hạn mức riêng.

**Lý do.** Giá từng làm giảm điểm chất lượng, khiến địa điểm tốt nhưng đắt bị loại sớm. Pool cũng dễ dồn vào một loại trải nghiệm.

**Ảnh hưởng.** Engine có pool rộng hơn. `spending_reach` (mức chi tối đa pool cho phép / ngân sách) của Phú Quốc tăng từ 0,77 lên 1,07, và cả 8 ca đều trên 0,9.

**Kết quả và hạn chế.** Số loại trải nghiệm mỗi pool tăng từ 9,6 lên 10,4. Độ đa dạng của lịch trong lần đo đợt 4 lại giảm nhẹ (0,781 xuống 0,763, chạy một lần). Tìm bù chưa lọc theo số tiền còn lại, và 59 điểm chưa có rating.

### 4.4 Agent C: tính giá, phân bổ, đánh giá (đợt 3–4)

**Trước.** Ngoại lệ giá nằm trong code theo ID và hash. Vé chung không được tính nên các điểm liên quan bị loại. Tool ước tính giá và Agent C có thể cho kết quả khác nhau với trẻ em. Agent C không nêu rõ pool đang thiếu gì.

**Sau.**
- Quy tắc giá nằm trong `data/price_planning_rules.json`, chỉ áp dụng khi phiên bản bằng chứng khớp.
- Có giá theo tuổi, chiều cao và loại ngày. Thiếu giá vé trẻ em thì dùng giá người lớn kèm cảnh báo †.
- Các điểm chung một vé dùng cùng một mức giá.
- Số phòng tính theo sức chứa. Phòng lớn không có giá riêng được ước tính và ghi cảnh báo.
- `supply_gaps` nêu vai trò thiếu, số lượng, khoảng giá và ID cần loại trừ.
- Điểm phải đi tàu bị giữ lại vì chưa biết thời gian tàu.

**Lý do.** Dễ bảo trì quy tắc giá, đưa điểm dùng vé chung vào lịch, và cho Agent B biết cần tìm gì.

**Ảnh hưởng.** Agent B nhận mục tiêu tìm bù. Adapter và Engine nhận vé chung.

**Kết quả** (673 điểm tham quan): xếp lịch được tăng từ 563 lên 607, bị loại vì vé chung giảm từ 65 xuống 0. Với ca Đà Nẵng có 2 trẻ, tool và Agent C khớp ở 34/34 địa điểm.

**Hạn chế.** 44 điểm đi tàu bị giữ lại, trong đó Đảo Phú Quý, Đảo Khỉ và tour ngày Vịnh Hạ Long trước đây xếp được. Phần lớn vé trẻ em vẫn là ước tính. Mỗi khách sạn chỉ có một mức giá, 19 khách sạn chưa có hồ sơ phòng.

### 4.5 Handoff, Adapter và Routing (đợt 3–4)

**Trước.** Handoff loại điểm dùng vé chung. Lý do loại chỉ nằm trong log. Engine và Validator không biết ma trận di chuyển đáng tin đến đâu.

**Sau.** `PlanningInput` có thêm ba trường:

| Trường | Nội dung |
|---|---|
| `shared_passes` | Vé, các điểm dùng được, giá cả nhóm, số ngày hiệu lực |
| `candidate_exclusions` | Mã lý do cho từng ứng viên bị loại |
| `routing_quality` | `HIGH`, `MEDIUM` hoặc `LOW` theo tỷ lệ cặp điểm phải ước tính |

Handoff cảnh báo `supply_gap:*` khi vẫn còn thiếu, nhưng không chặn lập lịch.

**Lý do.** Giữ được nguyên nhân qua các bước và tính tiền vé chung đúng một lần.

**Ảnh hưởng.** CP-SAT, route search và Validator dùng cùng quy tắc vé chung. Contract và schema chung thay đổi; input cũ vẫn đọc được.

**Kết quả và hạn chế.** Điểm dùng vé chung vào được lịch. Xe máy và phương tiện công cộng luôn ở mức `LOW` vì chưa có máy chủ định tuyến. Độ tin cậy không xét giao thông. Mọi replay đều dùng khoảng cách đường chim bay.

### 4.6 Planning Engine (đợt 3, 5, 6)

| Phần | Trước | Sau | Lý do |
|---|---|---|---|
| Constraints | Được lặp quán giữa các ngày, chỉ bị phạt | Mỗi quán một bữa trong cả chuyến, trừ khi người dùng cho phép (`trip_meal_limit`) | Người dùng phải được hỏi trước |
| Vé chung | Không hỗ trợ | Trả tiền một lần mỗi kỳ hiệu lực | Tránh loại điểm hoặc tính trùng tiền |
| Đa dạng | Mức phạt cố định theo taxonomy | `repeat_rules` theo `experience_type` và nguồn cung † | Mức phạt phù hợp với pool |
| Objective | Mỗi pha xếp hạng bằng thước đo riêng | Mọi pha dùng `search_value`: đủ bữa trước, rồi chất lượng trừ 0,25 × phần ngân sách thiếu so với 90% | Pha sau từng đảo ngược kết quả của pha trước |
| Route search | Vòng cuối chỉ chi thêm khi chất lượng tăng và mọi mặt khác không kém đi | Chi thêm khi giá trị chung tăng. Thử ngắn 6 khách sạn, giữ 2, rồi chọn 1. Tự hạ giá dịch vụ khác khi vượt trần | Tìm kiếm bị kẹt ở lịch rẻ |
| Thiếu bữa | Hai lần lặp quán bị phạt gần bằng một bữa thiếu | Bữa thiếu luôn nặng hơn mọi lần lặp | Sa Pa bị thiếu bữa |
| CP-SAT | Tự tìm nghiệm khi dưới 100 node | Từ 50 đến 99 node đi tiếp từ nghiệm route search | Có điểm xuất phát tốt hơn |
| Khách sạn | CP-SAT loại khách sạn đắt hơn mà không tốt hơn | Route search cũng loại | Hai cách tìm nhất quán |
| Chẩn đoán | Không tách "thiếu ứng viên" với "khoảng giá rộng" | Tính cận có và không có trần ngân sách | Validator và Replan cần nguyên nhân |

**Luồng sau khi sửa.** Kiểm tra trước, tính cận chi phí, chọn nhánh theo số node, tối ưu theo cùng thước đo, CP-SAT xếp giờ và kiểm mọi ràng buộc cứng, rồi ghi chẩn đoán. Giới hạn 30 giây, trọng số utility và trần ngân sách không đổi.

**Ảnh hưởng.** Validator và Replan dùng lại thước đo, giới hạn lặp quán và mã nguyên nhân của Engine.

**Kết quả.** Xem mục 3.2. Trên cùng input, đợt 5 tăng mức dùng ngân sách từ 59,1% lên 69,3% và đủ mọi bữa, với thời gian chạy tương đương.

**Khả năng đạt 90%** (báo cáo đợt 5; điều kiện: chi phí kỳ vọng, đủ bữa, không lặp quán, riêng Phú Quốc và Sa Pa được lặp):

| Kết luận | Ca |
|---|---|
| Đã chứng minh không thể với pool hiện tại | Đà Nẵng, Hà Nội, Huế, Nha Trang, Ninh Bình |
| Có lịch đạt, nhưng lịch tìm được kém chất lượng hơn nhiều | Đà Lạt, Sa Pa |
| Chưa kết luận | Phú Quốc |

**Hạn chế.** Engine thường dừng ở giới hạn thời gian mà chưa chứng minh tối ưu, nên kết quả dao động theo seed. Trần tính theo cận trên của giá, còn mục tiêu tính theo trung điểm. Nha Trang và Phú Quốc còn ngày ít điểm. Sửa lịch và một số yêu cầu đặc biệt vẫn chỉ dùng CP-SAT.

### 4.7 Validator và Replan (đợt 6)

**Trước.** Validator kiểm ràng buộc cứng và cảnh báo thiếu bữa với hai nguyên nhân. Khi thiếu bữa, chat gọi lại Agent B, rồi hỏi người dùng có bỏ bữa không. Lịch hợp lệ được công bố ngay, dù có ngày trống hoặc chi quá ít. Không có cơ chế giữ lịch tốt nhất giữa các vòng.

**Sau.**
- Thêm cảnh báo ngày trống, ngày lệch, thiếu điểm và chưa đạt 90%, mỗi cảnh báo có nguyên nhân.
- Lặp quán khi chưa được phép là lỗi cứng. Validator tự tính lại chi phí kỳ vọng và tiền vé chung.
- [quality.py](../../ai/planning/quality.py) chọn nơi xử lý: thiếu ứng viên về Agent B, rồi Agent C đánh giá lại nếu có dữ liệu mới; còn lựa chọn chưa dùng thì Engine chạy lại.
- Tối đa 2 vòng mỗi lượt chat, mỗi nơi chỉ được gọi lại vì chất lượng một lần, trong hạn 300 giây của `plan_trip`.
- Lịch mới chỉ thay lịch cũ khi có nhiều bữa hơn, hoặc cùng số bữa và giá trị cao hơn. Vòng sau lỗi thì dùng lại lịch đã đạt.

**Lý do.** Đưa vấn đề về đúng nơi sửa được và không để vòng sau làm mất lịch tốt.

**Ảnh hưởng.** Chat có câu hỏi mới về ăn lại quán. Thời gian chờ có thể dài hơn khi Engine chạy lại.

**Kết quả.** Không còn lượt lặp quán khi chưa hỏi. Trong replay 24 lượt, Engine chạy lại đúng một lần (Nha Trang) và không tốt hơn, nên lịch đầu được giữ. Vì vậy, **lợi ích của Replan với chất lượng lịch chưa được chứng minh**; replay chỉ cho thấy cơ chế giữ lịch tốt nhất hoạt động.

**Hạn chế.** Thời gian Engine dài nhất tăng từ 30,5 lên 60,5 giây khi chạy lại. Vòng qua Agent B chỉ được thử với dữ liệu giả lập.

## 5. Đã kiểm chứng và chưa kiểm chứng

### Đã kiểm chứng

| Nội dung | Bằng chứng | Mức tin cậy |
|---|---|---|
| Tác động của Engine đợt 5 | Cùng input, 8 ca × 3 seed | Cao trong phạm vi 8 ca |
| Chính sách lặp quán đợt 6 | Cùng input, 8 ca × 3 seed | Cao trong phạm vi 8 ca |
| Không vượt trần ngân sách | Chi phí cận trên cao nhất là 99,9% trong mọi lần chạy đã tổng hợp | Cao |
| Cải thiện từ đầu đến cuối (mục 3.1) | Cùng yêu cầu, baseline chạy một lần | Trung bình |
| Tác động riêng của đợt 2, 3, 4 lên lịch | Mỗi bên chạy một lần | Thấp, chênh lệch nhỏ không có ý nghĩa |
| Độ đầy đủ của catalog | Đo trực tiếp trên DB local | Cao về số lượng; một số giá trị vẫn là ước tính |
| Test offline | 1.605 test AI và backend đạt, theo báo cáo đợt 6 | Không chạy lại khi viết báo cáo này |

### Chưa kiểm chứng

- Chat đầy đủ với LLM thật, gồm prompt mới của Agent A và Orchestrator. Mọi replay dùng chiến lược mặc định của Agent C.
- Thời gian di chuyển thật. Replay dùng khoảng cách đường chim bay.
- Replan qua Agent B với catalog thật, và phản ứng của người dùng với câu hỏi ăn lại quán.
- 116 test backend cần PostgreSQL hoặc dịch vụ thật và 2 test AI bị loại khỏi lần chạy đợt 6. Đợt 0–1 ghi nhận 13 test PostgreSQL lỗi có từ trước; các báo cáo sau không cho biết đã sửa hay chưa.
- Bản cuối của CP-SAT trên 7 ca ngoài Huế. `cp_sat.py` có một chỉnh sửa nhỏ sau replay (bỏ ràng buộc trùng) và chỉ Huế được chạy lại.
- Tác động riêng của các thay đổi đánh dấu †.
- Bốn ca `trace_*` với Engine sau đợt 5 và 6. Hai đợt này chỉ replay 8 ca mới.
- Mức hài lòng của người dùng. Các chỉ số chất lượng đều do hệ thống tự tính.

## 6. Việc còn lại

1. **Quyết định cách hiểu mục tiêu 90%.** Có thể tính theo cận trên như trần ngân sách, chấp nhận giảm chất lượng, hoặc bổ sung ứng viên giá cao có chất lượng. Với 5/8 ca, chỉnh Engine không đủ để đạt mức này theo cách tính hiện tại.
2. Thêm quán sáng ở Phú Quốc. Lọc ứng viên tìm bù theo số tiền còn lại để giúp Sa Pa.
3. Chạy một số chuyến qua chat với LLM và định tuyến thật.
4. Chạy lại replay 8 ca × 3 seed trên bản code cuối, và chạy nhóm test PostgreSQL.
5. Mô hình hóa thời gian đi tàu để dùng lại 44 điểm đang bị giữ.

## 7. Nguồn

| Đợt | Báo cáo | Số liệu gốc trong `agent_results/` |
|---|---|---|
| 0–1 | [Đồng bộ DB và baseline](../reports/DATABASE_SYNC_BASELINE_20261228.md) | `baseline_20261228` |
| 2 | [Chất lượng catalog](../reports/CATALOG_QUALITY_PHASE2_20261228.md) | `phase2_20261228` |
| 3 | [Agent A và C](../reports/AGENT_A_C_PHASE3_20261228.md) | `phase3_20261228` |
| 4 | [Agent B và Handoff](../reports/AGENT_B_HANDOFF_PHASE4_20261228.md) | `phase4_20261228` |
| 5 | [Planning Engine](../reports/PLANNING_ENGINE_PHASE5_20261228.md) | `phase5_20261228` |
| 6 | [Validator và Replan](../reports/PLANNING_REPLAN_PHASE6_20261228.md) | `phase6_20261228` |

`agent_results/` và `logs/` không nằm trong Git.

- **Chi phí kỳ vọng:** trung điểm của khoảng giá. **Chi phí cận trên:** mức giá cao nhất, dùng cho trần ngân sách.
- **Chênh lệch số điểm giữa các ngày:** ngày nhiều nhất trừ ngày ít nhất, lấy trung bình các lần chạy.
- **Độ đa dạng:** số loại trải nghiệm khác nhau chia cho số điểm đã phân loại.
- Cột "đã cho lặp quán" dùng kết quả `allow_*` cho Phú Quốc và Sa Pa, kết quả `after_*` cho 6 ca còn lại. Huế sau đợt 5 dùng `after_hue_*`.
- Chỉ số "dùng ngân sách" trong báo cáo đợt 0–4 lấy giá phòng cao nhất, nên cao hơn chi phí kỳ vọng ở đây.

Chính sách hiện hành: [xếp lịch](PLANNING_SCHEDULING_POLICY.md), [ngân sách](BUDGET_OPTIMIZATION.md), [contract](PLANNING_CONTRACTS.md).
