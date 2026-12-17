Runtime chat traces are enabled automatically at the FastAPI ASGI boundary for
`POST /api/v1/chat/messages`. Importing modules and offline calls cannot write
traces. Set `TRAVELIO_TRACE_MODE=off` to disable, or `testing` in a test server's
environment (including tests that launch a separate server process).

Traces use numbered folders such as
`ai/logs/conversations/conversation001/runs/run001/`. Each conversation starts
at `run001`. Events retain the original `conversation_id` and `run_id`.
Each turn folder contains:

- `summary.md` is the first file to open. It includes the ordered timeline, routing decisions,
  final status, token totals per agent, individual LLM durations and component durations.
- `metrics.json` contains machine-readable totals, per-agent accounting, every LLM attempt,
  tools and nested spans. It is written atomically at run completion and finalized at HTTP completion.
- `events.jsonl`: structured events with trace/span ancestry and separate HTTP
  request, workflow, trip and turn IDs.
- `payloads/<sha256>.json`: redacted content stored once per run; `$payload`
  references can contain further references.

Read without starting the application:

```powershell
python -m ai.trace_view --run-id <run-id>
python -m ai.trace_view --conversation-id conversation001 --run-id run001
python -m ai.trace_view --conversation-id <conversation-id> --mode detailed
python -m ai.trace_view --run-id <run-id> --mode verbose --agent llm_orchestrator
python -m ai.trace_view --run-id <run-id> --step destination_agent
python -m ai.trace_view --conversation-id conversation001 --run-id run001 --mode metrics
```

`python -m ai.logging` supports the same options. Use the original IDs or
the folder names. Include the conversation when looking up a local name like
`run001` to narrow the result to one turn. The viewer resolves payload
references, accepts `--root`, and can read older ID-based folders and inline JSONL events.
Summary omits SQL; detailed includes SQL and parameters. SQL completion means
execution, while transaction events report commit/rollback separately. Turn
totals distinguish business DB events from SQL statements. LLM counts include
attempts/retries; token totals cover responses with reported usage.

Pytest/unittest processes, TestClient and HTTPX ASGITransport are disabled at the
write boundary; test configuration skips logger setup. Custom test transports or
tests against a separate running server must use `TRAVELIO_TRACE_MODE=testing`.
No retention deletion occurs. Redaction covers credential patterns, sensitive
keys and emails; arbitrary personal information in prose still needs care.
Writes are best effort and process-local; this is not a distributed trace store.

New chat events include `chat.context`, `answer.binding`, `answer.accepted`,
`answer.update`, `question.fields`, `question.issued`, `question.rendered`,
`response.route` and `chat.result`. The final chat event is `chat.turn_result`.
Question issuance in a database transaction is marked staged. The transaction
commit/rollback event determines whether it became durable. The graph node
`request_parser` remains an artifact compatibility name.

Metrics record input, cached input, output, reasoning and total tokens. Cached
input and reasoning are subsets and must not be added to total. Each provider
response counts once, even when both provider and harness log it. Each retry is
a separate call. A missing usage value is null, including tokens for failed
attempts when unavailable. `known_tokens` contains partial reported sums, while
`tokens` is null for any field not reported by every call. Zero-call paths have
no reported usage. No token estimates or costs are invented.

Turn duration uses the monotonic clock from request entry through HTTP completion.
Individual LLM attempts, retry waiting, tools and workflow spans have their own
durations. Nested spans overlap, so they must not be summed as total latency.
An unfinished run may only have JSONL events, or provisional metrics without
`finalized=true`. A failed logging write never blocks a business response.

This layout applies to new writes. Existing conversation logs are not rewritten
or backfilled. Payloads keep the full data after redaction. The viewer reads both
older inline events and payload references. For UTF-8 output on Windows, run
`$env:PYTHONUTF8='1'` before invoking the viewer if the shell encoding requires it.
