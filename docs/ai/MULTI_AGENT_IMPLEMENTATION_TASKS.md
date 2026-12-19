# Backlog triển khai điều phối Multi-Agent Travelio

Phạm vi từ lượt chat đến checkpoint `PlanningHandoff`. Đây là kế hoạch triển khai dựa trên working tree và commit `d9550da` được kiểm tra cùng thiết kế và nghiệm thu ngày 16/12/2026. Các tiêu chí bên dưới là điều kiện nghiệm thu của công việc tương lai. [Thiết kế điều phối](MULTI_AGENT_ORCHESTRATION.md) · [Nghiệm thu Agent C](../../agent_results/agent_c_fixed_acceptance_2026-12-16.md)

Phạm vi `stop_after` và handoff-only của các task vẫn dùng cổng dừng tại checkpoint. Chat hiện có bước tiếp tục sang Planning Engine và Validator khi handoff đủ dữ kiện. [Nghiệm thu toàn hệ thống](MULTI_AGENT_ACCEPTANCE.md#nghiệm-thu-offline-toàn-hệ-thống)

## 1. Audit và ranh giới triển khai

| Trạng thái | Source đã kiểm | Quyết định chia việc |
| --- | --- | --- |
| Tái sử dụng | `LangGraphOrchestrator` có `STEPS`, validate output, `stop_after` và nhánh dừng tại handoff của C. Mock graph có đường chạy solver riêng. | Thêm policy có version ở đường A/B/C và giữ các checkpoint legacy. [Graph](../../ai/orchestration/graph_workflow.py) |
| Tái sử dụng | A có `select`, session clarification, policy theo intent, provenance, timezone và durable final-resolve. | Giữ đường chính. Thêm kiểm thử nối graph mới và adapter chỉ xác minh đích đang giữ. [Graph](../../ai/orchestration/graph_workflow.py) · [Quyền chọn đích](../../ai/orchestration/destination_resolution.py) |
| Bổ sung | `TripRequest.missing_fields` và `normalize_trip_dates` đã xử lý thiếu ngày. Planner nhận defaults có cấp quyền, dựng cửa sổ hoạt động và trả `PlannerIssue`. Graph chuyển sang clarification khi các issue đều là thiếu field. `TimeConstraints` yêu cầu các ngày liên tiếp. Agent C đã cắt biên giờ đến/rời theo timezone của chuyến đi khi kiểm coverage. | Giữ hợp đồng ngày liên tiếp. Bổ sung kiểm tra biên, câu hỏi có thể trả lời và cách chiếu cửa sổ hiệu lực dùng chung khi B lọc slot và khi bàn giao. [Contract](../../shared/contracts.py) · [Planner](../../ai/planning/constraint_planner.py) · [Ngày](../../ai/orchestration/date_normalization.py) · [Day limits của C](../../ai/agents/budget/demand.py) |
| Bổ sung | B có `find`, truy vấn city/taxonomy và reference, bộ lọc/xếp hạng, limiter Google. B dùng budget và `meta.raw_prompt` trong phân loại. Report exhausted mô tả taxonomy. Helper resolve tên có thể chọn theo thứ tự ID khi trùng tên. | Thêm issue có kiểu, tra định danh an toàn, search theo target và port capability. Giữ report gốc và hành vi caller `find`. [B](../../ai/agents/recommendation/agent.py) · [Catalog](../../backend/app/repositories/place_catalog.py) · [Reference resolver](../../ai/planning/place_references.py) |
| Tái sử dụng và nối contract | `BudgetEvaluation` đã có diagnostics, `required_cost` và telemetry. `BudgetInput` nhận confirmations, nhưng graph chưa truyền các field đó. | Xây adapter và policy. Giữ trình tự Budget Preferences, Price Estimation, Spending Strategy, công thức phân bổ/reference, Budget Score/Rank, confidence, provenance và UNKNOWN. Giữ cách đọc `agent_c_budget` và toàn bộ 900 hồ sơ. Mọi đề xuất thay đổi nghiệp vụ cốt lõi được báo cáo riêng kèm fixture và lý do. [Contract C](../../ai/agents/budget/contracts.py) · [Pipeline C](../../ai/agents/budget/agent.py) · [Nguồn giá](../../ai/agents/budget/prices.py) |
| Bổ sung | Chat có receipt, khóa conversation, expected revision tùy chọn và kiểm workflow/episode/question. Persistence lưu JSON `GraphRun` và đối chiếu canonical episode/questions. Graph compile trực tiếp và dùng invalidation theo suffix. Guest dùng đường hiện hành. | Tái sử dụng persistence và identity hiện có. Thêm phiên bản snapshot, dependency, operation receipt và action revision bắt buộc trên nhánh mới của account-owned workflow. [Chat](../../backend/app/api/chat.py) · [Persistence](../../backend/app/services/persistence.py) · [Turns](../../ai/orchestration/turns.py) |
| Chưa có | Bổ sung có target, active pool merge, no-progress và planning interaction typed xuyên API/UI. Builder đã có handoff và 60/40 nhưng chưa có cổng kết thúc theo policy mới. | Tách side effect khỏi policy thuần, dùng builder/scorer hiện có và thêm lý do dừng/lineage. [Handoff](../../ai/orchestration/planning_handoff.py) · [Scorer](../../ai/orchestration/score_aggregation.py) |
| Ngoài phạm vi | Planning Engine, chọn danh sách cuối, gán điểm vào ngày, tối ưu tuyến đường và tích hợp solver. | Điểm cuối của nhánh này là LangGraph `END` sau handoff có hiệu lực, checkpoint chờ hoặc bị chặn. Engine, validator và explainer chỉ thuộc các đường legacy tương ứng. |

## 2. Bảng task

### Tiến độ triển khai

| ID | Trạng thái | Thay đổi, kiểm thử và bước còn lại |
| --- | --- | --- |
| QA-01 | PASS | Manifest, comparator và 2 unit tests. Baseline 16/16 probe, 748/900 giá, 369 có cả hai điểm. Full regression trước thay đổi 757 passed, 19 failed, 40 skipped, 1 deselected. 19 lỗi đúng ID và loại. Ba CSV đúng SHA-256. |
| CTR-01 | PASS | Contract, port B và payload công khai. 11 contract tests, producer B typed và vòng đời payload HTTP trên PostgreSQL cô lập. |
| CTR-02 | PASS | 23 policy tests, gồm revision/reconcile, ưu tiên cận chi exact, thiếu capability, refusal, quota và thứ tự ổn định. A/B/C và Planner chạy qua graph fixture. |
| ST-01 | PASS | Snapshot pin policy/revision/phase/quota. Load câu hỏi destination cũ, round-trip snapshot mới và từ chối lineage khác workflow. Save/reload trên PostgreSQL cô lập. |
| DEP-01 | PASS | Spy graph kiểm đích, giờ, cap, travelers, sở thích, must/avoid, facts, no-op và weights. Đổi weights chỉ tạo handoff mới. |
| ST-02 | PASS | Canonical PostgreSQL kiểm race issue, counter, rebind, upgrade dữ liệu cũ và rollback. HTTP fault sau khi flush xác nhận rollback cùng answer, facts, câu hỏi và revision, sau đó gửi lại cùng ID thành công. |
| ST-03 | PASS | PostgreSQL cô lập kiểm claim race, reservation trước outbound, rollback start, reconcile, rollback result, replay receipt, late result và lock workflow được giải phóng lúc B chờ. |
| DEST-01 | PASS | Stale episode bị loại trước parser. Đích mơ hồ chờ User. PostgreSQL kiểm bốn thứ tự hết lượt hỏi vẫn giữ quyền User. Hội thoại bật policy mới xác nhận delegation từ offer đã phát và dùng đúng timezone. |
| TCP-01 | PASS | Chuẩn hóa ngày một ngày từ duration. Kiểm UTC hai phía nửa đêm, làm tròn 09:16 và 17:19, lỗi khung giờ và resume. B và C nhận cùng TimeConstraints hiệu lực. |
| REC-01 | PASS | Suite B gốc cùng test producer typed. Kiểm empty pool, thiếu taxonomy, provider quota và scope. Warning tự do chỉ phục vụ hiển thị. |
| REC-02 | PASS | Catalog canonical có hai tên trùng trong phạm vi, một tên trùng ngoài vùng và alias truy về đúng ID. Kiểm hard avoid và giữ lựa chọn canonical cùng provenance xuyên BudgetInput. |
| REC-03 | PASS | Revalidate scope một lần, kiểm quyền mở rộng và refusal sau reload. Xác nhận ID phải đúng option, unknown giữ yêu cầu mơ hồ. Empty rescue chạy trước C. |
| CB-01 | PASS | Agent C thật sinh target cho lunch thiếu giá, museum đóng giờ đặc biệt, thiếu địa điểm distinct cấp chuyến, lodging và same-place recheck. Kiểm cửa sổ, count, scope và unit. |
| CB-02 | PASS | Catalog adapter và Google transport/limiter giả đã qua kiểm thử. Truy vấn PostgreSQL thực ưu tiên dữ liệu giá và giữ nguyên giá fixture. |
| CB-03 | PASS | HTTP fault sau commit pool nhưng trước khi trả response. Retry cùng ID dùng pool đã commit, C chạy tiếp, B không redispatch. Delta trùng, late result và stop-after B/C có test. |
| CU-01 | PASS | Giá có biểu phí theo tuổi, giá UNKNOWN, câu hỏi cận chi exact, số đêm, decline/unknown và shared pass có evidence. Vé chung vừa khít hoặc vượt trần 1 VND cho kết quả khác nhau. |
| CU-02 | PASS | Một action vé chung áp vào hai địa điểm và C chỉ tính một lần. Typed tuổi cập nhật dữ kiện đoàn. Xác nhận giá chỉ chạy lại C/handoff. Option giả, revision cũ và tariff thay đổi có test. |
| CU-03 | PASS | PostgreSQL kiểm action, duplicate receipt và stale. UI mount từ checkpoint, gửi form tuổi với question ID đã rebind và revision hiện hành, rồi gỡ câu hỏi superseded khi reload. |
| DEP-02 | PASS | Hai edit cùng revision khác ID cho một 201 và một 409. Parser chỉ thấy lượt được chấp nhận. Legacy checkpoint chạy lại C trước handoff. No-op và rebind giữ active refs/counter theo căn cứ. |
| OPS-01 | PASS | Canonical alias, xung đột, same-name/must/avoid/cap. PostgreSQL đọc hai pool artifact khác nhau. C và handoff dùng membership hiện hành. |
| OPS-02 | PASS | Reserve theo workflow/revision và optional cap. Test Google limiter giả, PostgreSQL claim/retry/rollback, held reservation và actual usage. Khi nạp checkpoint, quota lấy từ receipt DB. |
| OPS-03 | PASS | Đo target theo slot và distinct cấp chuyến từ chẩn đoán C. ID mới khi thiếu slot còn nguyên sẽ dừng. Giá ước tính cho kỳ lưu trú một phần được đo theo đúng các đêm, inventory vẫn là unconfirmed. |
| HAND-01 | PASS | Handoff 1.1 giữ refs/revision/stop reason. Replay 917 dòng giữ điểm/rank/null và provenance. Đủ 4 readiness, test tamper snapshot và API trả artifact hiệu lực. |
| HAND-02 | PASS | Stop-after B/C, resume, bốn readiness, WAITING_USER và BLOCKED_UPSTREAM. Checkpoint qua lỗi upstream và crash sau pool commit có mặt trên canonical PostgreSQL. Các nhánh dừng ở handoff có spy zero-engine. |
| QA-02 | PASS | PostgreSQL 17.6 có pgvector 0.8.2, upgrade dữ liệu cũ lên canonical head và truy vấn vector thực. Regression, integration, frontend và parity có JUnit/log trong báo cáo. |
| QA-03 | WAITING_LIVE | Chờ người dùng nghiệm thu sáu ca live. Đã bàn giao cấu hình, preflight factory offline và câu chat mẫu. |

[Báo cáo offline và hướng dẫn tự kiểm thử](MULTI_AGENT_ACCEPTANCE.md#nghiệm-thu-offline-toàn-hệ-thống) ghi evidence cho 25 task PASS và QA-03 chờ live. Các ca khách sạn và lập lịch dùng chung suite với [checkpoint HOTEL-01 đến HOTEL-06](HOTEL_AGENT_AUDIT.md#5-checkpoint-triển-khai-ngày-17122026).

Lệnh tái hiện baseline từ thư mục gốc với môi trường Python của dự án:

```powershell
python agent_results/agent_c_acceptance_probes_2026-12-16.py --output agent_results/multi_agent_probes.json
python agent_results/p0_replay.py . multi_agent_baseline --repeats 1
python -m pytest --junitxml=agent_results/multi_agent_baseline_regression.xml
python scripts/verify_multi_agent_baseline.py --probes agent_results/multi_agent_probes.json --replay agent_results/p0_multi_agent_baseline.json --junit agent_results/multi_agent_baseline_regression.xml
```

P0 là điều kiện bắt buộc để nghiệm thu offline. P1 là điều kiện bắt buộc trước khi xem xét bật live. Cột phụ thuộc liệt kê ID cần chốt contract hoặc hoàn thành trước khi nghiệm thu task. Mọi task bàn giao diff và evidence kiểm thử ở bước triển khai sau.

| ID | Task | Ưu tiên | Phụ thuộc |
| --- | --- | --- | --- |
| [CTR-01](#ctr-01) | Contracts và fixture | P0 | — |
| [CTR-02](#ctr-02) | Policy routing | P0 | CTR-01 |
| [ST-01](#st-01) | Snapshot và active refs | P0 | CTR-01 |
| [ST-02](#st-02) | Clarification bền vững | P0 | ST-01 |
| [ST-03](#st-03) | Operation receipt | P0 | ST-01 |
| [DEST-01](#dest-01) | A và người dùng | P0 | CTR-02, DEP-02 |
| [TCP-01](#tcp-01) | Time Planner và người dùng | P0 | CTR-02, DEP-02 |
| [REC-01](#rec-01) | Issue typed của B | P0 | CTR-01 |
| [REC-02](#rec-02) | Xác minh scope và danh tính | P0 | REC-01 |
| [REC-03](#rec-03) | Recovery B và câu hỏi | P0 | DEST-01, TCP-01, REC-02, ST-02 |
| [CB-01](#cb-01) | Tạo search target | P0 | CTR-01 |
| [CB-02](#cb-02) | Adapter search | P0 | REC-01, OPS-02 |
| [CB-03](#cb-03) | Graph B bổ sung và C | P0 | CTR-02, REC-03, CB-01, CB-02, CU-02, OPS-03 |
| [CU-01](#cu-01) | Câu hỏi giá và ngân sách | P0 | CTR-01 |
| [CU-02](#cu-02) | Answer, facts và BudgetInput | P0 | CU-01, ST-02, DEP-02 |
| [CU-03](#cu-03) | API và UI | P0 | REC-03, CU-02 |
| [DEP-01](#dep-01) | Projection phụ thuộc | P0 | ST-01 |
| [DEP-02](#dep-02) | Edit, stale và resume | P0 | DEP-01, ST-02 |
| [OPS-01](#ops-01) | Merge canonical | P0 | CTR-01 |
| [OPS-02](#ops-02) | Quota và reservation | P0 | ST-03 |
| [OPS-03](#ops-03) | No-progress | P0 | CB-01, OPS-01, OPS-02 |
| [HAND-01](#hand-01) | Contract handoff và điểm | P0 | DEP-02 |
| [HAND-02](#hand-02) | Terminal gate | P0 | CB-03, CU-03, HAND-01 |
| [QA-01](#qa-01) | Baseline replay | P0 | — |
| [QA-02](#qa-02) | Offline regression E2E | P0 | QA-01, HAND-02 |
| [QA-03](#qa-03) | Live Eval read-only | P1 | QA-02 |

## 3. Dependency graph và thứ tự triển khai

Sơ đồ thể hiện các phụ thuộc trực tiếp trong bảng. Mũi tên đi từ task tiền đề sang task phụ thuộc.

```mermaid
flowchart TD
    CTR_01["CTR-01 · Contracts và fixture"]
    CTR_02["CTR-02 · Policy routing"]
    ST_01["ST-01 · Snapshot và active refs"]
    ST_02["ST-02 · Clarification bền vững"]
    ST_03["ST-03 · Operation receipt"]
    DEST_01["DEST-01 · A và người dùng"]
    TCP_01["TCP-01 · Time Planner và người dùng"]
    REC_01["REC-01 · Issue typed của B"]
    REC_02["REC-02 · Xác minh scope và danh tính"]
    REC_03["REC-03 · Recovery B và câu hỏi"]
    CB_01["CB-01 · Tạo search target"]
    CB_02["CB-02 · Adapter search"]
    CB_03["CB-03 · Graph B bổ sung và C"]
    CU_01["CU-01 · Câu hỏi giá và ngân sách"]
    CU_02["CU-02 · Answer, facts và BudgetInput"]
    CU_03["CU-03 · API và UI"]
    DEP_01["DEP-01 · Projection phụ thuộc"]
    DEP_02["DEP-02 · Edit, stale và resume"]
    OPS_01["OPS-01 · Merge canonical"]
    OPS_02["OPS-02 · Quota và reservation"]
    OPS_03["OPS-03 · No-progress"]
    HAND_01["HAND-01 · Contract handoff và điểm"]
    HAND_02["HAND-02 · Terminal gate"]
    QA_01["QA-01 · Baseline replay"]
    QA_02["QA-02 · Offline regression E2E"]
    QA_03["QA-03 · Live Eval read-only"]
    CTR_01 --> CTR_02
    CTR_01 --> ST_01
    ST_01 --> ST_02
    ST_01 --> ST_03
    CTR_02 --> DEST_01
    DEP_02 --> DEST_01
    CTR_02 --> TCP_01
    DEP_02 --> TCP_01
    CTR_01 --> REC_01
    REC_01 --> REC_02
    DEST_01 --> REC_03
    TCP_01 --> REC_03
    REC_02 --> REC_03
    ST_02 --> REC_03
    CTR_01 --> CB_01
    REC_01 --> CB_02
    OPS_02 --> CB_02
    CTR_02 --> CB_03
    REC_03 --> CB_03
    CB_01 --> CB_03
    CB_02 --> CB_03
    CU_02 --> CB_03
    OPS_03 --> CB_03
    CTR_01 --> CU_01
    CU_01 --> CU_02
    ST_02 --> CU_02
    DEP_02 --> CU_02
    REC_03 --> CU_03
    CU_02 --> CU_03
    ST_01 --> DEP_01
    DEP_01 --> DEP_02
    ST_02 --> DEP_02
    CTR_01 --> OPS_01
    ST_03 --> OPS_02
    CB_01 --> OPS_03
    OPS_01 --> OPS_03
    OPS_02 --> OPS_03
    DEP_02 --> HAND_01
    CB_03 --> HAND_02
    CU_03 --> HAND_02
    HAND_01 --> HAND_02
    QA_01 --> QA_02
    HAND_02 --> QA_02
    QA_02 --> QA_03
```

| Đợt | Thứ tự và việc có thể chạy song song | Cổng nghiệm thu |
| --- | --- | --- |
| 0. Khóa bằng chứng | QA-01 cùng CTR-01. Dùng fixture sẵn có, pin commit và SHA snapshot. | Có manifest replay/fixture, danh sách baseline theo test ID và kết quả probe có thể chạy lại. |
| 1. Nền tảng offline | Sau CTR-01, chạy CTR-02, ST-01, REC-01 và chuẩn bị CB-01/CU-01 trên fixture. Sau ST-01, ST-02, ST-03 và DEP-01 có thể làm song song. REC-02, DEST-01 và TCP-01 có thể phát triển bằng adapter giả sau khi chốt interface. | Contract round-trip, policy ổn định khi đảo thứ tự, checkpoint legacy load được và migration chạy trên DB test. |
| 2. Tương tác upstream và lõi bổ sung | DEP-02 xong thì ghép DEST-01/TCP-01. Tách REC-02 với OPS-01/OPS-02 và CB-02. OPS-03 dùng fixture kết quả C. REC-03 nối scope/identity. CU-02 nối facts. HAND-01 có thể làm sau khi có orchestration state/resume. | A/Planner/B qua fixture, scope và quyền được kiểm. Operation claim/resume chạy qua DB test. Merge/quota/no-progress có test độc lập. |
| 3. Tích hợp end-to-end | CB-03 nối C/B, CU-03 nối API/UI sau khi các nhánh hỏi sẵn sàng. HAND-02 nối cổng kết thúc khi đã có các producer/consumer tương ứng. QA-02 ghép ma trận E2E và parity. | Bảy luồng qua runtime mới với fixture. Handoff nhất quán và Planning Engine call count bằng 0. Guest/flag tắt/`stop_after` giữ tương thích. |
| 4. Live Eval | QA-03 sau QA-02 và preflight môi trường. | Báo cáo từng ca với evidence provider/Supabase read-only. Routing live chỉ được xem xét sau khi đối chiếu dự đoán policy với kết quả thật. |

Để giảm conflict khi ghép, CTR và OPS giữ logic thuần trong module riêng. ST-02 giữ migration và repo question, ST-03 giữ repo operation. DEP-02 chốt primitive thay active refs trước khi CB-03 và HAND-02 sửa wiring của graph. CU-03 sở hữu API/UI projection, CB-03 sở hữu vòng tìm bổ sung và HAND-02 sở hữu đích terminal. Có thể viết fixture trước khi dependency runtime hoàn tất.

## 4. Đặc tả từng task

Các đường dẫn trong mục này tính từ root repo. Module ghi “mới” là vị trí đề xuất. **Unit** kiểm logic hoặc contract riêng. **Integration** kiểm điểm ghép được nêu, với fixture, adapter giả, PostgreSQL test hoặc live theo từng task. Điều kiện **Xong** yêu cầu bàn giao deliverable và evidence của các kiểm thử liệt kê.

### 4.1 Typed contracts và routing policy

<a id="ctr-01"></a>

#### CTR-01 · Chốt contract và fixture tương tác

- **P0 · Rủi ro trung bình.** Thêm contract điều phối dùng chung tại ranh giới producer/consumer. Source có `PlaceCandidates`, `BudgetInput` và các contract clarification, còn issue B, target và quyết định route chưa có.
- **Input → Output.** Contract A/B/C và schema hiện hành → `RecommendationIssue`, `InitialRecommendationResult`, `SearchArea`, `SearchTarget`, batch request/result, `RouteDecision`, typed question/answer payload và facts.
- **File và phụ thuộc.** Tạo `ai/orchestration/interaction_contracts.py`. Mở rộng `ai/agents/recommendation/contracts.py`, `ai/agents/interfaces.py`, `shared/contracts.py`, `shared/schemas/` và `shared/export_schemas.py`. Tiền đề trống.
- **Triển khai.** Định nghĩa enum và discriminated union. Đặt type dùng qua nhiều tầng theo chiều import hiện hành, dùng string IDs canonical. Chốt basis của revision, local date/window, reference/unit theo cặp, outcome theo target, evidence dạng có kiểu. Giữ port `find`, bổ sung port tùy chọn. Export schema cho phần công khai.
- **Nghiệm thu.** Round-trip cả payload mới và destination question cũ. Reject target sai ngày/khung, thiếu unit khi có reference, action sai variant, outcome dư/thiếu ID target và usage âm. **Unit** schema hợp lệ/sai. **Integration** fixture producer B, consumer policy và schema API round-trip. **Xong** khi bàn giao mô hình, schema và bộ payload tốt/xấu.

<a id="ctr-02"></a>

#### CTR-02 · Policy thuần và ưu tiên cạnh tranh

- **P0 · Rủi ro cao.** Đưa bảng routing vào một hàm thuần. `_route` hiện dựa vào prerequisite, legacy refresh và guard, `_outcome` kết thúc xử lý khi nhận `BudgetEvaluation`.
- **Input → Output.** State hiện hành, typed signals, quyền, capabilities và lịch sử → một `RouteDecision` có lý do và action đủ điều kiện.
- **File và phụ thuộc.** Mới `ai/orchestration/interaction_policy.py` và fixture `ai/tests/test_interaction_policy.py`. Cần CTR-01.
- **Triển khai.** Gate stale/kỹ thuật/chờ trước side effect. Kiểm A và planner trước B. Xếp scope, cận chi chính xác, must-visit, dữ kiện giá và nhu cầu search theo bảng thiết kế. Sort tín hiệu theo mức bắt buộc, ngày, giờ, role/group, ID. Đọc lịch sử refusal/unknown, quota và target khả thi trước khi chọn action.
- **Nghiệm thu.** Đảo diagnostics/outcomes cho cùng quyết định. Trong nhiều tín hiệu, conflict cap thật thắng optional reference. Optional reference riêng chỉ cho search thấp ưu tiên hoặc warning. Khi giữ nguyên cap có conflict thì dừng optional search. **Unit** phủ từng dòng và tình huống đồng thời. **Integration** replay fixture A/B/C và planner qua policy. **Xong** khi có bảng cases gắn reason code và policy chạy offline.

### 4.2 Workflow state, revision, checkpoint và persistence

<a id="st-01"></a>

#### ST-01 · Phiên bản snapshot và active refs

- **P0 · Rủi ro cao.** Mở rộng JSON `GraphRun`. Graph hiện compile trực tiếp, persistence hiện giữ `graph_snapshot`.
- **Input → Output.** Snapshot cũ/mới và canonical rows → state có version, input revision, signatures, lineage, route decision, facts và phase.
- **File và phụ thuộc.** `ai/orchestration/graph_workflow.py`, `ai/orchestration/workflow_state.py`, `backend/app/services/persistence.py`, `backend/app/services/workflow_factory.py`, `ai/interface.py`, `ai/config.py`. Cần CTR-01.
- **Triển khai.** Tách conversation revision, input revision và visit/revision counter nội bộ của graph. Chốt policy version lúc tạo workflow, đặt mặc định theo legacy, restore bằng validation. Preserve refs audit. Chỉ expose refs hiện hành. Quy định version không hỗ trợ và tín hiệu thiếu lineage cần hydrate. DEP-02 thực hiện lịch hydrate.
- **Nghiệm thu.** Load snapshot legacy có open destination question. Restore snapshot mới giữ phase/route/refs. Reject refs thuộc workflow khác. Guest và mock vẫn đi factory hiện có. **Unit** serialize/deserialize và migration fixture. **Integration** load/save từ DB test qua factory flag on/off. **Xong** khi bàn giao version state, chính sách tương thích và bằng chứng round-trip.

<a id="st-02"></a>

#### ST-02 · Planning clarification bền vững

- **P0 · Rủi ro cao.** Mở rộng lưu câu hỏi, trả lời và counter. Repo hiện dùng canonical episode, question, answer và trigger/constraint dành cho các kind cũ.
- **Input → Output.** Question draft/basis và answer hợp lệ → canonical receipt, một open question, counter và facts commit nguyên tử.
- **File và phụ thuộc.** `shared/contracts.py`, `ai/orchestration/clarification_policy.py`, `ai/orchestration/workflow_state.py`, `backend/app/repositories/clarifications.py`, `backend/app/services/persistence.py`, `backend/app/db/models.py`, `backend/alembic/`. Cần ST-01.
- **Triển khai.** Mở rộng envelope bằng payload riêng cho `planning_interaction`. Duy trì canonical episode/workflow link dù tập destination đã chốt. Cấp counter riêng và policy một câu mở xuyên các kind. Commit answer, facts/provenance, supersede và snapshot cùng transaction khi phù hợp. Hỗ trợ rebind identity còn đúng qua edit.
- **Nghiệm thu.** Question planning tối đa 3/workflow, độc lập với tối đa trip/destination hiện hành. Hai issue đồng thời chỉ có một câu mở. Rollback giữ đồng nhất answer/facts/snapshot. Upgrade đọc được dữ liệu cũ. **Unit** counter, constraint và state restore. **Integration** PostgreSQL upgrade, issue/answer/rebind/rollback và race. **Xong** khi bàn giao migration, repository API và log nghiệm thu DB test.

<a id="st-03"></a>

#### ST-03 · Operation receipt và reconcile

- **P0 · Rủi ro cao.** Bổ sung ledger duy nhất cho tìm bổ sung. Final-resolve của A là mẫu về claim bền vững.
- **Input → Output.** Workflow, revision, pool ref, target signature và allowance → claim/result receipt, usage và reconcile checkpoint.
- **File và phụ thuộc.** `backend/app/services/persistence.py`, `backend/app/services/conversations.py`, `backend/app/db/models.py`, `backend/alembic/`, repo operation mới trong `backend/app/repositories/`. Cần ST-01.
- **Triển khai.** Claim/reserve và commit result bằng transaction ngắn. Với nhánh mới, tách transaction/lock conversation cần thiết cho snapshot khỏi lúc outbound. Kiểm CAS revision/pool khi commit. Trả lại result đã commit cho replay. Ghi receipt riêng cho kết quả muộn và trạng thái mơ hồ. Giữ reservation tới reconcile. Retry kỹ thuật tối đa một lần khi biết chưa gửi hoặc có idempotency, theo OPS-02.
- **Nghiệm thu.** Hai claim cùng key chỉ một outbound có quyền phát. Crash trước claim, trước/ sau outbound và sau commit trước response cho đúng action khi resume. Late result không đổi pool hiệu lực. Provider thiếu idempotency với attempt mơ hồ chuyển pause/reconcile. **Unit** state machine/receipt. **Integration** PostgreSQL race, rollback và kiểm lock giải phóng khi adapter đang chờ. **Xong** khi bàn giao migration, ledger API và ma trận fault injection.

### 4.3 Agent A, Time Planner và User

<a id="dest-01"></a>

#### DEST-01 · Ghép lại A ↔ User vào nhánh mới

- **P0 · Rủi ro trung bình.** Dùng lại `select`, `authorize_selection`, clarification và final-resolve hiện hành.
- **Input → Output.** `TripRequest` và answer đã kiểm lượt → đích có quyền chọn và timezone, câu hỏi hoặc checkpoint bị chặn theo policy A.
- **File và phụ thuộc.** Trong `ai/orchestration/` sửa `graph_workflow.py`, `destination_resolution.py` và `destination_timezone.py`. Dùng `ai/tests/test_graph_workflow.py` và `ai/tests/test_destination_resolution.py`. Cần CTR-02, DEP-02.
- **Triển khai.** Gọi đường canonical của A từ policy, giữ option/snapshot identity và final-resolve receipt. Sau answer chỉ áp đích/timezone khi provenance hợp lệ. Nếu edit ảnh hưởng ranking khi đích chưa chốt, dùng quyết định invalidation của DEP-01.
- **Nghiệm thu.** Đích rõ chạy thẳng, mơ hồ chờ, option hợp lệ tiếp tục. Stale hoặc option sai bị chặn trước thay đổi. Delegation/exhaustion giữ quyền và số lần final-resolve. B/C chưa gọi khi thiếu đích. **Unit** tái dùng test quyền/timezone. **Integration** graph mới với A fake và canonical persistence fixture. **Xong** khi bàn giao wiring và test parity A.

<a id="tcp-01"></a>

#### TCP-01 · Làm rõ dữ kiện ngày/giờ và resume Time Planner

- **P0 · Rủi ro cao.** Mở rộng đường hỏi theo `PlannerIssue` hiện có, đặc biệt biên giờ đến/rời và xung đột có thể sửa.
- **Input → Output.** Request sau chuẩn hóa, timezone, planner defaults và answer có revision → `TimeConstraints`, câu hỏi `trip_request` hoặc checkpoint có blocker/lỗi kỹ thuật.
- **File và phụ thuộc.** `ai/planning/constraint_planner.py` và adapter thời gian trong `ai/planning/` nếu cần. Trong `ai/orchestration/` sửa `date_normalization.py`, `trip_request_defaults.py`, `graph_workflow.py` và `clarification_answers.py`. Cần CTR-02, DEP-02.
- **Triển khai.** Lập bảng field bắt buộc, field suy ra và mặc định được phép. Chỉ hỏi ngày/giờ thiếu khi ảnh hưởng constraint có thể giải. Provenance mặc định là soft. Chuyển aware datetime về local trip timezone, kiểm thứ tự/khung/ngày và chiếu giới hạn thời gian theo ngữ nghĩa hiện dùng của C, kể cả làm tròn phút. Dùng cùng biên hiệu lực cho slot retrieval B và handoff. Giữ ngày liên tiếp và behavior C khi replay. Giờ cấu hình thiếu, thiếu provenance hoặc schema lỗi đi nhánh kỹ thuật khi không có field actionable. Sau answer dùng DEP-02 để resume.
- **Nghiệm thu.** Khoảng ngày suy được thì không hỏi lại. Mốc giờ tùy chọn vắng vẫn dùng default được phép. Ca thiếu mốc bắt buộc đợi User, sau trả lời B nhận khung đúng và C giữ coverage. Ca single-day, timezone lệch offset, sát nửa đêm hoặc activity window xung đột có kết quả kiểm được. A chạy lại chỉ khi eligibility/ranking đang mở bị ảnh hưởng. **Unit** normalization/default/constraint cases. **Integration** parser → A/Planner → B/C với follow-up typed và handoff parity. **Xong** khi bàn giao bảng field/default và evidence đồng nhất thời gian.

### 4.4 Agent B ↔ A/User

<a id="rec-01"></a>

#### REC-01 · Issue typed của lượt B ban đầu

- **P0 · Rủi ro trung bình.** Đưa bằng chứng từ collector sang envelope, bổ sung ngoài port `find` hiện có.
- **Input → Output.** Request, đích, time constraints và telemetry thu thập → candidates, report gốc và issues có nguồn.
- **File và phụ thuộc.** `ai/agents/interfaces.py`, `ai/agents/recommendation/agent.py`, `contracts.py` cùng thư mục, `backend/app/repositories/place_catalog.py`. Cần CTR-01.
- **Triển khai.** Tạo adapter cho kết quả gốc và issue xảy ra tại nơi B quan sát được scope, reference hay provider. Adapter legacy chỉ suy ra dữ kiện kiểm được như pool trống. Giữ report và kết quả `find` của caller hiện hành.
- **Nghiệm thu.** Taxonomy hụt quota, provider hết quota, scope metadata sai và timeout phân biệt được. Warning text không đổi quyết định. **Unit** mapping từng issue và lỗi. **Integration** B với catalog/limiter giả và caller legacy. **Xong** khi bàn giao adapter typed và fixture các nguồn.

<a id="rec-02"></a>

#### REC-02 · Xác minh đích và định danh must-visit

- **P0 · Rủi ro cao.** A `select` và catalog `fetch_references` đã có. Thêm adapter kiểm same-destination và danh sách identity match trước khi resolve canonical.
- **Input → Output.** Scope issue, binding đã chọn hoặc ref bắt buộc → evidence cùng đích, approved-scope proposal hoặc identity matches/missing/conflict.
- **File và phụ thuộc.** `ai/agents/destination/agent.py`, `ai/orchestration/destination_resolution.py`, `ai/agents/recommendation/agent.py`, `backend/app/repositories/place_catalog.py`, `ai/planning/place_references.py`. Cần REC-01.
- **Triển khai.** Yêu cầu A xác minh với binding hiện hành, so mã khu vực/canonical ID và quyền. Metadata trong cùng đích mới được commit. Trả tất cả match đủ điều kiện cho ref mơ hồ, dùng exact ID hoặc match duy nhất có căn cứ. Gắn `user_requested` sau xác minh. Lưu ref gốc, alias và avoid conflict. Bảo đảm ref mơ hồ không rơi vào fallback chọn ID đầu ở C/handoff.
- **Nghiệm thu.** Same-destination metadata refresh được chấp nhận, đích khác tạo đề xuất cần quyền. Tên trùng cho matches mà không tự chọn. ID chính xác resolve, hard avoid báo conflict. **Unit** authority/boundary/identity. **Integration** A và catalog fixture có trùng tên và ref ngoài scope, đối chiếu map qua BudgetInput. **Xong** khi bàn giao port xác minh, adapter tra ID và evidence tests.

<a id="rec-03"></a>

#### REC-03 · Ghép recovery B và câu hỏi scope/identity

- **P0 · Rủi ro cao.** Legacy refresh có thể bị `place_recommendation_limit`. Nhánh mới dùng policy và recovery có kiểu.
- **Input → Output.** Initial result, scope/reference evidence và answer → refresh hợp lệ, yêu cầu tìm cứu pool trống, câu hỏi, chạy C hoặc blocker.
- **File và phụ thuộc.** `ai/orchestration/graph_workflow.py`, `interaction_policy.py`, `clarification_questions.py`, `clarification_answers.py` cùng thư mục. Cần DEST-01, TCP-01, REC-02, ST-02.
- **Triển khai.** Revalidate một lần/scope revision. Thử định danh trong scope trước khi hỏi nếu capability và quota cho phép. Issue câu hỏi typed scope/identity, chỉ commit option và boundary đã phát sau validate. Lên lịch lượt cứu pool trống qua CB-03. Pool mỏng có thể đánh giá đi C. Pool vẫn trống sau search hợp lệ cũng đi C nếu đủ prerequisite. Giữ report gốc trong các lượt bổ sung.
- **Nghiệm thu.** Scope invalid chạy A một lần, mở rộng phải có answer. Câu hỏi định danh chỉ mở sau tra hợp lệ. Taxonomy shortage không đổi đích. **Unit** gate và mapping câu hỏi. **Integration** graph với A/B fake, answer/rebind và checkpoint. **Xong** khi bàn giao wiring B↔A/User. Đường cứu pool có test tại CB-03.

### 4.5 Agent C ↔ B

<a id="cb-01"></a>

#### CB-01 · Ánh xạ diagnostics thành target theo slot

- **P0 · Rủi ro cao.** C đã tính coverage, thiếu giá và cận chi. Thêm adapter tạo target.
- **Input → Output.** `BudgetEvaluation`, times, pool, scope, capability → targets có role, ngày/khung, số thiếu, scope, exclusions và reference/unit nếu có căn cứ.
- **File và phụ thuộc.** Tạo `ai/orchestration/search_targets.py` và nối vào `ai/orchestration/interaction_policy.py`. Cần CTR-01.
- **Triển khai.** Map availability, coverage, giá so sánh được và above-reference. Lấy unit theo khóa `(group, role)` duy nhất. Bỏ cả cặp nếu mơ hồ. Gom slot tương thích, giữ hard avoid, alias và same-place constraint. Dùng distinct ở cấp ngày/chuyến như C.
- **Nghiệm thu.** Lunch UNKNOWN, bảo tàng đóng giờ đặc biệt, một bảo tàng cho nhiều slot và thiếu lodging tạo target đúng. Reference theo role chỉ là ưu tiên. **Unit** ngày/khung, counts, alias, unit. **Integration** lấy output C thật từ fixture qua target builder/policy. **Xong** khi bàn giao bảng mapping và expected targets.

<a id="cb-02"></a>

#### CB-02 · Search adapter theo capability

- **P0 · Rủi ro cao.** B đã có truy vấn catalog/provider và bộ lọc/xếp hạng. Taxonomy hiện chưa có lodging riêng.
- **Input → Output.** Batch đã cấp quota → candidates, outcome theo target và actual usage.
- **File và phụ thuộc.** `ai/agents/recommendation/agent.py`, `ai/agents/recommendation/contracts.py`, `backend/app/repositories/place_catalog.py`, `ai/agents/interfaces.py`. Cần REC-01, OPS-02.
- **Triển khai.** Map allowlist role/taxonomy/category theo capability. Dùng bộ lọc, verify và score B. Khi catalog có đường đọc lodging thì map category. Nếu thiếu trả `UNSUPPORTED`. Áp hard constraints/exclusions, ưu tiên dữ liệu có dấu vết giá và reference đúng unit. Giá áp dụng do C quyết định.
- **Nghiệm thu.** Mixed batch trả FOUND/PARTIAL/NO_MATCH/QUOTA_EXHAUSTED/UNSUPPORTED đúng từng target, timeout tách lỗi. Same-place chỉ đọc đúng place/alias trong quyền. **Unit** mapping/filter/usage. **Integration** catalog read-only và Google limiter giả. **Xong** khi bàn giao adapter, capability matrix và bằng chứng query giới hạn.

<a id="cb-03"></a>

#### CB-03 · Graph tìm bổ sung, merge rồi đánh giá lại C

- **P0 · Rủi ro cao.** Guard B gốc chặn legacy refresh và C hiện chưa điều hướng tìm bổ sung. Thêm node B riêng.
- **Input → Output.** Route search, request/facts, pool ref và receipt → delta đã kiểm, pool và C evaluation cùng lineage hoặc checkpoint.
- **File và phụ thuộc.** `ai/orchestration/graph_workflow.py`, `workflow_state.py`, `interaction_policy.py` cùng thư mục, `backend/app/services/persistence.py`. Cần CTR-02, REC-03, CB-01, CB-02, CU-02, OPS-03.
- **Triển khai.** Lập lịch sau B/C. Claim, gọi ngoài lock, validate và commit active pool/usage với CAS. C nhận toàn pool khi delta/evidence hiệu lực đổi. Giữ report B gốc. Resume từ pool đã commit nếu chưa hoàn tất C. Tôn trọng `stop_after` và dự trữ C/builder trước guard.
- **Nghiệm thu.** Một lượt cứu pool trống. Delta toàn trùng tránh chạy lại C. Delta hợp lệ buộc C nhận toàn pool. Hết quota, no-progress và unsupported có stop code. **Unit** edges/guard/scheduling. **Integration** graph+persistence với crash sau commit pool, late result và stop-after B/C. **Xong** khi bàn giao wiring và trace có/không có delta.

### 4.6 Agent C ↔ User

<a id="cu-01"></a>

#### CU-01 · Câu hỏi giá và cận chi có căn cứ

- **P0 · Rủi ro cao.** `BudgetDiagnostic.facts_to_confirm` và `RequiredCostAssessment` đã có. Thiếu draft và evidence đóng dấu revision.
- **Input → Output.** Diagnostics, tariff fingerprint, exact amount/basis và history → một question draft typed hoặc lý do giữ blocker/warning.
- **File và phụ thuộc.** `ai/orchestration/clarification_questions.py`, `interaction_policy.py` cùng thư mục, mới `ai/orchestration/budget_interactions.py`. Cần CTR-01.
- **Triển khai.** Sinh template cho đoàn/tuổi, dịch vụ, vé chung, phòng, ngày/đêm và tariff có allowlist. So confirmed minimum với allowed theo exact basis GROUP/PERSON sau quy đổi DAY/TRIP và shared pass do C cung cấp. Hiển thị cận dưới, trần, basis và lựa chọn edit/giữ nguyên. Đọc unpriced IDs kể cả khi status là OVERRUN_RISK.
- **Nghiệm thu.** 100.000 VND/3 người vừa khít và vượt 1 VND cho hai quyết định khác nhau. Above-reference, ước tính hoặc UNKNOWN một mình không tạo conflict chắc chắn. Decline/unknown không hỏi lặp cùng evidence. **Unit** template, exact comparison, suppression. **Integration** output C cho shared pass, gia đình, lưu trú và cap. **Xong** khi bàn giao mapping và payload mẫu.

<a id="cu-02"></a>

#### CU-02 · Commit câu trả lời và dựng BudgetInput dùng chung

- **P0 · Rủi ro cao.** Graph chưa điền `PriceSelection`, số đêm hoặc IDs đã xác nhận vào contract hiện có.
- **Input → Output.** Answer, evidence và pool → confirmed facts/provenance hoặc request patch, cùng một cách dựng `BudgetInput` cho C/handoff.
- **File và phụ thuộc.** `ai/orchestration/clarification_answers.py`, `turns.py`, `graph_workflow.py` cùng thư mục, `ai/planning/place_references.py`, `backend/app/services/persistence.py`. Cần CU-01, ST-02, DEP-02.
- **Triển khai.** Validate allowlist, type, fingerprint, scope, date, party và ID. Map sang `PriceSelection` hoặc patch đã xác nhận. Identity giữ ref gốc/canonical ID. Revalidate facts lúc dựng input, lưu decline/unknown theo căn cứ. C quyết định giá áp dụng.
- **Nghiệm thu.** Forged/stale option không ghi facts. Giá tự khai giữ đúng ngữ nghĩa provenance. Xác nhận giá chỉ chạy C/handoff, sửa tuổi đi đúng dependency. Giữ cap giữ conflict khi dừng. **Unit** mapping và field/fingerprint checks. **Integration** answer→persistence→BudgetInput/C và resume. **Xong** khi bàn giao adapter và bằng chứng invocation count theo loại answer.

<a id="cu-03"></a>

#### CU-03 · API và UI cho action planning

- **P0 · Rủi ro cao.** Chat có receipt/refs và FE có question context. Planning action còn thiếu.
- **Input → Output.** Snapshot/receipt/question → phase, answer view và options. Request typed chứa expected revision, refs và `input_id`.
- **File và phụ thuộc.** `backend/app/api/chat.py`, `backend/app/services/conversations.py`, `frontend/src/features/chat/services/chatApi.ts`, `frontend/src/features/chat/components/ChatsHome.tsx`, `frontend/tests/chat-api.test.ts`, `docs/api/CHAT_API.md`. Cần REC-03, CU-02.
- **Triển khai.** Chiếu WAITING_USER, blocked và readiness. Kiểm expected conversation revision cho action mới, kiểm input revision/evidence ở workflow. Server kiểm option theo snapshot. Render câu hỏi, quote/basis và trường hợp lệ. Giữ view destination legacy.
- **Nghiệm thu.** UI gửi đúng refs/revision. Stale reject trước parser. Cùng input ID/payload trả receipt cũ, cùng ID khác payload bị từ chối. View cập nhật đúng khi supersede/rebind. **Unit** serialization và view state. **Integration** chat với PostgreSQL test và UI fixtures destination/planning. **Xong** khi bàn giao API/UI và bằng chứng tương thích.

### 4.7 Dependency invalidation và resume

<a id="dep-01"></a>

#### DEP-01 · Projection và chữ ký phụ thuộc thật

- **P0 · Rủi ro cao.** `_invalidate` đang xóa theo suffix, cần chữ ký từ đầu vào thật.
- **Input → Output.** Request trước/sau, facts, stage inputs, binding, config và lineage → semantic diff, refs và stages bị invalidate.
- **File và phụ thuộc.** Mới `ai/orchestration/dependency_invalidation.py` và `ai/tests/test_dependency_invalidation.py`. Cần ST-01.
- **Triển khai.** Canonicalize field. Giữ prompt đã commit nếu no-op. Khi chưa chứng minh ngữ nghĩa tương đương, dùng raw prompt B đang đọc như đầu vào. Tách eligibility/binding của A và ranking đang mở. Chiếu defaults/fields của planner, facts/pool cho C và request mới nhất/score config cho handoff.
- **Nghiệm thu.** Đổi đích chạy A và các stage có dependency. Đổi thời gian chạy planner/B/C khi inputs đổi. Đổi cap chạy B hiện tại và C. Traveler/must/avoid chạy stage thực dùng. Giá chỉ C/handoff. Weights chỉ handoff. No-op giữ refs/counters. **Unit** ma trận edit/projection. **Integration** spy input của các node để đối chiếu chữ ký. **Xong** khi bàn giao projection matrix và invocation counts.

<a id="dep-02"></a>

#### DEP-02 · Resume, semantic edit và stale response

- **P0 · Rủi ro cao.** `check_reference`, receipt và expected revision đang có. Graph vẫn invalidation theo suffix.
- **Input → Output.** Edit/answer với revision, snapshot và semantic diff → commit, rebind/supersede, stage schedule hoặc receipt reuse.
- **File và phụ thuộc.** `ai/orchestration/graph_workflow.py`, `turns.py`, `workflow_state.py` cùng thư mục, `backend/app/services/persistence.py`, `backend/app/services/conversations.py`. Cần DEP-01, ST-02.
- **Triển khai.** Kiểm quyền, revision và evidence trước parse/commit. Giữ refs theo signature. Legacy thiếu diagnostics/required_cost/fingerprint chạy lại C trước khi policy đọc. Rebind câu còn căn cứ cùng identity/counter. Supersede nguyên tử khi mất căn cứ. Resume từ stage hợp lệ gần nhất sau chờ/handoff.
- **Nghiệm thu.** No-op dùng lại artifact. Edit sau handoff tạo checkpoint mới. Hai edit cùng expected revision chỉ một commit. Stale question bị chặn trước parser và facts. **Unit** invalidation/rebind/hydration. **Integration** turns + PostgreSQL test, race và replay refs. **Xong** khi bàn giao primitive resume và evidence canonical state.

### 4.8 Merge, quota và no-progress

<a id="ops-01"></a>

#### OPS-01 · Hợp nhất pool và bảo toàn canonical ID

- **P0 · Rủi ro cao.** B có candidate và report, C kiểm ID riêng. Persistence lưu candidates bằng upsert. Cần merge pool hiệu lực và membership theo artifact.
- **Input → Output.** Pool, delta, alias/ID evidence, must/avoid và cap → canonical pool, alias map, counts accepted/duplicate/rejected và audit refs.
- **File và phụ thuộc.** Tạo `ai/orchestration/candidate_pool.py`. Đối chiếu `ai/planning/place_references.py`, `backend/app/repositories/` và `backend/app/services/persistence.py` khi nối merge. Cần CTR-01.
- **Triển khai.** Dùng place ID, ánh xạ Google ID nếu có căn cứ. Cách ly delta xung đột, giữ record nguyên khối, chỉ thay với provenance kiểm được. Bảo toàn must-visit đủ điều kiện và candidate đóng góp coverage khi áp cap theo thứ tự ổn định. Kiểm đọc active pool qua artifact membership thay cho danh sách toàn bộ rows đã upsert.
- **Nghiệm thu.** Cùng tên khác ID vẫn là hai thực thể. Duplicate/alias là một. Bản cập nhật xung đột không làm bẩn pool. Must/avoid và Place Score đi đúng record. **Unit** alias/cap/ordering. **Integration** persistence đọc hai pool versions và resolve C theo canonical ID. **Xong** khi bàn giao merge, membership contract và fixture audit delta.

<a id="ops-02"></a>

#### OPS-02 · Reservation và quota xuyên lượt

- **P0 · Rủi ro cao.** Có `GraphLimits` và limiter Google phút/tháng/trip. Thiếu allowance bổ sung theo operation.
- **Input → Output.** Counters, provider caps và batch draft → reservation, actual usage, stop code hoặc allowance hiệu lực.
- **File và phụ thuộc.** Tạo `ai/orchestration/search_quota.py`. Nối với `ai/config.py`, `ai/agents/recommendation/limiter.py` và repo operation của ST-03. Cần ST-03.
- **Triển khai.** Khởi điểm 2 batch/input revision, 4/workflow, 3 target/batch, 20 ID mới/batch, 1 optional-reference batch khi hết target bắt buộc. Cap pool 400, 80 transitions, 8 revisits theo cấu hình hiện có. Catalog 1 page/target và 12 query target/workflow kể cả retry. Đếm lookup định danh, classifier và LLM riêng, áp limiter Google dùng chung. Dùng actual outbound attempts, reserve cho mơ hồ. Dự phòng C/handoff trước hard guard. Edit thường giữ quota toàn workflow.
- **Nghiệm thu.** Concurrent claim không vượt quota, duplicate không reserve lại. Retry kỹ thuật có căn cứ tối đa một lần, trừ attempts thực. Khi hết cap kết thúc có mã và log quota. **Unit** ranh giới cap và accounting. **Integration** ledger/limiter fake, rollback và resume sau edit. **Xong** khi bàn giao cấu hình, reservation policy và telemetry.

<a id="ops-03"></a>

#### OPS-03 · Đo tiến triển theo target và stop reason

- **P0 · Rủi ro cao.** C có coverage/price diagnostics. Cần so cùng target thay vì so tổng số ID.
- **Input → Output.** Work key, batch signature, outcome/delta và C before/after → progress, next eligibility và stop reason typed.
- **File và phụ thuộc.** Tạo `ai/orchestration/search_progress.py`. Nối với `ai/orchestration/interaction_policy.py` và ledger ST-03. Cần CB-01, OPS-01, OPS-02.
- **Triển khai.** Lưu key theo revision, mục đích, group/role, ngày/khung, scope, reference bắt buộc. Ghi exclusions, reference/unit, pool ref và sources/pages đã thử vào signature. Delta rỗng/toàn trùng, unsupported hoặc hết quota đóng target. Có ID mới thì so slot, giá dùng được, distinct coverage và must-visit resolve theo ngưỡng/basis gốc. Khi demand đổi chỉ tính bằng chứng còn so được. Một lượt không cải thiện dừng target trong revision hiện hành.
- **Nghiệm thu.** Có ID mới nhưng không tăng coverage vẫn dừng sau khi C đã đánh giá pool đó. Demand hoặc reference đổi không tự mở thêm quota. Evidence mới chỉ mở lại search khi work key chưa bị dừng và source/page còn được phép. **Unit** các bộ metrics, overlapping slots, stop reason. **Integration** replay repeated signature qua ledger và C fixture. **Xong** khi bàn giao progress evaluator và trace chứng minh vòng lặp hữu hạn.

### 4.9 Score Aggregation và PlanningHandoff

<a id="hand-01"></a>

#### HAND-01 · Contract handoff, điểm và readiness

- **P0 · Rủi ro cao.** `prepare_planning_handoff` đã so pool, score B/report và chẩn đoán. `aggregate_scores` đã tính 60/40 và rank theo role.
- **Input → Output.** Effective BudgetInput, BudgetEvaluation, score config, refs và lý do dừng → handoff versioned với readiness/diagnostics và refs truy vết.
- **File và phụ thuộc.** `ai/orchestration/planning_handoff.py`, `ai/orchestration/score_aggregation.py` (điểm tích hợp và parity), `ai/tests/test_planning_handoff.py`, schema export nếu API công bố handoff. Cần DEP-02.
- **Triển khai.** Tái sử dụng builder/scorer. Thêm metadata version/lineage/stop reason và workflow blocker có kiểu khi cần. Giữ priority conflict > blocker > warning > ready, parity với cũ. Chiếu effective constraints và tham chiếu ID đã xác nhận vào output. Xem contract tích hợp ở mục 5.
- **Nghiệm thu.** So từng candidate, budget rating, final score/rank và null. Conflict thắng blocker, blocker thắng warning. Engine prerequisites giữ riêng trong `engine_blockers`. Mixed request/times/pool/C refs reject. **Unit** formula/tie-break/readiness/serialization. **Integration** replay builder cùng BudgetInput và old snapshot fixtures. **Xong** khi bàn giao contract và parity diff theo ID.

<a id="hand-02"></a>

#### HAND-02 · Cổng kết thúc graph tại PlanningHandoff

- **P0 · Rủi ro cao.** Nhánh C hiện dừng khi đã có handoff. Thêm cổng policy xác định khi nào builder được chạy.
- **Input → Output.** RouteDecision và active lineage, open question/operation, prerequisite → handoff + END, WAITING_USER, blocked/reconcile hoặc stop-after checkpoint.
- **File và phụ thuộc.** `ai/orchestration/graph_workflow.py`, `workflow_state.py` cùng thư mục, `backend/app/services/persistence.py`, `backend/app/api/chat.py`. Cần CB-03, CU-03, HAND-01.
- **Triển khai.** Chỉ build khi hết action hợp lệ và không có câu hỏi/operation đang chờ. Nếu đủ đích, times, pool và C (kể cả pool rỗng đã đánh giá), có thể handoff với blocker/conflict. Nếu thiếu prerequisite, lưu blocked snapshot. Khi đạt `stop_after` đã yêu cầu, giữ checkpoint đã định. Commit handoff cùng refs/stop reason rồi route END.
- **Nghiệm thu.** Từng trạng thái readiness và WAITING_USER xuất đúng phase. Old handoff vẫn truy vết được sau edit. View hiện hành chỉ dùng active refs. Engine/solver, validator và explainer có call count bằng 0 ở nhánh mới. **Unit** terminal gates. **Integration** Graph + persisted API view sử dụng spy fail-on-call ở các node ngoài phạm vi. **Xong** khi bàn giao wiring terminal và checkpoint replay.

### 4.10 Regression, integration test và Live Eval

<a id="qa-01"></a>

#### QA-01 · Khóa baseline có thể replay

- **P0 · Rủi ro trung bình.** Báo cáo đã có probes, replay, CSV từng ID và baseline JUnit. Cần pin đầy đủ điều kiện so sánh.
- **Input → Output.** Existing evidence/fixtures và source phiên bản tiếp đất → manifest fixture, snapshot SHA, config, demand/mock và expected result.
- **File và phụ thuộc.** `agent_results/agent_c_fixed_verify_2026-12-16.py`, `agent_results/p0_replay.py`, `agent_results/agent_c_acceptance_probes_2026-12-16.py`, evidence baseline, test runner hiện có. Tiền đề trống.
- **Triển khai.** Ghi run commands, pin source/fixture/SHA và test ID/type. Replay probe và fixture no-search, lưu kết quả ngoài input fixture.
- **Nghiệm thu.** 16/16, 748/900 có giá, 369 có Budget Score + Final Score. Baseline 19 failed theo ID/type. Giữ điều kiện skip/deselect. **Unit** kiểm manifest/định dạng comparator bằng fixture nhỏ. **Integration** chạy 16 probes và replay ba fixture lịch sử. **Xong** khi bàn giao manifest và báo cáo có thể tái lập.

<a id="qa-02"></a>

#### QA-02 · Nghiệm thu offline, PostgreSQL và frontend

- **P0 · Rủi ro cao.** Có suites graph, B, C, handoff, clarification, persistence và chat cần ghép cho nhánh mới.
- **Input → Output.** Bảy luồng đã nối, baseline manifest và fixture fault → báo cáo E2E/parity/regression có test ID.
- **File và phụ thuộc.** `ai/tests/`, `backend/tests/`, `frontend/tests/`, comparator QA-01. Cần QA-01, HAND-02.
- **Triển khai.** Chạy checklist mục 6 theo cả feature flag. Dùng PostgreSQL test cho race/restart/migration, UI test giao tiếp typed, spy engine. So full regression theo ID và loại lỗi với baseline. Replay fixture no-search từng ID. Với search, so bản merge cùng effective pool trước khi tính parity điểm.
- **Nghiệm thu.** Tất cả cổng offline đạt, không có regression mới, đủ readiness/WAITING_USER, đủ crash windows và duplicate/stale/late. **Unit** coverage policy và trạng thái qua các suite task. **Integration** app+DB test, frontend và full regression. **Xong** khi bàn giao JUnit, diff replay và trace các checkpoint khó.

<a id="qa-03"></a>

#### QA-03 · Live Eval read-only theo ca đại diện

- **P1 · Rủi ro cao.** Smoke sau sửa dừng tại PostgreSQL preflight. Chưa có evidence token/latency mới.
- **Input → Output.** Môi trường đã preflight, đích provider/Supabase và fixtures được cấp quyền → báo cáo routing observation, chênh lệch và quyết định cổng live.
- **File và phụ thuộc.** `agent_results/agent_c_fixed_live_2026-12-16.py`, `backend/app/services/workflow_factory.py`, runtime telemetry và báo cáo eval dự kiến trong `agent_results/`. Cần QA-02.
- **Triển khai.** Xác minh quyền/đích, kết nối DB, mapping catalog và dữ liệu gửi trước outbound. Chạy Huế, gia đình, nhiều ngày cần lưu trú, trần thấp, thiếu giá và thiếu ứng viên ở chế độ quan sát với catalog/giá read-only. Lưu reason codes, outcome, readiness, latency, token khi có, usage/quota và phần bị chặn.
- **Nghiệm thu.** Mỗi ca có checkpoint/bằng chứng xác minh, parity chẩn đoán và kết quả đối chiếu route dự đoán với evidence provider. Verify stop/reconcile và 0 lời gọi engine. Nếu preflight chặn, ghi rõ cổng chưa đạt. **Unit** validate manifest/report và mô phỏng thiếu token/quota. **Integration** live smoke có điều kiện môi trường. **Xong** khi bàn giao report có evidence thật và kết luận cổng live.

## 5. Contract PlanningHandoff dành cho tích hợp sau

Handoff là artifact đọc được độc lập với vòng tương tác. Contract hiện hành trong code là nguồn cho các field nghiệp vụ. Metadata phiên bản, refs và lý do dừng dưới đây là phần bổ sung đề xuất của HAND-01/HAND-02. [PlanningHandoff](../../ai/orchestration/planning_handoff.py) · [BudgetEvaluation](../../ai/agents/budget/contracts.py) · [Score Aggregation](../../ai/orchestration/score_aggregation.py)

| Phần | Contract và cách đọc |
| --- | --- |
| Định danh và lineage | `trip_id`, `request` là bản hiệu lực. Metadata đề xuất gồm `schema_version`, workflow ID, input revision, refs request/destination/times/effective pool/evaluation/handoff và stop reason. Lưu ref tự thân ở envelope persistence để tránh phụ thuộc khi tạo artifact. Validate dựa trên lineage và signatures vì artifact tái sử dụng có thể được tạo ở revision cũ. |
| Đích và thời gian | `destination` chứa vùng đã chọn, provenance và quyền lựa chọn. `time_constraints.days` theo local date, mang activity windows, hard/soft, min/target/max, rest, meal windows, pace, transport, preferences và day endpoints khi resolve được. Dùng request và projection biên thời gian của TCP-01 để bàn giao giờ đến/rời đã xác nhận. |
| Pool và giá | `budget_evaluation.places[*].candidate` chứa toàn pool đã đánh giá theo canonical ID, kèm giá, status/UNKNOWN, unit, confidence, provenance, điều kiện và các rating theo role. Report B gốc nằm trong evaluation. Outcome từng lượt bổ sung thuộc ledger. |
| Điểm và rank | Ghép `scores` với `budget_evaluation.places` theo `place_id`, rồi ghép rating theo role cùng group. Giữ Place Score gốc, Budget Score và Budget Rank. Final Score mặc định bằng `0.6 × normalized_place_score + 0.4 × budget_score` theo config và ceiling. Xếp Final Rank riêng theo `(group, role)`, score giảm dần, hòa điểm theo place ID tăng dần. Thiếu điểm hợp lệ hoặc giá UNKNOWN giữ final score/rank null. Rank là thứ hạng ứng viên trong role. |
| Ràng buộc ngân sách và danh tính | `total_group_budget_vnd`, `required_cost`, `must_visit_place_ids`, `avoid_place_ids`, `unresolved_must_visit`, `must_visit_resolutions` và `diagnostics`. Giữ basis, đơn vị và số tiền exact, ví dụ chuỗi phân số khi C serialize. Cận chi đề cập phần must-visit có căn cứ trong scope. |
| Readiness và kết thúc | `USER_ACTION_REQUIRED` khi còn conflict, `INSUFFICIENT_DATA` khi có blocker, `READY_WITH_WARNINGS` khi còn warning, `READY` khi đủ điều kiện. Persist `warnings`, `blockers`, `conflicts` và typed stop reason ở artifact/envelope. `WAITING_USER` thuộc workflow phase và giữ checkpoint chờ. |
| Biên tích hợp tương lai | Adapter downstream sẽ đọc readiness/lineage rồi đánh giá các `engine_blockers` hiện có, chẳng hạn ma trận quãng đường/thời gian, đầu mút ngày và khả năng biểu diễn role scores/chi phí dùng chung của `PlanningInput`. Chọn điểm cuối, xếp ngày, tạo tuyến và gọi engine thuộc giai đoạn sau. |

## 6. Checklist nghiệm thu toàn workflow

- [x] Luồng thẳng với đích rõ đi A → TimeConstraints → B → C → tổng hợp → handoff, đúng số lần gọi và refs.
- [x] Thiếu đích, option sai, stale episode, delegated selection và exhaustion giữ quyền A, provenance và timezone. User xác nhận mới thay đích đã chốt.
- [x] Thiếu thời gian hỏi đúng field. Date/duration suy được và mặc định đúng policy. Mốc local của ngày lên/xuống và xung đột giờ kiểm được. B chỉ bắt đầu khi planner hợp lệ.
- [x] Scope metadata lỗi revalidate A một lần/scope revision. Mở rộng scope cần User. Must-visit mơ hồ tra trong vùng trước khi hỏi. Pool mỏng, empty rescue, taxonomy shortage và quota provider đi đúng nhánh.
- [x] Search C→B truyền role, ngày/khung, count, scope, reference/unit và excludes. Merge giữ canonical ID, must/avoid và bất biến hard constraints. C đánh giá toàn pool hiệu lực khi evidence đổi.
- [x] Hỏi điều kiện giá có snapshot basis. Tariff/price answer stale bị reject. Chỉ xác nhận giá chạy lại C/handoff. Decline/unknown tránh hỏi lại cùng căn cứ.
- [x] Verified/documented minimum vừa khít và vượt 1 VND, DAY/PERSON, group/overrun/shared pass, malformed/UNKNOWN và above-reference phân loại đúng.
- [x] Edit ngày/giờ, đích, travelers, sở thích, cap, must/avoid, facts và weights đúng số lần gọi. No-op giữ refs/counters. Resume sau answer và edit sau handoff đều chạy.
- [x] Query/page/provider/LLM usage, revalidate và question/transition caps cộng dồn đúng. Delta rỗng, alias trùng, ID mới thiếu tiến triển và unsupported đều dừng có reason code.
- [x] Crash trước/sau claim, sau outbound trước commit, sau commit trước response, resume lặp, stale revision, duplicate input và late result giữ active refs/receipt/quota nhất quán.
- [x] READY, READY_WITH_WARNINGS, INSUFFICIENT_DATA và USER_ACTION_REQUIRED đúng thứ tự. WAITING_USER và blocked thiếu prerequisite có checkpoint riêng. Reject mixed artifact refs.
- [x] Guest, mock, flag tắt, legacy snapshot/câu hỏi và `stop_after` B/C tương thích. Số lần gọi Planning Engine bằng 0 trong ca chỉ bàn giao handoff hoặc dừng ở checkpoint. Chat chỉ tiếp tục khi handoff đủ dữ kiện.
- [x] Replay 16/16 probe. Fixture giữ 748/900 có giá và 369 có Budget Score + Final Score. So theo ID, score/rank/null, giá, status, unit, confidence và provenance. Kiểm lineage của effective pool qua merge.
- [x] Regression đối chiếu theo test ID. Frontend và PostgreSQL canonical đạt. Catalog test dùng dữ liệu cô lập.
- [ ] Live Eval qua preflight và đủ sáu ca đại diện trước khi xem xét bật định tuyến live. Mỗi ca có route, outcome, readiness, usage, latency/token nếu có, và evidence dừng/reconcile.
