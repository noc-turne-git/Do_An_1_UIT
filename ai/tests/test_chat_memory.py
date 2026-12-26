import asyncio

import pytest
from pydantic import ValidationError

from ai.agents.llm import LLMResponse, MockLLMAdapter, ToolCall
from ai.config import AISettings
from ai.orchestration.rolling_summary import compact
from ai.orchestration.summary import validate_summary
from ai.schemas.chat_memory import MemoryMessage, MemorySnapshot, MemoryTurn, ReceiptEvidence, RollingSummary, SummaryItem


def summary(**sections):
    return RollingSummary(**{name: sections.get(name, ()) for name in RollingSummary.model_fields})


def test_summary_requires_all_five_sections_and_strict_sequence():
    with pytest.raises(ValidationError):
        RollingSummary(user_needs=[])
    with pytest.raises(ValidationError):
        SummaryItem(text='Hỏi giờ mở cửa', source_seqs=['1'])


def test_incremental_summary_checks_scoped_sources_and_exact_verified_evidence():
    old = SummaryItem(text='Đi cùng trẻ nhỏ', source_seqs=[1])
    fact = SummaryItem(text='Tên trong danh mục: Nhà thờ Con Gà', source_seqs=[4], reference_id='place:church')
    batch = (
        MemoryMessage(sequence=3, role='user', content='Mở cửa lúc nào?'),
        MemoryMessage(sequence=4, role='assistant', content='18:00',
                      evidence=(ReceiptEvidence(reference_id='place:church', fact=fact.text),)),
    )
    previous = summary(user_needs=[old])
    validate_summary(summary(user_needs=[old], verified_facts=[fact]), previous, batch)
    for invalid in (
        summary(next_steps=[old]),
        summary(user_needs=[fact]),
        summary(verified_facts=[SummaryItem(text='18:00', source_seqs=[4], reference_id='place:church')]),
        summary(verified_facts=[fact, fact]),
    ):
        with pytest.raises(ValueError):
            validate_summary(invalid, previous, batch)


def test_summary_budget_counts_utf8_bytes():
    entry = SummaryItem(text='ẵ' * 1400, source_seqs=[1])
    with pytest.raises(ValueError, match='UTF-8'):
        validate_summary(summary(user_needs=[entry]), None, ())


def snapshot():
    turns = tuple(MemoryTurn(
        user=MemoryMessage(sequence=i, role='user', content='Đi cùng trẻ nhỏ'),
        assistant=MemoryMessage(sequence=i + 1, role='assistant', content='Tôi đã ghi nhận'))
        for i in (1, 3, 5))
    return MemorySnapshot(cursor=0, summary=None, recent=turns, oldest=turns, threshold_reached=True)


def test_compaction_retries_validation_once_and_preserves_original_output():
    original = {'user_needs': [{'text': 'Đi cùng trẻ nhỏ', 'source_seqs': [666]}]}
    valid = summary(user_needs=[SummaryItem(text='Đi cùng trẻ nhỏ', source_seqs=[1])]).model_dump(mode='json')
    model = MockLLMAdapter([LLMResponse(kind='final', output=value) for value in (original, valid)])
    result = asyncio.run(compact(AISettings(), snapshot(), request_id='test', conversation_id='test',
                                 reason='threshold', llm=model))
    assert result.cursor == 6 and result.expected_cursor == 0
    assert result.summary.model_dump(mode='json') == valid
    first, retry = model.requests
    assert first.tools == retry.tools == []
    assert first.max_output_tokens == retry.max_output_tokens == 1200
    assert retry.messages[-1]['content']['previous_output'] == original


@pytest.mark.parametrize('response', [
    LLMResponse(kind='tools', tool_calls=[ToolCall(id='1', name='plan_trip', arguments={})]),
    TimeoutError(),
])
def test_compaction_execution_failure_uses_no_tool_and_does_not_retry(response):
    model = MockLLMAdapter([response])
    original = snapshot()
    assert asyncio.run(compact(AISettings(), original, request_id='test', conversation_id='test',
                               reason='threshold', llm=model)) is None
    assert len(model.requests) == 1
    assert original.cursor == 0 and original.summary is None


def test_compaction_uses_an_ordered_complete_prefix_when_full_batch_exceeds_input_budget():
    original = snapshot()
    large = original.oldest[1].assistant.model_copy(update={'content': 'ẵ' * 20000})
    second = original.oldest[1].model_copy(update={'assistant': large})
    original = original.model_copy(update={'oldest': (original.oldest[0], second, original.oldest[2])})
    model = MockLLMAdapter([LLMResponse(kind='final', output=summary().model_dump(mode='json'))])
    result = asyncio.run(compact(AISettings(), original, request_id='test', conversation_id='test',
                                 reason='context_budget', llm=model))
    assert result.cursor == original.oldest[0].end_sequence
    assert [msg['sequence'] for msg in model.requests[0].messages[1]['content']['new_messages']] == [1, 2]


def test_pending_reference_stays_open_until_authoritative_evidence_closes_it():
    task = SummaryItem(text='Chọn một điểm đến', source_seqs=[2], reference_id='question', status='pending')
    previous = summary(pending_actions=[task])
    user = MemoryMessage(sequence=3, role='user', content='Tôi đã chọn')
    with pytest.raises(ValueError, match='still-open'):
        validate_summary(summary(), previous, (user,))
    answered = MemoryMessage(sequence=4, role='assistant', content='Đã ghi nhận',
        evidence=[ReceiptEvidence(reference_id='question', status='completed')])
    with pytest.raises(ValueError, match='conflicting status'):
        validate_summary(previous, previous, (user, answered))
    done = SummaryItem(text='Đã ghi nhận lựa chọn', source_seqs=[4], reference_id='question', status='completed')
    validate_summary(summary(actions_taken=[done]), previous, (user, answered))


def test_context_pressure_triggers_one_compaction_below_threshold():
    from orchestrator_support import chat, finish
    from test_graph_workflow import workflow

    initial = snapshot()
    turns = tuple(turn.model_copy(update={'assistant': turn.assistant.model_copy(update={'content': 'ẵ' * size})})
                  for turn, size in zip(initial.recent, (6000, 6000, 12000)))
    initial = initial.model_copy(update={'threshold_reached': False, 'recent': turns, 'oldest': turns[:2]})
    summary_model = MockLLMAdapter([LLMResponse(kind='final', output=summary().model_dump(mode='json'))])
    main = MockLLMAdapter([finish('conversation')])
    turn = chat(workflow(), 'Hi', llm=main, summarizer_llm=summary_model, memory=initial)
    assert turn.reply == 'OK'
    assert turn.memory_update.cursor == 4
    assert len(summary_model.requests) == 1
    request = main.requests[0]
    assert request.conversation_bytes() <= 48 * 1024
    assert [message['content'] for message in request.messages[1]['content']['history']] == [
        message.content for message in turns[2].messages]


@pytest.mark.parametrize('compacts', [False, True])
def test_information_orchestrator_receives_memory_after_compaction_attempt(compacts):
    from orchestrator_support import chat, finish
    from test_graph_workflow import workflow

    preference = 'Mình muốn ở gần ga vì đi cùng trẻ nhỏ.'
    turns = tuple(MemoryTurn(
        user=MemoryMessage(sequence=seq, role='user', content=preference if seq == 1 else f'Câu hỏi {seq}'),
        assistant=MemoryMessage(sequence=seq + 1, role='assistant', content='Mình đã ghi nhận.',
            evidence=(ReceiptEvidence(reference_id='destination', status='pending'),) if seq == 1 else ()))
        for seq in range(1, 18, 2))
    memory = MemorySnapshot(cursor=0, summary=None, recent=turns[-6:], important=turns[:1],
                            oldest=turns[:3], threshold_reached=True)
    entry = SummaryItem(text=preference, source_seqs=[1])
    action = SummaryItem(text='Đã trả lời câu hỏi tiếp theo.', source_seqs=[4])
    valid = summary(user_needs=[entry], actions_taken=[action]).model_dump(mode='json')
    invalid = summary(user_needs=[entry], actions_taken=[action.model_copy(update={'status': 'completed'})])
    rejected = invalid.model_dump(mode='json')
    summary_model = MockLLMAdapter([
        LLMResponse(kind='final', output=rejected),
        LLMResponse(kind='final', output=valid) if compacts else TimeoutError(),
    ])
    composer = MockLLMAdapter([LLMResponse(kind='final', output={'text': preference})])
    decision = finish('information')
    decision['output']['reply'] = preference
    orchestrator = MockLLMAdapter([decision])
    turn = chat(workflow(), 'Mình muốn ở đâu và vì sao?', llm=orchestrator,
                composer=composer, summarizer_llm=summary_model, memory=memory)

    assert summary_model.requests[1].messages[-1]['content']['previous_output'] == rejected
    assert turn.reply == preference
    assert composer.requests == []
    payload = orchestrator.requests[0].messages[1]['content']
    history = [message['content'] for message in payload['history']]
    if compacts:
        assert turn.memory_update.summary.model_dump(mode='json') == valid
        assert preference not in history
        assert payload['rolling_summary']['sections']['user_needs'] == [{'text': preference, 'source_seqs': [1]}]
    else:
        assert turn.memory_update is None
        assert preference in history
        assert 'rolling_summary' not in payload


def test_compaction_coexists_with_server_bound_planning_answer():
    from orchestrator_support import chat
    from test_graph_workflow import workflow
    from test_question_batches import start_batch

    graph = workflow()
    previous = start_batch(graph)
    question = previous.pending_questions[0]
    old = summary(user_needs=[SummaryItem(text='Đi cùng 20 người lớn', source_seqs=[100])])
    memory = snapshot().model_copy(update={'summary': old})
    summarizer = MockLLMAdapter([LLMResponse(kind='final', output=old.model_dump(mode='json'))])
    main = MockLLMAdapter([])
    turn = chat(graph, '1. chưa biết', previous=previous, question_id=question.question_id,
                episode_id=question.episode_id, memory=memory, llm=main, summarizer_llm=summarizer)
    assert turn.tool_status == 'NEEDS_INPUT' and turn.error is None
    assert turn.run.answers_history[-1].question_id == question.question_id
    assert turn.request.travelers.adults != 20
    assert main.requests == [] and len(summarizer.requests) == 1
