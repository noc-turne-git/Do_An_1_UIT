# Project evaluations

[Eval v1](v1/README.md) có dataset 10 đoạn chat / 48 lượt user, runner lưu trace từng khâu và bảng tổng hợp 16 metric. Revision 6 thêm 2 lượt cho mỗi tool `search_places`, `estimate_place_cost`, `analyze_itinerary`.

- [Dataset](v1/dataset.json)
- [Hướng dẫn chạy và chấm](v1/README.md)
- [Báo cáo gần nhất](v1/report.md)

Chạy từ repo root: `python -B -m evals.v1.run --prepare --batch preview` để tạo cấu trúc/bảng chưa chạy mà không gọi API hoặc LLM. Khi được yêu cầu chạy thật, dùng `python -B -m evals.v1.run --batch run-001`: runner mặc định đăng nhập `demo@example.com` với mật khẩu demo đã được chỉ định, đọc cấu hình Supabase từ `backend/.env` và gọi backend local cổng 8001. Prepare/report không đăng nhập hoặc chạy dataset.
