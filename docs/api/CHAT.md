# Chat → Conversation → TripRequest → Trip

## Lifecycle

Chat home uses `conversation_id` in the URL. A planning turn creates and associates a
Trip, WorkflowRequest and canonical destination episode in the same transaction as
its messages and turn receipt. Advice and ordinary conversation preserve the current
planning state. Reloading the URL restores the latest 100 messages and the active
workflow can be restored from its relational state plus GraphRun snapshot.

Every transport calls the same `run_turn` path. The parser only extracts and merges
fields; Graph owns routing, question issuance, answer history and workflow lifecycle.
A referenced answer is checked against workflow, episode and open question identity
before parser execution. Closed, superseded, cross-episode and terminal answers return
409 and cannot become a new explicit input. Existing conversation rows are locked to
serialize turns. The parser sees the last 12 messages, previous_request, active question
snapshot, workflow context and the current date in Asia/Ho_Chi_Minh.

Chat form values belong to the conversation. POST /conversations accepts
`trip_details` on creation. POST /conversations/{id}/trip-details merges
destination, when, budget and travelers under the conversation lock.
GET /conversations/{id} restores these fields for the owner or guest session.
The next turn includes the form as parser context, separate from saved messages.
Saving the form leaves shared trip metadata and the current graph revision intact.

## API contract

Use `Authorization: Bearer <Supabase access token>` or a guest ID issued by POST
`/api/v1/chat/anonymous-sessions` in `X-Anonymous-Session-ID`. Guest sessions
cannot own trips or link to them. Unknown/foreign IDs return 404.

- POST `/api/v1/chat/conversations` creates an empty conversation (201) with optional title and trip_id.
- GET `/api/v1/chat/conversations` lists conversations and accepts trip_id, limit and offset.
- PATCH or DELETE `/api/v1/chat/conversations/{id}` changes the title or deletes a chat.
- POST `/api/v1/chat/messages`: `{ "input_id": "<uuid>", "content": "Đi Đà Lạt",
  "conversation_id": null, "workflow_id": null, "episode_id": null,
  "question_id": null, "expected_revision": null, "expected_transitions": null }`.
  Omitting conversation_id creates one atomically with the first message (201).
  Response: `{ message_id, conversation_id, role, content, created_at, assistant,
  trip_id, parser_status, missing_fields, error_code, input_id, revision, workflow_id,
  episode_id, workflow_status, questions, clarification_round, destination_round,
  remaining_destination_rounds, selection_policy, transitions }`. The full issued
  question/options snapshot and selection authority are returned for the UI. A response
  can have `remaining_destination_rounds=0` while a question remains open.
  The information cap does not revoke the user's ability to choose, refine or delegate.
  `input_id` is an idempotency identity: an identical committed retry returns the stored
  response, while reuse with different content returns 409.
  Only user messages can be submitted. Text is trimmed, nonblank, max 10,000 characters.
- GET `/api/v1/chat/conversations/{id}/messages?limit=100`: latest 1–100 messages,
  returned chronologically. Replaces the former trip-based history route.
- GET `/api/v1/chat/conversations/{id}`: `{ conversation_id, trip_id, request_id,
  active_episode_id, revision, trip_request }`.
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

Required values: destination.selection_mode; city for explicit destinations;
start_date/end_date; adults/children with at least one traveler; interests, pace,
transport_modes; budget amount/scope. Empty preference lists may represent no
preference; an explicit zero budget is allowed. Other constraints use TripRequest.
Preparation saves the accepted input. Continue with the next chat turn or the
[structured workflow endpoints](WORKSPACE.md).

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
The trace is `ai/logs/conversations/<conversation_id>/runs/<run_id>/events.jsonl`
(configured by `AI_TRACE_ROOT`). No aggregate `execution.jsonl` is written.
A `run_id` is generated for every HTTP chat turn and every direct `run_turn`; its
`workflow_id`, `trip_id`, and HTTP `request_id` remain separate correlation fields.
The HTTP response includes `X-Trace-Run-ID`. Read every run folder beneath a
conversation to reconstruct its history. Standalone runs use the `standalone`
conversation folder.

Events include chat extraction metadata, graph start/end states, node state
transitions/outputs, routes, agent decisions, LLM request/response metadata and
output validation, persistence operations, and transaction outcomes. Raw prompts,
message bodies, free-text constraints, credentials, and contact-like values are
redacted with length/fingerprint metadata. Parser events occur before the request
transaction commits; transaction events record committed or rolled-back outcomes.
Each run keeps its complete JSONL file until `DIAGNOSTIC_RETENTION_DAYS` (default
30) expires; old run folders are pruned at startup and at most once daily while
writing. Each event is bounded to 1 MiB, and oversize events record an explicit
truncation marker. Legacy `AI_LOG_FILE`, `LOG_MAX_BYTES`, and `LOG_BACKUP_COUNT`
settings are accepted; only `AI_LOG_FILE` affects the trace directory location.
Tokens and API keys are never logged.
Streaming is not implemented. Clients must retain `input_id` across an ambiguous timeout;
the receipt prevents a duplicate committed turn, workflow or episode.

## Real parser configuration and semantics

Set backend/.env LLM_PROVIDER=openai, OPENAI_MODEL and OPENAI_API_KEY (or
LLM_MODEL/LLM_API_KEY); OPENAI_BASE_URL optionally selects a compatible provider.
Chat does not depend on AGENT_RUNTIME_ENABLED. Mock mode without scripted responses
returns a safe error reply, not a fabricated request. Conversation association, revision and the durable `conversation_turns`
receipt table support restart and committed-turn retries.

The LLM returns a Vietnamese summary, field changes and grouped follow-up questions.
The server merges changed fields only, validates TripRequest and filters questions
against actual missing information. At most three question groups appear per turn.
Invalid JSON, inconsistent dates and invalid schema values keep the previous draft
and produce an error reply; provider exception text is never exposed.

meta.field_decisions uses UNASKED/SPECIFIED/DECLINED for TripRequest collection
fields. Legacy UNKNOWN/FLEXIBLE/AI_DECIDE/NO_PREFERENCE/DEFERRED decisions are
normalized for collection; destination keeps its separate intent/authority rules.
DECLINED closes a collection question without inventing a value. Defaults apply
only through the configured policy; no destination delegation is inferred from a
declined preference. Adults/children must total at least one for planning.
See [CLARIFICATION_POLICY.md](../ai/CLARIFICATION_POLICY.md) for the full rules.

clarifying = incomplete collection; ready = collection completed, including explicit
delegation; error = this turn failed and the previous validated values survived.
ready can advance the associated workflow and may still contain delegated nulls that
the destination policy resolves. Failed workflows are terminal: a new explicit
destination creates a new workflow and episode at destination_round=0 while preserving
the failed workflow history and the approved non-destination TripRequest baseline.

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
Scripted tests cover parser/state contracts and errors,
not a live model's Vietnamese interpretation accuracy.
