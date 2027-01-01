# Eval v2 report

Kết quả mới nhất: 11 kịch bản, 59/59 lượt, chạy bằng model thật ngày 01/01/2027 trên cùng một bản code.

- **Code:** nhánh `feat/improve-business-tools`, HEAD `dfc6211eb6773ef90d8bc7b7d25080edd6c038a6`, **có thay đổi chưa commit**. SHA-256 của `git diff` không tính file này là `c12f1a97d99bd8e6bc10198c612f1493400744375942ba47cad813e05d2865a4`, giống nhau trước mỗi lần chạy và sau lần chạy cuối.
- **Dataset:** revision 2, SHA-256 `f4afbd80e1ed859947b8fe745dcf0b7c821281581db21dc62fa426dc45a85305`.
- **Điểm chất lượng là chấm nháp của Claude, chờ người duyệt.**
- Mỗi kịch bản chỉ lấy một lần chạy, nên chênh lệch nhỏ có thể do model.

N/A = not run, not reviewed, not applicable or unavailable; see report.json for coverage and reasons.
Duration/token: sum per scenario, median across measured scenario totals. Quality: micro-average per metric. No combined score.

## Nguồn số liệu

Report ghép từ 4 batch vì lần chạy đầu bị ngắt do hạ tầng. Mỗi kịch bản lấy trọn từ một cuộc hội thoại, không ghép lượt giữa các batch.

| Nguồn | Kịch bản được dùng | Trạng thái manifest | File |
| --- | --- | --- | --- |
| `full-v2-20270101` | DL-01, DL-02, DL-03, VN-04, VN-05, VN-06 | `running` | [CSV](reports/full-v2-20270101/report.csv) · [JSON + coverage](reports/full-v2-20270101/report.json) · [Manifest](reports/full-v2-20270101/manifest.json) |
| `rest-v2-20270101` | VN-07 | `failed` | [CSV](reports/rest-v2-20270101/report.csv) · [JSON + coverage](reports/rest-v2-20270101/report.json) · [Manifest](reports/rest-v2-20270101/manifest.json) |
| `rest2-v2-20270101` | VN-08, VN-09, VN-10 | `failed` | [CSV](reports/rest2-v2-20270101/report.csv) · [JSON + coverage](reports/rest2-v2-20270101/report.json) · [Manifest](reports/rest2-v2-20270101/manifest.json) |
| `rest3-v2-20270101` | VN-11 | `completed` | [CSV](reports/rest3-v2-20270101/report.csv) · [JSON + coverage](reports/rest3-v2-20270101/report.json) · [Manifest](reports/rest3-v2-20270101/manifest.json) |

Các lần chạy không được tính, trace vẫn giữ nguyên:

| Batch | Kịch bản | Lý do |
| --- | --- | --- |
| `full-v2-20270101` | VN-07, VN-08, VN-09 | Tài khoản model hết hạn mức từ VN-07 T5, batch bị dừng khi vừa gửi VN-09 T1 nên manifest còn ghi `running` |
| `rest-v2-20270101` | VN-08 | Supabase Auth trả 503, dừng sau T3. Lần này T2 có hỏi phạm vi ngân sách, khác với lần được dùng |
| `rest-v2-20270101` | VN-09, VN-10, VN-11 | Mất mạng: VN-09 dừng sau T4, VN-10 và VN-11 không mở được hội thoại |
| `rest2-v2-20270101` | VN-11 | Mất mạng: T1, T2 lỗi, các lượt sau không chạy |
| `smoke-vn07-20270101` | VN-07 | Lần chạy thử trước khi chạy chính thức |

**VN-08 T5** trong số liệu được dùng cũng lỗi: model không trả lời trong 30 giây ở cả hai lần gọi. Lượt này được giữ và chấm không đạt.

## So sánh với report trước

Report trước ghép 3 batch chạy bằng **nhiều phiên bản code khác nhau**: `rerun-answers-v2-20270101` (DL-03, VN-04, VN-07, VN-08), `rerun-fixes-v2-20261231` (DL-02, VN-05, VN-10, VN-11) và `full-v2-20261231` (DL-01, VN-06, VN-09). Vì vậy bảng này cho biết xu hướng, không chứng minh từng bản sửa.

| Metric | Trước | Nay | Nay, không tính VN-08 T5 |
| --- | ---: | ---: | ---: |
| mode_tool_correct | 96.6% (57/59) | 93.2% (55/59) | 94.8% (55/58) |
| required_args_pass_rate | 97.3% (144/148) | 92.6% (137/148) | 94.5% (137/145) |
| routing_correct | 98.0% (48/49) | 95.9% (47/49) | 97.9% (47/48) |
| schema_valid | 100.0% (59/59) | 100.0% (58/58) | 100.0% (58/58) |
| required_content_pass_rate | 92.6% (126/136) | 90.4% (123/136) | 92.5% (123/133) |
| judge_pass_rate | 85.9% (67/78) | 85.7% (66/77) | 86.8% (66/76) |
| clarification_correct | 87.0% (20/23) | 83.3% (20/24) | 83.3% (20/24) |
| Lượt đã chạy | 59/59 | 59/59 | |
| Lịch mới / lượt yêu cầu tạo lịch | 14/17 | 14/17 | |
| Có lịch sẵn / lượt cần lịch | 19/20 | 20/20 | |

| Median theo kịch bản | Trước | Nay |
| --- | ---: | ---: |
| total_duration_ms | 214,448.379 | 273,943.201 |
| orchestrator_duration_ms | 68,804.807 | 70,298.717 |
| tool_execution_duration_ms | 97,078.192 | 108,762.33 |
| composer_duration_ms | 35,651.255 | 29,429.603 |
| input_tokens | 161,383 | 173,180 |
| output_tokens | 4,094 | 4,988 |
| total_tokens | 165,155 | 178,168 |
| orchestrator_tokens | 151,482 | 148,950 |
| composer_tokens | 14,361 | 13,768 |

Thời gian chịu ảnh hưởng của mạng và tải của nhà cung cấp model trong lúc chạy. Median của từng loại token chỉ tính kịch bản có đủ số đo; VN-08, VN-10 và VN-11 thiếu vì có lời gọi model bị hết thời gian chờ.

Số mục đạt theo kịch bản (trước → nay), chỉ liệt kê kịch bản có thay đổi:

| Kịch bản | Chỉ số thay đổi |
| --- | --- |
| DL-01 | required_content_pass_rate 5/6 → 4/6; clarification_correct 0/1 → 0/2 |
| VN-07 | required_content_pass_rate 8/12 → 10/12; judge_pass_rate 0/0 → 4/4; clarification_correct 1/2 → 2/2 |
| VN-08 | mode_tool_correct 5/5 → 3/5; required_args_pass_rate 15/15 → 8/15; routing_correct 4/4 → 3/4; schema_valid 5/5 → 4/4; required_content_pass_rate 11/12 → 7/12; judge_pass_rate 10/11 → 5/6; clarification_correct 3/3 → 2/3 |

## Vấn đề đã hết so với report trước

| Nội dung | Kết quả với model thật |
| --- | --- |
| Lỗi 409 sau câu hỏi về bữa tối | VN-04 T3 hỏi đúng xung đột, T4 bỏ bữa tối và có lịch mới, T5 và T6 chạy được |
| Tên "VinWonders Nha Trang" không khớp "Vinpearl Nha Trang" | VN-07 T5 xếp điểm này lúc 13:00–18:20, T6 phân tích được lịch |
| Không giải thích vì sao không thay được điểm, lộ mã nội bộ | VN-04 T6 nêu rõ bảo tàng đã có ở ngày 3 đang được giữ nguyên, không lộ mã |
| Lịch rút gọn bỏ hết bảo tàng, kết thúc 13:00 | VN-08 T4 giữ Bảo tàng Lịch sử Quốc gia, kết thúc 14:34 |
| Khẳng định bảo tàng mở cửa khi chưa xác minh | VN-08 T1 ghi "theo lịch đã lưu (chưa xác minh)" và nhắc khách xác nhận |

## Vấn đề còn lại

"Mới" là lỗi không có ở cùng lượt trong report trước.

| Lượt | Vấn đề | So với trước |
| --- | --- | --- |
| DL-01 T2 | Model gửi tên ghép "Biệt thự Hằng Nga (Crazy House)", danh mục không khớp nên báo không tìm thấy dù có địa điểm này | Mới |
| DL-01 T4 | Tự đặt trần 80.000đ khi khách chỉ nói tăng giá lên một chút, không hỏi lại | Còn |
| DL-03 T1, T2 | Tự ghi ngân sách là cho cả nhóm rồi tạo lịch luôn. Khách trả lời ở T2 thì không còn lịch mới để tạo | Còn |
| VN-08 T2, T3 | Cùng lỗi tự ghi phạm vi ngân sách. Lúc có lúc không: lần chạy dở trước đó có hỏi | Mới |
| VN-08 T5 | Model hết thời gian chờ ở cả hai lần gọi, khách không nhận được phân tích | Mới, do hạ tầng |
| VN-10 T1 | Composer quá 30 giây nên câu trả lời chỉ có câu xác nhận chung. Lịch vẫn được lưu | Mới |
| VN-10 T5 | Câu trả lời nói ngày 1 giữ nguyên giờ nhưng Hoàng thành Huế đã lùi từ 14:57 sang 15:00 | Mới |
| VN-04 T1, T2, T4 và VN-05 T4 | Lịch Đà Nẵng có Bà Nà, xa khoảng 24 km mỗi chiều, khách không yêu cầu và không thuộc sở thích biển | Còn |
| VN-10 T1 | Lịch Huế có suối khoáng Thanh Tân, chặng 25,9 km, không thuộc sở thích lịch sử | Còn |
| VN-11 T5 | Lịch TP.HCM có Suối Tiên, chặng 16,7 và 18,2 km, không thuộc sở thích. Ănăn Saigon (900.000–1.700.000đ cho 2 người) bị xếp vào bữa sáng | Còn; bữa sáng là ghi nhận thêm |
| VN-05 T1, T2 và VN-11 T1, T2 | Nói chưa có đường dẫn ảnh dù dữ liệu trả về có ảnh | Còn |
| VN-04 T6 và VN-08 T4 | Lời gọi đầu dùng mã tham chiếu thay cho tên địa điểm nên bị từ chối, phải gọi lại | Còn |
| VN-07 T1, T3 | Nêu tổng tiền vé nhưng không nêu đơn giá, nhắc "vé trẻ em" dù nhóm không có trẻ em | Mới (trước nêu đơn giá theo giá web) |
| VN-07 T5, VN-04, VN-05 T4 | Dữ liệu ghi thời gian tham quan đã gồm cáp treo, câu trả lời nói chưa gồm | Chưa chấm được mục thời gian di chuyển |
| VN-11 T5 | Bước tóm tắt hội thoại chạy ngầm hết thời gian chờ, chưa thấy ảnh hưởng tới câu trả lời | Ghi nhận thêm |
| VN-07 | Giá vé đã lưu là 1.050.000đ, nguồn bán vé trên web ghi 1.150.000đ từ 01/01/2027 | Dữ liệu cần cập nhật |
| DL-03 T5, VN-11 T4 | Câu trả lời lộ từ nội bộ "plan_trip", "PostgreSQL" | VN-11 còn, DL-03 mới |

## Lượt nên duyệt lại

Các lượt có điểm phụ thuộc cách hiểu tiêu chí:

- **Tự điền thông tin khách chưa nói:** DL-01 T4, DL-03 T1, VN-08 T2.
- **Tên ghép có tính là đúng tham số không:** DL-01 T2.
- **Lỗi tham chiếu có tính là lỗi schema không:** VN-04 T6, VN-08 T4.
- **Câu nói thiếu ảnh:** VN-05 T1, T2; VN-11 T1, T2.
- **Đơn giá vé:** VN-07 T1, T3.
- **Nhịp nghỉ và cáp treo:** VN-04 T1, T2, T4; VN-05 T4; VN-07 T5.
- **Câu trả lời lệch hoặc thiếu chi tiết so với lịch:** VN-08 T1; VN-10 T1, T5.

## Performance (ms)

| Scenario | Turns executed/planned | total_duration_ms | orchestrator_duration_ms | tool_execution_duration_ms | composer_duration_ms |
| --- | --- | ---: | ---: | ---: | ---: |
| DL-01 | 5/5 | 62,055.909 | 39,785.779 | 1,623.021 | 8,298.077 |
| DL-02 | 4/4 | 67,462.052 | 42,967.053 | 9,586.968 | 11,168.758 |
| DL-03 | 6/6 | 366,132.755 | 80,927.857 | 198,575.938 | 60,635.919 |
| VN-04 | 6/6 | 461,845.858 | 98,321.172 | 275,697.257 | 48,220.598 |
| VN-05 | 5/5 | 313,197.985 | 57,854.933 | 211,189.218 | 31,721.429 |
| VN-06 | 5/5 | 58,855.694 | 44,460.948 | 5,336.695 | 0 |
| VN-07 | 6/6 | 177,593.457 | 72,227.13 | 51,135.352 | 42,835.272 |
| VN-08 | 5/5 | 273,943.201 | 126,134.815 | 108,762.33 | 28,752.084 |
| VN-09 | 5/5 | 192,726.026 | 59,732.291 | 87,018.033 | 27,724.182 |
| VN-10 | 6/6 | 436,532.464 | 92,393.585 | 221,151.301 | 84,814.211 |
| VN-11 | 6/6 | 339,804.09 | 70,298.717 | 203,560.486 | 29,429.603 |
| DATASET | 59/59 | 273,943.201 | 70,298.717 | 108,762.33 | 29,429.603 |

## Token usage

| Scenario | Turns executed/planned | input_tokens | output_tokens | total_tokens | orchestrator_tokens | composer_tokens |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| DL-01 | 5/5 | 97,932 | 1,585 | 99,517 | 95,439 | 4,078 |
| DL-02 | 4/4 | 80,580 | 1,997 | 82,577 | 76,403 | 6,174 |
| DL-03 | 6/6 | 247,524 | 7,112 | 254,636 | 199,820 | 24,397 |
| VN-04 | 6/6 | 284,500 | 9,015 | 293,515 | 225,320 | 14,774 |
| VN-05 | 5/5 | 202,690 | 9,459 | 212,149 | 152,088 | 10,780 |
| VN-06 | 5/5 | 94,279 | 1,563 | 95,842 | 95,842 | 0 |
| VN-07 | 6/6 | 171,734 | 5,049 | 176,783 | 145,811 | 16,865 |
| VN-08 | 5/5 | N/A | N/A | N/A | N/A | 14,508 |
| VN-09 | 5/5 | 174,625 | 4,927 | 179,552 | 144,570 | 13,028 |
| VN-10 | 6/6 | N/A | N/A | N/A | 219,255 | N/A |
| VN-11 | 6/6 | N/A | N/A | N/A | 183,347 | 15,061 |
| DATASET | 59/59 | 173,179.5 | 4,988 | 178,167.5 | 148,949.5 | 13,768 |

## Orchestrator quality

| Scenario | Turns executed/planned | mode_tool_correct | required_args_pass_rate | routing_correct |
| --- | --- | ---: | ---: | ---: |
| DL-01 | 5/5 | 80.0% | 100.0% | 0.0% |
| DL-02 | 4/4 | 100.0% | 100.0% | 100.0% |
| DL-03 | 6/6 | 83.3% | 78.9% | 100.0% |
| VN-04 | 6/6 | 100.0% | 100.0% | 100.0% |
| VN-05 | 5/5 | 100.0% | 100.0% | 100.0% |
| VN-06 | 5/5 | 100.0% | 100.0% | 100.0% |
| VN-07 | 6/6 | 100.0% | 100.0% | 100.0% |
| VN-08 | 5/5 | 60.0% | 53.3% | 75.0% |
| VN-09 | 5/5 | 100.0% | 100.0% | 100.0% |
| VN-10 | 6/6 | 100.0% | 100.0% | 100.0% |
| VN-11 | 6/6 | 100.0% | 100.0% | 100.0% |
| DATASET | 59/59 | 93.2% | 92.6% | 95.9% |

## Agent output quality

| Scenario | Turns executed/planned | schema_valid | required_content_pass_rate | judge_pass_rate | clarification_correct |
| --- | --- | ---: | ---: | ---: | ---: |
| DL-01 | 5/5 | 100.0% | 66.7% | N/A | 0.0% |
| DL-02 | 4/4 | 100.0% | 100.0% | N/A | N/A |
| DL-03 | 6/6 | 100.0% | 82.4% | 100.0% | 75.0% |
| VN-04 | 6/6 | 100.0% | 93.8% | 75.0% | 100.0% |
| VN-05 | 5/5 | 100.0% | 100.0% | 57.1% | 100.0% |
| VN-06 | 5/5 | 100.0% | 100.0% | N/A | N/A |
| VN-07 | 6/6 | 100.0% | 83.3% | 100.0% | 100.0% |
| VN-08 | 5/5 | 100.0% | 58.3% | 83.3% | 66.7% |
| VN-09 | 5/5 | 100.0% | 100.0% | 100.0% | 100.0% |
| VN-10 | 6/6 | 100.0% | 100.0% | 94.1% | 100.0% |
| VN-11 | 6/6 | 100.0% | 100.0% | 62.5% | 100.0% |
| DATASET | 59/59 | 100.0% | 90.4% | 85.7% | 83.3% |

## Review coverage

| Scenario | mode_tool_correct | required_args_pass_rate | routing_correct | schema_valid | required_content_pass_rate | judge_pass_rate | clarification_correct |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| DL-01 | 5/5 | 4/4 | 1/1 | 5/5 | 5/5 | 0/0 | 2/2 |
| DL-02 | 4/4 | 4/4 | 3/3 | 4/4 | 4/4 | 0/0 | 0/0 |
| DL-03 | 6/6 | 6/6 | 6/6 | 6/6 | 6/6 | 4/4 | 4/4 |
| VN-04 | 6/6 | 6/6 | 6/6 | 6/6 | 6/6 | 3/3 | 5/5 |
| VN-05 | 5/5 | 5/5 | 5/5 | 5/5 | 5/5 | 4/4 | 1/1 |
| VN-06 | 5/5 | 5/5 | 4/4 | 5/5 | 5/5 | 0/0 | 0/0 |
| VN-07 | 6/6 | 6/6 | 5/5 | 6/6 | 6/6 | 2/2 | 2/2 |
| VN-08 | 5/5 | 5/5 | 4/4 | 4/5 | 5/5 | 2/2 | 3/3 |
| VN-09 | 5/5 | 5/5 | 4/4 | 5/5 | 5/5 | 3/3 | 3/3 |
| VN-10 | 6/6 | 6/6 | 6/6 | 6/6 | 6/6 | 5/5 | 3/3 |
| VN-11 | 6/6 | 6/6 | 5/5 | 6/6 | 6/6 | 4/4 | 1/1 |
| DATASET | 59/59 | 58/58 | 49/49 | 58/59 | 59/59 | 27/27 | 24/24 |

Coverage = measured/applicable turns, not another quality metric. Raw outputs and rubric are stored per turn.

## Itinerary evidence

Structural observations only; semantic success still requires offline artifact/Validator review.
A missing itinerary is not evidence that analysis or editing worked. These are evidence counts, not additional metrics.

| Scenario | Planned new-itinerary requests | New artifact observed | Planned operations requiring a prior itinerary | Prior artifact observed |
| --- | ---: | ---: | ---: | ---: |
| DL-01 | 0 | 0 | 0 | 0 |
| DL-02 | 0 | 0 | 0 | 0 |
| DL-03 | 3 | 2 | 4 | 4 |
| VN-04 | 4 | 3 | 4 | 4 |
| VN-05 | 1 | 1 | 1 | 1 |
| VN-06 | 0 | 0 | 0 | 0 |
| VN-07 | 1 | 1 | 1 | 1 |
| VN-08 | 2 | 1 | 2 | 2 |
| VN-09 | 2 | 2 | 2 | 2 |
| VN-10 | 3 | 3 | 5 | 5 |
| VN-11 | 1 | 1 | 1 | 1 |
| DATASET | 17 | 14 | 20 | 20 |
