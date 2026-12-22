# Tài liệu dự án

Đọc theo công việc đang làm; không cần đọc toàn bộ docs trước mỗi lần sửa code.

| Bạn cần biết gì? | Tài liệu |
| --- | --- |
| Cài đặt, cấu hình và chạy dự án | [README gốc](../README.md) |
| Hệ thống và luồng AI hoạt động thế nào; sửa ở đâu | [Architecture](architecture/Architecture.md) |
| Bảng, quan hệ, sở thích và cách lưu dữ liệu | [Database](architecture/Database.md) |
| Quy tắc hỏi lại và quyền chọn điểm đến | [Clarification policy](ai/CLARIFICATION_POLICY.md) |
| Hợp đồng dữ liệu và Constraint Planner | [Planning contracts](ai/PLANNING_CONTRACTS.md) |
| Solver và cách chạy Planning độc lập | [Planning Engine](ai/PLANNING_ENGINE.md) |
| Chạy Agent B với Qwen trên clone catalog local | [Agent B Qwen local](ai/AGENT_B_QWEN_LOCAL.md) |
| API hội thoại | [Chat](api/CHAT.md) |
| Short-term Memory, cấu hình và bộ kiểm thử | [Short-term Memory](ai/SHORT_TERM_MEMORY.md) |
| Saved Places qua chat, xác nhận và Long-term Memory | [Long-term Memory](ai/LONG_TERM_MEMORY.md) |
| API hồ sơ, catalog, chuyến đi, workspace và chia sẻ | [Workspace](api/WORKSPACE.md) |
| Test, fixture và lịch trình mẫu | [Testing](testing.md) |

Database mô tả bản schema trong code đang phát triển, **chưa đưa lên Supabase chính**.
Không coi tài liệu là xác nhận schema của database từ xa.

Architecture giữ luồng và trách nhiệm; Database giữ cấu trúc dữ liệu; API giữ
request/response. Khi sửa một phần, cập nhật trang đang sở hữu nội dung đó,
dẫn link từ trang khác thay vì chép lại. Quy tắc nghiệp vụ chi tiết nằm ở policy;
các tính năng planned phải được đánh dấu, không viết như đã triển khai.

## Báo cáo và lịch sử

Báo cáo kiểm thử, khảo sát, nghiệm thu và thiết kế cũ nằm trong
[docs/reports](reports/README.md). Số liệu và trạng thái ở đó chỉ áp dụng cho
đợt ghi nhận; dùng các tài liệu phía trên để đọc thiết kế hiện tại.
