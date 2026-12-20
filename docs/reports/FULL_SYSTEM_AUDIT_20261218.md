# Kiểm toán và nghiệm thu Travelio · 18/12/2026

> Tài liệu lịch sử: số liệu và trạng thái áp dụng cho đợt ghi nhận, không xác nhận thiết kế hoặc môi trường hiện tại. Xem [mục lục tài liệu](../README.md).

**Quyết định nghiệp vụ TR-06.** Ngân sách lập lịch chỉ tính lưu trú, ăn uống, tham quan và hoạt động. Route vẫn được tính theo phương tiện, khoảng cách và thời gian. Kết quả bên dưới ghi lại baseline của đợt audit. Đợt nghiệm thu TR-06 dùng PostgreSQL loopback riêng và dữ liệu fixture. Production không được ghi hay migrate.

## Phát hiện

| ID | Mức | Vị trí | Nguyên nhân gốc và ảnh hưởng | Bằng chứng | Sửa hoặc xử lý | Kiểm thử |
| --- | --- | --- | --- | --- | --- | --- |
| TR-01 | P1 | SQL `valid_price`, persistence | CHECK cũ buộc cận dưới của giá ước tính lớn hơn 0. Một lịch đã qua Planner và Validator bị rollback toàn lượt khi có giá 0–60.000 VND. | Run `cf24d29e-cc8c-40fd-a989-e554df14c062`, sự kiện 398–402. Payload lỗi `payloads/d62903656a206646204aaef665709c0413778aeb195876784de900907326a0a6.json`. | Giữ migration `20261218_estimated_price_bounds` có sẵn đầu đợt. ESTIMATED chấp nhận min ≥ 0 và max > 0. Hai cận 0 vẫn yêu cầu VERIFIED_FREE. UNKNOWN vẫn yêu cầu cả hai cận null. | `test_estimated_price_with_zero_lower_bound_is_persisted` ghi chính khoảng 0–60.000 và kiểm tra các trường hợp vi phạm SQLSTATE 23514. |
| TR-02 | P1 | Handoff → Adapter → CP-SAT | Adapter chỉ ánh xạ vài chuỗi chính xác. Sở thích có dấu, biến thể hoặc taxonomy hợp lệ có thể làm Solver ném lỗi trước khi giải. | Run `6eaf1cde-f111-449b-80f1-694a3770597b`, 312 và 314. PlanningInput tại `payloads/5057ada0af12d878d274cda6be88a587504a5cea86ea1485029158bf4970bc4f.json`. | Chuẩn hóa dấu, hoa thường và khoảng trắng. Ánh xạ nhóm thư giãn và mã taxonomy. Hard interest chưa ánh xạ bị chặn ở Adapter. Soft interest chưa ánh xạ giữ mức phạt và có cảnh báo Validator. | Regression mapping, replay handoff thật và giải lại bằng CP-SAT. |
| TR-03 | P1 | Output LLM phân tích nhu cầu Agent C | LLM trả đối tượng phân phòng với hai giá trị rỗng. Toàn bộ phân tích ưu tiên, bữa và nhu cầu rơi vào fallback. | Run `6eaf1cde-f111-449b-80f1-694a3770597b`, 260–262. Output tại `payloads/b40a6c835702c594bce626c44388d3b5dfd682d25e3b77e176817bc502226516.json`. | Chuẩn hóa đúng hình thức vắng mặt đã ghi nhận tại contract LLM của Agent C. Prompt yêu cầu trả null khi cả hai trường vắng. Contract phân phòng đã xác nhận vẫn kiểm tra số phòng và sức chứa. | Replay chính output đã ghi. Regression xác nhận ưu tiên được giữ và số phòng bằng 0 vẫn bị loại. |
| TR-04 | P1 | Adapter và CP-SAT | Adapter đòi mọi điểm theo vai trò phải giống nhau nên có thể loại nhà hàng phù hợp nhiều bữa. Solver cũng ném lỗi nếu người dùng bắt buộc đến nhà hàng. | `_model_score`, `build_model` cũ và oracle CP-SAT trong `test_planning_engine.py`. | Giữ điểm 60/40 theo bữa qua `PlanningPlace.meal_scores`. Ràng buộc nhà hàng must-visit xuất hiện ít nhất một lần trong các khung bữa tương thích. Validator tính điểm theo đúng bữa và kiểm tra lại độ bao phủ. Snapshot cũ dùng score scalar đã lưu. | Regression đóng vai trò và bắt buộc nhà hàng. Thiếu bữa tương thích phải INFEASIBLE. |
| TR-05 | P2 | Đọc lịch đã lưu và giao diện | API đọc tên chỉ từ catalog. Tên đã dùng khi lập lịch có thể thay đổi nếu catalog đổi tên sau khi lưu. UI không hiển thị giá hoạt động và tổng trong phạm vi. | `get_trip_itinerary`, `ItineraryBoard` và kiểm thử lưu, đổi tên catalog, tải lại. | Lấy tên từ ứng viên handoff đã lưu, tra catalog cho các ID còn lại. Hiện giá ước tính, miễn phí và chưa biết trong giao diện. | Kiểm tra API trong PostgreSQL riêng và render bằng Vitest. |
| TR-06 | P1 | Parser → Orchestrator → Agent C → Solver → Validator → API/UI | Luồng cũ dự phòng chi phí vận chuyển nhưng thiếu dữ liệu đơn giá tin cậy. | `budget/demand.py:normalize_input`, `graph_workflow.py:_ask_budget_scope`, `handoff_adapter.py:build_planning_input`, `validator.py`. | Áp dụng phạm vi ba nhóm. Orchestrator xin xác nhận trước khi đổi yêu cầu gồm đi lại. Lịch mới lưu nhóm chi phí và hiển thị tổng chưa gồm đi lại. Lịch cũ tiếp tục dùng tổng đã công bố. | Regression phân bổ, xác nhận và từ chối, route, ngân sách, PostgreSQL và giao diện. Ca 26 kiểm tra nghiệp vụ hiện hành. |
| TR-07 | P2 | Routing → Solver → Validator | Luồng mặc định có ma trận xe máy. Một mode hard khác không có dữ liệu phù hợp từng rơi thành lỗi Solver chung. Validator chưa kiểm tra độc lập mode. | `HaversineRoutingMatrix`, `test_hard_transport_mode_accepts_vietnamese_motorbike_name`. | Dùng chung kiểm tra mode ở Adapter, Solver, Validator. Adapter trả mã lỗi dữ liệu. Còn thiếu nguồn route cho các phương tiện chưa hỗ trợ và ca xác nhận end-to-end. | Regression mode xe máy tiếng Việt và đối chiếu mode hard trong Validator. |
| TR-08 | P2 | Handoff → Itinerary | Agent C giữ verified/documented/estimated và bằng chứng nguồn. Itinerary chỉ có UNKNOWN, VERIFIED_FREE, ESTIMATED. Các khoản biết giá dương hiện cùng chiếu xuống ESTIMATED. | `PriceStatus` hai lớp, `planning_input` và SQL enum. | **Mở.** Handoff lưu bằng chứng và liên kết artifact. Cần chốt cách đưa trạng thái giá gốc vào giao diện hoặc contract xuất lịch mà vẫn phân biệt báo giá hiện tại với chi phí tương lai. | Ca 19 và 20 đối chiếu từng hoạt động với nguồn giá. |
| TR-09 | P2 | Routing coverage và Planner | Handoff nhận ra shared purchase, nhưng Solver hiện phân chi phí theo hoạt động và bỏ ứng viên có khóa shared cost. Một điểm bắt buộc dùng vé chung có thể không lập lịch được dù đã có bằng chứng mua. | `planning_handoff.py:prepare_planning_handoff`, `handoff_adapter.py:build_planning_input`. | **Mở.** Cần mô hình biến mua sản phẩm và chi phí một lần cho tất cả địa điểm được bao phủ. Giữ nguyên điều kiện loại hiện tại cho đến khi có mô hình. | Ca 23 với hai điểm chung một vé và điều kiện áp dụng đã xác nhận. |
| TR-10 | P1 | Orchestrator → TimeConstraints → Solver | Khi giờ đến sớm hơn giờ bắt đầu mặc định hoặc giờ rời muộn hơn giờ kết thúc mặc định, projection cũ không ghi hard constraint. Solver được phép xếp ngoài giờ mềm nên có thể xếp trước khi đến hoặc sau khi rời đi. | `clip_time_constraints` cũ chỉ bật cờ hard nếu giờ đến/rời làm cửa sổ hẹp hơn. `build_model` dùng cả ngày cho biên mềm. | Giờ đến/rời do người dùng cung cấp thay biên mềm tương ứng, giữ biên cứng chặt hơn và làm tròn đến phút theo chiều an toàn. TimeConstraints hiện có một giá trị cho mỗi biên nên biên cứng được ưu tiên. | Regression qua Orchestrator đến handoff, và bộ test giờ địa phương qua nửa đêm. |
| TR-11 | P1 | Parser → TripRequest | Output parser chứa đối tượng phòng hợp lệ nhưng lượt live bị đánh dấu `INVALID_PARSER_CHANGE`, giữ nguyên bản yêu cầu rỗng. | Run `6605bd32-d58e-41af-afcb-55a60b5a58bf`, 41 và 43; output tại `payloads/2460f21ed4170eb01910db7168b22bf595e6de4ac23cd63f07301378c5338f54.json`. | **Đã có sửa trong baseline.** Parser khôi phục khóa tùy chọn khi dump bỏ giá trị null để có thể áp patch hợp lệ. Replay hiện giữ 1 phòng cho 2 khách, 2 đêm và ngân sách nhóm cho lưu trú. | Test parser hiện có và replay nguyên patch từ run. |

## Đối chiếu ranh giới

| Ranh giới | Đã kiểm tra | Khoảng trống |
| --- | --- | --- |
| User → Parser → Orchestrator | Patch trường có provenance, xác định lại điểm đến, tách trạng thái thiếu và người dùng chưa biết, câu hỏi có identity, test null/field lạ và revision. | Chưa chạy mới tiếng Việt viết tắt và các lượt cạnh tranh qua provider thật. |
| Orchestrator → A/B/C | Điểm đến và múi giờ, khung giờ, danh sách bắt buộc/tránh, eligibility theo giá, phân phòng, giá theo đêm/đầu người, kiểm tra provenance và danh tính ứng viên khi dựng handoff. | Coverage catalog theo địa phương và thời gian đáp ứng qua provider thật chưa được đo. |
| B/C → 60/40 → Handoff | Oracle kiểm tra chuẩn hóa theo ceiling, điểm theo vai trò, xếp hạng ổn định và bảo toàn ứng viên thiếu giá. | Chưa đo phân phối điểm trên 30 ca mới. |
| Handoff → Adapter → Engine | Budget group, giới hạn theo cận trên, giá khoảng, phòng/đêm, endpoint, routing, opening hours, hard và soft interest, required restaurant. | Vé dùng chung và ma trận phương tiện còn giới hạn. |
| Engine → Validator → PostgreSQL | Validator tính lại lịch, giá, giờ mở cửa, khoảng di chuyển, budget và endpoint. PostgreSQL chạy chuỗi Alembic canonical, kiểm tra constraint giá và cập nhật snapshot. Ca CP-SAT standalone ép thời hạn thấp và xác nhận native UNKNOWN. | Chưa có nguyên nhân tối thiểu của infeasible từ Solver. Opening hours qua nửa đêm còn ngoài phạm vi Solver. Chưa nghiệm thu timeout rồi resume trên một cuộc hội thoại live. |
| PostgreSQL → HTTP → Frontend | API đọc lịch được lưu và định danh chủ sở hữu. UI hiển thị tên, thời gian và trạng thái giá. | Chưa có browser E2E dùng LLM thật với API và PostgreSQL cô lập. |

## Kết quả và trace của baseline audit

- Baseline đầu đợt trên working tree đã có thay đổi về parser, giá và phân phòng. Bộ Python mặc định có 599 PASS, 35 skip vì thiếu DB, 1 live deselected, và 18 subtest PASS. Với PostgreSQL cô lập có 625 + 9 PASS và 18 subtest PASS. Frontend có 50 PASS. Baseline gồm thay đổi có trước lần audit này. [JUnit backend](../../agent_results/offline_acceptance_full_system_audit_baseline.xml) · [JUnit catalog](../../agent_results/offline_acceptance_full_system_audit_baseline_places.xml)
- Bản cuối có **644 test Python PASS** trên PostgreSQL cô lập, tăng 10 so với baseline. Hai lượt chạy có lần lượt 635 và 9 test PASS, thêm 18 subtest PASS trong nhóm catalog và một test live không được chọn. Các DB canonical, interaction, hotel và catalog dùng tên riêng trong cluster tại `127.0.0.1:55493`. Chuỗi Alembic canonical chạy trên các DB test. Cảnh báo SQLAlchemy khi introspect kiểu `vector` vẫn xuất hiện. [JUnit backend và AI](../../agent_results/offline_acceptance_full_system_audit_release.xml) · [JUnit catalog](../../agent_results/offline_acceptance_full_system_audit_release_places.xml)
- Integration kiểm tra gửi yêu cầu qua HTTP với output Parser giả lập, Agent C thật dùng adapter LLM giả lập, CP-SAT thật, Validator, PostgreSQL và API đọc lại. Hai biến thể hoàn thành ngay và timeout rồi thử lại đều PASS. Biến thể timeout tạo native UNKNOWN thật bằng giới hạn thử nghiệm, lưu kết quả thất bại, trả 404 ở GET lịch đã lưu, sau đó tiếp tục cùng hội thoại và công bố lịch có Validator hợp lệ. Test đối chiếu phân phòng ở Parser, Handoff và PlanningInput, bảo toàn nguồn giá, tổng 1.200.000 VND và tên trong itinerary sau khi đổi tên catalog.
- Frontend có **51/51 test PASS**. TypeScript và Vite build thành công khi đặt `tsBuildInfoFile` và thư mục output tại `agent_results`, do thư mục cache mặc định trong `node_modules/.tmp` bị từ chối ghi. Vite báo một chunk trên 500 kB.
- Replay bắt đầu từ output Agent C ở sự kiện 260 và handoff ở sự kiện 292 của các run đã ghi. Handoff `6eaf1cde…` trước đó lỗi mapping. Handoff `cf24d29e…` trước đó qua Validator rồi lỗi ghi SQL. Sau sửa, cả hai handoff dựng lại, CP-SAT trả `FEASIBLE`, Validator chấp nhận lịch mới, và phí trong scope của cả hai lịch được tìm thấy là 676.000 VND. Replay này chạy lại Solver từ checkpoint. Nó không phát lại nguyên giao dịch lịch sử hoặc yêu cầu provider mới. SQL cho đúng trường hợp giá được kiểm tra bằng regression độc lập. [Log replay](../../agent_results/full_system_audit_historical_replay.txt)
- Hai payload handoff của sự kiện 292 lần lượt là `payloads/6a047be1d11d760fc80cfe714b43f566f84cc3efca8a5490e8e668b9b2955122.json` và `payloads/a37e4a5140eff8bbe7abca355988fe5fc324fdb9e8b912376d8175fc408827bc.json`. Dùng `python -X utf8 -B -m ai.trace_view --run-id <id> --mode summary`, sau đó lọc step/agent. `-X utf8` giúp xem trace bằng PowerShell với đường dẫn và nội dung tiếng Việt.
- Ba lượt hỏi tiếp `44596fac-5796-40f7-a7be-8a23a9b698bd`, `fec33f43-e317-4b76-ab89-a8699ea15e46`, `c47c4b94-a946-4405-a200-ce56c68b7696` kết thúc `clarifying` tại sự kiện HTTP 322, 305, 305. Các trường lần lượt còn thiếu là pace/transport/interests, pace/transport, transport. Các lượt này được tính là bằng chứng hỏi tiếp.
- Run `eeb2732f-9f59-49c0-8119-53fda720d4c9` ghi nhận thêm cùng CHECK failure tại 556–560, với payload lỗi `payloads/6ceb42e3735f20e7b7f854c864eea18bbb957f85fcd7b1ee077598af75ea153e.json`. Handoff 452 nằm ở `payloads/93abccee86de61e518f4af93699009c9e4555a489a50caf02fd8e5339853df8f.json`. Handoff này cũng giải lại được lịch `FEASIBLE`, Validator chấp nhận, tổng trong scope 676.000 VND. [Replay parser và handoff](../../agent_results/full_system_audit_parser_and_handoff_replay.txt)
- Mẫu gồm 12 lượt lịch sử đã xem có 18 lượt gọi LLM và 228.643 token. Chi phí provider không có trong bằng chứng đo được. Đợt audit mới gọi LLM thật 0 lần và ghi 0 token live mới.
- Smoke và full live có trạng thái **BLOCKED** theo điều kiện P1. Tỷ lệ PASS live theo từng thành phần chưa đo vì mẫu bằng 0.

### PASS theo nhóm test offline

Mỗi tỷ lệ dùng số test thực thi trong các module mang tên thành phần tương ứng. Các ca integration đi qua nhiều thành phần và có thể xuất hiện trong nhiều nhóm kiểm tra. Bảng đo kết quả test, còn độ bao phủ catalog và provider thật chưa được đo ở bản này.

| Nhóm test | PASS |
| --- | ---: |
| Parser và chuẩn hóa ngày | 28/28 · 100% |
| Orchestrator, clarification, revision và API graph | 81/81 · 100% |
| Agent A, điểm đến | 39/39 · 100% |
| Agent B, đề xuất và catalog | 42/42 · 100% |
| Agent C, chi phí và bằng chứng phòng | 98/98 · 100% |
| 60/40 và Handoff | 18/18 · 100% |
| PlanningInput, routing, CP-SAT và Validator | 126/126 · 100% |
| PostgreSQL, persistence và API chat | 59/59 · 100% |
| Frontend | 51/51 · 100% |

## Ma trận đánh giá live

Các ca dưới đây là kịch bản chưa thực thi. Chuẩn bị fixture giá theo từng ca trong DB cô lập, đặt ngày tương lai dựa trên ngày chạy và giữ timezone đích. Dùng ca 01, 03, 06, 08, 13, 20 và 16 cho smoke. Với mọi ca, đối chiếu extraction, revision và input lineage. Nếu có lịch, đối chiếu từng ngày, các điểm phải đến/tránh, sự phù hợp của mode, ngân sách cận trên, Validator độc lập, artifact DB và phản hồi tải lại. Một ca hỏi tiếp hoặc bị chặn chỉ PASS nếu đúng lý do, có thể phục hồi theo yêu cầu và chưa công bố lịch không hợp lệ.

| Ca | Đầu vào hoặc diễn biến | Oracle chính |
| --- | --- | --- |
| 01 | Huế 2 ngày, 2 người lớn, ngân sách nhóm cho vé và ăn, giờ đi và sở thích rõ | Lịch đủ ngày, đúng scope và đúng số khách |
| 02 | Hà Nội một ngày, một người lớn, thông tin đầy đủ | Giờ, phí và tỉnh/thành đúng |
| 03 | Đi Quy Nhơn cùng bạn | Hỏi các dữ kiện thiếu, không kế thừa giá trị từ chuyến khác |
| 04 | Xác định Đà Nẵng rồi gửi ngày đi ở lượt sau | Ngày mới được lưu, không hỏi lại điểm đến |
| 05 | Có thời gian và nơi đến, thiếu số khách | Câu hỏi số khách với ID và revision |
| 06 | Cú pháp ngắn `HN 2n1đ, 2nl, 1tr/người/ngày` | Chuẩn hóa hoặc hỏi đúng phần viết tắt còn mơ hồ |
| 07 | Hai địa danh trùng tên, người dùng chọn một | ID canonical và provenance theo lựa chọn |
| 08 | Đổi Đà Lạt sang Huế trước khi chốt | Invalidate nơi cũ và không trộn ứng viên |
| 09 | Gợi ý điểm đến gần biển, sau đó ủy quyền lựa chọn | Tôn trọng authority của lựa chọn |
| 10 | Người dùng sửa ngày về sau khi nhận lịch | Tạo phiên bản mới, lịch mới có đúng ngày |
| 11 | Sửa giảm ngân sách sau khi nhận lịch | Kiểm định lại toàn bộ cận trên và status |
| 12 | Hai người, một phòng, hai đêm | Đơn giá/phòng/đêm nhân hai đêm |
| 13 | Ba người chia hai phòng 2+1 | Handoff và snapshot giữ nguyên phân phòng |
| 14 | Bốn người, hai phòng, mô tả chia giường mâu thuẫn | Hỏi đúng mâu thuẫn, giữ dữ kiện đã xác nhận |
| 15 | Một đêm khách sạn trong chuyến ba ngày | Checkout sau một đêm, không kéo dài stay |
| 16 | Ngân sách thấp nhưng đủ cho lịch toàn điểm miễn phí | VERIFIED_FREE và hard budget cùng đúng |
| 17 | Must-visit có giá thấp nhất vượt ngân sách | Báo xung đột, không bỏ địa điểm bắt buộc |
| 18 | Ngân sách cao nhiều vai trò và ứng viên | Giữ vai trò/điểm khác nhau, không coi mọi nhãn là khớp |
| 19 | Giá đã xác minh ở nguồn và giá dự toán cho ngày tương lai | Đối chiếu trạng thái, đơn vị, khoảng, điều kiện, nguồn và artifact qua Agent C, handoff, PlanningInput, Validator, PostgreSQL, API và UI. Đổi giá catalog rồi tải lại lịch đã lưu. |
| 20 | Giá ước tính 0–60.000 VND, thêm điểm miễn phí ước tính và điểm chưa biết giá | Cận dưới 0 và nguồn giữ qua SQL/API/UI. ESTIMATED_FREE hiện riêng, UNKNOWN không thành chi phí 0. |
| 21 | Giá UNKNOWN tại điểm tùy chọn | Không lập lịch với chi phí bằng 0 |
| 22 | Giá UNKNOWN ở điểm bắt buộc | Hỏi/tìm bằng chứng hoặc chặn đúng lý do |
| 23 | Hai điểm có cùng vé, thử cả tùy chọn, bắt buộc và một biểu giá độc lập đã xác nhận | Tùy chọn bị lọc với reason/evidence. Bắt buộc báo `shared_purchase_unsupported` và giữ yêu cầu nếu khách từ chối. Chỉ lập lại sau khi khách sửa yêu cầu. Biểu giá riêng đủ điều kiện được dùng. |
| 24 | Must-visit là nhà hàng và có hai khung bữa | Ít nhất một bữa hợp lệ, đúng điểm theo bữa |
| 25 | Must-visit và avoid cùng một địa điểm | Phát hiện xung đột trước Solving |
| 26 | Ngân sách nhóm ghi rõ gồm lưu trú và đi lại, phương tiện bắt buộc, sau đó xác nhận loại khoản đi lại | Lượt đầu giữ yêu cầu và xin xác nhận. Khi đồng ý, Solver/Validator tính riêng các khoản trong phạm vi, thử lại với trường hợp mặc định ba nhóm, kiểm tra tổng và scope sau tải lại, cùng mode, khoảng cách và thời gian vẫn hợp lệ. Khi từ chối, giữ yêu cầu và chưa công bố lịch. |
| 27 | Bắt buộc ô tô và có tọa độ các điểm | Tạo ma trận ô tô, đối chiếu hệ số, vận tốc, khoảng cách, thời gian và mode sau tải lại. Ghi rõ ước tính theo tọa độ. |
| 28 | Deadline cứng xung đột giờ mở của điểm bắt buộc | INFEASIBLE và không công bố lịch |
| 29 | Sau ca 28, người dùng nới đúng deadline | Invalidate và phục hồi trên cùng hội thoại |
| 30 | Ép native UNKNOWN bằng cấu hình solver của ca kiểm thử | Phân loại timeout và không có lịch hợp lệ |
| 31 | Gửi lại đúng input sau restart lúc đang hỏi | Resume giữ question/episode ID, không nhân đôi lượt |
| 32 | Lưu lịch có tên từ handoff, tải lại bằng chủ sở hữu | Payload và tên đúng. Tài khoản khác không đọc được |
| 33 | Một điểm bắt buộc chưa mở trước giờ rời sân bay | Không xếp trước giờ mở hay sau giờ rời |
| 34 | Chủ động yêu cầu gợi ý thông tin, rồi chuyển sang lập lịch | Lượt thông tin không tạo lịch, lượt sau bắt đầu đúng graph |
| 35 | Yêu cầu lập lịch đủ dữ liệu, bỏ trống phương tiện hoặc nêu nhiều nhóm | Orchestrator hỏi một nhóm và chưa tạo ma trận. Sau lựa chọn hợp lệ, dùng đúng mode và không hỏi lại. |
| 36 | Có lịch xe máy, đổi sang đi bộ trong hội thoại cũ | Tăng revision, thay artifact thời gian và handoff, tạo ma trận mới, áp dụng giới hạn đi bộ và xác minh lại lịch. |
| 37 | Chọn xe buýt hoặc metro, có chặng giữa hai tọa độ và chặng cùng vị trí | Mode `public_transport`, cộng 15 phút cho chặng có di chuyển. API/UI ghi rõ tuyến, trạm, vùng phục vụ và lịch chạy chưa xác minh. |

Ca 19 và 20 giữ tiêu chí nguồn và cận dưới, đồng thời thêm đối chiếu snapshot và các trạng thái dễ nhầm. Ca 23 thay tiêu chí tính một lần vì phiên bản hiện tại chưa lập mô hình mua vé chung. Ca 27 chuyển sang nghiệm thu ma trận ô tô vì đã có cấu hình phù hợp. Kiểm tra từ chối ma trận sai mode vẫn giữ trong regression và có thể chạy thêm biến thể yêu cầu phương tiện ngoài năm nhóm. Ca 26 tiếp tục dùng tiêu chí TR-06 và đối chiếu route độc lập với ngân sách.

## Phạm vi thay đổi TR-06

Ca 26 thay tiêu chí cước theo km và phí cố định vì chi phí di chuyển nằm ngoài nghiệp vụ ngân sách lập lịch. Việc nghiệm thu tập trung vào quyền xác nhận của người dùng, tính nhất quán của tổng và sự độc lập giữa định tuyến với chi phí.

| Ranh giới | Đối chiếu và file thay đổi |
| --- | --- |
| Parser và Orchestrator | `shared/budget_scope.py` dùng chung phép chọn nhóm và ưu tiên loại trừ. `ai/prompts/request_parser.py` phân biệt yêu cầu phương tiện, đơn vị số tiền và chi phí. `graph_workflow.py`, `clarification_questions.py` áp dụng đề xuất có ID, gắn với episode hiện tại. Đồng ý cập nhật nhóm được tính và giữ số tiền. Từ chối giữ yêu cầu và dừng trước Agent C. |
| Agent C | `demand.py`, `allocation.py`, `config.py`, `contracts.py`, `agent.py`, `prompts.py` chuyển sang ba nhóm với tỷ lệ cơ sở tương đối 30/35/25, chuẩn hóa theo nhu cầu và ưu tiên. Khi có nhóm đang hoạt động với trọng số dương, phân bổ đủ VND/người qua cơ chế làm tròn hiện có. Budget Score giữ phép so hai cận giá với ngân sách tham chiếu từng vai trò và hiệu chỉnh confidence. Khoản tham chiếu đổi do bỏ dự phòng. Ghép 60/40, giá chuẩn hóa, phân phòng và bằng chứng giữ nguyên. |
| Planning | `planning_handoff.py`, `handoff_adapter.py`, `interface.py` bỏ đơn giá khỏi entry point lập lịch mới. `constraints.py`, `solvers/cp_sat.py`, `extraction.py`, `validator.py` dùng nhóm chi phí đã chiếu, vẫn giữ ma trận, thời gian, khoảng cách và kiểm tra mode. Cà phê xếp như hoạt động nhưng tính vào ăn uống. CLI và báo cáo độc lập được cập nhật tại `mock_data.py`, `mock_planing_engine.md`, `standalone.py`, `markdown_reports.py`, `reporting.py`, `utils/travel_matrix.py`. |
| API, dữ liệu đã lưu và UI | `shared/contracts.py`, schema `planning_handoff`, `planning_input` và `itinerary` hỗ trợ phiên bản mới. Repository hiện có lưu contract trong artifact JSON bất biến và giữ tổng đã kiểm định trong projection PostgreSQL. API tải lại phạm vi từ artifact. `planning_response.py`, `ItineraryBoard.tsx` và `itineraryService.ts` hiển thị nhãn tổng của lịch hiện hành. Snapshot cũ đã có đơn giá vẫn tính lại được theo input lịch sử. Artifact thiếu trường phạm vi giữ tổng và dùng nhãn chung. |
| Regression và tài liệu | `test_budget_allocation.py`, `test_interaction_graph.py`, `test_planning_engine.py`, `test_hotel_workflow.py`, `test_interaction_database.py`, `test_database.py`, `itinerary-cost.test.tsx`, `backend/scripts/verify_agent_c.py`; `Architecture.md`, `Backend_ERD.md`, `PLANNING_CONTRACTS.md`, `PLANNING_ENGINE.md` và báo cáo này. |

### Kết quả nghiệm thu TR-06

- **Offline đạt.** 650 test Python PASS, tăng 6 so với baseline 644. Hai lượt trên PostgreSQL loopback đạt 641 và 9, thêm 18 subtest PASS như baseline. Hai ca gọi provider thật bị loại khỏi lượt offline. Cảnh báo introspection kiểu `vector` vẫn xuất hiện. [JUnit chính](../../agent_results/offline_acceptance_tr06_verified.xml) · [JUnit catalog](../../agent_results/offline_acceptance_tr06_verified_places.xml)
- **Frontend đạt 52/52**, tăng 1 so với baseline. TypeScript và Vite build thành công với cache và output trong `agent_results`. Vite cảnh báo một chunk JavaScript vượt 500 kB.
- **Ca 26 live đạt.** Chat nhận tiếng Việt, Parser thật giữ yêu cầu ngân sách gồm lưu trú và đi lại. Orchestrator hỏi xác nhận, nhận “Có”, giữ trần 4.500.000 VND và loại chi phí đi lại. Agent C nhận output đã kiểm tra từ LLM thật. CP-SAT và Validator chấp nhận lịch có phòng 2+1 trong hai đêm, tổng lưu trú 1.200.000 VND, ma trận xe máy và scope `accommodation`. Lịch và phạm vi tải lại qua HTTP từ PostgreSQL loopback. Địa điểm và giá đến từ fixture. Ba lượt thăm dò ban đầu bị chặn ở Adapter. Lượt chẩn đoán xác nhận `unmapped_required_interest` đối với `bảo tàng` khi sở thích được mang sang dưới dạng bắt buộc. Lượt nghiệm thu dùng khách không có sở thích tham quan cụ thể để kiểm tra quyết định ngân sách. [JUnit live](../../agent_results/tr06_live_final.xml)
- **Parser live đạt 7/7** cho ca 01, 03, 06, 08, 13, 20 và 16, qua tám lượt trích xuất. Phạm vi phép đo là các trường đầu vào và revision, gồm ca 08 chuyển Đà Lạt sang Huế và giữ ngày. Các oracle Solver, bằng chứng giá, PostgreSQL và UI của nhóm ca này dùng regression offline. [Ma trận kết quả và run ID](../../agent_results/tr06_parser_smoke.json)
- **TR-06 đóng theo nghiệp vụ đã chốt.** Đánh giá live toàn bộ ma trận và kiểm thử trực tiếp trên trình duyệt vẫn chờ thực hiện. PostgreSQL dùng cluster thử nghiệm riêng. Production không được ghi hay migrate.

## File thay đổi trong đợt audit gốc

- Contract và prompt Agent C: `ai/agents/budget/contracts.py`, `ai/agents/budget/prompts.py`.
- Điểm vào, Orchestrator, Adapter, Solver và Validator: `ai/interface.py`, `ai/orchestration/graph_workflow.py`, `ai/planning/constraints.py`, `ai/planning/handoff_adapter.py`, `ai/planning/time_boundaries.py`, `ai/planning/solvers/cp_sat.py`, `ai/planning/validator.py`, `shared/contracts.py`, `shared/schemas/planning_input.json`.
- Đọc và hiển thị lịch: `backend/app/api/workflows.py`, `frontend/src/features/itinerary/components/ItineraryBoard.tsx`, `frontend/src/features/itinerary/services/itineraryService.ts`.
- Test: `ai/tests/test_interaction_graph.py`, `ai/tests/test_planning_engine.py`, `backend/tests/test_hotel_workflow.py`, `backend/tests/test_interaction_database.py`, `frontend/tests/itinerary-cost.test.tsx`.

Working tree đã có sửa đổi ở parser, bộ chuẩn hóa giá Agent C, chính sách phân phòng, Planning Handoff, schema sinh sẵn, test, migration giá và tài liệu kiến trúc. Các thay đổi đó được dùng trong baseline. Phép phối hợp qua Orchestrator và tổng hợp 60/40 được giữ nguyên.


## Nghiệm thu TR-07, TR-08 và TR-09

Baseline đối chiếu là working tree sau TR-06, đã chạy lại với 650 test Python PASS, thêm 18 subtest, và 52 test frontend theo nghiệm thu TR-06. Các dòng lịch sử phía trên ghi kết quả của đợt audit trước. [JUnit baseline chính](../../agent_results/offline_acceptance_tr07_09_baseline.xml) · [JUnit baseline catalog](../../agent_results/offline_acceptance_tr07_09_baseline_places.xml)

| TR | Nguyên nhân gốc | Thực thi và bằng chứng offline |
| --- | --- | --- |
| TR-07 | Adapter tạo sẵn Haversine xe máy khi thiếu ma trận. Kiểm tra mode chỉ nhận một alias tiếng Việt, và thời gian chặng ngắn chịu mức sàn 5 phút. | Parser chuẩn hóa alias. Orchestrator hỏi khi thiếu hoặc mơ hồ và invalidate từ ràng buộc thời gian khi đổi mode. Adapter dựng ma trận đúng mode, kiểm tra cả ma trận khoảng cách và thời gian. CP-SAT và Validator áp dụng giới hạn đi bộ cấu hình 15 km/ngày và đối chiếu quãng đường lịch đã chọn. HTTP/SQL kiểm tra lần đổi từ xe máy sang xe buýt và tải lại lịch. |
| TR-08 | Adapter dùng enum chi phí ba trạng thái cho bằng chứng giá, loại miễn phí ước tính và làm mất provenance khỏi lịch xuất. | Agent C lưu trạng thái giá nguồn và dữ kiện đã dùng, Adapter giữ khoảng giá và evidence theo ID, Validator đối chiếu chi phí với snapshot, số khách và số đêm. Artifact lịch lưu snapshot riêng, API tải lại từ artifact, và frontend phân biệt giá nguồn với dự toán. Thử đủ sáu trạng thái, 0–60.000 VND, giá khách sạn 2+1, dữ liệu lịch sử và thay đổi catalog sau khi lưu. |
| TR-09 | Handoff đánh dấu giới hạn dựa trên `shared_cost_key`, vốn chỉ tồn tại với một số giá đã giải quyết. Adapter lọc ứng viên theo khóa này rồi báo lỗi chung nếu thiếu địa điểm bắt buộc. | Handoff thu reason, sản phẩm và bằng chứng; Adapter loại điểm tùy chọn và chặn điểm bắt buộc bằng `shared_purchase_unsupported`. Orchestrator dùng câu hỏi xác nhận hiện có, giữ yêu cầu khi khách từ chối, và có thể nhận xác nhận một biểu giá độc lập hợp lệ trong workflow bật planning interactions. Kiểm thử hai địa điểm cùng vé, thay thế, đồng ý, từ chối và giá riêng đã xác nhận. |

### Vị trí thay đổi

| Ranh giới | File và điểm thực thi |
| --- | --- |
| Request, clarification và revision | `shared/transport.py:TransportMode/selected_transport`, `shared/contracts.py:TripRequest.should_ask`, `ai/prompts/request_parser.py`, `ai/orchestration/request_parser.py:apply_changes`, `clarification_policy.py:default_table`, `clarification_answers.py:accept_answer`, `graph_workflow.py:_outcome/_route_interactions/_finish_handoff/_issue_constraint_proposal`, `ai/planning/constraint_planner.py:plan`. |
| Routing, planning và Validator | `ai/planning/routing_matrix.py:ROUTING_PROFILES/HaversineRoutingMatrix`, `handoff_adapter.py:build_planning_input`, `constraints.py:transport_mode_allowed/activity_cost_status`, `solvers/cp_sat.py:build_model`, `extraction.py:extract_itinerary`, `validator.py:ItineraryValidator.check`, `ai/orchestration/planning_response.py:render_itinerary`. |
| Agent C và shared ticket | `ai/agents/budget/contracts.py:Price`, `agent.py:BudgetAgent.evaluate`, `prices.py:resolve_published_price/requires_shared_purchase`, `price_validation.py:ConditionalTariff`, `ai/orchestration/planning_handoff.py:SharedPurchaseExclusion/prepare_planning_handoff`, `budget_interactions.py:standalone_ticket_questions/apply_budget_answer`, `interaction_runtime.py:collect_interactions`, `interaction_contracts.py:RouteReason`. |
| Snapshot, SQL, API và UI | `shared/contracts.py:PriceSnapshot/RoutingEstimate`, JSON schema `planning_input`, `planning_handoff`, `itinerary` và `costed_place_candidate`; `backend/app/repositories/budget_catalog.py:PRICE_PROJECTION`, `app/db/models.py:price_status_enum`, `alembic/versions/20261218_estimated_free_cost.py`, `app/api/workflows.py:get_trip_itinerary`, `frontend/src/features/itinerary/components/ItineraryBoard.tsx` và `services/itineraryService.ts`. |
| Regression | `ai/tests/test_routing_matrix.py`, `test_interaction_graph.py`, `test_budget_published_conditions.py`, `test_clarification_policy.py`, `test_trip_request_defaults.py`, `backend/tests/test_hotel_workflow.py`, `test_interaction_database.py`, `test_database.py`, `frontend/tests/itinerary-cost.test.tsx`. |

Các trường mới ở PlanningInput, Handoff và Itinerary có giá trị mặc định tương thích với snapshot cũ. Migration chỉ thêm ESTIMATED_FREE vào projection chi phí. Khi downgrade, PostgreSQL giữ nhãn enum và CHECK của revision downgrade từ chối nhãn đó. Nghiệp vụ TR-06 tiếp tục tính ngân sách trong ba nhóm đã chốt. Công thức 60/40 và ownership Agent A/B/C vẫn dùng đường thực thi hiện có.

Các giới hạn sau áp dụng cho đợt nghiệm thu. Haversine ước tính từ tọa độ và không xác minh tuyến thực, trạm dừng hoặc lịch chạy. Giá tương lai và tồn phòng phụ thuộc điều kiện thực tế. Phiên bản này chưa tính sản phẩm vé dùng chung. Workflow bật planning interactions có thể xác nhận giá riêng đã có bằng chứng. Báo cáo TR-06 vẫn ghi nhận `unmapped_required_interest` với nhãn bắt buộc “bảo tàng”, nằm ngoài ba thay đổi này.

### Kết quả cuối

| Hạng mục | Implementation | Nghiệm thu offline | Nghiệm thu live |
| --- | --- | --- | --- |
| TR-07 | Hoàn thành | PASS | Chưa chạy |
| TR-08 | Hoàn thành | PASS | Chưa chạy |
| TR-09 | Hoàn thành | PASS | Chưa chạy |

- **677 test Python PASS**, tăng 27 so với baseline sau TR-06. Đối chiếu theo test case riêng biệt, gồm 635 test không cần PostgreSQL, 38 test PostgreSQL chính, 2 test PostgreSQL catalog và 2 ca tọa độ tương đương được bổ sung trong lượt kiểm tra định tuyến. Lượt kiểm tra định tuyến và xác nhận vé có 15 PASS, gồm các ca chạy lại. Có thêm 18 subtest PASS. Hai ca provider thật nằm ngoài phạm vi chạy. [JUnit AI/backend](../../agent_results/offline_acceptance_tr07_09_current_no_postgres.xml) · [JUnit PostgreSQL](../../agent_results/offline_acceptance_tr07_09_acceptance_db.xml) · [JUnit PostgreSQL catalog](../../agent_results/offline_acceptance_tr07_09_acceptance_db_places.xml) · [JUnit định tuyến và xác nhận vé](../../agent_results/offline_acceptance_tr07_09_routing_confirmation.xml)
- **53/53 test frontend PASS**, tăng 1. Vitest chạy với một worker sau khi một test chat vượt timeout trong lượt chạy song song. TypeScript và Vite build thành công. Cảnh báo hiện có gồm introspection kiểu PostgreSQL `vector` và một chunk JavaScript Vite vượt 500 kB.
- Toàn bộ test PostgreSQL chạy với database thử nghiệm riêng tại `127.0.0.1:55493` và chuỗi Alembic canonical. Các ca HTTP kiểm tra snapshot bằng Agent C, CP-SAT, Validator, SQL và API thực thi trong môi trường test, với parser và provider giả lập.

Đã sẵn sàng chuyển sang smoke có kiểm soát, gồm các biến thể 19, 20, 23, 26, 27 và 35–37 trên PostgreSQL riêng với fixture đã khóa điều kiện áp dụng. Đợt này gọi LLM thật 0 lần. Tỷ lệ PASS live chưa được đo.
