# Eval v1 report

Batch: `tools-v6-preview` · Status: `prepared`

Dataset revision: 6 · SHA-256: `b3d42750fb4e85a603b6e4a74827bf276db0a504ab40ebadada66bb450729d78`

N/A = not run, not reviewed, not applicable or unavailable; see report.json for coverage and reasons.
Duration/token: sum per scenario, median across measured scenario totals. Quality: micro-average per metric.
No combined score. HTTP/tool failures stay in the report. All quality metrics require offline review.

[CSV](reports/tools-v6-preview/report.csv) · [JSON + coverage](reports/tools-v6-preview/report.json) · [Manifest](reports/tools-v6-preview/manifest.json)

## Performance (ms)

| Scenario | Turns executed/planned | total_duration_ms | orchestrator_duration_ms | tool_execution_duration_ms | composer_duration_ms |
| --- | --- | ---: | ---: | ---: | ---: |
| DL-01 | 0/6 | N/A | N/A | N/A | N/A |
| DL-02 | 0/4 | N/A | N/A | N/A | N/A |
| DL-03 | 0/5 | N/A | N/A | N/A | N/A |
| VN-04 | 0/4 | N/A | N/A | N/A | N/A |
| VN-05 | 0/4 | N/A | N/A | N/A | N/A |
| VN-06 | 0/4 | N/A | N/A | N/A | N/A |
| VN-07 | 0/6 | N/A | N/A | N/A | N/A |
| VN-08 | 0/4 | N/A | N/A | N/A | N/A |
| VN-09 | 0/4 | N/A | N/A | N/A | N/A |
| VN-10 | 0/7 | N/A | N/A | N/A | N/A |
| DATASET | 0/48 | N/A | N/A | N/A | N/A |

## Token usage

| Scenario | Turns executed/planned | input_tokens | output_tokens | total_tokens | orchestrator_tokens | composer_tokens |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| DL-01 | 0/6 | N/A | N/A | N/A | N/A | N/A |
| DL-02 | 0/4 | N/A | N/A | N/A | N/A | N/A |
| DL-03 | 0/5 | N/A | N/A | N/A | N/A | N/A |
| VN-04 | 0/4 | N/A | N/A | N/A | N/A | N/A |
| VN-05 | 0/4 | N/A | N/A | N/A | N/A | N/A |
| VN-06 | 0/4 | N/A | N/A | N/A | N/A | N/A |
| VN-07 | 0/6 | N/A | N/A | N/A | N/A | N/A |
| VN-08 | 0/4 | N/A | N/A | N/A | N/A | N/A |
| VN-09 | 0/4 | N/A | N/A | N/A | N/A | N/A |
| VN-10 | 0/7 | N/A | N/A | N/A | N/A | N/A |
| DATASET | 0/48 | N/A | N/A | N/A | N/A | N/A |

## Orchestrator quality

| Scenario | Turns executed/planned | mode_tool_correct | required_args_pass_rate | routing_correct |
| --- | --- | ---: | ---: | ---: |
| DL-01 | 0/6 | N/A | N/A | N/A |
| DL-02 | 0/4 | N/A | N/A | N/A |
| DL-03 | 0/5 | N/A | N/A | N/A |
| VN-04 | 0/4 | N/A | N/A | N/A |
| VN-05 | 0/4 | N/A | N/A | N/A |
| VN-06 | 0/4 | N/A | N/A | N/A |
| VN-07 | 0/6 | N/A | N/A | N/A |
| VN-08 | 0/4 | N/A | N/A | N/A |
| VN-09 | 0/4 | N/A | N/A | N/A |
| VN-10 | 0/7 | N/A | N/A | N/A |
| DATASET | 0/48 | N/A | N/A | N/A |

## Agent output quality

| Scenario | Turns executed/planned | schema_valid | required_content_pass_rate | judge_pass_rate | clarification_correct |
| --- | --- | ---: | ---: | ---: | ---: |
| DL-01 | 0/6 | N/A | N/A | N/A | N/A |
| DL-02 | 0/4 | N/A | N/A | N/A | N/A |
| DL-03 | 0/5 | N/A | N/A | N/A | N/A |
| VN-04 | 0/4 | N/A | N/A | N/A | N/A |
| VN-05 | 0/4 | N/A | N/A | N/A | N/A |
| VN-06 | 0/4 | N/A | N/A | N/A | N/A |
| VN-07 | 0/6 | N/A | N/A | N/A | N/A |
| VN-08 | 0/4 | N/A | N/A | N/A | N/A |
| VN-09 | 0/4 | N/A | N/A | N/A | N/A |
| VN-10 | 0/7 | N/A | N/A | N/A | N/A |
| DATASET | 0/48 | N/A | N/A | N/A | N/A |

## Review coverage

| Scenario | mode_tool_correct | required_args_pass_rate | routing_correct | schema_valid | required_content_pass_rate | judge_pass_rate | clarification_correct |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| DL-01 | 0/6 | 0/6 | 0/6 | 0/6 | 0/6 | 0/5 | 0/6 |
| DL-02 | 0/4 | 0/4 | 0/4 | 0/4 | 0/4 | 0/2 | 0/4 |
| DL-03 | 0/5 | 0/5 | 0/5 | 0/5 | 0/5 | 0/2 | 0/5 |
| VN-04 | 0/4 | 0/4 | 0/4 | 0/4 | 0/4 | 0/2 | 0/4 |
| VN-05 | 0/4 | 0/4 | 0/4 | 0/4 | 0/4 | 0/3 | 0/4 |
| VN-06 | 0/4 | 0/4 | 0/4 | 0/4 | 0/4 | 0/3 | 0/4 |
| VN-07 | 0/6 | 0/6 | 0/6 | 0/6 | 0/6 | 0/4 | 0/6 |
| VN-08 | 0/4 | 0/4 | 0/4 | 0/4 | 0/4 | 0/2 | 0/4 |
| VN-09 | 0/4 | 0/4 | 0/4 | 0/4 | 0/4 | 0/2 | 0/4 |
| VN-10 | 0/7 | 0/7 | 0/7 | 0/7 | 0/7 | 0/6 | 0/7 |
| DATASET | 0/48 | 0/48 | 0/48 | 0/48 | 0/48 | 0/31 | 0/48 |

Coverage = measured/applicable turns, not another quality metric. Raw outputs and rubric are stored per turn.
