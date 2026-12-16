# Tài liệu dự án

Đọc theo công việc đang làm; không cần đọc toàn bộ docs trước mỗi lần sửa code.

| Bạn cần biết gì? | Tài liệu |
| --- | --- |
| Cài đặt, cấu hình và chạy dự án | [README gốc](../README.md) |
| Hệ thống và luồng AI hoạt động thế nào; sửa ở đâu | [Architecture](architecture/Architecture.md) |
| Bảng, quan hệ, sở thích và cách lưu dữ liệu | [Database](architecture/Database.md) |
| Quy tắc hỏi lại và quyền chọn điểm đến | [Clarification policy](ai/CLARIFICATION_POLICY.md) |
| Solver và cách chạy Planning độc lập | [Planning Engine](ai/PLANNING_ENGINE.md) |
| API hội thoại | [Chat](api/CHAT.md) |
| API hồ sơ, catalog, chuyến đi, workspace và chia sẻ | [Workspace](api/WORKSPACE.md) |
| Test, fixture và lịch trình mẫu | [Testing](testing.md) |

Database mô tả bản schema trong code đang phát triển, **chưa đưa lên Supabase chính**.
Không coi tài liệu là xác nhận schema của database từ xa.

Architecture giữ luồng và trách nhiệm; Database giữ cấu trúc dữ liệu; API giữ
request/response. Khi sửa một phần, cập nhật trang đang sở hữu nội dung đó,
dẫn link từ trang khác thay vì chép lại. Quy tắc nghiệp vụ chi tiết nằm ở policy;
các tính năng planned phải được đánh dấu, không viết như đã triển khai.
