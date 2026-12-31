# Eval v2 report

Batch: `full-v2-20261231` · Status: `completed_with_errors`

Dataset revision: 1 · SHA-256: `d21fcf6b563299836043a0b8b31073cfe8ced7436ed4209fd094d60395e92fda`

N/A = not run, not reviewed, not applicable or unavailable; see report.json for coverage and reasons.
Duration/token: sum per scenario, median across measured scenario totals. Quality: micro-average per metric.
No combined score. HTTP/tool failures stay in the report. All quality metrics require offline review.

[CSV](reports/full-v2-20261231/report.csv) · [JSON + coverage](reports/full-v2-20261231/report.json) · [Manifest](reports/full-v2-20261231/manifest.json)

## Performance (ms)

| Scenario | Turns executed/planned | total_duration_ms | orchestrator_duration_ms | tool_execution_duration_ms | composer_duration_ms |
| --- | --- | ---: | ---: | ---: | ---: |
| DL-01 | 5/5 | 65,966.429 | N/A | N/A | N/A |
| DL-02 | 4/4 | 84,303.04 | N/A | N/A | N/A |
| DL-03 | 5/5 | 54,437.565 | N/A | N/A | N/A |
| VN-04 | 5/5 | 295,510.319 | N/A | N/A | N/A |
| VN-05 | 5/5 | 258,348.909 | N/A | N/A | N/A |
| VN-06 | 5/5 | 57,536.708 | N/A | N/A | N/A |
| VN-07 | 5/5 | 102,289.758 | N/A | N/A | N/A |
| VN-08 | 4/4 | 50,743.451 | N/A | N/A | N/A |
| VN-09 | 5/5 | 147,968.734 | N/A | N/A | N/A |
| VN-10 | 6/6 | 373,861.107 | N/A | N/A | N/A |
| VN-11 | 6/6 | 266,067.287 | N/A | N/A | N/A |
| DATASET | 55/55 | 102,289.758 | N/A | N/A | N/A |

## Token usage

| Scenario | Turns executed/planned | input_tokens | output_tokens | total_tokens | orchestrator_tokens | composer_tokens |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| DL-01 | 5/5 | N/A | N/A | N/A | N/A | N/A |
| DL-02 | 4/4 | N/A | N/A | N/A | N/A | N/A |
| DL-03 | 5/5 | N/A | N/A | N/A | N/A | N/A |
| VN-04 | 5/5 | N/A | N/A | N/A | N/A | N/A |
| VN-05 | 5/5 | N/A | N/A | N/A | N/A | N/A |
| VN-06 | 5/5 | N/A | N/A | N/A | N/A | N/A |
| VN-07 | 5/5 | N/A | N/A | N/A | N/A | N/A |
| VN-08 | 4/4 | N/A | N/A | N/A | N/A | N/A |
| VN-09 | 5/5 | N/A | N/A | N/A | N/A | N/A |
| VN-10 | 6/6 | N/A | N/A | N/A | N/A | N/A |
| VN-11 | 6/6 | N/A | N/A | N/A | N/A | N/A |
| DATASET | 55/55 | N/A | N/A | N/A | N/A | N/A |

## Orchestrator quality

| Scenario | Turns executed/planned | mode_tool_correct | required_args_pass_rate | routing_correct |
| --- | --- | ---: | ---: | ---: |
| DL-01 | 5/5 | N/A | N/A | N/A |
| DL-02 | 4/4 | N/A | N/A | N/A |
| DL-03 | 5/5 | N/A | N/A | N/A |
| VN-04 | 5/5 | N/A | N/A | N/A |
| VN-05 | 5/5 | N/A | N/A | N/A |
| VN-06 | 5/5 | N/A | N/A | N/A |
| VN-07 | 5/5 | N/A | N/A | N/A |
| VN-08 | 4/4 | N/A | N/A | N/A |
| VN-09 | 5/5 | N/A | N/A | N/A |
| VN-10 | 6/6 | N/A | N/A | N/A |
| VN-11 | 6/6 | N/A | N/A | N/A |
| DATASET | 55/55 | N/A | N/A | N/A |

## Agent output quality

| Scenario | Turns executed/planned | schema_valid | required_content_pass_rate | judge_pass_rate | clarification_correct |
| --- | --- | ---: | ---: | ---: | ---: |
| DL-01 | 5/5 | N/A | N/A | N/A | N/A |
| DL-02 | 4/4 | N/A | N/A | N/A | N/A |
| DL-03 | 5/5 | N/A | N/A | N/A | N/A |
| VN-04 | 5/5 | N/A | N/A | N/A | N/A |
| VN-05 | 5/5 | N/A | N/A | N/A | N/A |
| VN-06 | 5/5 | N/A | N/A | N/A | N/A |
| VN-07 | 5/5 | N/A | N/A | N/A | N/A |
| VN-08 | 4/4 | N/A | N/A | N/A | N/A |
| VN-09 | 5/5 | N/A | N/A | N/A | N/A |
| VN-10 | 6/6 | N/A | N/A | N/A | N/A |
| VN-11 | 6/6 | N/A | N/A | N/A | N/A |
| DATASET | 55/55 | N/A | N/A | N/A | N/A |

## Review coverage

| Scenario | mode_tool_correct | required_args_pass_rate | routing_correct | schema_valid | required_content_pass_rate | judge_pass_rate | clarification_correct |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| DL-01 | 0/5 | 0/5 | 0/5 | 0/5 | 0/5 | 0/0 | 0/5 |
| DL-02 | 0/4 | 0/4 | 0/4 | 0/4 | 0/4 | 0/0 | 0/4 |
| DL-03 | 0/5 | 0/5 | 0/5 | 0/5 | 0/5 | 0/5 | 0/5 |
| VN-04 | 0/5 | 0/5 | 0/5 | 0/5 | 0/5 | 0/4 | 0/5 |
| VN-05 | 0/5 | 0/5 | 0/5 | 0/5 | 0/5 | 0/4 | 0/5 |
| VN-06 | 0/5 | 0/5 | 0/5 | 0/5 | 0/5 | 0/0 | 0/5 |
| VN-07 | 0/5 | 0/5 | 0/5 | 0/5 | 0/5 | 0/2 | 0/5 |
| VN-08 | 0/4 | 0/4 | 0/4 | 0/4 | 0/4 | 0/3 | 0/4 |
| VN-09 | 0/5 | 0/5 | 0/5 | 0/5 | 0/5 | 0/3 | 0/5 |
| VN-10 | 0/6 | 0/6 | 0/6 | 0/6 | 0/6 | 0/5 | 0/6 |
| VN-11 | 0/6 | 0/6 | 0/6 | 0/6 | 0/6 | 0/4 | 0/6 |
| DATASET | 0/55 | 0/55 | 0/55 | 0/55 | 0/55 | 0/30 | 0/55 |

Coverage = measured/applicable turns, not another quality metric. Raw outputs and rubric are stored per turn.

## Itinerary evidence

Structural observations only; semantic success still requires offline artifact/Validator review.
A missing itinerary is not evidence that analysis or editing worked. These are evidence counts, not additional metrics.

| Scenario | Planned new-itinerary requests | New artifact observed | Planned operations requiring a prior itinerary | Prior artifact observed |
| --- | ---: | ---: | ---: | ---: |
| DL-01 | 0 | 0 | 0 | 0 |
| DL-02 | 0 | 0 | 0 | 0 |
| DL-03 | 3 | 0 | 4 | 0 |
| VN-04 | 4 | 3 | 3 | 3 |
| VN-05 | 1 | 1 | 1 | 1 |
| VN-06 | 0 | 0 | 0 | 0 |
| VN-07 | 1 | 0 | 1 | 0 |
| VN-08 | 2 | 0 | 2 | 0 |
| VN-09 | 2 | 2 | 2 | 2 |
| VN-10 | 3 | 3 | 5 | 5 |
| VN-11 | 1 | 1 | 1 | 1 |
| DATASET | 17 | 10 | 19 | 12 |
