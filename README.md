# Travel Planning

Ứng dụng lập kế hoạch du lịch dùng React/TypeScript, FastAPI, LangGraph, PostgreSQL/Supabase và CP-SAT.

Đọc [Architecture](docs/architecture/Architecture.md) để hiểu luồng hệ thống,
[Database](docs/architecture/Database.md) để hiểu dữ liệu, hoặc [mục lục docs](docs/README.md) để chọn phần cần đọc.

## Cài đặt

Chạy các lệnh dưới đây từ thư mục gốc với Python 3.11+ và Node/npm:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ./shared -e './ai[planning,test]' -e './backend[test]'
npm --prefix frontend install
```

Nếu chưa có cấu hình, sao chép `.env.example` thành `.env.local` ở gốc và
`backend/.env.example` thành `backend/.env`. Giữ cấu hình hiện có nếu các file đã tồn tại.

| Nơi cấu hình | Biến cần dùng |
| --- | --- |
| `.env.local` | `VITE_SUPABASE_URL`, `VITE_SUPABASE_PUBLISHABLE_KEY`; để trống `VITE_API_BASE_URL` khi dùng proxy local. |
| `backend/.env` | `DATABASE_URL`, `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY`. |
| AI trong `backend/.env` | `LLM_PROVIDER=openai`, `OPENAI_MODEL`, `OPENAI_API_KEY`; catalog, embedding và nhà cung cấp giá theo các biến trong file mẫu. |

Database phát triển cần schema phù hợp [Database.md](docs/architecture/Database.md),
Supabase Auth và extension `vector`. Cấu hình biến môi trường
không tự đồng bộ schema. Khi phát triển, Frontend, Backend và AI
dùng chung DB local; Supabase dùng để đăng nhập. Xem [nguồn catalog](docs/architecture/Database.md#nguồn-catalog-và-đồng-bộ).

Publishable/anon key dùng xác minh token qua Supabase Auth. `DATABASE_URL` là kết nối
SQL phía server. Service role key không được đưa vào frontend hoặc dùng thay key xác minh token.

## Chạy dự án

Khởi động cả frontend và backend:

```powershell
npm run dev:all
```

Mặc định lệnh này khởi động Docker Ollama CPU với `qwen3-embedding:0.6b`, PostgreSQL
local chứa vector Qwen, kiểm tra catalog và warmup model rồi mở backend 8001, frontend 5173.
Lần đầu có thể cần tải image/model và tạo vector; các lần sau dùng lại volume đã có.
Catalog nguồn phải được cấu hình trước khi tạo clone lần đầu; xem
[hướng dẫn Qwen local](docs/ai/AGENT_B_QWEN_LOCAL.md).

Cấu hình database và embedding remote được giữ cùng nhau trong
`backend/.env.embedding-remote.local`. Người dùng Supabase remote chạy:

```powershell
npm run dev:remote
```

Nếu chưa có file profile remote, lệnh này dùng cấu hình remote trong `backend/.env`.
`dev:all:remote` vẫn là alias của `dev:remote`. Dừng dev hiện tại trước khi đổi lệnh.
Map/Explore (khu vực, tìm kiếm, thẻ, ghim và chi tiết địa điểm) đọc qua backend API,
nên `dev:all` dùng database Docker local, `dev:remote` dùng database Supabase remote.
Đăng nhập vẫn dùng Supabase Auth. Hai profile dùng database tương ứng với encoder,
không tự động chuyển model khi lỗi. `npm run dev:services:stop` dừng container local và giữ volume.
Remote có thể dùng cùng model Qwen nếu vector trong Supabase được tạo bằng model đó.
`dev:remote` không khởi động Docker; nếu endpoint embedding trỏ về localhost, cần
chạy sẵn dịch vụ embedding trên máy đang chạy backend hoặc cấu hình endpoint truy cập được.
LLM chat vẫn dùng provider đã cấu hình; nếu dùng 9Router thì cần bật 9Router riêng.

Hoặc mở hai terminal tại thư mục gốc:

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --reload --host 127.0.0.1 --port 8001
```

```powershell
npm run dev
```

Frontend dùng URL Vite in ra, thường là `http://localhost:5173`. Proxy `/api` trỏ tới
backend cổng **8001**. Swagger ở `http://127.0.0.1:8001/docs`; health ở `/api/v1/health`.
Khi chạy khác origin, cấu hình `VITE_API_BASE_URL` và CORS của backend.

Backend yêu cầu cấu hình provider và PostgreSQL catalog để chạy AI; các endpoint mock
đã được gỡ. Cách chạy fixture, test và lịch trình mẫu nằm trong [testing.md](docs/testing.md).
