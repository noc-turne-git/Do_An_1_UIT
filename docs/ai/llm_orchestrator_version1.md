# LLM Orchestrator phiên bản 1 — baseline trước thay đổi

Tài liệu ghi lại kiến trúc đang có trước khi triển khai `response_instruction` và
`get_travel_information` (24/12/2026).

## Flow

Chat API → Context Manager → `orchestrate` → AgentHarness → ToolRegistry/ToolExecutor
→ Response Router → phản hồi trực tiếp, Question Builder hoặc Composer.

`backend/app/api/chat.py` lắp catalog reader, PlaceIdentityResolver và adapter favorite.
`ai/orchestration/llm_orchestrator.py:orchestrate` tạo TurnContext, kiểm tra câu trả lời
khớp câu hỏi đang mở, chuẩn bị catalog điểm đến và đăng ký handler theo lượt.
Harness chọn một tool mỗi bước: tối đa 4 bước, 3 tool call, một lần ghi planning
thành công; cho sửa lỗi validation tối đa một lần bằng feedback có cấu trúc.

## Input, output và trách nhiệm

| Thành phần | Input | Output và trách nhiệm |
| --- | --- | --- |
| Context Manager / TurnContext | Nội dung, history, request, workflow, câu hỏi, reference, memory | Context đã kiểm tra quyền và liên kết; `model_input()` cho Orchestrator |
| Context Builder | Model request và memory | Chọn history/summary theo budget trước từng request; giữ context nghiệp vụ và feedback |
| Rolling summary | Các lượt cũ và summary đã lưu | Candidate summary/cursor; repository commit khi hoàn tất chat |
| Orchestrator | System prompt, context, schema tool, tool exchange | ToolCall hoặc FinishDecision `{kind, focus, reply}`; focus tối đa 500 ký tự, reply chỉ có với conversation |
| Tool registry | Handler được lắp theo lượt | plan_trip, recommend_destination, get_place_details, estimate_route, estimate_place_cost, search_places, analyze_itinerary, manage_favorite_places |
| Planning workflow | PlanTripArgs và trạng thái đã lưu | PlanTripResult, TurnResult; sở hữu cập nhật request, checkpoint, lịch và câu hỏi |
| Place resolver / reader | Selector, reference, fields | Danh tính xác minh hoặc lựa chọn/thiếu dữ liệu; đọc dữ kiện catalog |
| Response Router | AgentResult, kết quả tool, context | Chọn đúng một đường phản hồi; ưu tiên câu hỏi/trạng thái/lỗi nghiệp vụ |
| Question Builder | PendingQuestion đã lưu | Render câu hỏi bằng code; không gọi Composer |
| Composer | purpose, user_text, focus, status, facts, warnings; history khi information; rolling_summary qua Context Builder | ComposerOutput.text; chỉ diễn đạt, không gọi tool hay ghi nghiệp vụ |

`conversation` trả nguyên văn reply đã qua schema. `information` gọi Composer để
tư vấn kiến thức chung hoặc nhắc lại context. Nhánh này dùng snapshot memory sau
compaction với Context Builder của Composer; khi không có memory dùng bốn mục history cuối.
`compose_results` tổng hợp kết quả đã chấp nhận; `destination_next_step` dùng câu hỏi
bằng code khi đã xác định điểm đến. Các lỗi, trạng thái chờ, favorite và route có
đường phản hồi trực tiếp bằng code.

Với catalog, Router dựng thẻ bằng code. Nếu có answer_focus hoặc batch có địa điểm
FOUND, Composer nhận purpose/focus/facts catalog và viết đoạn trả lời dưới thẻ.
Question Builder và Composer không sở hữu trạng thái workflow.

## Giới hạn phiên bản 1

Chưa có handler `get_travel_information`, Open-Meteo hoặc Tavily. Không có nguồn
dự báo thời tiết/sự kiện trực tiếp. Composer information nhận cả nội dung và memory
để tự xác định câu trả lời; focus chỉ mô tả chủ đề, chưa mang đủ yêu cầu trình bày.

Nguồn code: `ai/orchestration/{llm_orchestrator,context,context_builder,rolling_summary,
response_router,composer,orchestrator_contracts,tool_policy}.py`, `ai/tools/registry.py`,
`ai/prompts/{orchestrator,composer}.py`, `backend/app/services/place_identity_resolver.py`.
