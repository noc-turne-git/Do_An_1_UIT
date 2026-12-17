"""Question groups have a single immutable identity, even across restarts."""
from itertools import permutations
from uuid import uuid4

import pytest
from pydantic import ValidationError

from ai.agents.destination.agent import ExplicitDestinationAgent
from ai.orchestration.mock_workflow import mock_components
from ai.orchestration.clarification_questions import QuestionSpec, prepare_question, attach_identity
from ai.orchestration.graph_workflow import GraphRun
from orchestrator_support import chat, change, planning_call, MockLLMAdapter
from shared.contracts import PendingQuestion, TripRequest
from test_graph_workflow import execute, workflow
from support import confirmed_trip_request


FIELDS = ('trip.start_date', 'travelers.adults', 'travelers.children')


def test_known_duration_and_unspecified_reply_preserve_the_numbered_group():
    components = mock_components()
    components.destination_agent = ExplicitDestinationAgent()
    graph = workflow(components)
    composer = MockLLMAdapter([])
    first = chat(graph, 'tôi muốn đi nha trang chơi 2 ngày', planning_call(
        change('destination.city', 'Nha Trang'), change('trip.duration_days', 2)), composer=composer)
    assert first.run.state.pending_fields == list(FIELDS)
    previous = GraphRun.model_validate_json(first.run.model_dump_json())
    snapshot = previous.model_dump(mode='json')
    decline = planning_call(change('trip.start_date', None, 'DECLINED'),
        bindings=[dict(item_no=1, paths=['trip.start_date'], evidence='chưa biết')])
    for call in (planning_call(), decline):
        ambiguous = chat(graph, 'chưa biết', call, previous=previous, composer=composer)
        assert not ambiguous.error and ambiguous.tool_status == 'NEEDS_INPUT'
        assert '1. chưa biết' in ambiguous.reply
        assert ambiguous.run.model_dump(mode='json') == snapshot
    second = chat(graph, '1. chưa biết', decline, previous=previous, composer=composer)
    assert not second.error
    assert second.run.state.pending_fields == ['travelers.adults', 'travelers.children']
    assert second.run.answers_history[-1].declared_unknown_fields == ['trip.start_date']
    assert second.request.destination.city == 'Nha Trang' and second.request.trip.duration_days == 2
    assert second.request.trip.start_date is None and second.request.trip.end_date is None
    third = chat(graph, 'khởi hành 20/12/2026', planning_call(change('trip.start_date', '2026-12-20')),
                 previous=second.run, composer=composer)
    assert not third.error and third.request.trip.end_date.isoformat() == '2026-12-21'
    assert not composer.requests


def test_bare_unknown_is_valid_for_a_single_legacy_date_question():
    graph = workflow()
    data = confirmed_trip_request()
    data['trip'].update(start_date=None, end_date=None, duration_days=2)
    previous = execute(graph, data)
    assert previous.state.pending_fields == ['trip.start_date']
    question = previous.pending_questions[0]
    question.items = []
    restored = GraphRun.model_validate_json(previous.model_dump_json())
    turn = chat(graph, 'chưa biết', planning_call(change('trip.start_date', None, 'DECLINED')),
                previous=restored)
    assert not turn.error and turn.run.state.status == 'awaiting_relaxation'
    assert turn.run.answers_history[-1].declared_unknown_fields == ['trip.start_date']
    assert turn.request.trip.duration_days == 2 and not turn.run.pending_questions


def test_group_is_numbered_bounded_and_has_legacy_wire_compatibility():
    draft = prepare_question(QuestionSpec('trip_request', (*FIELDS, 'budget.amount')))
    assert [i.no for i in draft.items] == [1, 2, 3]
    assert draft.fields == list(FIELDS)
    assert draft.question.splitlines() == [f'{i.no}. {i.text}' for i in draft.items]
    issued = attach_identity(draft, question_id=uuid4(), episode_id=uuid4(),
                             intent_snapshot='EXPLICIT', round=1)
    snapshot = issued.model_dump(mode='json')
    for change in [dict(fields=['trip.start_date']), dict(items=list(reversed(snapshot['items']))),
                   dict(question='changed')]:
        with pytest.raises(ValidationError):
            PendingQuestion.model_validate(snapshot | change)
    legacy = {k: v for k, v in snapshot.items() if k != 'items'}
    assert PendingQuestion.model_validate(legacy).model_dump(mode='json') == legacy


def test_resume_one_group_consumes_one_slot_and_only_reasks_unanswered_fields():
    data = confirmed_trip_request()
    data['trip'].update(start_date=None, duration_days=None)
    data['travelers'].update(adults=None, children=None)
    graph = workflow()
    run = execute(graph, data)
    assert run.state.clarification_round == len(run.pending_questions) == 1
    question = run.pending_questions[0]
    assert question.fields == list(FIELDS)
    restored = GraphRun.model_validate_json(run.model_dump_json())
    edited = confirmed_trip_request()
    edited['travelers'].update(adults=None, children=0)
    updated = execute(graph, edited, previous=restored, answer_raw='3. 0 trẻ em, 1. 14/11/2026')
    assert updated.answers_history[-1].question_id == question.question_id
    assert updated.answers_history[-1].resolved_fields == ['trip.start_date', 'travelers.children']
    assert updated.answers_history[-1].declared_unknown_fields == []
    assert updated.state.pending_fields == ['travelers.adults']
    assert updated.state.clarification_round == 2
    assert updated.pending_questions[0].question_id != question.question_id
    assert updated.pending_questions[0].question.startswith('1. ')


def start_batch(graph):
    data = confirmed_trip_request()
    data['trip'].update(start_date=None, duration_days=None)
    data['travelers'].update(adults=None, children=None)
    llm = MockLLMAdapter([planning_call()])
    composer = MockLLMAdapter([])
    first = chat(graph, 'Lập lịch', seed=TripRequest.model_validate(data), llm=llm, composer=composer)
    assert first.tool_status == 'NEEDS_INPUT' and first.run.pending_questions[0].fields == list(FIELDS)
    assert first.reply.endswith(first.run.pending_questions[0].question)
    assert len(llm.requests) == 1 and not composer.requests
    return GraphRun.model_validate_json(first.run.model_dump_json())


@pytest.mark.parametrize('raw, adults, children, declined', [
    ('1. chưa biết', None, None, ['trip.start_date']),
    ('2. 3 người lớn', 3, None, []),
    ('3)0, Câu 2: 3', 3, 0, []),
    ('0 trẻ em, 2 người lớn', 2, 0, []),
    ('2. 2 người lớn, 3. chưa biết', 2, 0, ['travelers.children']),
])
def test_literal_answers_use_existing_tool_without_model(raw, adults, children, declined):
    graph = workflow()
    previous = start_batch(graph)
    q = previous.pending_questions[0]
    llm, composer = MockLLMAdapter([]), MockLLMAdapter([])
    turn = chat(graph, raw, previous=previous, episode_id=q.episode_id, question_id=q.question_id,
                llm=llm, composer=composer)
    assert not llm.requests and not composer.requests
    assert not turn.error and turn.tool_status == 'NEEDS_INPUT'
    assert (turn.request.travelers.adults, turn.request.travelers.children) == (adults, children)
    assert turn.run.answers_history[-1].question_id == q.question_id
    assert turn.run.answers_history[-1].declared_unknown_fields == declined
    if children is not None:
        source = 'default' if 'travelers.children' in declined else 'user'
        assert turn.request.meta.field_sources['travelers.children'] == source
    assert previous.state.clarification_round + 1 == turn.run.state.clarification_round


def test_ambiguous_refusal_repeats_group_without_model_or_write():
    graph = workflow()
    previous = start_batch(graph)
    q = previous.pending_questions[0]
    llm, composer = MockLLMAdapter([]), MockLLMAdapter([])
    turn = chat(graph, 'chưa biết', previous=previous, episode_id=q.episode_id, question_id=q.question_id,
                llm=llm, composer=composer)
    assert not llm.requests and not composer.requests
    assert turn.run is previous and '1. chưa biết' in turn.reply
    assert not turn.error and turn.tool_status == 'NEEDS_INPUT'


@pytest.mark.parametrize('raw', ['2', '2. 2 trẻ em', '3. 0, 3. 2', '4. 0',
                                 '1. mai', '2. 3 người lớn, đổi sang Đà Lạt'])
def test_no_partial_binding_for_complex_or_unmatched_message(raw):
    from orchestrator_support import finish
    graph = workflow()
    previous = start_batch(graph)
    q = previous.pending_questions[0]
    llm = MockLLMAdapter([finish('information')])
    turn = chat(graph, raw, previous=previous, episode_id=q.episode_id, question_id=q.question_id, llm=llm)
    assert len(llm.requests) == 1 and llm.requests[0].messages[-1]['content']['content'] == raw
    assert turn.run == previous


def test_context_deduplicates_questions_without_mutating_history_or_dropping_decisions():
    from datetime import date
    from ai.orchestration.context import TurnContext

    graph = workflow()
    previous = start_batch(graph)
    turn = chat(graph, '3. 0, 1. chưa biết', planning_call(
        change('travelers.children', 0), change('trip.start_date', None, 'DECLINED'),
        bindings=[dict(item_no=3, paths=['travelers.children'], evidence='0'),
                  dict(item_no=1, paths=['trip.start_date'], evidence='chưa biết')]), previous=previous)
    question = turn.run.pending_questions[0]
    history = [dict(role='user', content='3. 0, 1. chưa biết'),
               dict(role='assistant', content='Đã ghi nhận.\n' + question.question)]
    context = TurnContext('2 người lớn', history, 'test', None, date(2026, 11, 4), previous=turn.run)
    model = context.model_input()
    assert model['history'] == [history[0], dict(role='assistant', content='Đã ghi nhận.')]
    assert history[-1]['content'].endswith(question.question)
    assert model['active_question']['items'][0]['fields'] == ['travelers.adults']
    assert model['previous_request']['travelers']['children'] == 0
    assert model['previous_request']['meta']['field_decisions']['trip.start_date'] == 'DECLINED'
    assert context.request.meta.raw_prompt == '3. 0, 1. chưa biết'


@pytest.mark.parametrize('order', list(permutations([1, 2, 3])) + [(3, 1), (2,), (3,)])
def test_chat_answers_bind_to_items_independently_of_order(order):
    graph = workflow()
    previous = start_batch(graph)
    q = previous.pending_questions[0]
    raw = ['14/11/2026', '2 người lớn', '0']
    values = ['2026-11-14', 2, 0]
    changes = [change(FIELDS[n-1], values[n-1]) for n in order]
    bindings = [dict(item_no=n, paths=[FIELDS[n-1]], evidence=raw[n-1]) for n in order]
    text = ', '.join(f'{n}. {raw[n-1]}' for n in order)
    result = chat(graph, text, planning_call(*changes, bindings=bindings), previous=previous,
                  episode_id=q.episode_id, question_id=q.question_id)
    assert not result.error
    answer = result.run.answers_history[-1]
    assert answer.question_id == q.question_id
    assert answer.resolved_fields == [path for n, path in enumerate(FIELDS, 1) if n in order]
    assert answer.declared_unknown_fields == []
    assert result.run.state.pending_fields == [path for n, path in enumerate(FIELDS, 1) if n not in order]


@pytest.mark.parametrize('text,item,evidence', [('0', 3, '0'), ('2. 0', 3, '0'), ('3. 0', 3, '3'),
                                              ('4. 0', 3, '0'), ('3. 1', 3, '0'), ('3. 1', 3, '1')])
def test_ambiguous_or_mismatched_input_preserves_the_open_snapshot(text, item, evidence):
    graph = workflow()
    previous = start_batch(graph)
    original = previous.model_dump(mode='json')
    bindings = [dict(item_no=item, paths=['travelers.children'], evidence=evidence)]
    result = chat(graph, text, planning_call(change('travelers.children', 0), bindings=bindings),
                  previous=previous)
    assert result.error == 'INVALID_ANSWER'
    assert result.run.model_dump(mode='json') == original
    assert result.reply == previous.pending_questions[0].question


def test_semantic_answers_without_numbers_use_verbatim_evidence():
    graph = workflow()
    previous = start_batch(graph)
    bindings = [dict(item_no=3, paths=['travelers.children'], evidence='không có trẻ em'),
                dict(item_no=2, paths=['travelers.adults'], evidence='2 người lớn')]
    result = chat(graph, 'không có trẻ em, đi 2 người lớn', planning_call(
        change('travelers.children', 0), change('travelers.adults', 2), bindings=bindings),
        previous=previous)
    assert result.run.state.pending_fields == ['trip.start_date']
    assert result.run.answers_history[-1].resolved_fields == ['travelers.adults', 'travelers.children']
