# Eval v1 report

Batch: `full-v6-20261226-demo` · Status: `completed_with_errors`

Dataset revision: 6 · SHA-256: `b3d42750fb4e85a603b6e4a74827bf276db0a504ab40ebadada66bb450729d78`

N/A = not run, not reviewed, not applicable or unavailable; see reviewed_report.json for coverage and reasons.
Duration/token: sum per scenario, median across measured scenario totals. Quality: micro-average per metric.
No combined score. HTTP/tool failures stay in the report. All quality metrics require offline review.

[CSV](reviewed_report.csv) · [JSON + coverage](reviewed_report.json) · [Manifest](manifest.json)

## Performance (ms)

| Scenario | Turns executed/planned | total_duration_ms | orchestrator_duration_ms | tool_execution_duration_ms | composer_duration_ms |
| --- | --- | ---: | ---: | ---: | ---: |
| DL-01 | 6/6 | 84,176.023 | 54,840.422 | 3,332.615 | 0 |
| DL-02 | 4/4 | 67,872.993 | 43,519.137 | 2,011.755 | 9,590.924 |
| DL-03 | 5/5 | 62,881.346 | 49,317.784 | 1,094.811 | 0 |
| VN-04 | 4/4 | 170,141.957 | 54,198.178 | 83,860.104 | 19,965.53 |
| VN-05 | 4/4 | 56,475.191 | 48,555.017 | 172.666 | 0 |
| VN-06 | 4/4 | 45,516.757 | 31,220.544 | 3,587.564 | 0 |
| VN-07 | 6/6 | 104,325.862 | 71,144.841 | 2,962.858 | 8,025.236 |
| VN-08 | 4/4 | 51,696.041 | 41,188.397 | 0 | 0 |
| VN-09 | 4/4 | 54,411.904 | 42,027.459 | 1,339.276 | 0 |
| VN-10 | 7/7 | 253,590.258 | 97,677.258 | 79,134.747 | 42,221.078 |
| DATASET | 48/48 | 65,377.17 | 48,936.401 | 2,487.306 | 0 |

## Token usage

| Scenario | Turns executed/planned | input_tokens | output_tokens | total_tokens | orchestrator_tokens | composer_tokens |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| DL-01 | 6/6 | 104,847 | 579 | 105,426 | 105,426 | 0 |
| DL-02 | 4/4 | 87,507 | 1,176 | 88,683 | 82,652 | 6,031 |
| DL-03 | 5/5 | 75,554 | 1,212 | 76,766 | 76,766 | 0 |
| VN-04 | 4/4 | 87,177 | 2,775 | 89,952 | 76,994 | 5,122 |
| VN-05 | 4/4 | 60,467 | 713 | 61,180 | 61,180 | 0 |
| VN-06 | 4/4 | 59,302 | 673 | 59,975 | 59,975 | 0 |
| VN-07 | 6/6 | 118,749 | 1,322 | 120,071 | 113,956 | 6,115 |
| VN-08 | 4/4 | 60,656 | 1,210 | 61,866 | 61,866 | 0 |
| VN-09 | 4/4 | 62,532 | 1,036 | 63,568 | 63,568 | 0 |
| VN-10 | 7/7 | 181,378 | 4,254 | 185,632 | 159,068 | 18,989 |
| DATASET | 48/48 | 81,365.5 | 1,193 | 82,724.5 | 76,880 | 0 |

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

## Offline accounting review

Bản bổ sung dùng đúng số đo native đã finalized. Bộ xuất chuẩn từ chối số đo vì có outer span `user_turn completed` ghi sau `http.turn completed`; đã kiểm tra không có LLM/tool/DB activity phát sinh sau mốc finalized. Không sửa metrics hoặc raw trace gốc. Xem [accounting evidence](accounting_review.json).

Đánh giá chất lượng: xem `review.json` từng lượt; bằng chứng lưu sequence và output gốc. Không có tổng điểm chung.
