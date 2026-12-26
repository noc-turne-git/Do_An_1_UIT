# Short-term Memory của Travelio

Memory thuộc từng `conversation_id` và dùng được cho chat thường, tài khoản và khách. Nguồn chính thức của việc lập lịch vẫn là TripRequest, workflow, artifact và catalog. Summary cung cấp ngữ cảnh hội thoại, còn việc kiểm tra quyền, xác thực tham chiếu và thực thi thao tác thuộc các đường hiện có.

## Kế hoạch ST1–ST8

| Task | Phạm vi đã thống nhất | Kiểm chứng |
| --- | --- | --- |
| ST1 | Pydantic, JSONB `rolling_summary`, `summary_upto_seq`, `memory_seq` và migration | Backfill tin cũ, cursor ban đầu, sequence của tin mới |
| ST2 | Repository theo conversation, đọc lượt hoàn chỉnh và metadata receipt, ghi cursor có điều kiện | Cửa sổ 6 lượt, batch theo thứ tự, CAS và đối chiếu phạm vi |
| ST3 | Rolling Summary, prompt, incremental compaction, kiểm tra nguồn và trạng thái | Schema, UTF-8, nguồn giả, trạng thái pending, retry, timeout và batch quá lớn |
| ST4 | Nối Chat Context Manager và Chat API vào luồng lưu hiện tại | Chat thường, replay, quyền truy cập và checkpoint/resume |
| ST5 | Context Builder chọn từng nhóm và từng mục summary | Thứ tự ưu tiên, lượt nguyên vẹn, soft budget, hard budget và model budget |
| ST6 | Nối TurnContext, Orchestrator, Agent Harness và giới hạn Composer | Provider giả lập qua runtime thật, bao gồm tool và validation feedback |
| ST7 | Kiểm thử offline và regression | Suite Python, PostgreSQL cô lập, suite frontend |
| ST8 | Trace, metrics, cấu hình, kiến trúc và kịch bản live | Dữ liệu metrics theo lượt và hướng dẫn tái lập |

Đối chiếu nhóm 34 qua `agent/src/memory.py`, `agent/src/summary.py`, `agent/src/context.py`, `agent/tests/test_memory.py` và `agent/tests/test_context.py`. Travelio áp dụng cách tiến cursor theo lượt hoàn chỉnh, giữ lịch sử gốc, giữ trạng thái có bằng chứng và chọn từng nhóm theo budget. Provenance dùng sequence tin nhắn và receipt của Travelio.

## Dữ liệu và luồng

`RollingSummary` có đủ năm danh sách `user_needs`, `verified_facts`, `actions_taken`, `pending_actions`, `next_steps`. Mỗi `SummaryItem` có `text`, `source_seqs` và hai trường có thể là null `reference_id`, `status`. Mỗi mục mới trích sequence của batch hiện tại. Mục được giữ từ summary trước giữ nguyên provenance. Dữ kiện xác minh phải khớp văn bản bằng chứng từ receipt đã ràng buộc với đúng lượt. Bằng chứng catalog hỗ trợ danh tính và thông tin giờ/giá khi dữ liệu đã xác minh. Thiếu bằng chứng thì mục tương ứng có thể để trống. Tình trạng nghiệp vụ hiện tại vẫn lấy từ dữ liệu chính thức.

```mermaid
flowchart TD
    API[Chat API] --> Lock[Quyền, khóa conversation, receipt]
    Lock -->|Replay| Receipt[Phản hồi đã lưu]
    Lock -->|Resume checkpoint| Graph[Workflow hiện có]
    Lock -->|Lượt mới qua Orchestrator| Context[Chat Context Manager]
    Context --> Repo[Conversation Memory Repository]
    Repo --> DB[(Messages, receipts, rolling summary và cursor)]
    Context --> TC[TurnContext và dữ liệu nghiệp vụ tùy chọn]
    TC --> Harness[Orchestrator và Agent Harness]
    Harness --> Builder[Context Builder trên từng model request]
    Builder -->|Đủ ngưỡng hoặc vượt budget| Summary[Summarizer qua Agent Harness]
    Summary -->|Hợp lệ| Builder
    Summary -->|Lỗi| Builder
    Builder --> Model[Model và Business Tools hiện có]
    Model --> Router[Response Router và Composer]
    Router --> Store[Lưu assistant, receipt và CAS summary]
    Graph --> Store
    Store --> DB
```

Repository tìm lượt hoàn chỉnh bằng cặp user/assistant liền kề trong cùng hội thoại. Sequence toàn cục có thể có khoảng trống. Cursor là sequence của assistant cuối cùng được compact. Migration điền sequence theo `created_at, message_id`, còn API lịch sử tiếp tục trả nội dung tin nhắn gốc.

Ngoài sáu lượt recent, Repository giữ tối đa sáu lượt cũ hơn có tham chiếu
nghiệp vụ trong receipt và còn nằm sau cursor. Khi cursor tiến qua một lượt,
summary chịu trách nhiệm giữ phần ngữ cảnh cũ đó.

Chat API đọc memory sau quyền và kiểm tra revision. Orchestrator có tối đa một cơ hội compaction mỗi lượt. Với ít hơn chín lượt, batch chỉ chạy sớm khi phần hội thoại vượt mục tiêu mềm và các lượt cũ chiếm ít nhất 8 KiB, đồng thời giữ lại ít nhất lượt hoàn chỉnh mới nhất. Không gọi Summarizer khi riêng prompt, tool và dữ liệu nghiệp vụ đã vượt giới hạn cứng, vì tóm tắt không giúp được. Sau một lần compaction lỗi, hội thoại chờ thêm ba lượt mới rồi mới thử lại; trạng thái chờ này nằm trong bộ nhớ của từng tiến trình backend. Nếu batch không vừa input budget của Summarizer, runtime thử tiền tố ngắn hơn theo lượt hoàn chỉnh trước khi gọi model. Lượt reply được checkpoint xử lý trực tiếp và replay receipt dùng đường hiện có. Lần kế tiếp đi qua Orchestrator sẽ xét compaction.

Harness chỉ gửi kết quả validation hợp lệ sang runtime. Kết quả lỗi được lưu trong trace và phản hồi kiểm tra gửi lại chính Summarizer tối đa một lần. Khi timeout, lỗi thực thi, hết retry hoặc không có batch vừa budget, chat dùng summary cũ cùng lựa chọn history vẫn vừa budget. Summary mới và cursor được ghi cùng giao dịch hoàn tất assistant và receipt bằng cập nhật có điều kiện trên cursor đã đọc. Kết quả ghi từ lượt lỗi thời bị bỏ qua.

## Cấu hình và budget

Context Builder ưu tiên cặp user/assistant hoàn chỉnh gần nhất trước evidence và summary để câu trả lời ngắn còn ngữ cảnh câu hỏi. Nếu riêng dữ liệu bắt buộc của lượt đã vượt mục tiêu mềm, cặp gần nhất vẫn được giữ khi còn trong giới hạn byte cứng và model window. Cặp quá lớn không được cắt hoặc viết lại để vừa budget.

| Mục | Giá trị |
| --- | --- |
| `CHAT_MEMORY_ENABLED` | `true` mặc định, có thể tắt ở backend |
| `CHAT_MODEL_CONTEXT_TOKENS` | `131072` mặc định, đặt theo context window của model đang chạy |
| Recent History | 6 lượt hoàn chỉnh trước câu hiện tại |
| Batch và ngưỡng | Tối đa 3 lượt mỗi đợt, khi có ít nhất 9 lượt chưa compact, hoặc khi vượt mục tiêu mềm và các lượt cũ chiếm ít nhất 8 KiB |
| Số đợt | Tối đa 1 mỗi lượt đi qua Orchestrator |
| Summary | Tối đa 4.096 UTF-8 bytes trên toàn bộ JSON |
| `CHAT_SUMMARIZER_CALL_TIMEOUT_SECONDS` | 10 giây tối đa mỗi lần gọi mặc định, 20 giây tổng cộng nếu cần validation retry |
| Summarizer | Tối đa 1.200 output token, 1 validation retry, 0 tool call |
| Context | Mục tiêu mềm 48 KiB trên phần hội thoại (không tính system prompt, tool và output schema), giới hạn cứng mặc định của Harness 256 KiB trên toàn bộ payload gửi provider, kiểm tra model window có chừa output token |

Nếu đủ chỗ, giữ tất cả nhóm có sẵn. Khi vượt budget, giữ system prompt, tool schemas, tin hiện tại, tool calls/results và validation feedback. Business context cần thiết được giữ cùng các phần bắt buộc. Phần còn lại lần lượt ưu tiên lượt có tham chiếu nghiệp vụ, các mục summary và rồi các lượt recent từ mới đến cũ. Summary được chọn theo thứ tự `verified_facts` → `pending_actions` → `user_needs` → `next_steps` → `actions_taken`. Loại từng lượt hoặc từng mục nguyên vẹn. Nếu riêng phần bắt buộc vượt mục tiêu mềm, request chỉ được gửi khi còn trong giới hạn cứng và model window. Ước lượng trước lúc gửi đo đúng payload mà adapter gửi (`ai/agents/llm/payload.py`), không gồm output schema của tool. `ai/agents/llm/tokens.py` đếm bằng tokenizer `tiktoken` của model và cộng 2.560 token dự phòng cho phần provider tự thêm. Vocabulary được nạp ở luồng nền, lần đầu trên mỗi máy cần mạng để tải. Khi chưa có tokenizer, hệ thống tính hai ký tự ASCII hoặc một byte UTF-8 khác là một token. Trường `token_estimator` trong trace cho biết cách đã dùng, còn token usage trong trace lấy từ provider khi có.

Nhánh `information` được Orchestrator trả lời trực tiếp bằng `reply`, dùng snapshot sau
compaction và Context Builder như các lượt Orchestrator khác. Composer chỉ nhận `purpose`,
`response_instruction`, `status`, `facts`, `warnings`; không nhận nội dung tin nhắn,
history hoặc rolling summary. Các nhánh tổng hợp kết quả nghiệp vụ, thông tin cập nhật
và trả lời địa điểm dùng facts từ tool tương ứng.

## Kiểm thử và theo dõi

ST1–ST8 đạt kiểm thử offline trên PostgreSQL cô lập. Bản kết quả JUnit nằm trong
`.pytest_cache/travelio-stm-offline-final.xml` và `.pytest_cache/travelio-stm-targeted.xml`.

| Lần chạy | Kết quả |
| --- | --- |
| Python offline với đủ bốn database test cục bộ | PASS 1.107 test và 18 subtest. Hai ca live được lọc. SQLAlchemy báo một cảnh báo introspection kiểu `vector`. |
| Regression tập trung vào memory, chat, catalog, checkpoint và agent | PASS 70/70 |
| Frontend với `--maxWorkers=2` | PASS 155/155. Lần chạy đầu timeout ở một test chat. |
| Build frontend | PASS. Vite ghi cảnh báo kích thước chunk và dynamic import. |

Dùng PostgreSQL có pgvector ở loopback với database mới, tên chứa `test`. Pytest tự tạo scaffold Supabase tối thiểu và chạy migration từ baseline. Dùng database riêng cho mỗi lần chạy suite có fixture `database`.

```powershell
$env:TEST_DATABASE_URL = 'postgresql://travelio_test:travelio_test@127.0.0.1:55472/travelio_stm_test'
python -B -m pytest -q ai/tests/test_chat_memory.py ai/tests/test_chat_context_budget.py backend/tests/test_conversation_memory.py
python -B -m pytest -q -ra
npm --prefix frontend test
```

Để chạy đủ các regression PostgreSQL, cấp thêm ba database trống riêng trên
cùng instance test qua `INTERACTION_TEST_DATABASE_URL`, `IMPORT_TEST_DATABASE_URL`
và `HOTEL_TEST_DATABASE_URL`. Ca live tiếp tục được lọc theo cấu hình pytest.
Có thể tái lập luồng chat 14 lượt, xung đột và replay với
`python -B -m pytest -q -k test_chat_compacts_multiple_batches`.

Áp dụng migration trước khi khởi động bản backend này, kể cả khi tắt memory. Để nâng cấp database dev cô lập đã có schema Travelio, đặt `DATABASE_URL` trỏ đúng instance dev rồi chạy `alembic -c backend/alembic.ini upgrade canonical@head`. Backfill ghi metadata sequence lên bảng messages, vì vậy thời gian DDL và khóa tăng theo số tin nhắn.

Tra lượt qua `X-Trace-Run-ID` bằng `python -B -m ai.trace_view --run-id <run_id> --mode summary`. Lọc `--step chat.memory` để xem tải nguồn, compaction và persistence. Lọc `--step chat.context_budget` để xem số byte trước/sau chọn, ước lượng tokens và nhóm bị bỏ. Chế độ `--mode metrics` có `memory.contexts`, `memory.compactions`, `memory.persistence`, số lần compaction, context bytes lớn nhất và usage của `rolling_summarizer`. Trạng thái `staged` cần đọc cùng kết quả commit của giao dịch request. Trace JSONL và payload gốc tiếp tục được ghi đầy đủ.

### Kịch bản live chờ xác nhận

1. Chat thường bằng tiếng Việt với một sở thích ở lượt đầu. Gửi thêm đến lượt 10 và 13, rồi hỏi lại sở thích. Đối chiếu history, các batch không chồng nhau, cursor và câu trả lời trong trace.
2. Tra cứu một địa điểm có giờ mở cửa được xác minh và một địa điểm thiếu xác minh. Đẩy các lượt qua cửa sổ recent. Kiểm tra chỉ dữ kiện có receipt phù hợp nằm trong `verified_facts`, và truy vấn mới cần xác minh lại dữ kiện có thể đổi.
3. Bắt đầu lập lịch, nhận câu hỏi mở, reload, trả lời theo question ID hiện hành và replay cùng input ID. So sánh TripRequest, checkpoint, số lần chạy tool, receipt và revision.
4. Dùng provider test có thể mô phỏng timeout hoặc JSON sai cho Summarizer. Kiểm tra chat vẫn trả lời trong budget, receipt được lưu, cursor cũ còn nguyên và batch được xét lại ở lượt tiếp theo.
5. Gửi các tin Unicode dài quanh ngưỡng 48 KiB. Kiểm tra thứ tự nhóm được giữ, các lượt nguyên vẹn, thông tin hiện tại được bảo toàn và request vượt giới hạn cứng dừng trước provider.
6. Gửi hai request cùng revision khi compaction đang chạy. Kiểm tra phản hồi cho lượt xung đột, cursor chỉ tiến một lần và reload vẫn đọc đủ lịch sử.

Chất lượng tóm tắt tiếng Việt và mức tương thích thực tế của provider cần live test. Khi một lượt cũ quá lớn đối với Summarizer, cursor có thể dừng tại lượt đó. Context Builder tiếp tục chọn dữ liệu vừa budget và trace ghi lỗi. Các receipt cũ cung cấp những trường chính thức đã lưu tại thời điểm đó.

## Tệp bàn giao

| Nhóm | Tạo mới | Chỉnh sửa |
| --- | --- | --- |
| Schema, memory và context | `ai/schemas/chat_memory.py`, `ai/orchestration/summary.py`, `ai/orchestration/rolling_summary.py`, `ai/orchestration/context_builder.py`, `ai/prompts/summarizer.py` | `ai/orchestration/context.py`, `ai/orchestration/llm_orchestrator.py`, `ai/orchestration/response_router.py`, `ai/orchestration/place_response.py`, `ai/orchestration/composer.py`, `ai/workflows/turns.py` |
| Harness và cấu hình | | `ai/agents/llm/__init__.py`, `ai/agents/runtime/harness.py`, `ai/schemas/runtime.py`, `ai/config.py`, `backend/.env.example` |
| Chat API và PostgreSQL | `backend/app/repositories/conversation_memory.py`, `backend/alembic/versions/20261221_chat_memory.py` | `backend/app/api/chat.py`, `backend/app/services/chat_context.py`, `backend/app/db/models.py` |
| Metrics và kiểm thử | `ai/tests/test_chat_memory.py`, `ai/tests/test_chat_context_budget.py`, `backend/tests/test_conversation_memory.py` | `ai/trace_metrics.py`, `ai/tests/test_trace_metrics.py`, `backend/tests/conftest.py`, `backend/tests/test_database.py`, `backend/tests/test_chat_place_context.py` |
| Tài liệu | `docs/ai/SHORT_TERM_MEMORY.md` | `docs/README.md`, `docs/architecture/Architecture.md`, `docs/architecture/Database.md` |
