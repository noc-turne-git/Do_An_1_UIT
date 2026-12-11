# Kiểm thử lưu và xem lịch trình

Dùng một project Supabase dành cho dev/test đã có schema hiện tại. Cấu hình `backend/.env` với `DATABASE_URL`, `SUPABASE_URL` và `SUPABASE_PUBLISHABLE_KEY`, rồi trỏ `.env.local` của frontend tới cùng project. Xem [hướng dẫn chạy ứng dụng](../../README.md) và [thiết lập database](../../backend/supabase/README.md).

## Seed và mở chuyến đi

Từ thư mục gốc, sau khi kích hoạt Python environment của dự án:

```powershell
$env:SAMPLE_ITINERARY_PASSWORD = '<mật khẩu bạn chọn cho tài khoản test>'
# Lần đầu, nhập legacy service_role key của project dev/test trong shell backend.
$env:SUPABASE_SERVICE_ROLE_KEY = '<legacy service_role key>'
python -m backend.scripts.seed_sample_itinerary
```

Đăng nhập frontend với email `itinerary-test@example.com` và mật khẩu đã đặt trong `SAMPLE_ITINERARY_PASSWORD`. Các lần seed sau dùng lại mật khẩu này. Giữ service role key ở shell backend và bỏ biến khỏi shell sau khi seed nếu cần. [Supabase Auth Admin](https://supabase.com/docs/reference/python/auth-admin-createuser)

Mở URL mà script in ra, mặc định là `http://localhost:5173/trips/10000000-0000-4000-8000-000000000001`. Trang chi tiết dùng `GET /api/v1/trips/{trip_id}` và `GET /api/v1/trips/{trip_id}/itinerary`, gửi bearer token của tài khoản đang đăng nhập. Endpoint lịch trả phiên bản lưu mới nhất của chuyến đi và tên địa điểm từ bảng `places`. Danh sách Trips hiện lấy dữ liệu cục bộ, nên dùng URL trực tiếp cho chuyến đi đã seed.

Script dùng cùng repository với luồng lập lịch để ghi artifact và các bảng chi tiết. Bản ghi `workflow_requests` cung cấp liên kết khóa ngoại cho artifact. Khi chạy lại với cùng fixture, script trả lại cùng ID của lịch.

## Test tự động

Đặt `TEST_DATABASE_URL` tới một PostgreSQL local trống, dùng riêng cho test và có tên DB chứa `test`. Fixture pytest tạo schema và các user giả lập trong DB đó. Test dùng auth dependency override cho chủ chuyến đi và tài khoản khác.

```powershell
python -m pytest backend/tests/test_database.py -k seeded_itinerary -q
npm --prefix frontend test -- saved-itinerary.test.tsx
```

## Checklist trình duyệt

1. Seed hai lần và xác nhận cả hai lần trả cùng URL và ID artifact. Đăng nhập với tài khoản test và mở URL.
2. Đối chiếu [lịch](../../shared/samples/itinerary.json) và [tên địa điểm](../../shared/samples/itinerary_places.json). Có đúng ba ngày, lần lượt 6, 1 và 2 hoạt động. Ngày đầu bắt đầu với **Hồ Xuân Hương** lúc **08:00–08:50**. **Vườn hoa Thành phố Đà Lạt** hiển thị giờ đến **09:10** và giờ bắt đầu **09:15**.
3. Thu hẹp cửa sổ. Kiểm tra dòng tên dài và đoạn ghi chú xuống dòng, tên giữ dấu tiếng Việt và hoạt động có thời gian di chuyển `null` không hiện nhãn thời gian di chuyển.
4. Reload ngay trên URL chuyến đi. Trong Network, kiểm tra endpoint lịch trả `200` và giao diện vẫn có cùng ngày, giờ, tên và ghi chú. Có thể đăng nhập tài khoản khác để xác nhận endpoint lịch trả `404`.
