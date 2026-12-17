# Context and tool output

- Before investigating behavior across modules, consult `docs/architecture/Architecture.md` for entry points, ownership boundaries, and the first file/function to read for the symptom. Follow its links only when the issue needs deeper policy or workflow detail.
- Update architecture documentation only when the implemented architecture or ownership boundaries actually change; ordinary fixes and new investigation findings do not require a documentation edit.
- IDE-provided open-file snippets and selections may be incidental. Use those relevant to the task; avoid reprinting attached logs. IDE attachment controls belong in the Codex composer, not in these instructions.
- For workflow investigations, start with `python -B -m ai.trace_view --run-id <run_id> --mode summary`. Narrow with `--step` or `--agent`, then use `--mode verbose` or inspect referenced payloads when needed. Preserve event sequence numbers and payload paths for follow-up.
- Scope `rg` searches to relevant files or modules. Locate symbols, then read complete relevant functions/classes and their callers or dependencies as needed. Avoid unscoped recursive searches through dependencies, build/database artifacts, generated schemas, or all conversation logs.
- Reduce output at the command: select JSON fields, aggregate records, filter searches, or paginate results. Return locations and omitted-result counts when available. If output is truncated, retrieve the missing relevant portion before concluding.
- Reuse sufficient information from unchanged code already read in the session. Read again when files change, comparison is necessary, or evidence is incomplete.
- These are starting strategies, not hard limits on files, lines, reads, or tool calls. Expand to full source files and raw logs whenever the investigation requires them.
- Context optimization must preserve raw-log recording. Do not change the Codex model, reasoning effort, or `tool_output_token_limit` without explicit authorization.

## Preserve the existing UI

- Keep the existing layout, styling, controls, and visual interactions when changing data sources or behavior. Do not restyle, remove, replace, or rearrange existing UI without the user's explicit permission.
- New display fields may be added using the existing design. Preserve the layout for missing data and keep sample values out of real user views.

## Quy định khi viết và sửa code liên quan đến LLM

- Áp dụng trước mỗi lần viết mới, sửa lỗi hoặc refactor code xử lý đầu ra LLM.
- Code chỉ được kiểm tra kiểu dữ liệu, sự phù hợp với schema, mâu thuẫn giữa các trường và giới hạn đã quy định. Danh sách ID hợp lệ thuộc schema của câu hỏi đang mở. Code không được diễn giải lại câu người dùng để chấm cách LLM hiểu.
- Code không được tự sửa, thay thế hoặc ghi đè câu trả lời hay giá trị LLM trả về. Việc phát hiện lỗi kiểm tra hoặc nhận yêu cầu sửa lỗi chung không cấp quyền sửa đầu ra. Nếu cần ngoại lệ, phải trình bày hành vi, dữ liệu bị tác động và lý do để người dùng duyệt trước. Chỉ triển khai trong phạm vi đã được duyệt.
- Khi đầu ra vi phạm một trong bốn loại kiểm tra, giữ đầu ra gốc trong trace và dừng thực thi dữ liệu đó. Gửi lỗi có cấu trúc và ngữ cảnh liên quan về chính agent đã tạo đầu ra, tối đa một lần trong lượt. Kiểm tra kết quả mới trước khi ghi dữ liệu. Nếu thiếu thông tin, agent có thể yêu cầu hỏi người dùng.
- Khi hết lượt thử hoặc có lỗi thực thi, bộ định tuyến phản hồi báo lỗi và giữ trạng thái đã lưu. Composer chỉ diễn đạt kết quả hợp lệ. Nếu lỗi nằm ở bộ kiểm tra, sửa bộ kiểm tra.
- Sau mỗi lần code, báo người dùng những gì đã thay đổi, cách kiểm chứng và kết quả. Nếu chưa kiểm chứng, phải nêu rõ. Báo code có sửa đầu ra LLM hay không. Nếu có, nêu hành vi và phạm vi đã được duyệt.
