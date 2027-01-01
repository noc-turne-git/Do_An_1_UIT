# Chat → Conversation → TripRequest → Trip

## Lifecycle

Chat home uses `conversation_id` in the URL. A planning turn creates and associates a
Trip, WorkflowRequest and canonical destination episode in the same transaction as
its messages and turn receipt. Advice and ordinary conversation preserve the current
planning state. Reloading the URL restores the latest 100 messages and the active
workflow can be restored from its relational state plus GraphRun snapshot.

The `send_message` handler loads the active workflow and checks references before orchestration.
The conversation row lock, revision and workflow transition count serialize writes.
A stale workflow, episode or question reference returns 409 before a model call.
The model sees up to 12 messages, the form, prior TripRequest, current date in the
trip timezone (default Asia/Ho_Chi_Minh), workflow status and the issued items.
The server binds identities and performs validation. Chat and structured input
share the same planning graph through `PlanTripService`.

Chat form values belong to the conversation. POST /conversations accepts
`trip_details` on creation. POST /conversations/{id}/trip-details merges
destination, when, budget and travelers under the conversation lock.
GET /conversations/{id} restores these fields for the owner or guest session.
The next turn includes the form as orchestrator context, separate from saved messages.
Saving the form leaves shared trip metadata and the current graph revision intact.

## API contract

Use `Authorization: Bearer <Supabase access token>` or a guest ID issued by POST
`/api/v1/chat/anonymous-sessions` in `X-Anonymous-Session-ID`. Guest sessions
cannot own trips or link to them. Unknown/foreign IDs return 404.

- POST `/api/v1/chat/conversations` creates an empty conversation (201) with optional title and trip_id.
- GET `/api/v1/chat/conversations` lists conversations and accepts trip_id, limit and offset.
- PATCH or DELETE `/api/v1/chat/conversations/{id}` changes the title (1–250 characters) or deletes a chat.
  DELETE returns 204 on success and 409 while a turn is in progress. Saved trips are retained.
- POST `/api/v1/chat/messages`: `{ "input_id": "<uuid>", "content": "Đi Đà Lạt",
  "conversation_id": null, "workflow_id": null, "episode_id": null,
  "question_id": null, "expected_revision": null, "expected_input_revision": null, "expected_transitions": null }`.
  Omitting conversation_id creates one atomically with the first message (201).
  Response: `{ message_id, conversation_id, role, content, created_at, assistant,
  trip_id, trip_summary, trip_request, parser_status, missing_fields, error_code, tool_status, handoff_id,
  input_id, revision, input_revision, workflow_id,
  episode_id, workflow_status, questions, clarification_round, destination_round,
  remaining_destination_rounds, selection_policy, transitions }`. The full issued
  question/options snapshot and selection authority are returned for the UI. A response
  can have `remaining_destination_rounds=0` while a question remains open.
  For newly accepted itineraries and successful `read_result` turns, the reply carries `assistant.itinerary_display`.
  Older saved receipts can still contain a separate `trip_summary` message.
  The information cap does not revoke the user's ability to choose, refine or delegate.
  `input_id` is an idempotency identity: an identical committed retry returns the stored
  response, while reuse with different content returns 409.
  Only user messages can be submitted. Text is trimmed, nonblank, max 10,000 characters.
- GET `/api/v1/chat/progress` uses the same chat credentials and
  `X-Chat-Progress-ID` as the active send. It returns the current `stage`
  and, when available, the validated `trip_request` being used for planning.
  The turn response remains authoritative for saved history.
- GET `/api/v1/chat/conversations/{id}/messages?limit=100`: latest 1–100 messages,
  returned chronologically. Assistant messages with a saved turn receipt include its
  `trip_snapshot`. The first snapshot on the page may also include the preceding
  `previous_trip_snapshot` so the client can detect changes across page boundaries.
  A reply that delivers a new accepted itinerary includes its `itinerary_id` and
  its `itinerary_display` when stored in the receipt. The checkpoint can supply the
  display for its own itinerary when an older receipt only carries the ID.
- GET `/api/v1/chat/conversations/{id}/checkpoint` and POST
  `/api/v1/chat/conversations/{id}/save-trip` include the saved `trip_request` (or null)
  alongside the workflow state. Chat uses it to display the current trip fields.
- GET `/api/v1/chat/conversations/{id}`: `{ conversation_id, trip_id, request_id,
  active_episode_id, revision, trip_request, trip_details, turn_context }`.
  Copy `turn_context` fields into the next POST and generate a fresh `input_id`.
  For interactive planning, send the returned `input_revision` as `expected_input_revision`
  on free-text turns. Typed answers carry it as `planning_answer.expected_input_revision`.
  A timeout retry must repeat the entire original payload. Reload on a 409.
- GET `/api/v1/chat/conversations/{id}/workflows`: returns current and historical
  workflow identities, active episode identities and statuses for this chat.
- POST `/api/v1/chat/conversations/{id}/prepare-trip`:
  `{ "trip_request": <complete TripRequest object> }`.
  This is a structured handoff/testing endpoint, not an LLM call. Pydantic checks
  types, dates, budget consistency and the existing TripRequest contract. The service
  independently checks required values even when missing_fields is forged or fields
  are declared user-provided. Incomplete data returns 400; malformed data returns 422.
  Success returns Conversation metadata (200), creates Trip + WorkflowRequest +
  trip_request artifact, and links them in one transaction. Identical retries reuse
  the same Trip; a different payload on a linked Conversation is rejected (400).
  Locking the Conversation serializes concurrent preparation attempts.

For prepare-trip, `backend/app/services/conversations.py:require_ready`
revalidates TripRequest and checks that missing_fields is empty, both dates
are set and the adult and child counts are known and total at least one.
The chat graph can ask for input before reaching this point.
Preparation saves the accepted input. Continue with the next chat turn or the
[structured workflow endpoints](WORKSPACE.md).

## Checkpoint và lập lịch tương tác

- GET `/api/v1/chat/conversations/{id}/checkpoint` returns the current `revision`,
  `workflow_id`, `episode_id`, `transitions` and actionable `questions`. The versioned
  planning workflow also returns `input_revision`, `phase` and the current `readiness`
  after a handoff has been built. It also exposes the current `planning_outcome`
  and `itinerary` for reloading the active plan.

### Planning interaction

Account-owned workflows created with `PLANNING_INTERACTIONS_ENABLED=true` persist their
policy version and separate input revision. For subsequent turns, send
`expected_revision` with the conversation revision and `expected_input_revision` with
the current workflow input revision. The current checkpoint exposes both values.
`MAX_PLANNING_QUESTIONS` sets the per-workflow question cap from zero to three.
`PLANNING_SEARCH_LIMITS` accepts the JSON object defined by `SearchLimits`. The
workflow snapshot retains the configured limits for later turns.

Each `planning_interaction` question has a typed `interaction` object. Submit the
action and option ID from the issued question together with its identity and revision.
For an exact budget conflict, the following example retains the current budget.

```json
{
  "input_id": "720cc442-aeb8-472d-baf8-4bba8b681106",
  "conversation_id": "4e3a6673-2d83-4c92-a13d-0afc87ee77ad",
  "workflow_id": "3cf7436a-b5da-4df2-9d70-ec3de7070af5",
  "episode_id": "ad6f375e-7ea9-441e-86f3-2c24040e58c7",
  "question_id": "15120c67-a551-4273-a21b-18d31a205843",
  "expected_revision": 9,
  "expected_input_revision": 3,
  "content": "Giữ nguyên",
  "planning_answer": {
    "question_id": "15120c67-a551-4273-a21b-18d31a205843",
    "expected_input_revision": 3,
    "option_id": "decline",
    "action": { "kind": "decline" }
  }
}
```

The server validates options and structured facts against the issued snapshot before
updating the workflow. Use a regular message with both revisions for an edit beyond
the question. If the response is lost, retry the identical body with the same
`input_id`. A conflicting retry returns 409.

Free-text replies to a `planning_interaction` also use the chat orchestrator. Its
`plan_trip.planning_response` selects an issued `option_id` or supplies an
`action_json` with explicit facts from the question's action templates. The server
binds question/revision identities and validates the same typed action used by the
UI before execution. It does not parse the user's words or repair model values.
Invalid actions get at most one correction by the originating agent; rejection
retains the saved workflow. A source-tariff route without any published tariffs
remains a catalog gap, rather than asking the user for a nonexistent rate index.

GET `/api/v1/requests/{request_id}/planning-handoff` returns the current typed
`PlanningHandoff` for the authenticated owner. A 409 means the current workflow has
no handoff checkpoint. The handoff remains available after planning for inspection.
The schema is available in [planning_handoff.json](../../shared/schemas/planning_handoff.json).

Chat continues from `READY` and `READY_WITH_WARNINGS`. A `completed` outcome carries
the accepted `Itinerary`. Other final outcomes are `blocked` (handoff or routing data
cannot support planning), `infeasible`, `timeout` (solver returned without a feasible
solution or proof of infeasibility), `validation_failed`, and `error`. These outcomes
leave the workflow in `awaiting_relaxation` so the user can edit it. A fresh planning
turn can retry a timeout. A committed replay with the same `input_id` returns the
original response. The current checkpoint reflects any subsequent edit.

Use `GET /api/v1/requests/{request_id}/result` to read the accepted current result.
For the trip, `POST /api/v1/chat/conversations/{id}/save-trip` takes the accepted
`itinerary_id` and `expected_revision`. The ID must be the itinerary the checkpoint
displays: the current result, or `latest_itinerary` when the latest turn failed or
produced none. Any other version returns 409. The saved itinerary remains available at
`GET /api/v1/trips/{trip_id}/itinerary` across edits and chat deletion until the
owner saves an updated result. The interactive workflow must resume via chat.
An attempt to resume it through the structured `/run` or `/solve` endpoint returns 409.

See [collection and tool status](CHAT.md#tool-contract) for the destination,
date, traveler and budget rules.

### Thẻ xác nhận Saved Places

Khi rollout tính năng đã bật, lượt đề nghị thêm, sửa ghi chú hoặc gỡ có `assistant.favorite_card`. Thẻ mang ID do server cấp, thao tác, địa điểm, hai giá trị ghi chú, revision, hạn và trạng thái. Nút trên thẻ gửi POST `/api/v1/chat/messages` bằng `conversation_id`, `content`, `input_id`, `expected_revision` và `favorite_answer` gồm `confirmation_id` và `decision` (`confirm` hoặc `cancel`). Payload này dùng chung retry receipt với chat. Các binding lập lịch thuộc lượt riêng.

Favorite mutation commit cùng assistant và receipt. `saved_places_changed` chỉ bật nếu có thay đổi thực tế. GET messages chiếu trạng thái thẻ đã lưu hoặc xác định thẻ đang pending đã hết hạn hay xung đột revision. List Saved Places trả trực tiếp trong reply. [Hợp đồng và ngân sách truy xuất](../ai/LONG_TERM_MEMORY.md).

## Dữ liệu và kiểm thử

Conversation có thể chưa gắn trip; nhiều conversation có thể cùng gắn một trip.
Tin nhắn mới ghi conversation_id. Preparation tái sử dụng trip đã liên kết và
từ chối thay workflow bằng payload khác. Bảng, ownership và snapshot xem
[Database.md](../architecture/Database.md).

Cấu hình và khởi động theo [README](../../README.md). Cách test, kiểm tra history,
idempotency và quyền tài khoản nằm ở [testing.md](../testing.md).

## Logs and limitations

Console retains HTTP request IDs/status/duration and database status logs.
Committed messages log identifiers, role and character counts, without bodies.
Traces use paths like `ai/logs/conversations/conversation001/runs/run001/events.jsonl`
(configured by `AI_TRACE_ROOT`). Turn numbering starts at `run001` for each
conversation. The [trace viewer](../../ai/TRACE.md) accepts both folder names
and original IDs. No aggregate `execution.jsonl` is written.
A `run_id` is generated for every HTTP chat turn and every direct `run_turn`; its
`workflow_id`, `trip_id`, and HTTP `request_id` remain separate correlation fields.
The HTTP response includes `X-Trace-Run-ID`. For offline diagnostics, set
`runtime_trace(enabled=True)` and supply a distinct conversation ID while running
the scripted adapter, as in `backend/scripts/verify_agent_c.py:run`. The logger
buffers events without a conversation ID until a conversation or HTTP completion
is available. Test processes suppress trace writes.

Each completed HTTP turn also writes `metrics.json` and appends token and timing
tables to `summary.md`. See [trace guide](../../ai/TRACE.md) for commands, usage
coverage and interpretation of overlapping durations.

Events include chat orchestration metadata, graph start/end states, node state
transitions/outputs, routes, agent decisions, LLM request/response metadata and
output validation, persistence operations, and transaction outcomes. Diagnostic
traces include raw payloads and may contain message text and personal data. Handle
them as sensitive. The console summary and the diagnostic trace have separate scopes.
Streaming is not implemented. Clients must retain `input_id` across an ambiguous timeout;
the receipt prevents a duplicate committed turn, workflow or episode.

## Tool contract

Configure `LLM_PROVIDER=openai`, `OPENAI_MODEL` and `OPENAI_API_KEY` (or
`LLM_MODEL` and `LLM_API_KEY`). The HTTP graph also requires PostgreSQL and
the place catalog. `OPENAI_BASE_URL` optionally selects a compatible provider.
The chat orchestrator always uses AgentHarness. Default timeouts are 330 seconds
for the orchestrator including tools, 300 for plan_trip, and 30 for the composer.
For local experiments, `DISABLE_EXECUTION_TIMEOUTS=true` disables these execution
deadlines and LLM/embedding client HTTP timeouts. Manual cancellation still works.
The solver keeps its own configured search limit.
Set it back to false to restore the configured deadlines. External providers and
proxies may still impose their own time limits.
Set `VITE_DISABLE_EXECUTION_TIMEOUTS=true` in the root `.env.local` to also
disable the browser chat-message request deadline. Progress polling retains its
short request timeout and does not cancel the chat turn.
Configure `ORCHESTRATOR_TIMEOUT_SECONDS`, `PLAN_TRIP_TIMEOUT_SECONDS` and
`COMPOSER_TIMEOUT_SECONDS` respectively.

The model can return an `execute_tools` decision with `tool_plan.calls`, `tool_plan.after_tools`
and a complete `response_instruction`. The calls carry IDs, names and typed arguments from
the currently registered read tools. One decision may contain up to three independent calls,
with each tool name appearing once. The harness validates the whole batch before executing
it concurrently, retains the requested result order and counts each call against the same
three-tool turn budget. Planning, Saved Places and profile operations remain isolated.
`after_tools=compose` routes results directly without another Orchestrator call; `continue`
returns all results to the model before it chooses a dependent call or conditional branch.
The router preserves existing cards and lookup context, composes only validated facts, and
keeps a successful independent result visible when another lookup returns `NOT_FOUND`.
Native single-tool calls remain supported. Before a catalog-backed chat starts planning,
`recommend_destination` accepts up to three ranked area IDs and their reasons.
Optional `event_window_start` and `event_window_end` must be provided together in
ascending order. They describe an explicit event discovery period, without writing
trip dates. Otherwise event discovery uses the trip dates or a clearly labeled
30-day reference window when timing is unknown.

New destination-choice offers include `assistant.destination_showcase`. It holds
the issued question/episode IDs, event window, Agent A's structured prose,
comparison, selected catalog places/photos, and the cited event sources. Agent A
uses one call for all cities, with at most one repair for schema/ID/field errors.
Images stay outside model input. Tavily failures produce a notice and an empty
event source set; they never authorize invented events. Agent A failure retains
the saved request and open question. The same payload is persisted in the turn
receipt and restored by the message-history endpoint without external calls.
Follow-up place lookups can reference the selected place IDs. Only cards whose
question_id and episode_id match the current destination question can select a
city. Legacy responses without the field retain their existing rendering.
An offer may have an episode and open question while `workflow_id` is null.
To select an option directly, send `destination_option_id`, its city as `content`,
and the current `expected_revision`, `episode_id` and `question_id` with a new input ID.
Text replies and combined selection and planning requests use the regular chat path.
`search_places` is a read-only tool for finding venues without planning. It accepts `area`, `categories`,
`name_query`, `near` with `radius_km` (3 km in a straight line by default), price bounds, `min_rating`, opening time,
`use_preferences`, `sort_by` and `limit` (5 by default, at most 10). These are hard conditions: a price range must lie
completely within the requested bounds, and places without the required data are excluded.
`semantic_query` with `keywords` ranks the remaining places. Places without a comparable embedding or a matching
keyword are left out. If the embedding request fails or takes over 6 seconds, keywords rank the places and the reply
says so. Only permanently closed places are always excluded. `continue_previous` reuses the latest search of the
conversation: `more` skips every place already shown, `refine` changes conditions, and `drop_criteria` removes them.
`tool_status` is `COMPLETED`, `NO_RESULTS`, `NEEDS_INPUT`, `NEEDS_CHOICE` or an error code. TripRequest and the
workflow never change. Without a catalog connection the tool is not offered to the model.

Finished searches include `assistant.search_results`: `introduction`, catalog-backed `items` with photos,
price/category labels and distance, `conclusion`, and the exact plain-text fallback in `text`. The same payload
is stored in the receipt and restored in message history. Cards open the existing place details panel by catalog ID.
The reply suggests relaxing applied conditions only when fewer results than an explicitly requested count are
found, or no results are found. Default page size is not a requested count. Numeric suggestions are offers;
the criteria stay unchanged until the user agrees, and the follow-up search retains the other conditions.

`estimate_place_cost` is a read-only tool for standalone cost questions. It accepts up to five venues
(`places`, each with optional `nights` or `meals`) or general food cost (`area_meals`), plus optional
`party_size`, `adults`, `children`, `children_ages`, `room_count` and `visit_date`. Omitted facts fall back to
the latest estimate in the conversation, then to TripRequest. Editing the trip expires the older counts.

- `tool_status` is `COMPLETED`, `PARTIAL`, `NEEDS_INPUT`, `NEEDS_CHOICE` or an error code. `PARTIAL` shows only
  the known subtotal. An unknown price is never counted as zero.
- Children follow the planner's rules. Without a stored child fare they pay the adult fare, and the reply says so.
  When the fare depends on an unknown age, tickets cover the adults only and the reply asks for ages. Children
  under five need no food portion. A bare group size uses the adult price for all.
- Area food cost uses the median of per-person meal prices from at least three venues and states the sample
  count. Drinks, snacks and whole-table prices are excluded.
- When a place is not in the catalog and Tavily is configured, the tool searches the web in the same turn. Composer words
  the prices and the group total from the excerpts, and must link a source. `tool_status` stays `PARTIAL`.
- When a catalog place has no usable price, the reply offers a web search. Accepting it uses
  `get_travel_information` in the next turn. Web prices are unverified and never enter the catalog total.
- The conversation keeps the web sources in `CostContext.web_prices`, so the same place is not searched twice. A repeated
  price question calls the tool again, which reuses those sources.

`analyze_itinerary` is a read-only tool for questions about the itinerary the chat already completed. It accepts one to
three `focuses` (`overview`, `budget`, `route`, `density`, `suitability`, `explanation`, `improvement`), `answer_focus`,
and an optional `day` and place (`reference_id` or `place_name`). It is offered once the conversation has a workflow.

- `tool_status` is `COMPLETED`, `NEEDS_INPUT`, `NO_ITINERARY` or an error code. TripRequest and the workflow never change.
- Code computes every figure from the saved snapshot. Composer receives `facts`, `findings`, `suggestions` and
  `limitations`, with `llm_timeout_seconds` as its limit. The solver and the validator do not run again.
- During an open edit it reads the itinerary accepted before the edit. While a new plan is unfinished it reads the latest
  completed itinerary from the turn receipts. Missing artifacts drop only the facts they carry.
- A total that differs from its activities adds a `COST_MISMATCH` finding and removes percentages and day rankings.
- Days are ranked without lodging, because the whole stay is charged on the check-in day.
- The solver stores no reason for choosing or dropping a place, so the reply lists recorded evidence only.

A final decision has `kind` (conversation, information, compose_results or destination_next_step) and
`response_instruction` plus `reply` for conversation/information. General knowledge and
context questions return that reply directly. Current forecasts and upcoming events use
`get_travel_information` (Open-Meteo weather / Tavily basic web_search); completed sourced
facts and the same Orchestrator decision's response_instruction go to Composer.
Composer receives only purpose, response_instruction, status, facts, warnings, plus the notes of `analyze_itinerary`.
A result claim without verified tool data is rejected. See
[travel information](../ai/TRAVEL_INFORMATION.md) for provider configuration and limits.

The following example shows internal `PlanTripArgs` for “3. 0, 1. 14/11/2027”.
The issued fields in order are start date, adults and children. The HTTP client
sends the original text and turn references. The orchestrator constructs this call.

```json
{
  "action": "itinerary_planning",
  "changes": [
    {"path": "travelers.children", "decision": "SPECIFIED", "value_json": "0"},
    {"path": "trip.start_date", "decision": "SPECIFIED", "value_json": "\"2027-11-14\""}
  ],
  "bindings": [
    {"item_no": 3, "paths": ["travelers.children"], "evidence": "0"},
    {"item_no": 1, "paths": ["trip.start_date"], "evidence": "14/11/2027"}
  ],
  "destination_action": "none",
  "selected_option_id": null,
  "proposal_response": null
}
```

Other actions are `itinerary_modification`, `destination_recommendation`,
`destination_selection`, `selection_delegation` and `read_result`. Reading
requires an empty patch. See `ai/schemas/trip_tools.py`.

| tool_status | Chat behavior |
| --- | --- |
| NEEDS_INPUT | Display the saved question, numbered items and optional lettered choices. No composer. |
| HANDOFF_READY | Structured workflows accept RouteData via the [solve endpoint](WORKSPACE.md). Continue interactive workflows through [chat](CHAT.md#planning-interaction). Only authenticated responses expose handoff_id. |
| BLOCKED, CHECKPOINT, AWAITING_RELAXATION, FAILED | Deterministic notice. An unresolved input or failed plan cannot be presented as a schedule. |
| DESTINATION_RESOLVED | Confirm the destination and ask what to do next. |
| COMPLETED | The composer receives verified facts from a feasible itinerary accepted by the validator. |
| null | No tool result. Conversation returns the validated FinishDecision.reply directly. Information uses the composer. |

`questions[0].items` holds up to three objects with `no`, `fields` and `text`.
One persisted question consumes one round. An accepted partial response produces
one AnswerHistory and a new question identity for any further collection.
Omitted fields retain their decisions. Invalid or ambiguous bindings leave the
issued snapshot open. A legacy question may omit items.

meta.field_decisions uses UNASKED/SPECIFIED/DECLINED for TripRequest collection
fields. Legacy UNKNOWN/FLEXIBLE/AI_DECIDE/NO_PREFERENCE/DEFERRED decisions are
normalized for collection; destination keeps its separate intent/authority rules.
DECLINED closes a collection question without inventing a value. Defaults apply
only through the configured policy; no destination delegation is inferred from a
declined preference. Adults/children must total at least one for planning.
See [CLARIFICATION_POLICY.md](../ai/CLARIFICATION_POLICY.md) for the full rules.

The compatibility field `parser_status` describes collection readiness.
Use `error_code` for turn failures, `tool_status` for the current action and
`workflow_status` for planning. A new explicit destination after failure creates
a new workflow and episode with the retained non-destination baseline.

Inspect a run from repository root, using `X-Trace-Run-ID` from the response:

```powershell
python -B -m ai.trace_view --run-id <run_id> --mode summary
```

Narrow with `--step` or `--agent`, then use `--mode verbose` when needed.
Keep event sequence numbers and payload paths for follow-up. Inspect the referenced
raw payloads when the summary does not explain the behavior.

Live smoke test: sign in, send a request, answer questions, then try uncertainty,
flexibility, AI delegation and deferral for a preference. Revise the dates. Inspect
the same conversation's trip_request, workflow/episode associations and log per turn.
Scripted tests exercise tool calls, state contracts and errors. Evaluate Vietnamese
interpretation quality separately with a live model.
