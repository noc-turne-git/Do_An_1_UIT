# Chat → Conversation → TripRequest → Trip

## Lifecycle

Chat home uses `conversation_id` in the URL. A planning turn creates and associates a
Trip, WorkflowRequest and canonical destination episode in the same transaction as
its messages and turn receipt. Advice and ordinary conversation preserve the current
planning state. Reloading the URL restores the latest 100 messages and the active
workflow can be restored from its relational state plus GraphRun snapshot.

Use the [chat contract](CHAT.md#api-contract) for account and guest access, message
payloads, trip preparation and idempotent retries. The LLM Orchestrator chooses
tools for free text. A typed planning answer resumes the graph directly.
The server checks workflow, episode, question and revision references before
running either path. A competing message or deletion returns 409.

## API contract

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
`itinerary_id` and `expected_revision`. The saved itinerary remains available at
`GET /api/v1/trips/{trip_id}/itinerary` across edits and chat deletion until the
owner saves an updated result. The interactive workflow must resume via chat.
An attempt to resume it through the structured `/run` or `/solve` endpoint returns 409.

See [collection and tool status](CHAT.md#tool-contract) for the destination,
date, traveler and budget rules.

## Database upgrade

Use the [canonical Alembic branch](../../README.md#migration-database) to provision or upgrade the database.

The migration preserves all trips and messages, creates a Conversation per existing
Trip, and backfills messages.conversation_id. Legacy messages.trip_id remains
nullable for compatibility; all new chat writes use conversation_id. Conversation
ownership has RLS; authenticated clients can read their conversations/messages,
while writes go through the backend. service_role retains CRUD grants. No existing
message content or trip is deleted. Old Conversations already linked to legacy
Trips are kept as-is; prepare-trip rejects relinking them.

## Run and verify

Configure backend DATABASE_URL, SUPABASE_URL, SUPABASE_PUBLISHABLE_KEY and frontend
Supabase settings. Run backend on port 8000 and `npm run dev` at the root. Vite proxies
/api to backend. For separate production origins set VITE_API_BASE_URL and backend CORS.

1. Sign in and send several messages on Chats home. Observe conversation_id in URL.
2. Check conversations/messages in DB: same conversation, no new Trip.
3. Reload the URL: history must be restored; another account must receive 404.
4. Submit an incomplete TripRequest to prepare-trip: no Trip should be inserted.
5. Submit a complete, actually validated TripRequest: inspect returned trip_id and
   request_id, and the trip_request artifact. Repeating the same submission must not
   create another Trip. Test data shape is available in shared/samples/trip_request.json.

The [test guide](../testing.md) lists the commands and separate database URLs for
offline tests, canonical migrations and interactive workflows.

## Logs and limitations

See [trace handling](CHAT.md#logs-and-limitations) and the [trace viewer](../../ai/TRACE.md).
Raw payloads may contain sensitive information. Use the response's `X-Trace-Run-ID`
to inspect a specific turn.

See [tool configuration and status](CHAT.md#tool-contract) for the model provider,
validation rules, retry handling and collection state.
