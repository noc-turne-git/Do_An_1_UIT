import asyncio

from ai.agents.contracts import AgentContext, AgentDefinition, ExecutionLimits
from ai.agents.llm import LLMRequest, MockLLMAdapter
from ai.agents.runtime.harness import AgentHarness
from ai.orchestration.context_builder import ContextBuilder, SUMMARY_PRIORITY
from ai.schemas.chat_memory import MemoryMessage, MemorySnapshot, MemoryTurn, ReceiptEvidence, RollingSummary
from ai.schemas.favorite_places import FavoriteChoice, ListFavorites


def request_and_memory():
    turns = tuple(MemoryTurn(
        user=MemoryMessage(sequence=i, role='user', content=chr(65 + i) * 280),
        assistant=MemoryMessage(sequence=i + 1, role='assistant', content='Đã ghi nhận', evidence=(
            (ReceiptEvidence(reference_id='artifact'),) if i == 1 else ())))
        for i in (1, 3, 5))
    entries = {key: [{'text': key * 10, 'source_seqs': [1]}] for key in SUMMARY_PRIORITY}
    memory = MemorySnapshot(cursor=0, summary=RollingSummary(**entries),
                            recent=turns[1:], important=turns[:1], oldest=(), threshold_reached=False)
    request = LLMRequest(output_schema={'type': 'object'}, tools=[{'name': 'plan_trip'}], messages=[
        {'role': 'system', 'content': 'protected system'},
        {'role': 'user', 'content': {'content': 'protected user', 'active_question': {'id': 'active'}, 'history': []}},
        {'role': 'assistant', 'tool_calls': [{'id': 'x', 'name': 'plan_trip', 'arguments': {}}]},
        {'role': 'tool', 'call_id': 'x', 'output': {'status': 'completed'}, 'error': None},
        {'role': 'user', 'content': {'validation_error': 'INVALID_AGENT_OUTPUT'}},
    ])
    return request, memory


def test_context_preserves_mandatory_data_and_latest_exchange_before_optional_evidence():
    request, memory = request_and_memory()
    full, full_bytes, all_turns, all_sections = ContextBuilder(8192, 8192, 16000).build(request, 1, memory)
    assert all_turns == [2, 4, 6]
    assert set(all_sections) == set(SUMMARY_PRIORITY)
    selected, measured, turns, sections = ContextBuilder(1440, 8192, 16000).build(request, 1, memory)
    assert measured == full_bytes
    assert selected.context_bytes() <= 1440
    assert 6 in turns
    assert sections == list(selected.messages[1]['content'].get('rolling_summary', {}).get('sections', {}))
    assert selected.messages[1]['content']['active_question'] == {'id': 'active'}
    assert selected.messages[1]['content']['content'] == 'protected user'
    assert selected.tools == request.tools
    assert selected.messages[0] == full.messages[0]
    assert selected.messages[2:] == full.messages[2:]
    assert request.messages[1]['content']['history'] == []
    assert set(memory.summary.model_dump()) == set(SUMMARY_PRIORITY)


def test_latest_exchange_survives_prompt_over_soft_target_but_respects_hard_limits():
    request, memory = request_and_memory()
    request.messages[0]['content'] = 'deployment prompt ' * 400
    builder = ContextBuilder(1440, 16000, 32000)
    selected, _, sequences, _ = builder.build(request, 1, memory)
    assert sequences == [6]
    assert selected.messages[1]['content']['history'] == [
        {'role': message.role, 'content': message.content} for message in memory.recent[-1].messages]
    assert selected.messages[0] == request.messages[0]
    assert selected.messages[2:] == request.messages[2:]
    base_size = request.context_bytes()
    limited, _, sequences, _ = ContextBuilder(1440, base_size, 32000).build(request, 1, memory)
    assert sequences == []
    assert limited.context_bytes() <= base_size


def test_optional_turns_are_dropped_as_pairs_when_model_limit_is_smaller_than_bytes_budget():
    request, memory = request_and_memory()
    model_limit = 5000
    selected, _, sequences, _ = ContextBuilder(8192, 8192, model_limit).build(request, 1, memory)
    assert selected.estimated_input_tokens(selected.context_bytes()) + selected.max_output_tokens <= model_limit
    history = selected.messages[1]['content']['history']
    assert [message['role'] for message in history] == ['user', 'assistant'] * len(sequences)


def test_latest_exchange_survives_when_mandatory_context_consumes_soft_budget():
    request, memory = request_and_memory()
    soft_limit = request.context_bytes() - 1
    selected, _, sequences, sections = ContextBuilder(soft_limit, 8192, 16000).build(request, 1, memory)
    assert sequences == [memory.recent[-1].end_sequence]
    assert sections == []
    assert selected.messages[1]['content']['history'] == [
        {'role': message.role, 'content': message.content} for message in memory.recent[-1].messages
    ]
    assert selected.messages[2:] == request.messages[2:]

    for builder in (
        ContextBuilder(soft_limit, request.context_bytes(), 16000),
        ContextBuilder(soft_limit, 8192, request.estimated_input_tokens(request.context_bytes()) + request.max_output_tokens),
    ):
        limited, _, sequences, _ = builder.build(request, 1, memory)
        assert sequences == []
        assert limited == request


def test_harness_rejects_mandatory_context_over_hard_limit_without_calling_provider():
    for limits, error in [
        (ExecutionLimits(max_context_bytes=1), 'MAX_CONTEXT_BYTES'),
        (ExecutionLimits(max_model_context_tokens=4096), 'MAX_MODEL_CONTEXT'),
    ]:
        mock = MockLLMAdapter([])
        definition = AgentDefinition(name='test', description='test', system_prompt='test',
                                     output_schema=RollingSummary, limits=limits)
        result = asyncio.run(AgentHarness(mock).run(definition, AgentContext(
            request_id='test', input_data={'content': 'untouched current message'})))
        assert result.error.code == error
        assert mock.requests == []


def test_favorite_context_yields_to_existing_request_and_limits_unicode():
    request, memory = request_and_memory()
    builder = ContextBuilder(8192, 8192, 16000)
    prepared, *_ = builder.build(request, 1, memory)
    choices = tuple(FavoriteChoice(reference_id=f'choice:{i}', place_id=str(i), name='Đà Nẵng ' * 40, area_id=None)
                    for i in range(5))
    selected = builder.with_favorites(prepared, 1, choices)
    content = selected.messages[1]['content']
    assert 0 < len(content['favorite_places']['items']) < len(choices)
    assert {k: v for k, v in content.items() if k != 'favorite_places'} == prepared.messages[1]['content']
    no_room = ContextBuilder(prepared.context_bytes(), 8192, 16000)
    assert no_room.with_favorites(prepared, 1, choices) is prepared


def test_bound_favorites_survive_schemas_over_soft_target_within_hard_limits():
    request, _ = request_and_memory()
    request.tools.append({'name': 'get_travel_information', 'description': 'schema ' * 8000})
    choice = FavoriteChoice(reference_id='issued:1', place_id='cafe-1', name='Cafe', area_id='hoi_an')
    page = ListFavorites(action='list', filter={'area_id': 'hoi_an'}, limit=1, offset=1)
    before = request.model_dump()
    size = request.context_bytes()
    builder = ContextBuilder(48 * 1024, size + 1536, size + 8192)
    assert size > builder.target_bytes
    selected = builder.with_favorites(request, 1, (choice,), page)
    content = selected.messages[1]['content']
    assert content['favorite_next_page'] == page.model_dump(mode='json', exclude_none=True)
    assert content['favorite_places']['items'] == [choice.model_dump(mode='json', exclude_none=True)]
    assert selected.context_bytes() - size <= 1536
    assert selected.tools == request.tools
    assert selected.messages[2:] == request.messages[2:]
    assert request.model_dump() == before
    for limited in (
        ContextBuilder(builder.target_bytes, size, size + 8192),
        ContextBuilder(builder.target_bytes, size + 1536,
                       request.estimated_input_tokens(size) + request.max_output_tokens),
    ):
        assert limited.with_favorites(request, 1, (choice,), page) is request
