# Thiết kế điều phối Multi-Agent Travelio

[Backlog triển khai, dependency và cổng nghiệm thu](MULTI_AGENT_IMPLEMENTATION_TASKS.md)

Phạm vi từ yêu cầu chuyến đi đến checkpoint `PlanningHandoff`. Tài liệu audit working tree ngày 16/12/2026 và đề xuất thiết kế cho A, B, C qua Orchestrator. Các ngưỡng định lượng bên dưới là cấu hình khởi điểm để kiểm thử. Báo cáo sau sửa ghi nhận 16/16 probe offline, 748/900 hồ sơ có giá và 369 hồ sơ có cả hai điểm. Smoke live sau sửa dừng tại preflight PostgreSQL, nên các số liệu đó chưa xác nhận routing live. [Nghiệm thu sau sửa](../../agent_results/agent_c_fixed_acceptance_2026-12-16.md) · [Audit ban đầu](../../agent_results/agent_c_standalone_acceptance_2026-12-16.md)

## 1. Audit source hiện tại

| Khu vực | Đã có trong source | Phần cần xây dựng |
| --- | --- | --- |
| LangGraph | `LangGraphOrchestrator` dựng graph theo `STEPS`. `_route` chọn node từ state, `_node` validate output và lưu artifact. `DataRequirement(provider, reason, exclude_place_ids)` định hướng về upstream trong nhánh refresh cũ. Khi đã có `recommendation_report`, route về B có thể dừng ở `place_recommendation_limit`. | Policy riêng cho đường chạy A/B/C với tín hiệu có kiểu. Dùng một node B bổ sung riêng để giữ B gốc và tránh rơi vào guard tìm lại của nhánh cũ. [Graph](../../ai/orchestration/graph_workflow.py) |
| A và quyền chọn đích | `DestinationAgent.select(TripRequest) → DestinationResult`. Contract hiện có `SelectionPolicy`, `DestinationEpisode`, provenance, `InformationRequest`, `DestinationRecovery`, danh sách lựa chọn và durable final-resolve. Orchestrator kiểm quyền rồi áp dụng đích và timezone. | Tái sử dụng nguyên đường chọn đích. Thêm đường nhận yêu cầu kiểm tra phạm vi từ B với lý do có kiểu và ràng buộc giữ đích đã chọn. [A](../../ai/agents/destination/agent.py) · [Quyền chọn](../../ai/orchestration/destination_resolution.py) |
| Time Constraint Planner | `normalize_trip_dates` suy ra phần còn thiếu của khoảng ngày khi có đủ căn cứ. Planner xác thực ngày, chính sách mặc định và ràng buộc theo ngày. Graph đã hỏi qua `trip_request` khi toàn bộ lỗi planner là `missing_required_field`. Agent C áp dụng biên đến/rời khi kiểm coverage. | Hoàn thiện đường thu thập/kiểm tra thời gian theo policy, dùng chung ngữ nghĩa biên địa phương cho B, C và handoff. Chỉ hỏi giờ đến/rời khi dữ kiện cụ thể cần cho một hard constraint và không có căn cứ được phép. [Chuẩn hóa ngày](../../ai/orchestration/date_normalization.py) · [Planner](../../ai/planning/constraint_planner.py) · [Coverage của C](../../ai/agents/budget/demand.py) |
| B và giới hạn tìm | `PlaceAgent.find(request, destination, time_constraints, max_candidates, exclude_place_ids)`. B thực tế trả list có `report`. `PlaceCandidates` là envelope lưu trữ. `RecommendationReport` có quota taxonomy, số request, exhausted groups và warning chuỗi. Catalog tìm theo city/taxonomy, có tra riêng tham chiếu must/avoid. Google có limiter theo lượt gọi. | Output sự cố B có mã, lý do và phạm vi. Thêm cổng tìm bổ sung theo target, thống kê theo target, danh sách nguồn hỗ trợ và hợp nhất pool. `report.exhausted` có thể chỉ là thiếu quota taxonomy, chưa đủ để kết luận hết quota provider hoặc thiếu slot bắt buộc. [Protocol](../../ai/agents/interfaces.py) · [B](../../ai/agents/recommendation/agent.py) · [Catalog](../../backend/app/repositories/place_catalog.py) · [Limiter](../../ai/agents/recommendation/limiter.py) |
| C và giá | `BudgetInput` hỗ trợ `must_visit_place_ids`, `accommodation_nights`, `price_selections`. Graph hiện chỉ điền request, destination, time constraints, places và report. `BudgetEvaluation` có diagnostics, must-visit resolutions, `required_cost` và `llm_attempts`. `_outcome` trả ngay với `BudgetEvaluation`. | Ánh xạ diagnostics sang target tìm hoặc câu hỏi typed. Bổ sung wiring các xác nhận vào cùng một `BudgetInput` cho C và handoff. [Contracts C](../../ai/agents/budget/contracts.py) · [Coverage](../../ai/agents/budget/coverage.py) · [Graph](../../ai/orchestration/graph_workflow.py) |
| Lượt chat và checkpoint | `graph_snapshot` là snapshot ứng dụng của `GraphRun`. Graph compile hiện tại dùng `builder.compile()`. Persistence lưu artifacts, đối chiếu episode/câu hỏi/câu trả lời chuẩn. Chat có `input_id`, receipt, khóa conversation, `expected_revision`, `expected_transitions` và tham chiếu workflow/episode/question. Luồng khách thiếu snapshot workflow bền vững. | Version schema snapshot, lưu quyết định route, dependency lineage và operation receipt cho tìm bổ sung. Mở rộng câu hỏi ngoài destination và cấp revision bắt buộc cho action mới. [Persistence](../../backend/app/services/persistence.py) · [Chat](../../backend/app/api/chat.py) · [Turns](../../ai/orchestration/turns.py) |
| Invalidation | `_invalidate` xóa theo suffix của `STEPS`. Edit hiện quay về parser và chạy lại chuỗi phụ thuộc phía sau. `GraphRun.revisions` đếm node chạy lại, khác revision conversation. `stop_after` và handoff đã có điểm dừng. | Áp dụng dependency signatures và tách input revision khỏi số visit. Giữ artifact cũ để audit, chỉ công bố refs hiện hành. Đặt điểm quyết định trước builder và giữ khả năng resume/edit sau handoff. [State](../../ai/orchestration/workflow_state.py) · [Graph](../../ai/orchestration/graph_workflow.py) |
| Handoff | `prepare_planning_handoff` đối chiếu từng candidate, Place Score và report B với C. Tính Final Score theo role, 60% Place Score đã chuẩn hóa và 40% Budget Score. Readiness dùng conflict, blocker và warning. Graph dừng khi đã có handoff trên nhánh C. | Tạo handoff từ bộ artifact nhất quán sau khi policy quyết định kết thúc. Tạo được handoff có blocker khi thiếu dữ liệu. Giữ trạng thái chờ riêng nếu câu hỏi còn mở. [Handoff](../../ai/orchestration/planning_handoff.py) · [Tổng hợp điểm](../../ai/orchestration/score_aggregation.py) |

## 2. Kiến trúc mục tiêu

```mermaid
flowchart LR
    U["User / Chat API"] <-->|"Câu hỏi, xác nhận, chỉnh sửa"| O
    subgraph G["LangGraph Orchestrator"]
        O["Kiểm lượt, parse và commit yêu cầu"]
        R["Policy routing deterministic"]
        T["Constraint Planner"]
        M["Merge candidate pool"]
        H["Score Aggregation 60/40 và PlanningHandoff"]
        O --> R
        R --> T
        T --> R
        M --> R
        R --> H
    end
    R <-->|"TripRequest / DestinationResult"| A["Agent A"]
    R -->|"Tìm ban đầu hoặc tìm bổ sung"| B["Agent B"]
    B -->|"Ứng viên, report, issues / outcomes"| M
    R <-->|"BudgetInput / BudgetEvaluation"| C["Agent C"]
    R -->|"Câu hỏi hoặc yêu cầu chỉnh sửa"| O
    O <-->|"Revision, snapshot, receipts"| P[("Workflow persistence")]
    R <-->|"Quyết định và artifact refs"| P
    H -->|"Checkpoint cuối"| P
```

Orchestrator sở hữu trạng thái, điều kiện gọi agent, chính sách chọn câu hỏi, quyền ghi yêu cầu và điểm dừng. A trả kết quả xác minh/xếp hạng đích trong quyền đã cấp. B cung cấp ứng viên và bằng chứng giới hạn tìm kiếm. C sở hữu giá áp dụng, reference, Budget Score/Rank, coverage và kết luận cận chi bắt buộc. User xác nhận dữ kiện và quyết định mọi thay đổi đối với ngân sách, đích đã chọn, must-visit và hard constraints. Parser hiện có có thể trích xuất nội dung thành bản nháp. Route và commit dùng validator và bảng quyết định, không cần một lượt LLM điều phối.

Trong đường chạy mới, sau B và sau C, policy đọc output đã validate rồi ghi một `RouteDecision`. Nhánh tìm thêm gọi một node riêng, merge, rồi gọi C trên pool hiệu lực. `_route` chỉ đọc quyết định hoặc chọn prerequisite còn thiếu. Bản xuất `RecommendationReport` từ lượt B gốc đi cùng pool vào C/handoff, còn outcomes từng lượt lưu ở ledger riêng để giữ đúng ngữ nghĩa quota taxonomy của report cũ.

## 3. Bảy luồng tương tác

### 3.1 A ↔ User xác nhận điểm đến

**Input/output** dùng `TripRequest`, `DestinationResult`, `PendingQuestion` và `AnswerHistory` hiện có. Bắt đầu khi thiếu đích đã được phép dùng hoặc edit làm hết hiệu lực đích. Orchestrator xác thực lựa chọn thuộc snapshot đang mở, sau đó mới áp dụng provenance và timezone. Với yêu cầu ban đầu, áp dụng cơ chế ủy quyền và final-resolve hiện hành theo intent, provenance và cấu hình đã có. Tín hiệu B/C không cấp quyền mới, không dùng hết vòng để đổi một đích đã chọn. Kết thúc khi có đích hợp lệ và constraint planner có thể chạy, hoặc chờ User, hoặc A kết luận hết phương án theo policy A.

```mermaid
sequenceDiagram
    actor U as User
    participant O as Orchestrator
    participant A as Agent A
    participant P as Persistence
    U->>O: Yêu cầu hoặc câu trả lời
    O->>A: TripRequest đã kiểm quyền
    A-->>O: DestinationResult
    alt Thiếu thông tin hoặc cần chọn
        O->>P: Issue câu hỏi và checkpoint
        O-->>U: Thông tin cần bổ sung hoặc các lựa chọn
        U->>O: Trả lời kèm workflow, episode, question, revision
        O->>O: Kiểm lựa chọn và provenance
        O->>A: Xác minh yêu cầu đã cập nhật
        A-->>O: DestinationResult
    end
    O->>O: Nếu đã chọn hợp lệ, cập nhật timezone và dựng TimeConstraints
```

### 3.2 Time Constraint Planner ↔ Orchestrator ↔ User

Parser chuẩn hóa ngày đi, ngày về và số ngày theo khoảng ngày bao gồm hai đầu. Orchestrator có thể thu thập dữ kiện bắt buộc từ parser trước khi A chạy. Sau khi đích và timezone được chốt, planner dựng `TimeConstraints` từ request và policy đã kiểm quyền. Giờ đến/rời có xác nhận được đổi sang timezone của đích trước khi đối chiếu theo ngày. Khi thiếu hai mốc giờ, dùng cửa sổ hoạt động đã được policy cho phép với provenance soft nếu đủ căn cứ. Khi constraint thực sự phụ thuộc vào mốc còn thiếu, hỏi đúng field có thể bổ sung. Giá trị không thể cung cấp hoặc xung đột không giải được giữ blocker. Lỗi schema, cấu hình và provenance đi nhánh lỗi kỹ thuật.

Câu trả lời hợp lệ cập nhật `TripRequest` qua luồng `trip_request` hiện có. Sau đó chạy lại planner và các artifact phụ thuộc. Nếu A vẫn đang chọn và input ranking đổi, đánh giá lại quyền và đầu vào của A. B chỉ chạy sau khi có đích và `TimeConstraints` hợp lệ. Backlog TCP-01 quy định kiểm thử đồng nhất biên thời gian với C.

```mermaid
sequenceDiagram
    actor U as User
    participant O as Orchestrator
    participant T as Time Constraint Planner
    O->>T: TripRequest, timezone đích và defaults đã cấp
    T-->>O: TimeConstraints hoặc PlannerIssue
    opt Thiếu dữ kiện bắt buộc hoặc conflict có thể sửa
        O-->>U: Câu hỏi gắn revision và field hợp lệ
        U->>O: Dữ kiện hoặc quyết định giữ nguyên
        O->>O: Validate patch và kiểm dependency A
        O->>T: Chạy lại khi đủ điều kiện
    end
    O->>O: Chạy B khi constraints hợp lệ hoặc checkpoint chờ/bị chặn
```

### 3.3 B → Orchestrator → A/User xử lý thiếu ứng viên và phạm vi

**Input/output** B nhận đích đã chọn, request và time constraints. B xuất pool, report và `RecommendationIssue`. Khi metadata scope có lỗi kiểm chứng được, Orchestrator gọi lại A một lần với **cùng** yêu cầu và ràng buộc đích đã chọn. A xác minh đích, Orchestrator đối chiếu mã vùng và quyền. Nếu metadata thay đổi hợp lệ trong cùng đích, làm mới phụ thuộc. Nếu cần đổi đích hoặc rộng ra ngoài vùng đã được phép, hỏi User. Điểm bắt buộc chưa resolve chỉ được tra định danh trong phạm vi cho phép. Nếu còn mơ hồ, hỏi tên, liên kết hoặc ID, giữ nguyên yêu cầu ghé. Với pool mỏng nhưng có thể đánh giá, chuyển C để chọn slot thiếu. Pool trống và B báo còn năng lực tìm trong cùng scope thì cho một lượt bổ sung B do cùng cơ chế quota quản lý, sau đó C đánh giá kể cả khi pool vẫn trống.

```mermaid
sequenceDiagram
    actor U as User
    participant O as Orchestrator
    participant B as Agent B
    participant A as Agent A
    O->>B: Yêu cầu, vùng đã chọn, TimeConstraints
    B-->>O: Candidates, report, typed issues
    alt Phạm vi hoặc metadata đích cần xác minh
        O->>A: Xác minh cùng đích qua TripRequest hiện hành
        A-->>O: Kết quả xác minh
        opt Cần mở rộng ra ngoài phạm vi được phép
            O-->>U: Đề xuất phạm vi và yêu cầu xác nhận
        end
    else Must-visit chưa rõ hoặc xung đột
        opt Còn đường tra định danh trong phạm vi
            O->>B: Tìm theo tham chiếu gốc
            B-->>O: Kết quả định danh và bằng chứng
        end
        O-->>U: Hỏi nếu vẫn chưa rõ hoặc còn xung đột
    else Pool mỏng trong đích đã chọn
        O->>O: Đánh giá qua C hoặc cấp một lượt cứu pool trống
    end
```

### 3.4 C → Orchestrator → B → C tìm bổ sung

**Input/output** nhận `BudgetEvaluation` theo pool hiện hành và tạo batch `SupplementalSearchRequest`. Cung cấp role, slot, số lượng thiếu, phạm vi, loại bằng chứng và reference theo đơn vị phù hợp. B dùng giới hạn slot/ngày, địa lý và hard constraints hiện có để lọc. B dùng tình trạng có dữ liệu giá làm tín hiệu truy hồi nếu có capability. C xem giá có áp dụng, so sánh được và phù hợp reference trên pool merge. Giá chưa biết không đồng nghĩa miễn phí. Budget reference là ưu tiên lọc/xếp hạng, vẫn có thể trả ứng viên hợp lệ khác nếu có ích cho coverage. Dừng khi mục tiêu đạt, hết phạm vi/quota, không tiến triển, hoặc có lỗi cần User xử lý. Khi cap xác nhận đã vượt do must-visit, ưu tiên hỏi User thay vì tìm địa điểm thay thế.

```mermaid
sequenceDiagram
    participant O as Orchestrator
    participant C as Agent C
    participant B as Agent B
    participant P as Persistence
    O->>C: BudgetInput từ pool hiện hành
    C-->>O: Diagnostics, RequiredCostAssessment
    loop Còn target hợp lệ, quota và khả năng tiến triển
        O->>P: Claim operation theo revision, target và pool
        O->>B: SupplementalSearchRequest
        B-->>O: Candidates và outcomes từng target
        O->>O: Validate và merge pool
        O->>P: Commit delta, quota và pool hiệu lực
        opt Pool hoặc bằng chứng được chấp nhận đã thay đổi
            O->>C: BudgetInput toàn pool đã merge
            C-->>O: Đánh giá đầy đủ và diagnostics mới
        end
        O->>P: Commit đánh giá, tiến triển và checkpoint
    end
    O->>O: Chọn hỏi User hoặc kết thúc ở handoff
```

### 3.5 C → Orchestrator → User xác nhận giá và xử lý ngân sách

**Input/output** dùng `BudgetDiagnostic` và `RequiredCostAssessment` để lập `InteractionQuestion`. Hỏi điều kiện cụ thể khi có dữ kiện User có thể xác nhận, ví dụ số người thực dùng, độ tuổi trẻ, phương án phòng hoặc suất giá được công bố. Lựa chọn và giá tham chiếu hiển thị gắn với snapshot giá. Orchestrator validate câu trả lời, map theo allowlist sang `PriceSelection` hoặc một edit có xác nhận, rồi chạy lại đúng phụ thuộc. C vẫn xác minh giá áp dụng. Nếu `confirmed_min_vnd > allowed_vnd`, hiển thị cận dưới và trần cùng basis, rồi hỏi User có muốn sửa ngân sách, đổi yêu cầu hoặc dừng. Nếu User giữ nguyên, chốt handoff có xung đột. Nếu User chưa biết dữ kiện và đã hết cách bổ sung hợp lệ, chốt handoff thiếu dữ liệu.

```mermaid
sequenceDiagram
    actor U as User
    participant O as Orchestrator
    participant C as Agent C
    participant P as Persistence
    C-->>O: Giá có điều kiện hoặc cận chi bắt buộc
    O->>P: Lưu câu hỏi, căn cứ giá và revision
    O-->>U: Dữ kiện cần xác nhận hoặc lựa chọn xử lý
    U->>O: Xác nhận, chỉnh sửa hoặc giữ nguyên
    alt Xác nhận dữ kiện dịch vụ
        O->>C: BudgetInput với PriceSelection cập nhật
        C-->>O: BudgetEvaluation mới
    else Chỉnh sửa yêu cầu
        O->>O: Commit edit và chạy dependency invalidation
    else Giữ nguyên hoặc chưa thể cung cấp dữ kiện
        O->>O: Ghi nhận quyết định và kết thúc nếu hết cách bổ sung
    end
```

### 3.6 User chỉnh sửa yêu cầu

**Input/output** edit có revision kỳ vọng và dữ liệu được validate. Parser trích xuất draft, Orchestrator tính diff có ngữ nghĩa và xác minh quyền. Edit làm thay đổi căn cứ của câu hỏi sẽ supersede câu hỏi rồi chạy lại phần phụ thuộc. Với edit không đổi căn cứ, giữ câu hỏi bằng cùng identity, rebind ở revision mới nếu cần và tái phát hành view hiện tại. Câu trả lời cũ bị chặn trước parser. Edit không đổi ngữ nghĩa giữ artifact và counters. User có thể edit sau checkpoint cuối. Kết thúc lượt khi có câu hỏi mới, handoff mới hoặc reusable checkpoint.

```mermaid
sequenceDiagram
    actor U as User
    participant O as Orchestrator
    participant P as Persistence
    participant G as LangGraph
    U->>O: Edit cùng expected_revision và input_id
    O->>P: Kiểm receipt, revision, question và active refs
    O->>O: Validate draft, quyền và diff
    alt Có thay đổi ngữ nghĩa
        O->>P: Commit request revision, supersede câu hỏi hết hiệu lực
        O->>G: Lịch node có dependency thay đổi
        G-->>O: Artifact mới hoặc trạng thái chờ
    else Edit tương đương
        O->>O: Tái sử dụng active refs và counters
    end
    O-->>U: Checkpoint hoặc câu hỏi hiện hành
```

### 3.7 Kết thúc và tạo PlanningHandoff

**Input/output** builder dùng effective `BudgetInput`, `BudgetEvaluation` hiện hành và cấu hình score. Chỉ chạy khi không còn search/action được lên lịch hoặc câu hỏi mở. Dùng `prepare_planning_handoff` và 60/40 theo từng role. Giá UNKNOWN hoặc thiếu thành phần điểm vẫn xử lý theo logic hiện hành. Lưu handoff cùng refs, readiness, lý do dừng, blockers và conflicts. Bằng chứng thiếu do workflow mà handoff hiện chưa chiếu, chẳng hạn scope chưa xác minh, được kiểm tại cổng kết thúc. Nếu còn đích/thời gian hợp lệ để tạo handoff, truyền blocker có kiểu qua đối số tùy chọn và dùng cùng thứ tự readiness. Nếu thiếu prerequisite, trả trạng thái blocked có snapshot và chưa có handoff. Kết thúc tại LangGraph `END`.

```mermaid
sequenceDiagram
    participant O as Orchestrator
    participant H as PlanningHandoff builder
    participant P as Persistence
    actor U as User
    O->>O: Kiểm hết action và cùng dependency lineage
    O->>H: BudgetInput hiệu lực, C evaluation, score config
    H->>H: Đối chiếu pool, tổng hợp 60/40, tính readiness
    H-->>O: PlanningHandoff
    O->>P: Lưu handoff, refs và lý do dừng
    O-->>U: Trạng thái bàn giao và chẩn đoán
```

## 4. Bảng quyết định routing

Áp dụng từ trên xuống trên output hợp lệ thuộc revision hiện hành. Khi có nhiều tín hiệu cùng mức, sắp xếp theo bắt buộc trước, ngày, đầu khung giờ, group/role và ID. Gom các target tương thích trong một batch, còn User chỉ nhận một câu hỏi actionable mỗi lần. Gate quyền, quota và lịch sử áp dụng trước khi phát action.

Khi đang chờ câu hỏi hoặc reconcile, lượt tự động dừng tại checkpoint. Khi có câu trả lời, policy đánh giá lại tín hiệu theo revision và bỏ các action đã hết hiệu lực hoặc đã bị User từ chối trên cùng căn cứ. Nếu User giữ nguyên một xung đột cận chi xác nhận, kết thúc lượt tương tác với conflict và bỏ các lượt tìm ứng viên tùy chọn. Các thiếu hụt khác được giữ trong handoff.

| Ưu tiên | Tín hiệu typed | Route và quyền quyết định | Điều kiện ra |
| --- | --- | --- | --- |
| 0 | Revision cũ, schema sai, timeout hoặc lỗi kỹ thuật | Reject stale trước side effect. Schema lỗi đi nhánh lỗi kỹ thuật. Timeout có retry/reconcile theo operation receipt, không được diễn giải thành thiếu ứng viên. | Có output hợp lệ, đã reconcile hoặc rethrow lỗi kỹ thuật với checkpoint trước đó. |
| 1 | Đích chưa hợp lệ, A `needs_more_info`, `needs_user_choice`, `no_valid_candidate` | Policy A hiện tại, hỏi theo `InformationRequest`, lựa chọn hoặc recovery có thật. Chỉ áp dụng chọn đích được policy và provenance cho phép. | Có đích hợp lệ hoặc dừng/chờ theo contract A. |
| 1a | Thiếu `TimeConstraints` hợp lệ hoặc có `PlannerIssue` | Chạy planner nếu chưa có output hợp lệ. Hỏi trường bắt buộc hoặc xung đột có thể sửa, dùng defaults theo policy. Lỗi kỹ thuật và thiếu dữ kiện có mã riêng. | Có `TimeConstraints` hợp lệ, chờ User hoặc bị chặn trước B. |
| 2 | B `SCOPE_METADATA_INVALID` hoặc `SCOPE_EXTENSION_REQUIRED` | Orchestrator thử A revalidate cùng đích cho lỗi metadata. Hỏi User khi cần mở scope ngoài quyền. Quota một lần revalidate cho mỗi scope revision. | Cùng đích xác thực được, có User edit hoặc handoff bị chặn. |
| 3 | C `required_cost.status == ABOVE_ALLOWED_BUDGET` | User nhận cận dưới xác nhận và trần hợp lệ. Kiểm `allowed_vnd` tồn tại và phép so chính xác `confirmed_min_vnd > allowed_vnd`. `REQUIRED_COST_ABOVE_ALLOWED_BUDGET` là chẩn đoán hiển thị, căn cứ số học lấy từ `required_cost`. | User xác nhận edit hoặc kết thúc với conflict hiện hành. |
| 4 | B/C must-visit unresolved, bị chặn, tránh trùng hoặc chắc chắn không khả dụng | Tra định danh một lần trong scope nếu có thể. Hỏi User nếu chưa xác định được điểm, có xung đột hoặc cần đổi ngày/hard constraint. Giữ điểm bắt buộc gốc khi tìm bổ sung. | Định danh đã được xác nhận và ứng viên hợp lệ, có edit, hoặc vẫn giữ blocker/conflict. |
| 5 | `PRICE_UNAVAILABLE` gắn với must-visit và có `facts_to_confirm` được hỗ trợ | Hỏi dữ kiện giá của chính địa điểm/biểu phí này. Nếu giá thực sự vắng hoặc tariff lỗi, chỉ tìm nguồn/định danh tương đương khi backend có khả năng và giữ cùng place ID. | C xác minh lại. Nếu thiếu nguồn và không còn hành động, giữ blocker. |
| 6 | B pool trống có `EMPTY_POOL`. C `MISSING_CANDIDATES`, `CANDIDATES_UNAVAILABLE`, `INSUFFICIENT_CANDIDATE_COVERAGE` | Tìm trong scope. Thiếu ứng viên thì tìm đúng role. Không khả dụng thì yêu cầu khớp ngày/giờ, loại ID bị đóng cho target đó. Thiếu độ phủ thì tìm thêm ứng viên đủ số lượt phân biệt, kể cả khi đã có ứng viên cùng role. | C tính lại coverage và dừng nếu hết quota/nguồn hoặc không tiến triển. |
| 7 | C `PRICE_UNAVAILABLE` theo slot hoặc `PRICE_NOT_COMPARABLE` | Tìm ứng viên thay thế có bằng chứng giá và đơn vị thích hợp, hoặc hỏi nếu có dữ kiện cụ thể làm giá hiện hành áp dụng được. Bằng chứng có dữ liệu giá của B chỉ dùng ưu tiên. C kiểm giá cuối. | Có đủ giá dùng được hoặc giữ mức blocker/warning của C. |
| 8 | `required_cost.status == OVERRUN_RISK` hoặc `INCOMPLETE` | Hỏi khi có điều kiện giá hoặc dữ kiện ngân sách được hỗ trợ và ảnh hưởng phần bắt buộc. Nếu có `unpriced_place_ids`, xử lý cùng nhánh giá. Có thể kèm cảnh báo khi không đủ căn cứ hỏi. | C xác minh lại hoặc dừng với rủi ro/dữ kiện còn thiếu được giữ. |
| 9 | C `ABOVE_REFERENCE`, `REFERENCE_OVERRUN_RISK` | Tìm thêm phương án có giá tốt hơn trong một lượt ưu tiên thấp nếu còn quota sau nhu cầu bắt buộc. Không yêu cầu tăng ngân sách dựa trên reference của role. | Tìm được phương án hoặc giữ cảnh báo. |
| 10 | `AVAILABILITY_UNCONFIRMED`, issue optional hoặc không có action | Giữ cảnh báo. Có thể ưu tiên dữ liệu giờ tốt hơn trong batch đã mở. Chỉ hỏi User khi có dữ kiện cụ thể như ngày lưu trú hoặc thông tin xác nhận đã đặt. | Handoff hoặc trạng thái blocked nếu thiếu prerequisite. |

Readiness tiếp tục dùng `USER_ACTION_REQUIRED` cho conflict, `INSUFFICIENT_DATA` cho blocker, hoặc `READY_WITH_WARNINGS` / `READY`. `OVERRUN_RISK` có thể đồng thời có địa điểm chưa có giá vì thứ tự tính status của C, nên policy đọc cả `unpriced_place_ids`, unresolved must-visit và diagnostics. `NO_KNOWN_OVERRUN` chỉ nói về must-visit đã định giá trong phạm vi được tính. `required_cost` dùng basis GROUP/PERSON và cận chính xác sau chuẩn hóa kỳ DAY/TRIP, loại trùng shared pass và áp dụng overrun đã xác nhận. Không cộng giá của toàn pool hoặc dùng Budget Score để suy ra trần toàn chuyến. Không tự suy diễn hết phòng từ giờ mở hoặc coverage.

## 5. Typed contracts

| Tái sử dụng | Vai trò |
| --- | --- |
| `TripRequest`, `SelectionPolicy`, `DestinationResult`, `DestinationEpisode`, `TimeConstraints` | Input chính thức, quyền chọn A, lịch và constraint hợp lệ. |
| `PlaceCandidate`, `PlaceCandidates`, `RecommendationReport` | Ứng viên chuẩn, envelope lưu, và report vòng đầu theo taxonomy. |
| `BudgetInput`, `BudgetEvaluation`, `BudgetDiagnostic`, `RequiredCostAssessment`, `BudgetRole`, `PriceSelection`, `Group`, `Unit` | Input/output C. `BudgetDiagnostic.reference_vnd` không có unit, nên lấy `BudgetRole.price_unit` qua khóa `(group, role)`. Nếu không khớp duy nhất, bỏ cặp reference/unit trong target và ghi rõ thiếu căn cứ so giá. |
| `PendingQuestion`, `AnswerHistory`, `ArtifactReferences`, `PlanningHandoff` | Chuẩn danh tính câu hỏi/câu trả lời, active refs, readiness và điểm. Mở rộng ở phần tương tác, không ép option giá vào `QuestionOption.city`. |

Các khối dưới là schema đề xuất, dùng kiểu Pydantic nghiêm ngặt và discriminated union cho các variant. `revision` trong schema orchestration là revision nội dung có ảnh hưởng đến tính toán, ký hiệu `input_revision` ở snapshot.

```text
RecommendationIssue {
  code: EMPTY_POOL | TAXONOMY_SHORTAGE | SCOPE_METADATA_INVALID |
        SCOPE_EXTENSION_REQUIRED | UNRESOLVED_MUST_VISIT |
        BLOCKED_MUST_VISIT | MUST_VISIT_AVOID_CONFLICT | PROVIDER_QUOTA
  reference?: str, area_id?: str, group_or_taxonomy?: str
  place_ids: list[PlaceId]
  evidence: union<ReferenceEvidence, ScopeEvidence, ProviderUsageEvidence>
}
InitialRecommendationResult {
  places: list[PlaceCandidate], report?: RecommendationReport
  issues: list[RecommendationIssue]
}
SearchArea {
  destination_artifact_id: UUID, area_id: str, region: Region
  timezone: str, approved_subarea_ids: list[str]
}
SearchTarget {
  target_id: str
  purpose: COVERAGE | PRICED_ALTERNATIVE | WITHIN_REFERENCE |
           RESOLVE_MUST_VISIT | RECHECK_SAME_PLACE
  group?: Group, role: str
  date?: LocalDate, window_minutes?: (int, int)
  requested_count: PositiveInt
  reference_vnd?: NonNegativeInt, comparison_unit?: Unit
  area: SearchArea
  excluded_place_ids: list[PlaceId]
  must_visit_reference?: str, same_place_id?: PlaceId
  diagnostic_keys: list[str], required: bool
}
SupplementalSearchRequest {
  operation_id: UUID, workflow_id: UUID, input_revision: int
  pool_artifact_id: UUID, time_constraints_artifact_id: UUID
  request: TripRequest, destination: DestinationResult
  time_constraints: TimeConstraints, targets: list[SearchTarget]
  quota: {max_new_candidates: PositiveInt, provider_attempts_remaining: Count,
          catalog_queries_remaining: Count, llm_attempts_remaining: Count}
}
TargetOutcome {
  target_id: str
  status: FOUND | PARTIAL | NO_MATCH | UNSUPPORTED | QUOTA_EXHAUSTED
  place_ids: list[PlaceId]
  reason_code?: NO_ELIGIBLE_MATCH | NO_PRICE_HINT | UNSUPPORTED_ROLE |
                UNSUPPORTED_AREA | PROVIDER_CAP | CATALOG_CAP | CLASSIFIER_CAP
  price_evidence: map[PlaceId, CATALOG_RECORD_PRESENT | NOT_OBSERVED]
}
SupplementalSearchResult {
  operation_id: UUID, input_revision: int, pool_artifact_id: UUID
  candidates: list[PlaceCandidate], outcomes: list[TargetOutcome]
  usage: {provider_attempts: int, catalog_queries: int, llm_attempts: int}
}
```

- `date` và cặp phút dùng ngày địa phương, `0 <= start < end <= 1440`. Target có ngày phải chồng khung hợp lệ trong `TimeConstraints`. Thiếu ngày/khung nghĩa là tìm cấp chuyến hoặc dữ kiện slot chưa đủ. Ví dụ `activities` có thể tìm taxonomy tham quan đã được B dùng trong phạm vi. Hỏi ngày lưu trú khi cần xác minh. Không tự tạo ngày lưu trú.
- `reference_vnd` và `comparison_unit` có cả hai hoặc cùng rỗng. Một số role C gồm `lunch`, `night`, `activities` hoặc role dịch vụ cụ thể, khác với taxonomy B. Dùng bảng mapping allowlist có kiểm capability theo backend. B hiện chưa có taxonomy lodging trong enum `Taxonomy`. Nếu adapter đọc được hạng mục lưu trú từ catalog bằng đường read-only, map rõ category và tái dùng pipeline B. Nếu không có nguồn hỗ trợ, trả `UNSUPPORTED` cho `night`. Tránh chạy lại truy vấn sightseeing ứng với một target lưu trú.
- `excluded_place_ids` theo target. Hard avoid áp dụng mọi target. Tìm ứng viên mới loại IDs hiện có và aliases đã biết. Tra cùng place hoặc resolve tham chiếu được phép đọc lại đúng ID mục tiêu nếu ID đó không thuộc hard avoid, với evidence mới có nguồn. Kiểm outcome đủ đúng tập `target_id`, ID trong result, phạm vi và quota. `TargetOutcome.FOUND` chỉ mô tả bằng chứng tìm của B. C xác định target đã giải quyết.
- B gốc có thể cung cấp issue ngay tại chỗ phát hiện trong provider/collector, ví dụ unresolved và blocked must-visit. Với adapter cũ, Orchestrator chỉ dựng tín hiệu có thể xác minh từ dữ liệu typed như pool trống/ID chưa ánh xạ. Warning chuỗi vẫn phục vụ hiển thị và audit, không quyết định route.

```text
RouteDecision {
  input_revision: int, dependency_refs: ArtifactReferences
  action: RUN_A | RUN_CONSTRAINTS | RUN_B | SEARCH_B | RUN_C |
          ASK_USER | BUILD_HANDOFF | PAUSE_BLOCKED | STOP
  reason_code: enum, diagnostic_keys: list[str], target_ids: list[str]
  operation_id?: UUID, question_id?: UUID
}
InteractionQuestion {
  question_id: UUID, input_revision: int, dependency_fingerprint: str
  issue: MUST_VISIT_IDENTITY | MUST_VISIT_CONFLICT | SEARCH_SCOPE |
         PRICE_FACTS | BUDGET_CONFLICT | REQUIRED_AVAILABILITY
  evidence: discriminated union<PlaceEvidence, ScopeEvidence, PriceEvidence, RequiredCostAssessment>
  fields: list<AllowedFieldOrFact>, options: list<InteractionOption>
}
InteractionAnswer {
  question_id: UUID, expected_input_revision: int
  action: discriminated union<ConfirmIdentity, ApproveScope, ConfirmPriceFacts,
                             ConfirmRequestPatch, Decline, Unknown>
}
ConfirmedBudgetFacts {
  must_visit_place_ids: list[PlaceId], accommodation_nights?: int
  price_selections: map[PlaceId, PriceSelection]
  provenance: map<FactKey, question/answer ID + dependency fingerprint>
}
```

Question/answer đề xuất là payload có kiểu bổ sung cho envelope câu hỏi/câu trả lời hiện hành, dùng kind mới `planning_interaction`, với counter group riêng. Câu hỏi giữ workflow/episode/question ID và một trạng thái mở duy nhất. Tùy chọn tương tác có ID, nhãn và hành động có payload riêng. `ConfirmedBudgetFacts` lưu ở snapshot và commit cùng câu trả lời. Với nhận diện must-visit, lưu thêm liên kết giữa từng tham chiếu gốc và ID do User xác nhận để dựng `BudgetInput` và hiển thị đúng ý định. Bảo đảm chỉ ứng viên thực sự được người dùng yêu cầu mới mang `user_requested`. Validate `must_visit_resolutions` giữ đủ tham chiếu gốc, kể cả chưa resolve.

Với dữ liệu tra tên, B giữ danh sách identity match và chỉ gắn `user_requested` khi match duy nhất hoặc có ID chính xác. Helper `resolve_places` hiện chọn theo thứ tự ID khi trùng tên, nên đường tương tác cần chặn suy diễn danh tính mơ hồ trước khi chuyển pool sang C. Câu trả lời dạng option chỉ chấp thuận đúng payload đã phát. `ConfirmRequestPatch` mang expected input revision, các trường được phép sửa và giá trị cũ/mới. Trả lời tự do có thể dùng parser hiện hành để trích xuất patch, rồi kiểm theo question và căn cứ của revision. Edit ngoài phạm vi câu hỏi dùng đường edit riêng. `Decline` hoặc `Unknown` chỉ đóng câu hỏi tương ứng và lưu căn cứ để tránh hỏi lặp.

Với `PRICE_FACTS`, lưu `place_id`, tariff/evidence fingerprint, biến được hỏi, loại dữ liệu, miền giá trị và provenance. Map dữ kiện dịch vụ qua allowlist sang `service_scope`, `rate_index`, `conditions_confirmed`, `room_occupancies`, `pass_purchase` hoặc `calculation_inputs` đã khai báo. Dữ kiện chung về đoàn như tuổi trẻ đi qua edit `TripRequest.travelers`. `applicable_price` chung chung hoặc điều kiện chưa có mapping thì chờ nguồn/giữ blocker. Không ghi nhận giá User nhập thành giá verified. Giá xác nhận có hiệu lực trong snapshot căn cứ tương ứng, C quyết định status theo resolver hiện hành.

## 6. State, checkpoint và invalidation

### State và tính nhất quán

- Giữ `GraphRun`, `WorkflowState` và active refs hiện có. Thêm `interaction` có version, `input_revision`, `phase` (`RUNNING`, `WAITING_USER`, `WAITING_RECONCILIATION`, `HANDOFF_READY`, `HANDOFF_BLOCKED`, `BLOCKED_UPSTREAM`), `RouteDecision`, facts có provenance, candidate lineage và operation ledger. Dùng `WorkflowState.status=clarifying` cho câu hỏi mở. Handoff là checkpoint chỉnh sửa được, giữ projection `planning` như đường C hiện tại. Phase thể hiện trạng thái bàn giao để tránh dùng `completed` của đường itinerary.
- `conversation.revision` khóa lượt HTTP. `input_revision` tăng khi commit thay đổi có ngữ nghĩa đối với request hoặc facts. `transitions` giữ đơn điệu để kiểm snapshot. `GraphRun.revisions` giữ ngữ nghĩa đếm node chạy lại. Pool có artifact ID riêng mỗi lần effective payload thay đổi. Candidate base, pool hiệu lực, source report, delta từng operation, C và handoff liên kết qua dependency fingerprints. Lưu hash canonical theo stage, dùng key order ổn định và giữ thứ tự ở danh sách mang ngữ nghĩa và bỏ timestamp/wording chỉ phục vụ hiển thị.
- Snapshot ứng dụng chỉ định node tiếp theo từ phase/quyết định. Phân biệt checkpoint kết thúc turn với claim operation gọi B. Trước một lượt B bổ sung, ghi operation ID, signature, input refs, pending decision và quota reservation bền vững. Khi nhận output, kiểm claim và active refs rồi commit delta, pool refs, usage, trạng thái tiếp theo và snapshot trong cùng transaction. C re-evaluation có checkpoint tiếp tục riêng sau khi pool đã commit. Không cần thay checkpointer LangGraph để có cơ chế này.
- Áp dụng khóa/CAS theo workflow revision. Operation key duy nhất cho `workflow_id + input_revision + base_pool + batch_signature`. Receipt `input_id` trả lại response đã commit nếu gửi trùng. Nếu crash sau khi provider đã nhận request nhưng trước khi lưu result, reconcile theo operation key, dùng result đã lưu hoặc cơ chế idempotency của adapter nếu có. Với provider không có idempotency và kết quả còn mơ hồ, ghi trạng thái cần reconcile, giữ quota đã reserve và dừng lượt đó. Không bảo đảm exactly-once ở provider ngoài. Stale result chỉ được lưu audit, không cập nhật active pool. Giữ lock cho thao tác snapshot và claim, không giữ transaction trong lúc gọi provider ở thiết kế claim mới.
- Trên load, validate snapshot, episode, câu hỏi, artifact refs và signatures. Snapshot cũ nhận defaults, thiếu diagnostics/`required_cost` hoặc dấu vân tay đầu vào thì đánh giá lại C trước khi cho chính sách mới đọc. Nếu B cũ chưa có issue typed, chỉ dùng tín hiệu suy ra từ contract hợp lệ hoặc hydrate bằng adapter mới khi cần. Giữ câu hỏi destination đang mở theo chuẩn cũ. Bật policy mới theo workflow/version để các caller legacy, mock và `stop_after` giữ điểm dừng đã định. Trạng thái resume nhiều lượt bền vững áp dụng cho workflow account-owned. Guest tiếp tục đường hiện hành cho đến khi có cơ chế sở hữu snapshot tương ứng.

### Dependency invalidation

Graph logic `request → A → TimeConstraints → B → C → Handoff` là thứ tự chạy ban đầu. Quan hệ invalidate tính bằng inputs thật của từng node, kể cả các cạnh trực tiếp từ request vào B và C. Stage có chữ ký đầu vào còn khớp thì tái sử dụng artifact kể cả khi input revision tăng. Builder luôn giữ request mới nhất vì nó xuất cả `TripRequest`.

| Thay đổi đã được chấp nhận | Chạy lại | Tái sử dụng và điều kiện |
| --- | --- | --- |
| Edit tương đương, lời xác nhận lặp, khác whitespace hoặc metadata hiển thị | Không chạy lại agent | Duy trì provenance và câu hỏi hiện hành. Không coi thay đổi `meta.raw_prompt` đơn thuần là request mới. Giữ nguyên prompt nghiệp vụ đã commit của stage trên no-op. |
| Đích, timezone, boundary địa lý hoặc quyền chọn đích | A nếu thay đổi input quyết định/xác minh đích, rồi TimeConstraints, B, C, handoff nếu phụ thuộc đổi | Khi đổi vùng, bỏ effective pool cũ, resets liên quan scope, đối chiếu lại must-visit và các facts giá phụ thuộc vùng. |
| Ngày, giờ, pace, phương tiện hoặc daily preferences | TimeConstraints nếu projection planner đổi và B/C/handoff nếu input của chúng đổi | A đã chốt giữ binding nếu đích và điều kiện đủ tư cách giữ nguyên. A chưa chốt tính lại khi input ảnh hưởng ranking, do Catalog A nhận toàn request. Bỏ pool bổ sung nếu lọc/ngày/khung thay đổi. |
| Traveler, ngân sách hoặc preferences/must-do | B, C, handoff khi projection đổi. Thêm A nếu đích chưa chốt và ranking đổi. Thêm TimeConstraints nếu field planner dùng đổi. | B hiện đưa ngân sách, travelers, preferences và ràng buộc vào prompt, nên edit ngân sách thực sự có thể chạy B, kể cả TimeConstraints giữ nguyên. Một patch tác động chỉ vào facts giá thuộc hàng dưới. |
| Must-visit, avoid hoặc hard constraint | B, C và handoff. Thêm A nếu thay đổi tư cách/vùng và TimeConstraints nếu ảnh hưởng projection lịch. | Không tái dùng kết quả tìm từ scope hoặc bộ lọc cũ. Revalidate facts bằng place ID và fingerprint. |
| Giá đã xác nhận cho dịch vụ, đêm đã xác nhận hoặc ID must-visit bổ sung có sẵn trong pool | C và handoff | Nếu cần tra ID chưa có trong pool, chạy B bổ sung trước. Đổi ngày chuyến đi hoặc tuổi của đoàn dùng quy tắc edit request tương ứng. |
| Merge bổ sung có thay đổi được chấp nhận | C và handoff nếu có | Giữ A, TimeConstraints và B gốc. Refs ứng viên trỏ pool hiệu lực. |
| Chỉ đổi cấu hình tổng hợp điểm | Handoff | Điểm đầu vào giữ nguyên. Nếu cấu hình đổi bản thân score B hoặc C, chạy lại thành phần sở hữu điểm. |

Với đích đã chốt, chữ ký A lưu eligibility và binding riêng để edit không tự bầu lại đích. Nếu A phải revalidate, Orchestrator áp dụng kiểm tra giữ vùng. Với B, tính chữ ký dựa trên dữ liệu thực sự đưa vào query/classification, kể cả phần mô tả nghiệp vụ của `meta.raw_prompt` mà B đang đọc. Nếu hai lượt có mô tả khác và chưa chứng minh tương đương về nghiệp vụ, invalidate B một cách bảo thủ. Ví dụ `PriceSelection` dùng action có kiểu, đứng ngoài nội dung prompt B. Các câu hỏi gắn dependency fingerprint và revision của evidence. Câu trả lời đến sau khi evidence đổi bị reject trước khi ghi facts. Với giá, kiểm lại date, party, scope, tariff fingerprint và place ID để bỏ facts mất hiệu lực.

## 7. Merge, quota và đo tiến triển

1. **Merge.** Dùng `place_id` làm khóa chuẩn. Nếu `google_place_id` cho biết hai ID cùng một thực thể và không có xung đột, giữ canonical ID đã có trong catalog/pool, ánh xạ alias cho tham chiếu và audit. Cùng tên chỉ là tín hiệu tra cứu. Khi ID xung đột, cách ly delta của bản ghi liên quan. Giữ record cũ cho bản trùng, trừ bản cập nhật có nguồn xác thực hoặc provenance must-visit đã kiểm chứng. Chọn một `PlaceCandidate` đồng nhất, không gộp từng trường về giá, giờ hay score từ nhiều source. Giữ must-visit đủ điều kiện trong cap pool, ưu tiên giữ ứng viên đang đóng góp coverage và giữ thứ tự quyết định ổn định. Re-resolve must/avoid trên canonical IDs. `BudgetInput` kiểm không trùng ID và không có price selection cho ID vắng.
2. **Quota khởi điểm.** Tối đa 2 lượt tìm bổ sung mỗi input revision, gồm lượt cứu pool trống, tối đa 4 lượt bổ sung mỗi workflow, tối đa 3 target mỗi batch và 20 ID mới được nhận mỗi batch. Giữ cap pool và guard chuyển bước hiện tại (mặc định 400 ứng viên, 80 transitions). Các node mới tính vào transitions, giữ guard rerun hiện có (mặc định 8) và ưu tiên dừng graceful trước khi chạm hard guard. A revalidate tối đa 1 lần mỗi scope revision. Optional reference tối đa 1 lượt, chỉ khi không có target bắt buộc chờ. Planning interaction tối đa 3 câu hỏi/workflow, 1 câu hỏi mở, tách counter với 3 trip questions và 2 destination rounds mặc định. Edit thông thường không reset quota toàn workflow.
3. **Provider và chi phí gọi.** Trừ actual outbound attempts từ reservation theo provider. Tiếp tục limiter Google theo phút, tháng và trip, cộng dồn qua các lượt kể cả retry. Lượt bổ sung lấy phần nhỏ hơn giữa allowance còn lại và quota đã cấp cho operation. Với catalog, cap query/page theo batch và theo workflow. Cấu hình khởi điểm 3 target, 1 page/target, 12 lượt truy vấn tìm bổ sung theo target/workflow, gồm retry. Theo dõi truy vấn tra reference và embedding/LLM riêng. Adapter bổ sung ưu tiên truy vấn typed deterministic, dùng lại pipeline xác thực/xếp hạng B. Tác vụ LLM hiện hành được tính vào execution limits và usage của lượt. Một technical retry tối đa mỗi operation nếu biết attempt trước chưa gửi hoặc có idempotency. Retry không tái cấp quota nghiệp vụ. Nếu provider từ chối hoặc backend không hỗ trợ, ghi reason typed và chọn target khác còn hiệu lực hoặc kết thúc.
4. **No-progress.** Chuẩn hóa work key từ input revision, purpose, group/role, ngày/khung, scope và tham chiếu bắt buộc. Ghi signature batch với exclusions, reference và pool thêm vào operation ledger. Cùng work key và cấu hình đã thử chỉ được truy vấn lại nếu có evidence mới như trang/provider được phép chưa thử. Dừng target ngay nếu delta rỗng, chỉ trùng, hoặc backend báo `UNSUPPORTED`/`QUOTA_EXHAUSTED`. Nếu có ID mới, sau C so thiếu slot, thiếu giá dùng được, số ứng viên khả dụng/phù hợp reference, và must-visit mới resolve đúng. So trên cùng target/ràng buộc, với reference gốc của target khi đo tiến triển giá. Mục tiêu tổng hợp `activities` đo cả cấp ngày và chuyến qua độ phủ distinct, không cộng thiếu slot chồng lấn. Nếu demand/reference đổi qua lần C mới, chỉ tính bằng chứng candidate có thể đối chiếu cùng slot, cùng unit và ngưỡng ban đầu. Việc chẩn đoán biến mất vì demand đổi không tự tăng quota. Một lượt không cải thiện đánh dấu target no-progress và ngừng auto-search cho tập target đó trong revision hiện hành. C vẫn chạy trên pool mới đã được chấp nhận để output khớp với B.
5. **Stop.** Hết quota, đã hỏi và User từ chối, không còn capability, hoặc không tiến triển đều cho lý do dừng typed. Giữ diagnostics cuối và các target chưa giải quyết. Nếu có đủ A, times, pool và C hợp lệ, tạo handoff với readiness tương ứng. Khi hết guard trong một operation chưa có C mới, resume từ pool đã commit với khoản dự trữ một lượt C và builder. Nếu guard kỹ thuật đã hết, dùng trạng thái blocked với snapshot đang có, không bàn giao các refs khác revision. User có thể gửi một edit thực sự để tạo kế hoạch chạy mới, trong giới hạn toàn workflow.

Mỗi quyết định ghi route code, revision, refs, target/operation ID, quota cấp và dùng, số ID thêm/trùng/bị loại, thay đổi coverage/price, lý do dừng và ảnh hưởng readiness. Dùng telemetry `BudgetEvaluation.llm_attempts` và log `workflow.route`, `artifact.saved` hiện có để đối chiếu theo run. Log operation mới dùng ID và mã chẩn đoán, evidence chi tiết theo cơ chế artifact hiện hành.

## 8. File dự kiến khi triển khai

| File hoặc khu vực | Thay đổi dự kiến |
| --- | --- |
| `ai/orchestration/graph_workflow.py`, `workflow_state.py` | Wiring policy và node B bổ sung trên nhánh mới. Tách ghi output khỏi invalidation suffix khi đi qua đường này. Giữ cấu trúc `STEPS/REFS/OUTPUTS` cho artifact nghiệp vụ và dùng sidecar state/receipts cho control nodes. Chặn stale refs trước khi save và handoff. |
| Mới `ai/orchestration/interaction_contracts.py`, `interaction_policy.py`, `dependency_invalidation.py` | RouteDecision, target construction, thứ tự ưu tiên, merge/lineage, quota/no-progress và dependency signatures. Tách phần tác dụng phụ về graph và persistence. |
| `ai/agents/interfaces.py`, `ai/agents/recommendation/contracts.py`, `ai/agents/recommendation/agent.py` | Thêm port bổ sung và issues có kiểu, bọc kết quả tìm gốc. Giữ chữ ký và hành vi của `find` cho các caller hiện có. Tái sử dụng filter, schema validation, score và telemetry B. |
| `backend/app/repositories/place_catalog.py`, `ai/agents/recommendation/limiter.py` | Truy vấn read-only theo target với capability rõ ràng. Cấp ngân sách provider theo phần còn lại, giữ limiter dùng chung. Bổ sung cơ chế lấy candidate có bằng chứng giá nếu nguồn hỗ trợ và để C resolve. |
| `ai/orchestration/planning_handoff.py`, `ai/planning/place_references.py` | Cùng ánh xạ must-visit và evidence đã xác nhận cho C/handoff. Thêm tham số blocker có kiểu nếu cần để chiếu readiness. `score_aggregation.py` tiếp tục được gọi với trọng số 60/40. |
| `shared/contracts.py`, `shared/schemas`, `ai/orchestration/clarification_questions.py`, `clarification_answers.py`, `turns.py` | Bổ sung kind/payload câu hỏi, action, typed facts và check revision. Giữ validate cho các kind đang dùng. Cập nhật schema dùng qua API. |
| `backend/app/services/persistence.py`, `conversations.py`, `backend/app/repositories/clarifications.py`, `backend/app/db/models.py`, `backend/alembic/` | Mở rộng luồng issue/answer, SQL constraints và trigger cho counter mới, operation ledger duy nhất, reconcile và snapshot version. Thiết kế migration tương thích dữ liệu cũ. `PlaceRepository.save_candidates` đang upsert nên mọi read active pool đi qua artifact được trỏ. Nếu có query lấy toàn bộ row theo request cho view hiện hành thì chuyển query theo active artifact/membership. |
| `ai/interface.py`, `ai/config.py`, `backend/app/services/workflow_factory.py`, `backend/app/api/chat.py`, `frontend/src/features/chat/services/chatApi.ts` và UI chat liên quan | Cờ policy, cấu hình quota, port wiring, view phase/readiness/action và truyền expected revision. Giữ tương thích chat và API cũ. |
| `ai/tests/`, `backend/tests/`, tests frontend chat | Test fixtures theo bảng nghiệm thu, test tương thích snapshot, transaction và UI. |

Agent A dùng `select` hiện hành và kiểm quyền ở Orchestrator. Agent C dùng `evaluate` hiện hành. Phân bổ, Budget Score, Budget Rank, giá Supabase và công thức tổng hợp điểm giữ theo source đã audit. Điểm kết thúc là handoff.

## 9. Kế hoạch triển khai

| Giai đoạn | Deliverable | Cổng qua giai đoạn |
| --- | --- | --- |
| 1. Contract và policy offline | Chốt enums, state version, dependency projection, giá trị mặc định. Pipe các fixture A/B/C vào pure policy, chưa bật route trong runtime. | Coverage của bảng routing gồm nhiều tín hiệu đồng thời, policy ổn định khi đảo thứ tự diagnostics. Probes C vẫn đạt. |
| 2. A/B/User và durability | Dùng lại A ↔ User, thêm issues B, kiểm scope và xác minh danh tính. Mở rộng schema hỏi/đáp, operation/snapshot checkpoint, revision và invalidate theo dependency. | Resume và rollback qua repo PostgreSQL test, giữ quyền chọn A, đồng nhất receipt và refs. Phân luồng legacy/feature flag được kiểm. |
| 3. C/B và C/User | Tìm bổ sung theo capability, merge/stop, xác nhận `PriceSelection`, xử lý exact cap. Gắn builder sau cổng kết thúc. | Qua đủ bảy luồng trên fixture, với routing deterministic. Chạy parity scoring và replay độc lập. |
| 4. Read-only live có kiểm soát | Kiểm các ca đại diện với đích provider/Supabase và dữ liệu fixture đã được phê duyệt, đối chiếu diagnostics ở chế độ quan sát trước khi bật tự route. | Có outcome, latency, token khi provider cung cấp, usage/quota và readiness cho từng ca. Xác minh preflight, quyền và khả năng dừng/reconcile rồi mới xem xét bật cờ định tuyến live. |

## 10. Bộ test và tiêu chí nghiệm thu

| Luồng | Fixture bắt buộc | Tiêu chí |
| --- | --- | --- |
| 1. A ↔ User | Đích rõ, đích mơ hồ, User chọn option hợp lệ, option/stale episode sai, delegated selection, exhaustion theo policy A. | B/C chưa chạy trước khi đích hợp lệ. Provenance và timezone đúng. Chỉ một câu hỏi mở. Giữ chính sách A hiện hành và số lần final-resolve theo operation. |
| 2. Time Planner ↔ User | Thiếu ngày, ngày suy ra được, mốc đến/rời khác offset với đích, constraint bắt buộc thiếu mốc, hard window xung đột. | Chỉ hỏi field cần thiết. Soft default có căn cứ. B, C và handoff nhất quán về ngày/giờ. Đích đã chốt giữ binding khi điều kiện đủ tư cách còn nguyên. |
| 3. B → A/User | Pool trống, taxonomy mỏng, provider quota, metadata scope lỗi, hết khả năng trong scope, tham chiếu thiếu hoặc mơ hồ, tránh trùng must-visit. | Một lần revalidate cùng đích cho issue metadata. Hỏi trước khi mở ngoài phạm vi. Giải ID không thay điểm User đã yêu cầu. Không tự đổi đích từ thiếu quota hay warning chuỗi. |
| 4. C → B → C | Required lunch toàn UNKNOWN, museum đóng theo special hours, một museum cho nhiều slot distinct, thiếu hotel có/không có backend hỗ trợ, above-reference, delta trùng ID/alias, alias conflict, no-progress, batch quá cap. | Target có role, ngày/khung, số thiếu, basis đơn vị, khu vực và excludes đúng. Không cộng dồn mục tiêu ngày/chuyến sai. C chỉ chạy lại khi evidence/pool đổi và luôn nhận toàn pool. Must-visit, avoid, score và ID canonical được giữ. Không retry vô hạn khi toàn trùng, có ID mới nhưng không tăng coverage, hoặc provider hết quota. |
| 5. C → User | Trần đoàn 100.000 VND/3 người vừa khít và vượt 1 VND, DAY/PERSON, overrun, shared pass, tariff gia đình, tariff malformed, price risk kèm unpriced IDs, User chọn giữ ngân sách. | Quote đúng GROUP/PERSON và cận chính xác. Chỉ verified/documented minimum vượt allowed tạo xung đột chắc chắn. Above-reference không thành xung đột tổng. Price answer áp dụng đúng revision của tariff, điều kiện sai bị reject. Xác nhận dịch vụ hợp lệ chỉ invalidate C/handoff. UNKNOWN/malformed giữ semantics của C. |
| 6. User edit | No-op, giá dịch vụ, ngân sách, ngày/giờ, đích, must/avoid, edit sau handoff, câu trả lời cũ sau edit, hai edit đồng thời. | Kiểm số lần gọi theo bảng dependency. Chữ ký/refs không đổi ở stage tái sử dụng. Edit thật supersede câu hỏi đã mất căn cứ. Form stale không ghi facts. Cùng input ID trả cùng receipt, hai edit cùng revision chỉ một edit được commit. Không áp late result vào pool mới. |
| 7. Handoff | READY, warnings, blocker, conflict, chờ câu hỏi, quota/no-progress, mixed artifact refs, validate legacy checkpoint, `stop_after` B/C. | Cùng bộ request/destination/times/pool/C. Điểm 60/40 theo role giữ đúng công thức và tie-break và giữ giá trị null. Chờ User hoặc upstream blocked hiển thị đúng phase. Handoff nhất quán rồi END và không gọi Planning Engine. |
| Xuyên luồng | Crash trước/sau claim, sau outbound và trước commit, sau commit và trước response, resume nhiều lần, feature flag tắt, guest, catalog read-only. | Không nhân đôi question, receipt, claims hoặc quota. Provider attempt mơ hồ được reconcile. Không ghi dữ liệu giá. Policy cùng input cho cùng quyết định. API/FE tương thích với destination questions cũ. |

Mốc parity dùng focused tests hiện có của graph, clarification, recommendation, budget và handoff, cùng bộ test PostgreSQL ở backend. Chạy lại 16 probe độc lập và replay cùng snapshot, fixture, demand và score config để đối chiếu từng ID, giữ **748/900** hồ sơ có giá và **369** hồ sơ có Budget Score + Final Score cho fixture không có tìm bổ sung. Với fixture có merge, so sánh cùng effective pool trước khi đối chiếu công thức và kết quả từng ID. So lỗi full regression theo ID/loại lỗi với baseline nghiệm thu (19 lỗi tồn tại, không có lỗi mới ở bản sau sửa), kiểm thêm frontend và các ca live Huế, gia đình, lưu trú nhiều ngày, trần thấp, thiếu giá và thiếu ứng viên khi đủ điều kiện môi trường. [Bằng chứng nghiệm thu C](../../agent_results/agent_c_fixed_acceptance_2026-12-16.md)
