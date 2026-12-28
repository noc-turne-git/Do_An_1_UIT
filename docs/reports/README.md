# Báo cáo và lịch sử triển khai

Các tài liệu ở đây ghi lại quá trình làm và kết quả tại thời điểm kiểm tra.
Chúng có thể chứa thiết kế đã thay thế, lỗi đã sửa hoặc trạng thái môi trường cũ.
Đọc [mục lục tài liệu](../README.md) để tìm thiết kế và hướng dẫn hiện tại.

| Tài liệu | Nội dung |
| --- | --- |
| [Nghiệm thu Multi-Agent](MULTI_AGENT_ACCEPTANCE.md) | Các đợt kiểm thử và bằng chứng bàn giao. |
| [Audit 18/12/2026](FULL_SYSTEM_AUDIT_20261218.md) | Phát hiện, sửa lỗi và nghiệm thu theo đợt. |
| [Đợt 6, Validator và Replan](PLANNING_REPLAN_PHASE6_20261228.md) | Chính sách lặp quán, nguyên nhân thiếu chất lượng, vòng Replan có giới hạn và replay nhiều seed. |
| [Đợt 5, Planning Engine](PLANNING_ENGINE_PHASE5_20261228.md) | Nguyên nhân chưa dùng hết ngân sách, khả năng đạt 90%, route search và replay nhiều seed. |
| [Đợt 4, Agent B và Handoff](AGENT_B_HANDOFF_PHASE4_20261228.md) | Scoring, đa dạng, tìm bổ sung, độ tin cậy routing và khả năng dùng ngân sách. |
| [Đợt 3, Agent A và C](AGENT_A_C_PHASE3_20261228.md) | Vé chung, giá, nhu cầu chuyến đi và so sánh baseline. |
| [Khảo sát Ollama embedding](OLLAMA_EMBEDDING_EVALUATION.md) | Benchmark CPU, đánh giá và đề xuất chuyển đổi. |
| [Chạy Qwen local 20/12/2026](AGENT_B_QWEN_LOCAL_20261220.md) | Kết quả backfill và kịch bản Agent B. |
| [Chuyển database 17/12/2026](DATABASE_MIGRATION_20261217.md) | Lịch sử chuyển môi trường development và kiểm tra dữ liệu. |
| [Thiết kế lưu trữ cũ](Backend_ERD.md) | Skeleton và quyết định trong giai đoạn đầu. |
| [Thiết kế contracts cũ](PLANNING_CONTRACTS_HISTORY.md) | Ghi chú triển khai, fixture và các vấn đề của skeleton. |
| [Migration chat cũ](CHAT_MIGRATION_HISTORY.md) | Ghi chú chuyển lịch sử tin nhắn sang Conversation. |

Một số file bằng chứng trong `agent_results/` và tài liệu schema gốc được dẫn
trong báo cáo không có trong checkout này. Các liên kết đó được giữ để truy vết;
chúng không xác nhận rằng bằng chứng có sẵn hoặc kiểm thử vừa được chạy lại.

Baseline máy đọc `docs/ai/multi_agent_baseline.json` giữ tại vị trí cũ vì
`scripts/verify_multi_agent_baseline.py` và kiểm thử đang sử dụng đường dẫn này.
