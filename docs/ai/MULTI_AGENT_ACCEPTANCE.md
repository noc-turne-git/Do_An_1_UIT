# Nghiệm thu Multi-Agent Travelio

Nhánh điều phối có phiên bản đã chạy từ lượt chat đến `PlanningHandoff` trong các ca offline và PostgreSQL cô lập. Kết quả chưa đủ điều kiện nghiệm thu toàn bộ 26 task. Suite PostgreSQL đầy đủ dừng ở migration catalog cần `pgvector`. Live Eval chờ cổng offline đầy đủ và quyền sử dụng provider thật.

## Workflow đã triển khai

```mermaid
flowchart TD
    User["Người dùng"] --> Parse["Trích xuất hoặc kiểm tra action"]
    Parse --> A["Agent A"]
    A --> Time["Time Constraint Planner"]
    Time --> B["Agent B"]
    B --> Policy["Routing theo dữ kiện đã kiểm"]
    Policy -->|Xác minh lại phạm vi| A
    Policy -->|Thiếu dữ liệu hoặc ứng viên| Search["Agent B tìm bổ sung"]
    Search -->|Delta hợp lệ| Pool["Hợp nhất pool và lưu receipt"]
    Pool --> C["Agent C đánh giá pool hiệu lực"]
    Policy -->|Đủ dữ liệu cho C| C
    Search -->|Hết quota hoặc không tiến triển| Policy
    C --> Policy
    A -->|Cần lựa chọn| Wait["Checkpoint WAITING_USER"]
    Time -->|Cần xác nhận giờ hoặc ngày| Wait
    Policy -->|Cần quyết định| Wait
    Wait -->|Trả lời hoặc chỉnh sửa| Parse
    Search -->|Kết quả outbound chưa xác định| Reconcile["Checkpoint WAITING_RECONCILIATION"]
    Policy -->|Thiếu tiền đề| Blocked["Checkpoint BLOCKED_UPSTREAM"]
    Policy -->|Kết thúc vòng tương tác| Scores["Score Aggregation 60/40"]
    Scores --> Handoff["PlanningHandoff 1.1"]
    Handoff --> End["Checkpoint và LangGraph END"]
```

```mermaid
sequenceDiagram
    actor U as Người dùng
    participant O as Orchestrator
    participant A as Agent A
    participant T as Time Constraint Planner
    participant B as Agent B
    participant C as Agent C
    participant D as PostgreSQL
    O->>A: Yêu cầu hiệu lực và quyền chọn đích
    opt Cần xác nhận điểm đến
        A-->>O: Lựa chọn có ID và provenance
        O->>D: Lưu câu hỏi và checkpoint chờ
        O-->>U: Hỏi điểm đến
        U->>O: Chọn option cùng workflow, episode và revision
        O->>A: Xác minh lựa chọn
    end
    O->>T: Điểm đến, local dates và constraints
    opt Cần xác nhận thời gian
        T-->>O: Trường hoặc biên thời gian cần sửa
        O-->>U: Hỏi dữ kiện cụ thể
        U->>O: Trả lời
        O->>T: Dựng lại TimeConstraints
    end
    O->>B: Tìm trong vùng đã xác nhận
    opt B phát hiện vấn đề phạm vi hoặc danh tính
        B-->>O: Issue có kiểu
        alt Metadata phạm vi cần xác minh
            O->>A: Xác minh lại cùng điểm đến
            O->>B: Tìm lại với metadata đã xác thực
        else Cần mở rộng phạm vi hoặc chọn địa điểm bắt buộc
            O-->>U: Hiển thị phương án trong quyền được cấp
            U->>O: Chấp thuận, xác nhận ID hoặc giữ nguyên
        end
    end
    O->>C: Pool hiệu lực và dữ kiện giá
    opt C cần ứng viên bổ sung
        C-->>O: Diagnostics theo slot hoặc biểu giá
        O->>D: Commit claim và reservation
        O->>B: SearchTarget có scope, exclusions và quota
        B-->>O: Delta và usage
        O->>D: CAS revision và commit receipt cùng pool
        O->>C: Đánh giá lại toàn pool khi pool hoặc bằng chứng đổi
    end
    opt C cần xác nhận điều kiện giá hoặc cận chi
        C-->>O: Tariff evidence hoặc RequiredCostAssessment
        O-->>U: Câu hỏi và quyền sửa theo snapshot
        U->>O: Action có kiểu
        O->>D: Lưu answer, facts và checkpoint
        O->>C: Chạy lại theo dependency của thay đổi
    end
    opt Người dùng sửa yêu cầu
        U->>O: Edit cùng cả hai revision
        O->>O: Giữ các artifact có chữ ký tương thích
    end
    O->>D: Lưu điểm tổng hợp, PlanningHandoff và lineage
    O-->>U: Phase và readiness
```

## Routing và phạm vi chạy lại

| Tình huống | Route và thành phần |
| --- | --- |
| Revision cũ hoặc action khác nội dung đã phát | Từ chối trước khi chạy parser hoặc ghi facts. |
| Thiếu điểm đến hoặc cần xác minh option | Agent A và câu hỏi canonical. B chỉ chạy khi đã có điểm đến và thời gian hợp lệ. |
| Đổi ngày, giờ, nhịp độ hoặc constraint Planner | Time Constraint Planner → B → C khi projection tương ứng thay đổi. A giữ binding hợp lệ. |
| Scope B không hợp lệ | Xác minh lại cùng đích qua A một lần theo scope rồi chạy B. |
| Mở rộng scope, must-visit mơ hồ hoặc xung đột avoid | Tìm bằng chứng trong scope hoặc hỏi bằng payload typed. Áp dụng đúng ID, phạm vi hoặc patch đã xác nhận. |
| Thiếu role, độ phủ hoặc giá có thể so | B bổ sung theo target nếu được cấp quota. C chạy lại khi pool hoặc bằng chứng hiệu lực thay đổi. Delta chỉ trùng giữ kết quả C. |
| Xác nhận điều kiện giá, số đêm hoặc canonical ID đã nằm trong pool | C → tổng hợp điểm → handoff. |
| Cận chi bắt buộc vượt trần | Hỏi về ngân sách toàn chuyến trên căn cứ số học chính xác. Giữ conflict nếu người dùng giữ nguyên trần. Giá vượt reference theo role có thể mở lượt tìm ưu tiên thấp. |
| Chỉnh ngân sách, số người, sở thích, must-visit hoặc avoid | Chạy lại B/C khi đầu vào của chúng đổi. A hoặc Planner chỉ chạy nếu dữ kiện của stage đó đổi. |
| Edit tương đương hoặc chỉ thay trọng số tổng hợp | Edit tương đương dùng lại checkpoint. Trọng số tổng hợp chỉ cần dựng lại handoff. |
| Operation chưa rõ có gửi outbound hay chưa | Giữ reservation, lưu checkpoint và chờ reconcile. Kết quả đã muộn lưu ở ledger. |

## Đối chiếu và kiểm thử

| Cổng | Evidence |
| --- | --- |
| Offline regression | Baseline có 757 passed, 19 failed, 40 skipped và 1 deselected. Lượt đầy đủ sau triển khai có 820 passed, 19 failed, 46 skipped và 1 deselected. Đối chiếu JUnit giữ cùng 19 ID và loại lỗi. [Manifest](multi_agent_baseline.json) · [JUnit sau triển khai](../../agent_results/multi_agent_final_regression.xml) |
| Agent C | 16/16 probe. Ba fixture replay có 917 dòng, gồm Catalog 900, Đà Lạt 6 và Huế 11. Đối chiếu đầy đủ từng ID với commit `d9550da` cho 0 chênh lệch về điểm, rank, giá, unit, confidence, provenance và giá trị null. Catalog giữ 748 hồ sơ có giá và 369 địa điểm có cả hai điểm. [Probe](../../agent_results/multi_agent_after_probes.json) · [Replay](../../agent_results/p0_multi_agent_after.json) · [Chi tiết điểm và giá](../../agent_results/multi_agent_scores_after.json) |
| Frontend | 46 test đạt cùng build production. Build báo kích thước JS vượt ngưỡng cảnh báo của Vite. |
| PostgreSQL cô lập | 6 test đạt trên PostgreSQL 17. Chạy schema workflow canonical trước phần catalog cần vector, rồi thực thi hai migration mới. Kiểm question/rebind, CAS và duplicate claim, rollback/restart, lock outbound, hai phiên bản pool, action HTTP, idempotency và truy vấn catalog read-only. [JUnit](../../agent_results/multi_agent_postgres_targeted.xml) |
| PostgreSQL đầy đủ | `canonical@head` dừng tại `20261127_places_semantic_search_columns` do thiếu extension `vector`. [JUnit thử full PostgreSQL](../../agent_results/multi_agent_postgres.xml) |
| Live | BLOCKED. Chưa gọi LLM hoặc Google thật. Trong workflow mới, catalog được đọc và membership ứng viên lưu ở artifact của workflow. Snapshot offline giữ nguyên checksum. Việc đối chiếu trực tiếp 900 hàng với Supabase còn chờ quyền live. |

### Lượt gọi trong các ca đối chiếu

| Ca | A | Planner | B ban đầu | B bổ sung | C | Planning Engine | LLM |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Artifact mẫu offline | 1 | 1 | 1 | 0 | 1 | 0 | 0 |
| B yêu cầu xác minh lại scope | 2 | 2 | 2 | 0 | 1 | 0 | 0 |
| Thiếu độ phủ, delta hợp lệ | 1 | 1 | 1 | 1 | 2 | 0 | 0 |
| Xác nhận giữ cap qua API PostgreSQL | 1 | 1 | 1 | 0 | 1 | 0 | Parser fixture 1 lượt, provider 0 |
| Xác nhận điều kiện giá | 1 | 1 | 1 | 0 | 2 | 0 | 0, adapter giả |
| Delta alias trùng | 1 | 1 | 1 | 1 | 1 | 0 | 0, adapter giả |
| Replay C trực tiếp, mỗi fixture | 0 | 0 | 0 | 0 | 1 | 0 | 2 lượt mock gồm Budget Preferences và Spending Strategy. Price Estimation 0. |

Các fixture workflow dùng adapter A/B/C thay thế hoặc catalog giả. Ca SQL catalog dùng PostgreSQL cục bộ. Các con số này không đại diện latency, token hay tỷ lệ thành công của môi trường live.

Baseline JUnit có 7 `AssertionError` và 12 `FileNotFoundError`. Lượt đối chiếu giữ nguyên danh sách theo ID và loại lỗi. Skips của PostgreSQL trong lượt offline bao gồm các ca mới, đã chạy riêng bằng một PostgreSQL 17 cục bộ dùng cho kiểm thử.

```powershell
python -m pytest --tb=short --junitxml=agent_results/multi_agent_final_regression.xml
python scripts/verify_multi_agent_baseline.py --probes agent_results/multi_agent_after_probes.json --replay agent_results/p0_multi_agent_after.json --junit agent_results/multi_agent_final_regression.xml
python -m pytest backend/tests/test_interaction_database.py -m postgres -q
npm.cmd test
npm.cmd --prefix frontend run build
```

Suite PostgreSQL cô lập dùng `INTERACTION_TEST_DATABASE_URL`. Suite đầy đủ dùng `TEST_DATABASE_URL` và cần một DB test trống khác có cài pgvector.

### Trước và sau

| Phần | Trước | Sau |
| --- | --- | --- |
| Điều phối A/B/C | A và Planner có câu hỏi hiện hành. B là một lượt gợi ý, sau C dựng thẳng handoff. | Policy versioned, question/answer typed, tìm bổ sung theo target, audit usage và checkpoint tiếp tục. |
| Dữ kiện và lịch sử | Graph invalidation theo thứ tự node. | Input revision cùng projection của producer, lineage theo artifact, canonical receipts và CAS khi ghi delta. |
| Điểm và nguồn giá | Agent C đánh giá theo pipeline hiện hành. Orchestrator tổng hợp 60/40. | Giá, công thức, rank và provenance giữ parity trên cùng input. Handoff bổ sung metadata truy vết. |
| Điểm dừng | Nhánh mock có các node lập itinerary. | Nhánh điều phối mới dừng tại handoff hoặc checkpoint chờ. Trong ca mẫu, Engine, Validator và Explainer đều có 0 lời gọi. |

## Artifact và contract kết nối sau này

Đây là phần định danh của payload được sinh từ fixture offline. Payload đầy đủ gồm hai ứng viên, điểm theo role, toàn bộ BudgetEvaluation và metadata đầu vào. [PlanningHandoff từ fixture](../../agent_results/multi_agent_planning_handoff.json)

```json
{
  "schema_version": "1.1",
  "trip_id": "21a17124-c965-49a1-b057-6987670b9114",
  "readiness": "USER_ACTION_REQUIRED",
  "score_weights": { "place_weight": 0.6, "budget_weight": 0.4 },
  "lineage": {
    "workflow_id": "3cf7436a-b5da-4df2-9d70-ec3de7070af5",
    "input_revision": 0,
    "stop_reason": "NO_ACTION",
    "refs": {
      "trip_request_id": "87c8407e-442e-4bbd-983c-5b71379154a6",
      "destination_result_id": "cfb77e45-8086-4266-9715-6037701f6a1a",
      "time_constraints_id": "92539bbe-aa3c-4ab9-89c1-70c290a18731",
      "candidates_id": "0ee5cf87-b893-4d87-b700-5e2c9e9ed743",
      "costed_candidates_id": "a762c79e-fb4b-4863-9183-8f714bcbc80a"
    }
  }
}
```

Downstream lấy snapshot hiện hành qua `GET /api/v1/requests/{request_id}/planning-handoff`, kiểm version và lineage, rồi đọc `readiness`, `blockers`, `conflicts` và `engine_blockers`. Ghép `budget_evaluation.places` với `scores` bằng `place_id`, sau đó ghép rating trong đúng group và role. Các trường price unit, confidence, provenance và điều kiện áp dụng nằm trong BudgetEvaluation. Request và TimeConstraints giữ ràng buộc người dùng và cửa sổ theo giờ địa phương. `engine_blockers` ghi tiền đề của adapter tương lai, gồm dữ liệu di chuyển, day endpoints và cách biểu diễn role scores/shared costs. [JSON Schema](../../shared/schemas/planning_handoff.json) · [API](../api/CHAT_API.md)

## File bàn giao

| File | Chức năng |
| --- | --- |
| `ai/orchestration/interaction_contracts.py`, `interaction_policy.py`, `interaction_runtime.py` | Contract, policy thuần và adapter gom tín hiệu. |
| `ai/orchestration/graph_workflow.py`, `workflow_state.py`, `dependency_invalidation.py` | Wiring LangGraph, snapshot versioned, active refs và projection. |
| `ai/orchestration/budget_interactions.py`, `clarification_answers.py`, `clarification_policy.py` | Basis của câu hỏi, kiểm action, facts và counter. |
| `ai/orchestration/candidate_pool.py`, `search_targets.py`, `search_progress.py`, `search_quota.py` | Membership canonical, target, quota và no-progress. |
| `ai/orchestration/planning_handoff.py` | Handoff versioned, hợp đồng readiness và lineage. |
| `ai/planning/constraint_planner.py`, `time_boundaries.py`, `place_references.py` | Dữ kiện Planner actionable, thời gian hiệu lực và đối chiếu ID. |
| `ai/agents/budget/contracts.py`, `demand.py` | Adapter facts/must-visit và dùng chung phép chiếu biên ngày. |
| `ai/agents/recommendation/agent.py`, `contracts.py`, `supplemental.py`, `google_places.py`, `limiter.py` | Issue producer B, catalog/Google supplemental và tính usage. |
| `ai/config.py`, `ai/interface.py`, `ai/agents/interfaces.py` | Cấu hình feature flag, quota và port B tùy chọn. |
| `backend/alembic/versions/20261217_supplemental_ops.py`, `20261217_planning_questions.py`, `backend/app/db/models.py` | Ledger, counter, trigger và unique constraints. |
| `backend/app/repositories/supplemental_operations.py`, `clarifications.py`, `place_catalog.py` | Claim CAS, canonical question, rebind và truy vấn catalog read-only. |
| `backend/app/services/persistence.py`, `conversations.py` | Commit ngắn trước outbound, lưu snapshot và tiếp tục receipt. |
| `backend/app/api/chat.py`, `workflows.py` | Action, checkpoint và handoff API. |
| `frontend/src/features/chat/components/ChatsHome.tsx`, `PlanningFactForm.tsx`, `frontend/src/features/chat/services/chatApi.ts` | Hiển thị và gửi action có revision. |
| `shared/contracts.py`, `shared/export_schemas.py`, `shared/schemas/{pending_question,answer_history,interaction_question,interaction_answer,planning_handoff}.json` | Wire envelopes và JSON Schema công khai. |
| `ai/tests/test_{interaction_contracts,interaction_graph,interaction_policy,multi_agent_baseline,search_operations}.py` | Test policy, contract, fixture graph, baseline và tìm bổ sung. |
| `backend/tests/test_{interaction_database,database,full_backend,persistence}.py`, `frontend/tests/chat-api.test.ts` | PostgreSQL, hành vi HTTP, ORM migration và serialization của frontend. |
| `scripts/{verify_multi_agent_baseline,replay_multi_agent_scores}.py`, `docs/ai/multi_agent_baseline.json` | Khóa baseline, tái hiện số liệu và so theo ID. |
| `docs/api/CHAT_API.md`, `docs/ai/MULTI_AGENT_IMPLEMENTATION_TASKS.md`, báo cáo này | Contract tích hợp và tiến độ nghiệm thu. |

## Trạng thái và điều kiện còn lại

**10 PASS, 14 IN_PROGRESS, 2 BLOCKED.** Feature flag mặc định tắt và được khóa theo phiên bản khi tạo workflow.

| ID | Trạng thái | Evidence và phần còn lại |
| --- | --- | --- |
| QA-01 | PASS | Manifest, comparator và 2 unit tests. Baseline 16/16 probe, 748/900 giá, 369 có cả hai điểm. Full regression trước thay đổi 757 passed, 19 failed, 40 skipped, 1 deselected. 19 lỗi đúng ID và loại. Ba CSV đúng SHA-256. |
| CTR-01 | PASS | Contract, port B và payload công khai. 11 contract tests, producer B typed và vòng đời payload HTTP trên PostgreSQL cô lập. |
| CTR-02 | PASS | 23 policy tests, gồm revision/reconcile, ưu tiên cận chi exact, thiếu capability, refusal, quota và thứ tự ổn định. A/B/C và Planner chạy qua graph fixture. |
| ST-01 | PASS | Snapshot pin policy/revision/phase/quota. Load câu hỏi destination cũ, round-trip snapshot mới và từ chối lineage khác workflow. Save/reload trên PostgreSQL cô lập. |
| DEP-01 | IN_PROGRESS | Signature và projection theo stage. Test edit ngân sách, biên giờ, facts và rebind giữ refs đúng. Còn ma trận toàn bộ biến thể edit. |
| ST-02 | IN_PROGRESS | PostgreSQL cô lập đạt rollback issue, race hai issuer, rebind giữ ID, commit answer và chặn câu thứ tư. Còn kiểm rollback facts qua graph và cổng full migration. |
| ST-03 | PASS | PostgreSQL cô lập kiểm claim race, reservation trước outbound, rollback start, reconcile, rollback result, replay receipt, late result và lock workflow được giải phóng lúc B chờ. |
| DEST-01 | IN_PROGRESS | Dùng đường A hiện có. Fixture chọn option đúng giữ provenance/timezone và chạy B sau chọn. Còn ma trận delegation/exhaustion với policy mới. |
| TCP-01 | IN_PROGRESS | Cùng helper local time với C. Fixture conflict → trả lời → B/Handoff nhận 09:16, A giữ binding. Còn ranh giới ngày/giờ và lỗi planner đầy đủ. |
| REC-01 | PASS | Suite B gốc cùng test producer typed. Kiểm empty pool, thiếu taxonomy, provider quota và scope. Warning tự do chỉ phục vụ hiển thị. |
| REC-02 | IN_PROGRESS | Match tên trả tập ID, exact ID có ưu tiên; scope revalidation giữ binding. Còn test catalog trùng tên, avoid và evidence xuyên C. |
| REC-03 | IN_PROGRESS | Fixture scope, khóa không đổi đích, và one-shot empty rescue qua B trước C đã đạt. Còn ma trận fixture identity/refuse đầy đủ. |
| CB-01 | IN_PROGRESS | Mapper theo slot, scope và reference. Output C thật sinh recheck cùng place. Còn fixture aggregate coverage chồng slot và lodging. |
| CB-02 | PASS | Catalog adapter và Google transport/limiter giả đã qua kiểm thử. Truy vấn PostgreSQL thực ưu tiên dữ liệu giá và giữ nguyên giá fixture. |
| CB-03 | IN_PROGRESS | Fixture delta hợp lệ, alias trùng và ID mới không tăng coverage đều đi đúng nhánh. PostgreSQL ghi hai pool và một receipt. Còn fault injection lúc HTTP resume sau crash. |
| CU-01 | IN_PROGRESS | Câu hỏi cận chi exact, điều kiện tariff, số đêm và lịch sử decline/unknown. Fixture vượt cap một đồng đạt. Còn fixture tariff thật và shared pass. |
| CU-02 | IN_PROGRESS | Typed action và một BudgetInput cho C/handoff. Xác nhận giá chỉ chạy lại C. Loại facts khi tariff đổi. Còn ca đổi tuổi qua UI và shared pass nhiều địa điểm. |
| CU-03 | IN_PROGRESS | HTTP action, receipt và checkpoint kiểm trên PostgreSQL cô lập. 46 frontend tests và build đạt. Còn ma trận giao diện supersede/rebind. |
| DEP-02 | IN_PROGRESS | Stale trước parser, no-op giữ checkpoint, rebind giữ ID/counter đã chạy qua graph. Còn race hai edit khác input ID và hydration dữ liệu cũ. |
| OPS-01 | PASS | Canonical alias, xung đột, same-name/must/avoid/cap. PostgreSQL đọc hai pool artifact khác nhau. C và handoff dùng membership hiện hành. |
| OPS-02 | PASS | Reserve theo workflow/revision và optional cap. Test Google limiter giả, PostgreSQL claim/retry/rollback, held reservation và actual usage. Khi nạp checkpoint, quota lấy từ receipt DB. |
| OPS-03 | IN_PROGRESS | Graph đã kiểm alias trùng và ID mới không tăng coverage. Còn ma trận overlapping slots và distinct coverage ở cấp chuyến. |
| HAND-01 | PASS | Handoff 1.1 giữ refs/revision/stop reason. Replay 917 dòng giữ điểm/rank/null và provenance. Đủ 4 readiness, test tamper snapshot và API trả artifact hiệu lực. |
| HAND-02 | IN_PROGRESS | Cả stop-after B/C và resume, WAITING_USER, blocked upstream, 4 readiness và zero-engine đã qua fixture. Còn fault E2E ở các task phụ thuộc. |
| QA-02 | BLOCKED | Full migration trên PostgreSQL tạm thiếu pgvector ở migration cũ. 6 PostgreSQL tests cô lập và 46 frontend tests đạt. JUnit khớp 19 lỗi baseline. Còn full PostgreSQL và các ca E2E đã ghi. |
| QA-03 | BLOCKED | Cần QA-02 và môi trường được cấp quyền provider/Supabase read-only. |

Trạng thái theo từng ID, file và evidence cập nhật trực tiếp trong [bảng 26 task](MULTI_AGENT_IMPLEMENTATION_TASKS.md#tiến-độ-triển-khai). `PASS` chỉ áp dụng cho task đã có đủ bằng chứng. Các mốc còn lại gồm kiểm hết các nhánh luồng hiếm, full migration và regression PostgreSQL có pgvector, và sáu ca Live Eval read-only trước khi xem xét bật feature flag trên môi trường thật.
