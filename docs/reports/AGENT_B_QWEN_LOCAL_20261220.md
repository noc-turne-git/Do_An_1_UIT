# Kết quả chạy Agent B Qwen local · 20/12/2026

> Số liệu của phiên chạy, không xác nhận dịch vụ đang hoạt động. Hướng dẫn chạy xem [Agent B Qwen local](../ai/AGENT_B_QWEN_LOCAL.md).


Ngày 20/12/2026 (Asia/Bangkok):

- **976/976 vector Qwen hợp lệ**, đủ 14 khu vực và 9 bản ghi chưa gán khu vực;
  kiểm tra ID, document, model, 1024 chiều, giá trị hữu hạn/khác không và hash pass.
- 98 HTTP response backfill được giữ nguyên, tổng cộng **976 vector**, độc lập
  với 61 vector của benchmark ban đầu.
- Đã kiểm tra resume sau checkpoint 130 vector: worker tiếp tục từ hàng NULL,
  không ghi đè các vector đã tạo; kiểm tra URL/lock có **8 test pass**.
- Kiểm tra hồi quy cuối: **48 passed, 1 deselected** cho safety, recommendation
  và catalog; có 13 cảnh báo deprecation từ dependency hiện có.
- Hash toàn bộ catalog nguồn trước và sau giống nhau:
  `7abab350b37382bb5917f8bbe9f4735645b8b7547e41868ee8ce15f05cbf6703`.
- **30/30 kịch bản Agent B pass**, tổng **132 truy vấn semantic** dùng đúng Qwen;
  không có `embedding_missing`, `embedding_fallback` hoặc cảnh báo khác.
- Backend thử nghiệm đã khởi động ở **http://127.0.0.1:8002** sau verify + warmup;
  `GET /api/v1/health` trả `{"status":"ok"}`. Health chỉ xác nhận process sống;
  bằng chứng catalog/provider nằm ở verification và các kịch bản phía trên.
- Snapshot tài nguyên sau kịch bản: Ollama khoảng **1,125 GiB / 2 GiB**,
  PostgreSQL khoảng **63,62 MiB / 512 MiB**; cả hai `OOMKilled=false`.
  Đây là snapshot, không phải số đo đỉnh của toàn bộ backfill.

Bằng chứng: `logs/agent-b-qwen/state.json`, `source-catalog.json`,
`embedding-http/`, `scenarios-01/results.json`, JSON input/output/SQL của từng
kịch bản và trace theo run ID trong `scenarios-01/traces/`. Runtime snapshot ở
`logs/agent-b-qwen/runtime-resources.json`. `logs/` không nằm trong Git, cần giữ
riêng nếu chia sẻ báo cáo. Không thay đổi output LLM hoặc logic Agent B.
