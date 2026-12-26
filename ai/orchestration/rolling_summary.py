"""Run one tool-free, bounded compaction through the existing agent harness."""
from collections import OrderedDict
from time import monotonic

from ai.agents.contracts import AgentContext, AgentDefinition, AgentStatus, ExecutionLimits
from ai.agents.runtime.factory import create_agent_harness
from ai.logging import log_execution
from ai.orchestration.summary import validate_summary
from ai.prompts.summarizer import PROMPT
from ai.schemas.chat_memory import (
    COMPACTION_BATCH, CONTEXT_TARGET_BYTES, SUMMARY_MAX_BYTES, SUMMARIZER_MAX_OUTPUT_TOKENS,
    MemorySnapshot, RollingSummary, SummaryUpdate,
)


_FAILED_LIMIT = 1024
_failed = OrderedDict()


def cooling_down(conversation_id, snapshot):
    """Whether this process failed to compact this chat within the last few turns."""
    failed_at = _failed.get(conversation_id)
    return (failed_at is not None and
            sum(turn.end_sequence > failed_at for turn in snapshot.recent) < COMPACTION_BATCH)


def record_attempt(conversation_id, snapshot, succeeded):
    _failed.pop(conversation_id, None)
    if not succeeded and conversation_id is not None and snapshot.recent:
        _failed[conversation_id] = snapshot.recent[-1].end_sequence
        if len(_failed) > _FAILED_LIMIT:
            _failed.popitem(last=False)


async def compact(settings, snapshot: MemorySnapshot, *, request_id, conversation_id, reason, llm=None):
    if not snapshot.oldest or (snapshot.cursor and snapshot.summary is None):
        return None
    started = monotonic()
    usage = {}
    validation_retries = 0
    cursor = snapshot.cursor
    error = None
    outcome = 'failed'
    call_timeout = settings.chat_summarizer_call_timeout_seconds
    max_validation_retries = 1
    definition = AgentDefinition(name='rolling_summarizer', description='Compact completed conversation turns',
        system_prompt=PROMPT, output_schema=RollingSummary,
        limits=ExecutionLimits(max_steps=1, max_tool_calls=0, max_retries=0, max_validation_retries=max_validation_retries,
            timeout=call_timeout * (1 + max_validation_retries), llm_timeout=call_timeout,
            max_context_bytes=CONTEXT_TARGET_BYTES, max_output_tokens=SUMMARIZER_MAX_OUTPUT_TOKENS,
            max_model_context_tokens=settings.chat_model_context_tokens))
    batch = tuple(message for turn in snapshot.oldest for message in turn.messages)

    def input_data(messages):
        return {'previous_summary': snapshot.summary.model_dump(mode='json') if snapshot.summary else None,
                'new_messages': [message.model_dump(mode='json', exclude_defaults=True) for message in messages]}

    batch_selected = False

    async def fit_batch(request, input_index):
        nonlocal batch, batch_selected
        # Find a prefix of complete turns once. Validation retries use the
        # same source set, even when feedback itself makes the retry too large.
        sizes = (len(batch),) if batch_selected else range(len(batch), 0, -2)
        for size in sizes:
            messages = list(request.messages)
            messages[input_index] = dict(messages[input_index], content=input_data(batch[:size]))
            option = request.model_copy(update={'messages': messages})
            wire_bytes = option.context_bytes()
            if (batch_selected or (wire_bytes <= definition.limits.max_context_bytes
                    and option.estimated_input_tokens() + option.max_output_tokens
                    <= settings.chat_model_context_tokens)):
                batch, batch_selected = batch[:size], True
                return option
        return request  # Harness emits the context limit failure before any call.
    harness = None
    try:
        harness = create_agent_harness(definition, settings, llm=llm)
        result = await harness.run(definition, AgentContext(request_id=request_id, conversation_id=conversation_id,
            input_data=input_data(batch)), prepare_request=fit_batch,
            validate_output=lambda output: validate_summary(output, snapshot.summary, batch))
        usage = result.token_usage
        validation_retries = sum(event.event == 'llm_retry' for event in result.events)
        if result.status != AgentStatus.SUCCESS or not isinstance(result.output, RollingSummary):
            error = result.error.code if result.error else 'SUMMARIZER_NO_OUTPUT'
            return None
        cursor = batch[-1].sequence
        outcome = 'validated'
        return SummaryUpdate(expected_cursor=snapshot.cursor, cursor=cursor, summary=result.output)
    except Exception as exc:
        error = type(exc).__name__
        return None
    finally:
        if harness is not None and llm is None and hasattr(harness.llm, 'aclose'):
            try:
                await harness.llm.aclose()
            except Exception as exc:
                log_execution(step='chat.memory.summarizer_close', event_type='memory.compaction', phase='failed',
                              error=type(exc).__name__)
        log_execution(step='chat.memory.compaction', event_type='memory.compaction', phase=outcome,
            duration_ms=(monotonic() - started) * 1000,
            result={'attempts': 1, 'validation_retries': validation_retries,
                    'reason': reason, 'turns': len(batch) // 2, 'tokens': usage,
                    'previous_cursor': snapshot.cursor, 'candidate_cursor': cursor,
                    'summary_limit_bytes': SUMMARY_MAX_BYTES}, error=error)
