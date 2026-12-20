# Báo cáo chuyển database development · 17/12/2026

> Trạng thái môi trường tại thời điểm ghi nhận; cấu hình hiện tại cần kiểm tra riêng. Schema trong code xem [Database](../architecture/Database.md).

Ngày 17/12/2026, Supabase development **BichNgan** đã được cập nhật đến
`20261217_chat_notifications`. Revision này bổ sung bảng `notifications` và
cột `conversations.trip_details` sau `20261216_workspace`. Dữ liệu từ **ThienNgan** được sao chép bổ sung sang đích,
giữ lại dữ liệu BichNgan có sẵn. Sau chuyển, đích có 900 địa điểm, 5 tài khoản
và hồ sơ, 30 cuộc trò chuyện và 283 tin nhắn. Supabase nguồn được truy cập chỉ đọc
và vẫn ở revision `20261130_profile_names_backfill`.

Đã sao lưu schema public/auth và dữ liệu của cả hai project trong
`backend/.local-backups/20261216T170758Z/`; thư mục này được bỏ qua bởi Git.
Luồng chuyển chép `auth.users`, `auth.identities` và các bảng ứng dụng có dữ liệu,
giữ UUID tài khoản. Phiên đăng nhập và cấu hình nhà cung cấp Auth không được chuyển.
Project BichNgan hiện bật email và chưa bật Google. Storage nguồn không có tệp.

Frontend `.env.local` và backend `backend/.env` hiện cùng trỏ BichNgan.
Đã kiểm tra API catalog và các thao tác chuyến/workspace/lưu địa điểm/chia sẻ trên
DB đích, rollback toàn bộ dữ liệu của lượt kiểm tra. Việc này chưa xác nhận tất cả
màn hình frontend đã nối API; Explore hiện còn dữ liệu viết sẵn.

