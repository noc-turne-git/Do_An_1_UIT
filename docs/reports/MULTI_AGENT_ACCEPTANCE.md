# Nghiệm thu Multi-Agent Travelio

> Tài liệu lịch sử: số liệu và trạng thái áp dụng cho đợt ghi nhận, không xác nhận thiết kế hoặc môi trường hiện tại. Xem [mục lục tài liệu](../README.md).

Chat đã chạy từ lượt người dùng qua `PlanningHandoff` đến lịch trình đã kiểm trong các ca offline và PostgreSQL cô lập. Kết quả PostgreSQL canonical và hướng dẫn tự kiểm thử chat nằm ở phần nghiệm thu offline cuối báo cáo. QA-03 chờ nghiệm thu live.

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
    End -->|Chat có handoff sẵn sàng| Routing["Routing Matrix và PlanningInput"]
    Routing --> Solver["CP-SAT"]
    Solver -->|Có lịch khả thi| Validator["Validator"]
    Validator -->|Chấp nhận| Plan["Lưu và trả lịch qua chat"]
    Routing -->|Thiếu dữ liệu| Edit["Chờ điều chỉnh"]
    Solver -->|Vô nghiệm hoặc hết thời gian| Edit
    Validator -->|Bác kết quả| Edit
    Edit --> Parse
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
| Offline regression | Baseline có 757 passed, 19 failed, 40 skipped và 1 deselected. Lượt đầy đủ sau triển khai có 820 passed, 19 failed, 46 skipped và 1 deselected. Đối chiếu JUnit giữ cùng 19 ID và loại lỗi. [Manifest](../ai/multi_agent_baseline.json) · [JUnit sau triển khai](../../agent_results/multi_agent_final_regression.xml) |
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

Downstream lấy snapshot hiện hành qua `GET /api/v1/requests/{request_id}/planning-handoff`, kiểm version và lineage, rồi đọc `readiness`, `blockers`, `conflicts` và `engine_blockers`. Ghép `budget_evaluation.places` với `scores` bằng `place_id`, sau đó ghép rating trong đúng group và role. Các trường price unit, confidence, provenance và điều kiện áp dụng nằm trong BudgetEvaluation. Request và TimeConstraints giữ ràng buộc người dùng và cửa sổ theo giờ địa phương. `engine_blockers` ghi tiền đề còn thiếu cho adapter, chẳng hạn endpoint chỉ định chưa có dữ liệu hoặc loại chi phí dùng chung chưa biểu diễn được. [JSON Schema](../../shared/schemas/planning_handoff.json) · [API](../api/CHAT.md)

## Nghiệm thu endpoint ngày 17/12/2026

Điểm đầu và cuối từ ngày nhận phòng đến hết ngày trả phòng mặc định là khách sạn CP-SAT chọn trong một lần solve. Phương án dùng một kỳ lưu trú N đêm liên tiếp từ ngày 1 theo mô hình hiện có. Với chuyến lưu trú một phần, ngày N+1 là ngày trả phòng. Những ngày sau đó và toàn bộ chuyến không lưu trú dùng đầu mở ở mỗi phía để trống. Endpoint chỉ định theo ngày được ưu tiên hơn địa điểm đến hoặc rời chuyến. Điểm ngoài pool cần tọa độ hoặc cặp ma trận đã bao phủ ID. Tên trùng cần căn cứ phân giải. Quy tắc mặc định không phát sinh câu hỏi.

Routing Matrix Provider nhận vị trí thực. Adapter thêm hàng và cột 0 cho đầu mở để lập mô hình. Extraction ghi `null` cho thời lượng chặng qua đầu mở và cho thời điểm đến điểm cuối khi chặng cuối đi qua đầu mở. Validator kiểm lại cả endpoint hiệu lực lẫn các giá trị thiếu này. Haversine vẫn ghi provenance `ESTIMATED` cho định tuyến từ tọa độ.

| Chốt nghiệm thu | Kết quả |
| --- | --- |
| Lưu trú đủ và một phần | Điểm đầu/cuối theo khách sạn hiệu lực, trả phòng đúng ngày, giá phòng tính đúng một lần, đầu mở sau kỳ lưu trú. |
| Chuyến không lưu trú | Chạy khi người dùng chủ động bỏ lưu trú và khi handoff không có kỳ lưu trú. Provider không nhận ID ảo. Validator bác output gán 0 phút cho chặng chưa biết. |
| Endpoint chỉ định và lựa chọn khách sạn | Kiểm ưu tiên theo ngày, tên trùng, tọa độ thiếu hoặc mâu thuẫn, điểm ngoài pool và ma trận bất đối xứng. Đổi hướng chi phí phù hợp làm CP-SAT chọn được từng khách sạn. Mỗi lần gọi `plan_handoff` ghi nhận đúng một lần gọi `CpSolver.solve`. |
| Regression Python | 565 pass trước thay đổi, 572 pass sau thay đổi. Cả hai lượt có 31 skip và 1 deselect. JUnit cho cùng kết quả đối với mọi test ID có ở cả hai lượt. Một ca cũ chặn lưu trú một phần được thay bằng ca solve và kiểm lại kết quả. |
| Parity A/B/C | 16/16 probe Agent C đạt. Replay 917 dòng gồm 6 Đà Lạt, 11 Huế và 900 catalog có 0 khác biệt về giá, điểm, rank, null và provenance. |
| PostgreSQL cô lập | 7/7 pass, gồm xác nhận số đêm và phân phòng qua API, replay, reload handoff, một lần lập lịch và Validator. |
| Migration canonical | Dừng ở `CREATE EXTENSION vector` do PostgreSQL 17 cục bộ thiếu `vector.control`. |
| Frontend | 46/46 test đạt và production build thành công. |

Evidence ở `agent_results/endpoint_{before,after,db,db_full}_20261217.xml`, `endpoint_budget_probes_20261217.json` và `endpoint_score_replay_20261217.log`. Các lần chạy endpoint tiếp tục dừng graph tại handoff. Lời gọi solve phát sinh khi caller gọi `plan_handoff` với handoff hiệu lực.

## Nghiệm thu lập lịch trong chat ngày 17/12/2026

Chat tiếp tục từ PlanningHandoff hiệu lực ở trạng thái `READY` hoặc `READY_WITH_WARNINGS`. Adapter dùng Haversine mặc định để dựng hai ma trận và PlanningInput. Runtime dùng cấu hình CP-SAT hiện có với giới hạn 10 giây cho một lần solve. Quy tắc endpoint, dữ liệu Agent A/B/C và công thức 60/40 giữ theo nghiệm thu trước. Handoff công khai vẫn truy xuất được sau khi lập lịch. Các lượt yêu cầu dừng tại checkpoint vẫn kết thúc ở bước đã chỉ định.

Runtime lưu PlanningInput hiệu lực, artifact itinerary, kết quả Validator và solver attempt. Lịch đã kiểm xuất hiện dưới dạng tin nhắn theo ngày và dưới dạng dữ liệu có cấu trúc trong phản hồi chat và checkpoint. Khi người dùng sửa yêu cầu, các artifact bị ảnh hưởng mất hiệu lực và có thể được đọc lại theo ID để đối soát. Cùng `input_id` trả receipt đã commit. Một lượt lập lịch mới có thể thử lại sau timeout.

| Chốt nghiệm thu | Kết quả |
| --- | --- |
| Chat và lưu kết quả | API xác nhận 2 đêm và phân phòng, tự chạy đúng một lần CP-SAT, kiểm lịch, trả tên khách sạn và lịch theo ngày. Reload checkpoint, API result và itinerary theo trip trả cùng lịch. |
| Thiếu dữ liệu, infeasible và timeout | Handoff thiếu giá bắt buộc dừng trước solver. Một model có ràng buộc mâu thuẫn trả `INFEASIBLE` thực tế. Kiểm nhánh timeout bằng cách đưa native status `UNKNOWN` vào extraction và xác nhận lượt mới có thể lập lịch lại. |
| Validation failure | Validator thật bác lịch có hoạt động ngoài pool. Artifact chứa lịch bị bác và findings. API hiện hành không công bố lịch đó. |
| Edit, replay và rollback | No-op và replay giữ lịch, không solve lại. Edit ngân sách làm lịch cũ mất hiệu lực. Giả lập lỗi sau khi flush snapshot nhưng trước commit, kiểm revision và kết quả cũ còn nguyên, rồi gửi lại cùng `input_id` thành công. |
| Regression Python | 572 pass, 31 skip, 1 deselect và 18 subtest pass. [JUnit](../../agent_results/chat_planning_regression_20261217.xml) |
| PostgreSQL cô lập | 7/7 pass. [JUnit](../../agent_results/chat_planning_postgres_20261217.xml) |
| PostgreSQL canonical | `canonical@head` dừng tại `20261127_places_semantic_search_columns` vì PostgreSQL 17 cục bộ thiếu `vector.control`. [JUnit](../../agent_results/chat_planning_canonical_20261217.xml) |
| Frontend | 46/46 test đạt. TypeScript và Vite production build đạt với cache và output nằm trong `agent_results` do môi trường chặn ghi cache vào `node_modules/.tmp`. |

Kiểm thử chạy trong workspace và PostgreSQL cục bộ với provider fixture. Cổng pgvector và Live Eval trên môi trường có quyền provider vẫn chờ nghiệm thu.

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
| `docs/api/CHAT.md`, báo cáo này | Contract tích hợp và kết quả nghiệm thu. |

## Nghiệm thu offline toàn hệ thống

**25 task PASS, QA-03 chờ nghiệm thu live tại thời điểm báo cáo.** Bằng chứng kiểm thử được tổng hợp trong bảng dưới đây. Các lượt kiểm dùng dữ liệu fixture, transport giả và PostgreSQL trên loopback. Dữ liệu Supabase và trạng thái feature flag của môi trường live giữ nguyên.

| Cổng | Bằng chứng |
| --- | --- |
| Regression Python | 626 test đạt, gồm 34 test PostgreSQL, cùng 18 subtest. Một ca live được deselect. 571 ID chung giữa lượt đầu và lượt cuối có cùng kết quả. Ca lodging còn lại được tham số hóa thành ca một đêm và hai đêm. Trong 19 ID lỗi của manifest lịch sử, một ID hiện chạy và đạt, 18 ID vắng trong checkout này. [JUnit suite chính](../../agent_results/offline_acceptance_release.xml) · [JUnit places](../../agent_results/offline_acceptance_release_places.xml) · [So sánh theo ID](../../agent_results/offline_regression_comparison.json) |
| Workflow A/B/C | Fixture đích rõ, quyền chọn/delegation, từ chối scope và định danh, cửa sổ theo ngày/giờ địa phương, no-op và ma trận edit. Kiểm giá Unknown, biểu phí tuổi, vé dùng chung và cận chi chênh một đồng. |
| C → B → C | Phân biệt thiếu chỗ và thiếu giá, coverage distinct cấp chuyến, alias trùng và kỳ lưu trú một phần. Lỗi sau commit pool vẫn cho HTTP retry tiếp tục từ pool đó và giữ một operation receipt. |
| PostgreSQL | PostgreSQL 17.6 + pgvector 0.8.2. `canonical@head` đạt với dữ liệu cũ được nâng cấp. Truy vấn cosine thực trên vector 1024 chiều chọn đúng catalog trong scope. SQLAlchemy phát một cảnh báo khi reflect kiểu vector. Hai edit cạnh tranh cho một 201 và một 409. Rollback facts giữ lại câu hỏi đang mở. Kiểm được snapshot terminal khi lỗi upstream. |
| Engine, Routing và Validator | Có ca solver native khả thi và infeasible. Timeout kiểm bằng status `UNKNOWN` tại extraction và thử lại ở lượt sau. Kiểm endpoint mở, lưu trú đủ/một phần, phí phòng mỗi kỳ, ma trận có hướng, provenance Haversine và Validator chặn lịch ngoài pool. Reload chat, request result và trip trả cùng lịch đã chấp nhận. |
| Parity | 16/16 probe Agent C. Replay 6 Đà Lạt, 11 Huế và 900 catalog. Không có khác biệt theo ID về giá, điểm, rank, null và provenance. [Probes](../../agent_results/offline_acceptance_budget_probes.json) · [Replay](../../agent_results/offline_acceptance_scores.json) |
| Frontend | 47 test đạt. TypeScript và Vite production build đạt với cache/output trong `agent_results`. Vite báo một bundle lớn hơn ngưỡng 500 kB. [Tests](../../agent_results/offline_frontend_tests.log) · [Build](../../agent_results/offline_frontend_build.log) |
| Trace và cờ | Cờ mặc định tắt. Factory chat gắn B/C, tạo interaction cho workflow có tài khoản và thực thi handoff. Trace fixture thiếu dữ kiện chọn END tại event 110. Fixture cứu pool trống chọn tìm bổ sung tại event 64 và END tại event 113. [Preflight cờ](../../agent_results/offline_flag_preflight.txt) · [Trace thiếu dữ liệu](../../agent_results/offline_trace_summary.txt) · [Trace tìm bổ sung](../../agent_results/offline_supplement_trace_summary.txt) |

Các thay đổi phát sinh từ ca kiểm gồm chờ khóa chat ngoài event loop, ghi đúng projection và snapshot lỗi với ràng buộc bất biến của PostgreSQL, hydrate đánh giá C cũ, nối dữ kiện tuổi với biểu phí đã review, đo tiến triển theo coverage của C và sửa adapter mock đọc đúng offer khi được ủy quyền.

pgvector được biên dịch vào bản sao PostgreSQL trong `agent_results/offline_pg17`. Cluster test lắng nghe `127.0.0.1:55493`, dùng data dir riêng, tạo mới database canonical, interaction, hotel và places cho mỗi lượt. Hai suite places dùng database rỗng riêng vì kiểm import/DDL trong transaction. [Script chạy lại trên workspace Windows đã chuẩn bị](../../agent_results/run_offline_postgres.ps1) · [Hướng dẫn build pgvector trên Windows](https://github.com/pgvector/pgvector/tree/v0.8.2#windows)

Từ root workspace đã chuẩn bị, chạy lại PostgreSQL và regression với `powershell -NoProfile -File agent_results/run_offline_postgres.ps1 -Label replay`. Thêm `-PostgresOnly` để chạy riêng integration PostgreSQL. Chạy `npm test` cho frontend. Hai file JUnit ghi suite chính và hai suite places, tương ứng với các database fixture được khởi tạo riêng.

Trace giữ cả sequence và payload theo run ID. [Raw trace handoff](../../agent_results/offline_workflow_traces/offline-workflow-acceptance/runs/29405e22-b080-4733-9992-b0f05320300b/events.jsonl) · [Raw trace tìm bổ sung](../../agent_results/offline_workflow_traces/offline-supplement-acceptance/runs/0f73bc73-d34d-4598-aab0-dd6cf30b54f2/events.jsonl)

## Tự kiểm thử live trên chat

Chuẩn bị một môi trường development có Auth và PostgreSQL riêng cho tài khoản test. Database cần sẵn schema `canonical@head`, pgvector, catalog địa điểm, giá và khách sạn cho các đích sẽ thử. Tài khoản Auth cần có ID tương ứng trong database lưu workflow. Chat sẽ ghi tin nhắn và kết quả vào database development. Các thao tác truy vấn catalog khi chat chỉ đọc dữ liệu địa điểm và giá.

1. Tại root, dùng `.env.local` cho frontend và `backend/.env` cho backend. Với cài đặt mới, sao chép từ hai file `.env.example` tương ứng.
2. Điền `SUPABASE_URL` và `SUPABASE_PUBLISHABLE_KEY` cho backend, `VITE_SUPABASE_URL` và `VITE_SUPABASE_PUBLISHABLE_KEY` cho frontend, cùng trỏ đến Auth development. Điền `DATABASE_URL` cho database development. Giữ `VITE_API_BASE_URL` trống để dùng proxy Vite ở local.
3. Bật các biến dưới đây. Dùng model và key của môi trường development. `OPENAI_BASE_URL` chỉ cần nếu dùng endpoint OpenAI-compatible riêng.

   ```dotenv
   PLANNING_INTERACTIONS_ENABLED=true
   PLACE_RECOMMENDATION_ENABLED=true
   LLM_PROVIDER=openai
   OPENAI_MODEL=<model-development>
   OPENAI_API_KEY=<key-development>
   ```

   `GOOGLE_MAPS_API_KEY` cấp capability Google nếu ca cần tìm ngoài catalog. `PLACE_EMBEDDING_API_KEY`, `PLACE_EMBEDDING_BASE_URL` và model phù hợp với vector trong catalog cần cho tìm ngữ nghĩa. Routing mặc định dùng Haversine từ tọa độ. `AGENT_RUNTIME_ENABLED` là cấu hình riêng của adapter mock. Factory chat tự tiếp tục từ handoff đủ dữ kiện sang CP-SAT và Validator.

4. Chạy từ root bằng PowerShell. Bước cài đặt chỉ cần cho workspace mới.

   ```powershell
   npm --prefix frontend ci
   .\.venv\Scripts\python.exe -m pip install -e ./shared -e './ai[test]' -e './backend[test]'
   npm run dev:all
   Invoke-RestMethod http://127.0.0.1:8001/api/v1/health
   ```

   Nếu chưa có `.venv`, tạo bằng `python -m venv .venv`. Chạy lệnh health từ terminal thứ hai ngay sau khi backend khởi động. Endpoint này kiểm tra tiến trình. Mở [Travelio Chat](http://localhost:5173/chats), đăng nhập tài khoản test và tạo hội thoại mới sau khi bật cờ vì workflow đã tạo giữ policy trong snapshot. Khởi động lại backend sau khi sửa `backend/.env`.

| Ca | Câu chat mẫu và cách kiểm tra |
| --- | --- |
| Đích rõ, lịch hoàn chỉnh | “Lên lịch Đà Lạt từ 12 đến 14/3/2027 cho 2 người lớn, không có trẻ em. Ngân sách 5 triệu cho cả nhóm, gồm ăn uống và vé. Tôi tự lo chỗ ở.” Kiểm lịch theo ngày và tải lại hội thoại để so kết quả. |
| Mơ hồ và quyền chọn | “Từ 12 đến 14/3/2027, hai người lớn, ngân sách 5 triệu. Tôi phân vân Huế và Đà Lạt, hãy gợi ý trước.” Khi có lựa chọn, trả lời “Tôi chọn Huế” hoặc mở hội thoại khác và trả lời “Bạn chọn giúp mình”. Đối chiếu provenance với cách chọn thực tế. |
| Gia đình và biểu phí | “Nhà tôi có 2 người lớn và 2 trẻ, đi Huế 12–14/3/2027, trần 4 triệu gồm vé và ăn uống. Bắt buộc ghé Đại Nội. Nếu giá vé phụ thuộc độ tuổi thì hỏi tôi.” Khi câu hỏi tuổi xuất hiện, nhập `7, 12`. So lại căn cứ và revision sau khi tải trang. |
| Khách sạn đủ và một phần | “Đi Đà Lạt 12–15/3/2027 cho 3 người lớn. Ngân sách 9 triệu gồm khách sạn và ăn uống. Hãy tìm chỗ ở từ đêm đầu, 2 đêm, chia hai phòng 2 và 1.” Kiểm điểm đầu và cuối theo khách sạn đến hết ngày trả phòng. Thử biến thể 3 đêm trong hội thoại mới. |
| Endpoint chỉ định | “Đi Huế ngày 12/3/2027 cho 2 người lớn. Tôi đến Ga Huế lúc 08:30, rời Bến xe phía Nam lúc 18:00. Riêng ngày đó hãy bắt đầu ở Ga Huế và kết thúc ở Bến xe phía Nam. Ngân sách 1,5 triệu.” Kiểm ngày và giờ địa phương, ID/tọa độ địa điểm được chọn và endpoint trong lịch. |
| Trần thấp và giữ nguyên | “Đi Huế một ngày 12/3/2027 cho 3 người lớn, bắt buộc ghé Đại Nội. Trần cứng 100.000 đồng cho cả nhóm gồm vé, không vượt trần.” Nếu dữ liệu có cận dưới đã xác nhận vượt trần, thử giữ nguyên rồi sửa ngân sách. Nếu giá chưa xác minh, đối chiếu blocker hoặc cảnh báo theo evidence. |
| Pool mỏng, tìm bổ sung | “Đi Huế ngày 12/3/2027 cho 2 người. Tôi cần quán chay phục vụ trong khung 11:45–12:30, ưu tiên nơi có giá kiểm chứng và không mở rộng khỏi Huế.” Xem target theo vai trò, khung giờ và scope. Khi hệ thống xin phép mở rộng, chọn giữ nguyên ở một lượt và cho phép ở lượt thử khác. |
| Chỉnh sửa sau khi có lịch | Trong ca Đà Lạt, gửi “Tăng ngân sách lên 6 triệu, ngày thứ hai bắt đầu lúc 09:30, tránh Chợ Đà Lạt.” Kiểm lịch theo revision mới. Gửi lại yêu cầu tương đương rồi tải lại trang để kiểm reuse kết quả. |

Nếu ngày mẫu đã qua, đổi sang các ngày tương lai cùng độ dài. Với các ca phụ thuộc dữ liệu, câu hỏi và readiness thực tế đi theo evidence của catalog. Dùng checkpoint dưới `/api/v1/chat/conversations/{conversation_id}/checkpoint` và handoff dưới `/api/v1/requests/{workflow_id}/planning-handoff` để đối chiếu revision, phase, readiness và itinerary. Nếu cần đọc trace, bắt đầu bằng `python -B -m ai.trace_view --run-id <run_id> --mode summary`.
