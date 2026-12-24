# Quy tắc hỏi lại và chọn điểm đến

Tài liệu mô tả quy tắc đang áp dụng trong contracts, persistence và orchestration.
Giữ tên selected_region, question, fields; không đổi tên theo ví dụ minh họa.

Khi đã biết số người lớn và chưa có thông tin trẻ em, request dùng mặc định
0 trẻ em với nguồn `default` và không hỏi riêng trường này. Giá trị người dùng
đã cung cấp hoặc đã từ chối trả lời được giữ nguyên. Người dùng có thể cập nhật
lại số trẻ em trong lượt sau.

Agent C mặc định số người ăn bằng tổng thành viên chuyến đi. Số người ăn
tường minh trong lựa chọn dịch vụ được ưu tiên. Đây là giả định để lập ngân sách,
không xác nhận thay các điều kiện giá khác hoặc sửa giá nguồn.

## Intent và quyền chọn

| selection_intent | Ý nghĩa | selection_authority |
| --- | --- | --- |
| EXPLICIT | User chỉ định điểm đến cụ thể | USER |
| USER_UNKNOWN | User chưa biết chọn đâu nhưng tự chọn từ gợi ý | USER |
| ANY_DESTINATION | User chưa ràng buộc nơi đến, cần danh sách tư vấn | USER; không tự chuyển thành SYSTEM khi hết lượt |
| DELEGATE_SELECTION | User nhờ Agent chọn | Chỉ có hiệu lực khi lượt phản hồi sau danh sách gợi ý cấp quyền cho các candidate đã đưa ra |
| UNSPECIFIED | Chưa có bằng chứng ý định | null |

selection_mode (explicit/implicit/ambiguous) mô tả cách resolve địa danh,
không phải intent hoặc quyền ủy thác. implicit không suy ra ANY. Một candidate
duy nhất không cấp quyền chọn cho USER_UNKNOWN/UNSPECIFIED. `selection_intent`,
`selection_authority` và `destination_source` là ba field riêng: source chỉ là
`USER`, `AGENT_DELEGATED`, `SYSTEM_DEFAULT` hoặc null. `SYSTEM_DEFAULT` chỉ giữ để đọc
dữ liệu lịch sử, không được runtime hiện tại tạo mới. `selection_provenance`
chỉ giữ evidence/audit của phát biểu user, không thay source. Legacy thiếu
intent/authority dùng UNSPECIFIED/null, không suy ra từ city hay field_sources.
User chọn option biến candidate thành ràng buộc EXPLICIT để Agent A xác minh,
authority/source là USER. `meta.field_sources` dùng `user` viết thường;
đây là field khác với `destination_source`.

## Ba question kinds, phân loại theo mục đích

| kind | Mục đích | Budget |
| --- | --- | --- |
| trip_request | Hoàn thiện dữ liệu cơ bản để lập chuyến | clarification_round, giới hạn theo policy |
| destination_info | Thông tin resolve điểm đến hoặc xác nhận đổi constraint | destination_round, giới hạn theo max_destination_rounds |
| destination_choice | Chọn candidate trong snapshot options | Tăng destination_round nhưng vẫn được phát khi đã chạm giới hạn thông tin |

`AISettings` mặc định `graph_max_clarifications=10`, `max_destination_rounds=10`;
`MAX_DESTINATION_ROUNDS` (hoặc alias `GRAPH_MAX_DESTINATION_ROUNDS`) có thể thay đổi.
Caller Python dùng trực tiếp ClarificationPolicy/GraphLimits có default collection 3.
Không suy giới hạn runtime từ một con số hard-code trong ví dụ hoặc default SQL cũ.

Không suy kind từ field path hoặc chỉ từ selection_status. Budget có thể được hỏi
để hoàn thiện chuyến hoặc để phân biệt điểm đến. needs_more_info dùng structured
information_requests (purpose, fields, reason); no_valid_candidate dùng structured
recovery (reason, fields, constraint_proposal). Không route bằng prose trong
selection_reason hoặc placeholder destination.*. Không tự nới hard constraints.

Counter chỉ tăng khi question mới có identity được persist/issued thành công.
Retry cùng question_id và nội dung không tăng; cùng ID khác nội dung bị từ chối.
Agent A chạy lại không tiêu lượt hỏi. Slot duy nhất là (episode_id, counter_group,
round); kind chỉ mô tả mục đích. Một câu có thể gộp nhiều fields. Issuance và cập
nhật budget nằm trong cùng transaction.

Question lưu ID, episode, kind, status, intent/round snapshot, fields, toàn bộ
options (stable option/candidate ID, rank, reason), constraint proposal. Answer
liên kết đúng episode/question; option phải thuộc snapshot đã issued. Reject
stale, cross-episode và retry khác nội dung. Không dựng question từ pending_items
theo field. Câu hỏi cuối còn open vẫn nhận câu trả lời dù đã chạm giới hạn.
Giới hạn dừng thu thập thông tin, không tước quyền chọn hoặc ủy quyền của user.

## Tư vấn, lựa chọn và hết lượt thông tin

Khi nhịp độ có quyết định DECLINED, dùng mặc định “thư thả” với nguồn default.
Giữ quyết định DECLINED và đầu ra LLM gốc trong trace. Cấu hình preference_defaults
tường minh vẫn được ưu tiên. Mặc định này chỉ áp dụng sau khi xử lý câu hỏi đang mở,
không dùng cho nhịp độ chưa được hỏi hoặc giá trị người dùng đã chốt.

Hết lượt destination_info không cho phép tự chọn rank 1, kể cả ANY_DESTINATION hoặc
chỉ có một candidate. Code từ chối `authorize_selection(..., final=True)`.
Khi không được hỏi thông tin thêm, graph giữ cơ hội user chọn/ủy quyền qua
destination_choice hoặc chờ điều chỉnh yêu cầu ở awaiting_relaxation.

`DestinationConversation` giữ phase, candidate hiện tại, các batch trước, candidate
đã từ chối, feedback và delegated_candidate_ids. Gợi ý lại loại những nơi đã từ chối.
Trong chat, orchestrator diễn giải lời chọn và trả option ID. Code đối chiếu ID với
snapshot của câu hỏi đang mở. API vẫn cần identity đúng của câu hỏi. Chọn một option
chuyển thành EXPLICIT, sau đó Agent A xác minh. Sau khi xác minh, chỉ thu thập thông
tin lập lịch nếu người dùng đã yêu cầu lập lịch cho chuyến đi đó.

Ủy quyền phải đến từ lượt user sau danh sách gợi ý và gắn với candidate đã đưa ra.
Nói “chọn giúp” ở lượt đầu không cho phép Agent chọn một nơi chưa được tư vấn.
Grant không tái sử dụng ở lượt khác. Candidate được chọn phải thuộc danh sách được
ủy quyền và khớp ràng buộc địa lý. Nếu model tự trả selected khi chưa có quyền,
graph chuyển thành gợi ý để user lựa chọn. EXPLICIT chỉ xác minh nơi user chỉ định.

CODE ghi selection_method USER_EXPLICIT/USER_CHOICE với destination_source=USER,
hoặc AGENT_DELEGATED với source=AGENT_DELEGATED. Model tự khai source/method không
phải bằng chứng cấp quyền. Thiếu giá trị/identity không được suy ra delegation.

Các cột final_resolve_status/id/result và API persistence claim/result còn để đọc
và xử lý dữ liệu tương thích. Runtime tư vấn hiện tại không dùng exhaustion/final
resolve để cấp quyền chọn. Không dùng claim lịch sử làm căn cứ chọn tự động.

Có trẻ em mà chưa đủ tuổi thì `travelers.children_ages` được hỏi một lần cho mọi trẻ
trong lượt thu thập TripRequest, trước khi gọi các agent. Đủ tuổi hoặc khách trả lời chưa biết
thì không hỏi lại, kể cả khi lập lại lịch. Trẻ chưa rõ tuổi được tính suất ăn như người lớn.
Hết lượt hỏi thì câu hỏi tuổi về vé tham quan bắt buộc vẫn là đường dự phòng.

TripRequest hết lượt chỉ áp defaults đã cấu hình: children=0, preferences theo
config. Ngân sách chưa chốt hoặc hết lượt hỏi dùng mặc định 1.000.000 VND/người/ngày
khi đã biết ngày và số người. Quy đổi đúng scope hiện có, hoặc whole_trip nếu
scope trống. Giữ quyết định DECLINED, ghi nguồn default và hiển thị là ngân sách
mặc định tạm tính. Không áp mức VND cho ngoại tệ. Ngân sách người dùng cung cấp
được ưu tiên, mặc định tính lại theo ngày và số người. start_date/end_date, adults và city
explicit không default; declared_unknown không bỏ qua các field bắt buộc này.
Collection dùng UNASKED/SPECIFIED/DECLINED; các quyết định legacy như UNKNOWN,
FLEXIBLE/AI_DECIDE/NO_PREFERENCE/DEFERRED được chuẩn hóa cho collection.
DECLINED ở field TripRequest khác destination được loại khỏi câu hỏi tiếp;
destination USER_UNKNOWN vẫn chưa resolved và không cấp quyền chọn. LLM Orchestrator
gửi thay đổi qua plan_trip. Graph sở hữu lịch sử câu trả lời, giữ counter khi
người dùng đổi ý trong cùng episode.
end_date = start_date + duration_days - 1; ngày mơ hồ phải hỏi lại.

## Lifecycle B và compatibility

Failed luôn terminal. Explicit destination sau failed bắt buộc tạo request_id
mới VÀ episode_id mới, có thể giữ trip_id. Workflow cũ và lịch sử giữ nguyên.
Episode mới có destination_round=0, final resolve not_started; workflow mới có
clarification_round=retry_count=0.

Seed TripRequest mới bằng deep copy TripRequest mới nhất đã validate của workflow
cũ; giữ dữ liệu không thuộc destination và provenance của chúng. Thay toàn bộ
destination bằng input explicit mới có provenance user; xóa metadata destination
cũ, parser_status và missing_fields cache rồi validate lại. Không copy artifact
references, pending questions, answers hoặc final resolve. Persist TripRequest
thành artifact mới thuộc workflow mới trong cùng transaction.

Sau completed, thay đổi yêu cầu có thể resume cùng workflow theo invalidation;
nếu bắt đầu lựa chọn destination mới thì tạo episode mới, giữ lịch sử episode cũ.
Không reset counter trên chính episode cũ.

Snapshot cũ đọc được nhờ defaults. Thiếu question identity/episode hoặc thiếu
option candidate ID/rank/reason chỉ được đọc lịch sử, không nhận selection.
Dữ liệu legacy không tự cấp delegation hoặc quyền nhận selection. Issuance mới
phải dùng budget đã biết, không reset budget legacy để tiếp tục hỏi.

## Nhóm câu hỏi và câu trả lời

`StateMachine.issue_question` kiểm tra các field thực sự cần hỏi rồi gọi
`clarification_questions.prepare_question`. Một PendingQuestion có một identity,
một kind, tối đa ba `items` liên tiếp và một bản văn đã đánh số 1., 2., 3.
Mỗi item lưu `no`, `fields` và `text`. Field chỉ thuộc một item. Câu hỏi
thu thập mới được gộp theo nhóm. Số người lớn và số trẻ em nằm
trong một mục người đi cùng. Số tiền và phạm vi ngân sách nằm trong một mục
ngân sách; binding của số tiền cũng cho phép đơn vị tiền tệ. Giới hạn ba mục
tính theo nhóm. Khi trả lời một phần, câu tiếp theo chỉ hỏi các trường còn thiếu.
Chat lập lịch gộp các mục còn thiếu về ngày, người đi cùng, phương tiện, ngân sách,
nhịp độ và sở thích trước khi chọn tối đa ba mục. Không hỏi nhịp độ chung khi
mọi ngày đã có nhịp độ riêng. Còn hai mục thì hỏi cả hai trong
cùng lượt; còn bốn mục thì hỏi ba mục trước và mục còn lại ở lượt tiếp theo.
Các câu hỏi đã phát trước thay đổi giữ nguyên số mục, nội dung và ID khi tải lại.
Khi chưa có lựa chọn lưu trú, số đêm mặc định bằng số ngày trừ một, tối thiểu
không đêm (3 ngày thành 2 đêm). Agent C, kiểm tra giá và tương tác dùng cùng
quy tắc này. Không hỏi lại số đêm chỉ vì thiếu ứng viên khách sạn. Lựa chọn
không cần lưu trú, số đêm cụ thể và câu trả lời tương tác còn hiệu lực được
ưu tiên trước mặc định. Không ghi mặc định thành dữ kiện do người dùng cung cấp.
Các mục cùng đợt dùng chung một lượt hỏi của counter tương ứng. Lựa chọn destination
dùng một câu với phương án A, B, C… và ID trong snapshot. Đề xuất thay hard
constraint là một câu riêng, lưu `current_values` và `proposed_values` trong
`constraint_proposal`. Phản hồi phải xác nhận hoặc từ chối đúng proposal.

`TurnContext` kiểm tra workflow, episode, question và transitions trước lượt model.
`plan_trip` nhận changes và bindings. `clarification_answers.validate_bindings`
đối chiếu số câu, path và trích đoạn với nội dung người dùng. Người dùng có thể
trả lời tự nhiên, trả lời từng phần hoặc đảo thứ tự. Một số đơn lẻ mơ hồ trong
nhóm nhiều câu sẽ giữ câu hỏi cũ. Khi nhận câu trả lời, `accept_answer` tạo một
AnswerHistory với resolved_fields và declared_unknown_fields. Mục bỏ qua vẫn
UNASKED. Graph tính lại nhu cầu, chỉ phát ID mới khi cần hỏi tiếp.

`response_router.route_response` gọi `render_question` trực tiếp khi cần bổ sung.
Không gọi Composer ở nhánh này. Câu hỏi cũ chưa có items giữ nguyên payload.
Hai màn hình chat dùng `frontend/src/features/chat/services/useChatTurn.ts`
để gửi lại các tham chiếu sau khi tải trang.

Xem [Architecture](../architecture/Architecture.md) cho luồng và điểm vào code,
[Database](../architecture/Database.md) cho lưu trữ,
[Chat](../api/CHAT.md) cho API và [testing](../testing.md) cho cách kiểm tra.


### Phương tiện nội vùng

Orchestrator yêu cầu chọn một trong năm nhóm phương tiện nội vùng trước khi lập lịch. Giá trị mặc định về phương tiện trong cấu hình cũ vẫn đọc được khi khởi tạo để tương thích, nhưng không đi vào bảng giá trị mặc định của chuyến. Sau khi đổi phương tiện, cơ chế revision hiện có dựng lại các artifact phụ thuộc.
