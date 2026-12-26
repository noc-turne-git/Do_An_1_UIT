# Eval v1 report

Đã chạy và chấm đủ 48/48 lượt bằng demo@example.com; đã kiểm chứng database và lưu 2 lịch. [Đánh giá chi tiết](reports/full-v6-20261226-demo/assessment.vi.md) · [Đủ 16 metric và accounting đã đối chiếu](reports/full-v6-20261226-demo/reviewed_report.md). Bảng chuẩn bên dưới giữ N/A khi bộ xuất từ chối trailing outer span; xem báo cáo bổ sung để đọc số đo native đã xác minh.

Batch: `full-v6-20261226-demo` · Status: `completed_with_errors`

Dataset revision: 6 · SHA-256: `b3d42750fb4e85a603b6e4a74827bf276db0a504ab40ebadada66bb450729d78`

N/A = not run, not reviewed, not applicable or unavailable; see report.json for coverage and reasons.
Duration/token: sum per scenario, median across measured scenario totals. Quality: micro-average per metric.
No combined score. HTTP/tool failures stay in the report. All quality metrics require offline review.

[CSV](reports/full-v6-20261226-demo/report.csv) · [JSON + coverage](reports/full-v6-20261226-demo/report.json) · [Manifest](reports/full-v6-20261226-demo/manifest.json)

## Performance (ms)

| Scenario | Turns executed/planned | total_duration_ms | orchestrator_duration_ms | tool_execution_duration_ms | composer_duration_ms |
| --- | --- | ---: | ---: | ---: | ---: |
| DL-01 | 6/6 | 84,103.704 | N/A | N/A | N/A |
| DL-02 | 4/4 | 67,772.548 | N/A | N/A | N/A |
| DL-03 | 5/5 | 62,629.92 | N/A | N/A | N/A |
| VN-04 | 4/4 | 170,052.78 | N/A | N/A | N/A |
| VN-05 | 4/4 | 56,432.039 | N/A | N/A | N/A |
| VN-06 | 4/4 | 45,376.752 | N/A | N/A | N/A |
| VN-07 | 6/6 | 104,143.871 | N/A | N/A | N/A |
| VN-08 | 4/4 | 51,625.251 | N/A | N/A | N/A |
| VN-09 | 4/4 | 54,290.799 | N/A | N/A | N/A |
| VN-10 | 7/7 | 253,426.41 | N/A | N/A | N/A |
| DATASET | 48/48 | 65,201.234 | N/A | N/A | N/A |

## Token usage

| Scenario | Turns executed/planned | input_tokens | output_tokens | total_tokens | orchestrator_tokens | composer_tokens |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| DL-01 | 6/6 | N/A | N/A | N/A | N/A | N/A |
| DL-02 | 4/4 | N/A | N/A | N/A | N/A | N/A |
| DL-03 | 5/5 | N/A | N/A | N/A | N/A | N/A |
| VN-04 | 4/4 | N/A | N/A | N/A | N/A | N/A |
| VN-05 | 4/4 | N/A | N/A | N/A | N/A | N/A |
| VN-06 | 4/4 | N/A | N/A | N/A | N/A | N/A |
| VN-07 | 6/6 | N/A | N/A | N/A | N/A | N/A |
| VN-08 | 4/4 | N/A | N/A | N/A | N/A | N/A |
| VN-09 | 4/4 | N/A | N/A | N/A | N/A | N/A |
| VN-10 | 7/7 | N/A | N/A | N/A | N/A | N/A |
| DATASET | 48/48 | N/A | N/A | N/A | N/A | N/A |

## Orchestrator quality

| Scenario | Turns executed/planned | mode_tool_correct | required_args_pass_rate | routing_correct |
| --- | --- | ---: | ---: | ---: |
| DL-01 | 6/6 | 100.0% | 100.0% | 100.0% |
| DL-02 | 4/4 | 75.0% | 75.0% | 75.0% |
| DL-03 | 5/5 | 100.0% | 83.3% | 80.0% |
| VN-04 | 4/4 | 100.0% | 100.0% | 100.0% |
| VN-05 | 4/4 | 100.0% | 100.0% | 100.0% |
| VN-06 | 4/4 | 100.0% | 100.0% | 100.0% |
| VN-07 | 6/6 | 66.7% | 83.3% | 83.3% |
| VN-08 | 4/4 | 100.0% | 100.0% | 100.0% |
| VN-09 | 4/4 | 100.0% | 100.0% | 100.0% |
| VN-10 | 7/7 | 100.0% | 100.0% | 100.0% |
| DATASET | 48/48 | 93.8% | 93.4% | 93.8% |

## Agent output quality

| Scenario | Turns executed/planned | schema_valid | required_content_pass_rate | judge_pass_rate | clarification_correct |
| --- | --- | ---: | ---: | ---: | ---: |
| DL-01 | 6/6 | 100.0% | 90.0% | 83.3% | 75.0% |
| DL-02 | 4/4 | 75.0% | 80.0% | 100.0% | 100.0% |
| DL-03 | 5/5 | 100.0% | 88.9% | 100.0% | 0.0% |
| VN-04 | 4/4 | 100.0% | 100.0% | 100.0% | 100.0% |
| VN-05 | 4/4 | 100.0% | 100.0% | 100.0% | 100.0% |
| VN-06 | 4/4 | 100.0% | 100.0% | 100.0% | N/A |
| VN-07 | 6/6 | 83.3% | 90.9% | 100.0% | 100.0% |
| VN-08 | 4/4 | 100.0% | 100.0% | 100.0% | 100.0% |
| VN-09 | 4/4 | 100.0% | 100.0% | 100.0% | 100.0% |
| VN-10 | 7/7 | 100.0% | 100.0% | 80.0% | 100.0% |
| DATASET | 48/48 | 95.8% | 95.1% | 92.1% | 87.5% |

## Review coverage

| Scenario | mode_tool_correct | required_args_pass_rate | routing_correct | schema_valid | required_content_pass_rate | judge_pass_rate | clarification_correct |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| DL-01 | 6/6 | 4/4 | 6/6 | 6/6 | 6/6 | 5/5 | 4/4 |
| DL-02 | 4/4 | 3/3 | 4/4 | 4/4 | 4/4 | 2/2 | 1/1 |
| DL-03 | 5/5 | 2/2 | 5/5 | 5/5 | 5/5 | 1/1 | 1/1 |
| VN-04 | 4/4 | 2/2 | 4/4 | 4/4 | 4/4 | 2/2 | 1/1 |
| VN-05 | 4/4 | 4/4 | 4/4 | 4/4 | 4/4 | 3/3 | 1/1 |
| VN-06 | 4/4 | 3/3 | 4/4 | 4/4 | 4/4 | 3/3 | 0/0 |
| VN-07 | 6/6 | 4/4 | 6/6 | 6/6 | 6/6 | 4/4 | 3/3 |
| VN-08 | 4/4 | 1/1 | 4/4 | 4/4 | 4/4 | 2/2 | 1/1 |
| VN-09 | 4/4 | 2/2 | 4/4 | 4/4 | 4/4 | 1/1 | 3/3 |
| VN-10 | 7/7 | 5/5 | 7/7 | 7/7 | 7/7 | 6/6 | 1/1 |
| DATASET | 48/48 | 30/30 | 48/48 | 48/48 | 48/48 | 29/29 | 16/16 |

Coverage = measured/applicable turns, not another quality metric. Raw outputs and rubric are stored per turn.
