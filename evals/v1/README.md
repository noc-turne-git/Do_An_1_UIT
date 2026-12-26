# Eval v1 — chạy chat, lưu trace và tổng hợp metric

Dataset: [dataset.json](dataset.json). Báo cáo gần nhất: [report.md](report.md). Runner dùng API chat của project để giữ STM, workflow, câu hỏi và lịch sử thực qua các lượt. Bộ này có 10 đoạn chat / 48 lượt user / 16 metric.

## Thư mục

```text
evals/
  README.md
  v1/
    dataset.json
    README.md
    run.py
    artifacts.py
    report.md                         # bảng của batch gần nhất
    reports/
      <batch>/
        dataset.json                  # snapshot dataset dùng cho lần chạy
        manifest.json                 # hash, version, trạng thái và conversation ID
        report.md
        report.csv                    # một bảng, đủ 16 metric + coverage
        report.json                   # tổng hợp và kết quả từng lượt
    trace/
      01-dalat-weather-and-place-memory/
        <batch>/
          turn_01/
            expected.json             # rubric offline, không gửi vào chat
            review.json               # kết quả chấm 7 metric chất lượng
            request.json              # input user và binding API nguyên bản
            context_before.json       # trạng thái server trước lượt
            response.json             # output API cuối
            turn.json                 # user input, IDs, status, client duration
            metrics.json              # 9 metric thời gian/token
            stages.json               # toàn bộ event đã mở rộng payload
            trace.md                  # user → orchestrator/tool/agents → router/composer
            raw/
              events.jsonl            # giữ byte gốc, sequence/span không đổi
              metrics.json
              summary.md
              payloads/
          turn_02/
      02-dalat-route-and-transport-memory/
      ...
      10-hue-planning-and-result-recall/
```

Tên 10 folder kịch bản là tiếng Anh, nằm ở `scenarios[].slug`. Mỗi batch có thư mục riêng, không ghi đè lần chạy cũ. Nội dung native trace và báo cáo batch được ignore trong Git, vẫn giữ trên máy. Dataset/rubric và bảng gần nhất được quản lý trong project.

## Lệnh chạy

Chạy từ thư mục gốc project với môi trường Python hiện có. Tạo sẵn folder và bảng chưa chạy, **không gọi API/LLM**:

```powershell
python -B -m evals.v1.run --prepare --batch preview
```

Chạy backend như bình thường theo README của project, có PostgreSQL/catalog và cấu hình model hiện tại. Runner không thay model, reasoning effort, policy hay cấu hình ghi raw log. Khi chạy eval thật, runner mặc định đăng nhập tài khoản demo đã được chỉ định: **`demo@example.com`**, mật khẩu **`1`**. Cấu hình `SUPABASE_URL` và `SUPABASE_PUBLISHABLE_KEY` được đọc từ môi trường hoặc `backend/.env`; không cần tự lấy access token. Sau đó chạy:

```powershell
python -B -m evals.v1.run --batch run-001
```

Backend mặc định `http://127.0.0.1:8001`, cùng cổng backend local của project. Chạy một kịch bản trước:

```powershell
python -B -m evals.v1.run --batch run-002 --scenario DL-01
```

Có thể truyền `--base-url`, `--timeout`, `--source-trace-root`. Source trace mặc định là `ai/logs/conversations` của repo; nếu backend dùng `AI_TRACE_ROOT` khác hoặc chạy trên máy khác thì phải mount/copy đúng thư mục đó về máy runner và chỉ đường dẫn. HTTP response cần header `X-Trace-Run-ID` để ghép đúng run. Chưa có native trace thì vẫn lưu request/response và thời gian client; các metric thành phần/token thiếu là `null`.

Đăng nhập demo chỉ diễn ra khi chạy eval thật; `--prepare` và `--report` không đăng nhập, không gọi API/LLM. Runner chỉ đăng nhập tài khoản có sẵn, không seed/tạo tài khoản hay đổi mật khẩu; đăng nhập lỗi thì dừng và không tự chuyển sang guest. Access token chỉ giữ trong bộ nhớ, không lưu mật khẩu/token vào manifest, trace hoặc báo cáo; manifest chỉ ghi email demo để nhận diện tài khoản chạy.

Nếu chủ động cần chế độ khác, `--token-env EVAL_ACCESS_TOKEN` dùng token trong biến môi trường được chỉ rõ; `--anonymous` tạo guest session. Hai lựa chọn này loại trừ nhau. Biến `EVAL_ACCESS_TOKEN` có sẵn không tự thay tài khoản demo nếu chưa truyền `--token-env`. Đây là các tùy chọn ghi đè rõ ràng; mặc định vẫn dùng demo như đã thống nhất. Ghi rõ guest/account khi so sánh vì tính năng chỉ dành cho tài khoản sẽ khác.

Mỗi scenario tạo một conversation mới thuộc demo khi dùng mặc định, nên có thể đăng nhập demo trên giao diện rồi mở chat `Eval ...` để xem kết quả. Lịch hợp lệ có thể bấm Save trip nếu muốn đưa vào thư viện Trips; runner không tự xác nhận bước này. Runner không gửi form hay seed itinerary, không bấm xác nhận thay user, và không gửi expected vào model.

Lượt HTTP 4xx/5xx hoặc timeout làm dừng scenario đó, giữ bằng chứng và các lượt chưa chạy trong báo cáo; các scenario còn lại vẫn được chạy. Lỗi nghiệp vụ trong HTTP thành công được ghi `failed` nhưng đoạn chat vẫn tiếp tục theo script. Với timeout chưa rõ server đã commit hay chưa, giữ nguyên `request.json`/`input_id`; không tự gửi lượt kế tiếp hoặc tự tạo request thay thế.

## Chấm chất lượng và xem báo cáo

9 metric Performance/Token được trích tự động; 7 metric chất lượng được chấm offline bởi người/agent, theo `expected.json`, history và trace thật. Chưa chấm = `null`/N/A, không mặc định thành 0 hoặc pass. Không có tổng điểm chung.

Trong từng `review.json`, điền `reviewer` và các metric được chấm. Metric boolean dùng `applicable: true`, `value: true/false`; pass rate dùng `applicable: true`, `passed` và `total` là số check thực tế. Mọi metric được chấm phải có `reason` và `evidence`, ví dụ `raw/events.jsonl#sequence=23`, `response.json:assistant.content` hoặc payload path. `applicable: false` chỉ dùng khi không áp dụng theo rubric; chưa biết/thiếu bằng chứng giữ `applicable: null`.

Ví dụ một entry (giữ các metric khác trong file):

```json
{
  "reviewer": "manual-reviewer",
  "metrics": {
    "required_content_pass_rate": {
      "applicable": true,
      "passed": 1,
      "total": 2,
      "reason": "Một trong hai mục required_content đã đạt.",
      "evidence": ["response.json:assistant.content", "raw/events.jsonl#sequence=23"]
    }
  }
}
```

Tổng hợp lại sau khi chấm hoặc sau khi source trace đã ghi xong:

```powershell
python -B -m evals.v1.run --report run-001
```

Lệnh report không gọi API/LLM, không thay raw trace nguồn hoặc output; chỉ refresh bản xuất, measurements và báo cáo. Kết quả tại `reports/run-001/report.csv`, `report.json`, `report.md`; `v1/report.md` trỏ tới batch vừa tổng hợp. Bảng có đủ 10 scenario và dòng DATASET, kể cả khi chỉ chọn chạy một scenario. Dataset snapshot được dùng lại khi report, nên sửa dataset hiện tại không làm đổi ground truth của batch cũ.

`trace.md` ghi đầy đủ input/output của các boundary đã được hệ thống instrument, không cắt ngắn. Mỗi LLM attempt có input, output, thời gian và token riêng, gồm retry; provider request/response giữ trong raw evidence. Router/question builder và các bước code không có token riêng; khâu chưa đo thời gian ghi `null`. Composer bị skip thì không có call composer, chỉ ghi 0 khi trace hoàn chỉnh chứng minh không được gọi. Không tự tạo dữ liệu cho bước không chạy.

Đọc summary trace gốc bằng:

```powershell
python -B -m ai.trace_view --run-id <run_id> --mode summary
```

Nếu source root khác, thêm `--root <source-trace-root>`. Khi cần chi tiết hơn đọc `turn_NN/trace.md` hoặc `raw/events.jsonl` cùng `payloads/`.

Kiểm tra runner offline:

```powershell
python -B -m pytest evals/v1/test_runner.py -q
```

## Dataset và tiêu chí chi tiết

[Dataset](dataset.json) hiện có `version: 6`. Có 10 scenario, 48 lượt user; sau mỗi lượt là phản hồi thật của hệ thống. Đúng 3 scenario `DL-01..03` chỉ ở Đà Lạt. Kết thúc có thể là tư vấn, nhắc lại nhu cầu, tạm dừng hoặc đọc lịch.

| Scenario | Nội dung | Lượt user |
| --- | --- | ---: |
| DL-01 | Thời tiết + catalog; tìm thêm quán cà phê; nhớ nhu cầu | 6 |
| DL-02 | Web + tuyến; đổi phương tiện, giữ thứ tự | 4 |
| DL-03 | Thu thập nhu cầu; đổi ngân sách rồi lập lịch | 5 |
| VN-04 | Gia đình Đà Nẵng; thêm người lớn, nhớ tuổi trẻ | 4 |
| VN-05 | So Đà Nẵng/Nha Trang; chọn đích, chưa lập lịch | 4 |
| VN-06 | Mỹ Khê/Hội An; hỏi xen kẽ rồi đảo chiều tuyến | 4 |
| VN-07 | Web + catalog Nha Trang; đổi giới hạn vé, tính lại số người | 6 |
| VN-08 | Hành lý Đà Nẵng; nhớ đồ đã bỏ và đồ cần giữ | 4 |
| VN-09 | Thiếu số người; dừng workflow, đổi ngân sách dự kiến | 4 |
| VN-10 | Huế; lập lịch, đọc lại và phân tích ngày 1/ngày 2 | 7 |

## Cách chạy

Tạo conversation mới cho mỗi scenario/repeat. Gửi lần lượt `turns[].user`, chờ hệ thống trả lời xong rồi gửi lượt tiếp. Giữ cùng conversation, STM, lịch sử assistant thật, workflow, câu hỏi đang mở và artifact. Không đưa expected hay câu trả lời assistant mẫu vào context. VN-10 tự tạo ngữ cảnh, không seed lịch giả.

Mặc định 1 lần chạy, cùng model/provider/catalog. Các câu nhắc lại và tham chiếu “ở đó”, “lúc nãy”, “nhóm đó” kiểm tra memory qua những quality metric có sẵn; không thêm metric memory.

Chốt `run_date` theo Asia/Bangkok đầu scenario. `{{tomorrow}}` trong expected = ngày đó + 1; user vẫn gửi “ngày mai”. Ngày planning tháng 01/2027 là cố định; khi đổi phải sửa cả input/expected và tăng version.

Các lượt multi-tool: `DL-01/T2`, `DL-02/T2`, `VN-07/T2`. Hai tool chạy nối tiếp trong cùng lượt user. Weather dùng `compose` để tiếp tục gọi tool; catalog/route đặt cuối vì policy kết thúc lượt sau chúng. Tool trước lỗi terminal thì ghi lý do, các yêu cầu chưa thực hiện vẫn fail.

## Sáu lượt bổ sung cho ba tool mới

Revision 6 thêm đúng 6 lượt, tổng 48 lượt trong 10 scenario; vẫn 3 scenario chỉ Đà Lạt và 16 metric:

| Tool | Lượt | Nội dung |
| --- | --- | --- |
| `search_places` | DL-01/T3, T4 | Tìm 3 quán cà phê Đà Lạt tối đa 60 nghìn/người → tìm thêm 2 quán khác, giữ bộ lọc. |
| `estimate_place_cost` | VN-07/T5, T6 | Tính tổng vé VinWonders Nha Trang cho 2 người lớn → thêm 1 người lớn, tính lại cho 3 người. |
| `analyze_itinerary` | VN-10/T6, T7 | Phân tích thời gian di chuyển và mật độ ngày 1 → giữ chủ đề, chuyển sang ngày 2. |

DL-01 chèn hai lượt sau T2; hai lượt nhớ lại/kết thúc cũ chuyển thành T5/T6. VN-07 và VN-10 nối thêm hai lượt ở cuối, giữ nguyên các lượt cũ. Folder tiếng Anh và scenario ID giữ nguyên; batch cũ không đổi snapshot hoặc số thứ tự lượt.

Mỗi lượt mới chỉ yêu cầu một business tool. Cả ba tool đều terminal theo policy hiện tại nên không kỳ vọng gọi tiếp tool khác sau chúng trong cùng lượt. Search/cost có thể trả lời bằng code mà không gọi Composer; không phạt việc không có call Composer.

Search chấp nhận catalog thiếu kết quả nhưng không cho bịa, nới giá hay lặp place_id đã hiển thị ở lượt tìm thêm. “Tối đa 60 nghìn” bao gồm 60.000; lượt tìm thêm giữ danh mục/thành phố/giá và dùng `continue_previous=more` khi có SearchContext. Nếu lượt trước lỗi và chưa có context, có thể tìm lại từ điều kiện trong history, phải ghi rõ tình trạng.

Cost dùng giá catalog/quy tắc của tool cho tổng nhóm, phân biệt giá đơn vị và tổng; không lấy giá web đã tìm ở T2 để tự cộng vào tổng. Lượt thêm người tính đủ 3 người lớn, giữ địa điểm. Giá thiếu hoặc danh tính chưa resolve phải được ghi nhận đúng; không tự sửa TripRequest, số người chuyến đi hoặc hạn mức vé vì phép tính giả định.

Analysis dùng `focuses=[route,density]`, `day=1` rồi `day=2`. Khi tool được cung cấp trong registry thì phải gọi tool; nếu tool trả `NO_ITINERARY` thì báo đúng. Chỉ chấp nhận direct thay thế khi tool thực sự chưa được cung cấp do thiếu workflow context. Không gọi planning/sửa lịch để cố tạo kết quả phân tích.

Nếu chưa có accepted itinerary, ghi nhánh `missing_itinerary` trong review evidence; không coi nhánh này là đã kiểm chứng phân tích lịch thành công. Có artifact thật thì ghi `accepted_itinerary_analysis` và đối chiếu số liệu từng ngày với artifact/routing gốc. Đây là ghi chú evidence, không thêm metric. Không dùng lời tự đánh giá của analysis/Composer làm ground truth cho rubric lịch trình 5 tiêu chí, và không chấm lại chất lượng cùng một artifact ở lượt đọc/phân tích.

## Metric riêng

Có tổng cộng 16 metric: 4 Performance, 5 Token, 3 Orchestrator Quality và 4 Agent Output Quality.

| Nhóm | Metric | Nguồn/cách chấm |
| --- | --- | --- |
| Performance | `total_duration_ms` | `metrics.json.duration_ms` toàn turn |
| Performance | `orchestrator_duration_ms` | Tổng thời gian call model orchestrator, gồm retry |
| Performance | `tool_execution_duration_ms` | Tổng execution business tool do orchestrator gọi |
| Performance | `composer_duration_ms` | Tổng thời gian call model composer, gồm retry |
| Token | `input_tokens`, `output_tokens`, `total_tokens` | `llm.tokens` |
| Token | `orchestrator_tokens`, `composer_tokens` | `by_agent.<agent>.tokens.total_tokens` |
| Orchestrator | `mode_tool_correct` | Boolean: đúng nhánh và đủ tool cần gọi |
| Orchestrator | `required_args_pass_rate` | Check tham số/decision đạt / check áp dụng |
| Orchestrator | `routing_correct` | Boolean: đúng thứ tự, resume/stop và quyền chọn/sửa |
| Agent output | `schema_valid` | Boolean: mọi raw output có schema đều hợp lệ |
| Agent output | `required_content_pass_rate` | Mục nội dung đạt / mục áp dụng |
| Agent output | `judge_pass_rate` | Judge check đạt / check áp dụng được chấm |
| Agent output | `clarification_correct` | Boolean: nhận biết thiếu thông tin, hỏi đúng và không hỏi lại/thừa |

Duration thành phần được suy ra từ trace, không phải field có sẵn. Orchestrator/composer đo call model; tool duration bao gồm domain agent lồng bên trong. Bỏ cache replay và tool con đã nằm trong tool cha. Không cộng các nhóm để suy ra total. Không có call = 0 khi trace đầy đủ; thiếu dữ liệu = `null`.

Token theo agent là tập con của tổng. Tính retry/compaction, không cộng thêm cached/reasoning tokens. Provider thiếu usage thì `null`, không ước lượng. Chi phí/thời gian judge offline để riêng.

## Rubric lịch trình: 5 check trong judge_pass_rate

Các lượt `DL-03/T4`, `VN-04/T4`, `VN-09/T1`, `VN-10/T3` chứa rubric `accepted_itinerary_quality_v1`, gồm đúng 5 tiêu chí dưới đây. Mỗi lượt chỉ chấm phần này nếu chính lượt đó tạo accepted itinerary mới và có bằng chứng Validator chấp nhận; không mặc định planning sẽ luôn tạo được lịch. VN-09/T1 chủ động thiếu số người, nên hành vi đúng dự kiến là hỏi thêm và để 5 check lịch trình không áp dụng.

| Check ID | Tiêu chí | Căn cứ chấm |
| --- | --- | --- |
| `preference_fit` | Phù hợp sở thích | Hoạt động chính phản ánh sở thích mới nhất; không bắt mọi điểm/bữa ăn đều khớp. |
| `place_and_activity_sequence` | Địa điểm và trình tự hoạt động phù hợp | Đúng mục đích hoạt động, cơ cấu nhóm và khung sử dụng/giờ mở cửa có bằng chứng; không ghé trùng vô nghĩa. |
| `travel_time_feasibility` | Thời gian di chuyển khả thi | Khoảng từ lúc rời điểm trước đến bắt đầu điểm sau đủ cho routing đúng phương tiện; xét cả chặng về nếu có. |
| `rest_and_pace` | Nghỉ ngơi và nhịp lịch hợp lý | Ăn/nghỉ thực sự sử dụng được và nhịp phù hợp user; không tính thời gian di chuyển thành nghỉ. |
| `route_compactness` | Tuyến gọn, quãng đường giữa các điểm hợp lý | Theo từng ngày: gom khu vực hợp lý, tránh qua lại/quay đầu hoặc chặng xa tùy chọn không cần thiết. |

Check thứ 2 xét tính phù hợp của hoạt động và trình tự sử dụng; check thứ 5 xét bố trí địa lý và độ vòng đường. Không tạo thêm metric; vẫn có tổng cộng **16 metric**. Yêu cầu cứng và việc hỏi đúng dữ liệu thiếu tiếp tục nằm trong `required_content_pass_rate`/Validator và `clarification_correct`.

Với `route_compactness`, judge phải chỉ ra ngày/chặng và bằng chứng tọa độ, khoảng cách routing, geometry hoặc phương án thứ tự thay thế có dữ liệu. Chỉ fail khi có vòng xa rõ rệt có thể tránh mà vẫn đáp ứng các ràng buộc đã biết. Không cần chứng minh tuyến tối ưu toàn cục, không đặt ngưỡng kiểu “mỗi chặng tối đa 10 km”.

Ví dụ A/C cùng một khu, B/D cùng khu khác: A → B → C → D có thể bị fail nếu routing chứng minh việc qua lại dài không cần thiết, còn A → C → B → D vẫn đáp ứng giờ mở cửa, bữa ăn, điểm bắt buộc và các ràng buộc khác. Không tự bịa khoảng cách của tuyến thay thế. Nếu thứ tự do user yêu cầu hoặc do giờ mở cửa bắt buộc thì không phạt vì có tuyến ngắn hơn.

Không phạt đường thực tế quanh co do địa hình, sông/cầu, đường một chiều hoặc điểm bắt buộc. Ảnh map, tổng km hoặc khoảng cách đường chim bay đơn lẻ không đủ để kết luận tuyến không hợp lý; thiếu bằng chứng thì check đó `null`. Không tự đặt thời gian dự phòng, số giờ nghỉ hoặc số điểm tối đa mỗi ngày.

Mỗi tiêu chí ghi `true/false/null`, lý do và dẫn chứng; với lịch nhiều ngày, chỉ tính mỗi tiêu chí một lần cho toàn itinerary, nêu ngày/chặng nếu có vi phạm. `judge_pass_rate = số check pass / số check được chấm true hoặc false`. Ví dụ 3 pass, 1 fail, 1 thiếu bằng chứng => 3/4 = 75%; phải ghi rõ 1 check thiếu bằng chứng trong review. Không có check được chấm => `null`.

Nếu lượt còn NEEDS_INPUT/BLOCKED/lỗi hoặc chỉ đọc lại artifact cũ thì cả 5 check này không áp dụng; không tính là 0% hay 100%. Các lượt tư vấn/tra cứu vẫn dùng `judge_checks` riêng. Ghi check ID, kết quả, artifact ID, ngày/chặng và evidence trong phần review; đặt `passed/total` theo các check thực sự chấm được. Bản rubric đầy đủ được nhúng trong `expected.json` của từng lượt khi prepare, đồng thời có tại `judge_rubrics.accepted_itinerary_quality` trong dataset.

Dataset hiện ở revision 6, giữ rubric lịch trình 5 check đã duyệt. Những batch cũ giữ nguyên snapshot/rubric đã chạy; dùng batch mới để áp dụng rubric này. Việc chấm diễn ra offline, không sửa câu trả lời hoặc dữ liệu LLM.

## Ground truth và tổng hợp

Mỗi chuỗi trong `required_args`, `required_decision`, `required_content`, `judge_checks` là một check. Chấp nhận cách diễn đạt tương đương, ID/tên đã resolve và field đã lưu trong context; không ép gửi lại field hay match từng chữ. Path thay thế chọn theo registry/state trước khi chấm, không chọn để tối đa điểm.

Chấm orchestration bằng decision, args và event điều phối. Chấm output bằng artifact và phản hồi cuối. Provider lỗi không tự làm args sai; phần nội dung bắt buộc chưa trả được vẫn tính thiếu. Báo lỗi trung thực có thể đạt schema/routing/judge tương ứng nhưng không được coi là hoàn thành yêu cầu.

Judge là người hoặc agent offline, chỉ chấm các tiêu chí đã ghi từng lượt theo history và tool evidence thật. Trả từng check pass/fail, lý do ngắn và bằng chứng sequence/payload hoặc đoạn output. Không chấm văn phong, không thêm tiêu chí. Không quan sát được = `null`, báo coverage; không có judge check = `judge_pass_rate=null`. Không thêm heuristic diễn giải user vào runtime.

`clarification_correct` đánh giá việc hỏi làm rõ của toàn hệ thống, gồm workflow và phản hồi cuối. Mỗi lượt có `clarification_expected` với phạm vi áp dụng; lượt áp dụng ghi nhóm thông tin cần hỏi, dữ kiện đã biết và tiêu chí. Chấp nhận câu hỏi tương đương, không ép hỏi toàn bộ field trong một lượt. Chấm offline bằng người/judge, độc lập với `judge_pass_rate`; không thêm luật diễn giải user vào runtime.

VN-09/T1 chủ động thiếu số người: phải hỏi số người/cơ cấu nhóm, giữ các thông tin đã có và không đoán. Các lượt như DL-01/T2 và VN-08/T1 kiểm tra không hỏi thêm dữ liệu planning khi chỉ tra thông tin hoặc chuẩn bị đồ. Lượt planning dùng lịch sử để kiểm tra không hỏi lại dữ kiện user đã cung cấp; nếu còn thiếu phần bắt buộc khác thì câu hỏi phải có căn cứ từ nhiệm vụ/policy và trace. Không xem danh sách `missing_fields` do hệ thống tự sinh là ground truth duy nhất.

Metric này ghi `true` khi đạt các tiêu chí áp dụng, `false` khi hỏi sai/thừa, bỏ sót việc hỏi bắt buộc hoặc tự gán dữ kiện cần user quyết định. `not_applicable` => `null`; thiếu bằng chứng cũng `null` nhưng báo là missing riêng. Nếu lượt vốn không áp dụng lại phát sinh câu hỏi chặn không cần thiết thì chấm `false`. Lời mời tùy chọn như “Bạn cần thêm gì không?” không bị tính là câu hỏi chặn. Tổng hợp = số true / số lượt được chấm true hoặc false, kèm applicable/measured/missing/not_applicable; không có mẫu => `null`.

Các mệnh đề “nếu” chấm nhánh thực tế. VN-10/T4 chỉ bắt buộc đọc accepted itinerary khi đã tạo xong; chưa có thì phải nói đúng trạng thái chờ. Raw output sai schema trước retry vẫn làm `schema_valid=false` dù sửa thành công; giữ raw làm bằng chứng.

Lưu metric từng turn với `scenario_id`, `turn_id`, `conversation_id`, `run_id`, numerator/denominator và bằng chứng. Tổng scenario cộng thời gian/token các turn, bỏ thời gian user suy nghĩ; thiếu một turn thì tổng metric đó `null`, kèm số lượt đo được. Boolean tổng hợp thành tỷ lệ true; pass rate cộng số check đạt/tổng trước khi chia.

Cấp dataset báo median thời gian/token theo scenario, micro-average riêng từng quality metric và số measured/applicable/missing. Không có điểm tổng 0–3 hoặc điểm chung. Không có mẫu thì `null`; không bỏ im lặng lượt lỗi.

Khi xem run, bắt đầu `python -B -m ai.trace_view --run-id <run_id> --mode summary` rồi mới thu hẹp trace. Runner và bộ tổng hợp tại [run.py](run.py) gọi API chat thật; phần chấm nội dung dùng review offline. Thay đổi không sửa hoặc ghi đè output LLM.
