"""Question groups have a single immutable identity, even across restarts."""
from itertools import permutations
from uuid import uuid4

import pytest
from pydantic import ValidationError

from ai.agents.destination.agent import ExplicitDestinationAgent
from ai.orchestration.mock_workflow import mock_components
from ai.orchestration.clarification_questions import LABELS, QuestionSpec, prepare_question, attach_identity
from ai.orchestration.graph_workflow import GraphRun
from orchestrator_support import chat, change, planning_call, MockLLMAdapter
from shared.contracts import PendingQuestion, TripRequest
from test_graph_workflow import execute, workflow
from support import confirmed_trip_request


FIELDS = ('trip.duration_days', 'travelers.adults', 'travelers.children')


def test_known_duration_and_unspecified_reply_preserve_the_numbered_group():
    components = mock_components()
    components.destination_agent = ExplicitDestinationAgent()
    graph = workflow(components, stop_after='constraint_planner')
    composer = MockLLMAdapter([])
    first = chat(graph, 'tôi muốn đi nha trang chơi 2 ngày', planning_call(
        change('destination.city', 'Nha Trang'), change('trip.duration_days', 2)), composer=composer)
    assert first.run.state.pending_fields == ['travelers.adults', 'travelers.children']
    previous = GraphRun.model_validate_json(first.run.model_dump_json())
    snapshot = previous.model_dump(mode='json')
    decline = planning_call(change('travelers.adults', None, 'DECLINED'),
        bindings=[dict(item_no=1, paths=['travelers.adults'], evidence='chưa biết')])
    ambiguous = chat(graph, 'chưa biết', planning_call(), previous=previous, composer=composer)
    assert ambiguous.tool_status == 'NEEDS_INPUT'
    assert ambiguous.run.model_dump(mode='json') == snapshot
    second = chat(graph, '1. chưa biết', decline, previous=previous, composer=composer)
    assert not second.error
    assert second.run.state.pending_fields == ['travelers.children']
    assert second.run.answers_history[-1].declared_unknown_fields == ['travelers.adults']
    assert second.request.destination.city == 'Nha Trang' and second.request.trip.duration_days == 2
    assert second.request.trip.start_date is None and second.request.trip.end_date is None
    third = chat(graph, 'khởi hành 20/12/2026, 2 người lớn, không có trẻ em', planning_call(
        change('trip.start_date', '2026-12-20'), change('travelers.adults', 2), change('travelers.children', 0)),
                 previous=second.run, composer=composer)
    assert not third.error and third.request.trip.end_date.isoformat() == '2026-12-21'
    assert not composer.requests


def test_bare_unknown_is_valid_for_a_single_legacy_date_question():
    from ai.orchestration.workflow_state import StateMachine
    from ai.planning.engine import CPSATPlanningEngine
    from ai.planning.validator import ItineraryValidator

    components = mock_components()
    components.planning_engine = CPSATPlanningEngine()
    components.validator = ItineraryValidator()
    graph = workflow(components)
    data = confirmed_trip_request()
    data['trip'].update(start_date=None, end_date=None, duration_days=2)
    previous = execute(workflow(components, stop_after='constraint_planner'), data)
    StateMachine(previous).issue_question(QuestionSpec('trip_request', ('trip.start_date',)),
                                          request=previous.outputs['request_parser'])
    assert previous.state.pending_fields == ['trip.start_date']
    question = previous.pending_questions[0]
    question.items = []
    restored = GraphRun.model_validate_json(previous.model_dump_json())
    turn = chat(graph, 'chưa biết', planning_call(change('trip.start_date', None, 'DECLINED')),
                previous=restored)
    assert not turn.error and turn.run.state.status == 'completed', turn.run.errors
    assert turn.run.answers_history[-1].declared_unknown_fields == ['trip.start_date']
    assert turn.request.trip.duration_days == 2 and not turn.run.pending_questions


def test_group_is_numbered_bounded_and_has_legacy_wire_compatibility():
    draft = prepare_question(QuestionSpec('trip_request', (*FIELDS, 'budget.amount')))
    assert [i.no for i in draft.items] == [1, 2, 3]
    assert draft.fields == [*FIELDS, 'budget.amount']
    assert draft.items[1].fields == ['travelers.adults', 'travelers.children']
    assert draft.question.splitlines() == [f'{i.no}. {i.text}' for i in draft.items]
    issued = attach_identity(draft, question_id=uuid4(), episode_id=uuid4(),
                             intent_snapshot='EXPLICIT', round=1)
    snapshot = issued.model_dump(mode='json')
    for change in [dict(fields=['trip.duration_days']), dict(items=list(reversed(snapshot['items']))),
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
    updated = execute(graph, edited, previous=restored, answer_raw='2. 0 trẻ em, 1. 3 ngày')
    assert updated.answers_history[-1].question_id == question.question_id
    assert updated.answers_history[-1].resolved_fields == ['trip.duration_days', 'travelers.children']
    assert updated.answers_history[-1].declared_unknown_fields == []
    assert updated.state.pending_fields == ['travelers.adults']
    assert updated.state.clarification_round == 2
    assert updated.pending_questions[0].question_id != question.question_id
    assert updated.pending_questions[0].question.startswith('1. ')


def start_batch(graph):
    """Restore a persisted pre-grouping question to exercise existing conversations."""
    data = confirmed_trip_request()
    data['trip'].update(start_date=None, duration_days=None)
    data['travelers'].update(adults=None, children=None)
    llm = MockLLMAdapter([planning_call()])
    composer = MockLLMAdapter([])
    first = chat(graph, 'Lập lịch', seed=TripRequest.model_validate(data), llm=llm, composer=composer)
    assert first.tool_status == 'NEEDS_INPUT' and first.run.pending_questions[0].fields == list(FIELDS)
    assert first.reply.endswith(first.run.pending_questions[0].question)
    assert len(llm.requests) == 1 and not composer.requests
    restored = GraphRun.model_validate_json(first.run.model_dump_json())
    legacy = restored.pending_questions[0].model_dump()
    legacy['items'] = [dict(no=no, fields=[path], text=LABELS[path])
                       for no, path in enumerate(FIELDS, 1)]
    legacy['question'] = '\n'.join(f"{item['no']}. {item['text']}" for item in legacy['items'])
    restored.pending_questions[0] = PendingQuestion.model_validate(legacy)
    return restored


@pytest.mark.parametrize('raw, adults, children, declined', [
    ('1. chưa biết', None, None, ['trip.duration_days']),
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
        change('travelers.children', 0), change('trip.duration_days', None, 'DECLINED'),
        bindings=[dict(item_no=3, paths=['travelers.children'], evidence='0'),
                  dict(item_no=1, paths=['trip.duration_days'], evidence='chưa biết')]), previous=previous)
    question = turn.run.pending_questions[0]
    history = [dict(role='user', content='3. 0, 1. chưa biết'),
               dict(role='assistant', content='Đã ghi nhận.\n' + question.question)]
    context = TurnContext('2 người lớn', history, 'test', None, date(2026, 11, 4), previous=turn.run)
    model = context.model_input()
    assert model['history'] == [history[0], dict(role='assistant', content='Đã ghi nhận.')]
    assert history[-1]['content'].endswith(question.question)
    assert model['active_question']['items'][0]['fields'] == ['travelers.adults']
    assert model['previous_request']['travelers']['children'] == 0
    assert model['previous_request']['meta']['field_decisions']['trip.duration_days'] == 'DECLINED'
    assert context.request.meta.raw_prompt == '3. 0, 1. chưa biết'


@pytest.mark.parametrize('order', list(permutations([1, 2, 3])) + [(3, 1), (2,), (3,)])
def test_chat_answers_bind_to_items_independently_of_order(order):
    graph = workflow()
    previous = start_batch(graph)
    q = previous.pending_questions[0]
    raw = ['14/11/2026', '2 người lớn', '0']
    values = [3, 2, 0]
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


def test_numbered_quote_can_stop_before_an_extra_preference():
    from ai.orchestration.clarification_answers import validate_bindings
    from ai.orchestration.orchestrator_contracts import PlanTripArgs

    legacy = prepare_question(QuestionSpec('trip_request', FIELDS)).model_dump()
    legacy['items'] = [dict(no=no, fields=[path], text=LABELS[path]) for no, path in enumerate(FIELDS, 1)]
    legacy['question'] = '\n'.join(f"{item['no']}. {item['text']}" for item in legacy['items'])
    question = attach_identity(PendingQuestion.model_validate(legacy),
        question_id=uuid4(), episode_id=uuid4(), intent_snapshot='EXPLICIT', round=1)
    text = '1. 3 ngày, 2. 2 người lớn, 3. 0 trẻ em. Nhịp độ tham quan thì tôi chưa chốt.'
    values = [3, 2, 0]
    quotes = ['1. 3 ngày', '2. 2 người lớn', '3. 0 trẻ em.']
    bindings = [dict(item_no=i+1, paths=[path], evidence=quotes[i]) for i, path in enumerate(FIELDS)]
    changes = [change(path, value) for path, value in zip(FIELDS, values)]
    args = PlanTripArgs(action='itinerary_planning', bindings=bindings,
        changes=[*changes, change('preferences.pace', None, 'DECLINED')])
    original = args.model_dump()
    validate_bindings(question, args, text)
    assert args.model_dump() == original


def test_semantic_answers_without_numbers_use_verbatim_evidence():
    graph = workflow()
    previous = start_batch(graph)
    bindings = [dict(item_no=3, paths=['travelers.children'], evidence='không có trẻ em'),
                dict(item_no=2, paths=['travelers.adults'], evidence='2 người lớn')]
    result = chat(graph, 'không có trẻ em, đi 2 người lớn', planning_call(
        change('travelers.children', 0), change('travelers.adults', 2), bindings=bindings),
        previous=previous)
    assert result.run.state.pending_fields == ['trip.duration_days']
    assert result.run.answers_history[-1].resolved_fields == ['travelers.adults', 'travelers.children']


def test_traveler_group_accepts_multiple_values_and_reasks_only_missing_fields():
    graph = workflow()
    data = confirmed_trip_request()
    data['trip'].update(start_date=None, duration_days=None)
    data['travelers'].update(adults=None, children=None)
    first = chat(graph, 'Lập lịch', planning_call(), seed=TripRequest.model_validate(data))
    question = first.run.pending_questions[0]
    assert [item.fields for item in question.items] == [['trip.duration_days'], ['travelers.adults', 'travelers.children']]
    restored = GraphRun.model_validate_json(first.run.model_dump_json())
    partial = chat(graph, '2. 2 người lớn', planning_call(change('travelers.adults', 2),
        bindings=[dict(item_no=2, paths=['travelers.adults'], evidence='2 người lớn')]), previous=restored)
    assert not partial.error and partial.request.travelers.children is None
    assert partial.run.pending_questions[0].fields == ['trip.duration_days', 'travelers.children']
    assert partial.run.pending_questions[0].items[1].fields == ['travelers.children']
    both = chat(graph, '2. 2 người lớn và 0 trẻ em', planning_call(
        change('travelers.adults', 2), change('travelers.children', 0),
        bindings=[dict(item_no=2, paths=['travelers.adults', 'travelers.children'],
                       evidence='2 người lớn và 0 trẻ em')]), previous=restored)
    assert not both.error
    assert both.run.pending_questions[0].fields == ['trip.duration_days']
    assert both.run.answers_history[-1].resolved_fields == ['travelers.adults', 'travelers.children']


def test_budget_group_accepts_currency_in_same_binding_without_rewriting_output():
    from ai.orchestration.clarification_answers import validate_bindings
    from ai.orchestration.orchestrator_contracts import PlanTripArgs

    question = attach_identity(prepare_question(QuestionSpec('trip_request', ('budget.amount', 'budget.scope'))),
        question_id=uuid4(), episode_id=uuid4(), intent_snapshot='EXPLICIT', round=1)
    assert len(question.items) == 1
    assert question.items[0].fields == ['budget.amount', 'budget.scope']
    args = PlanTripArgs(action='itinerary_planning', changes=[
        change('budget.amount', 10000000), change('budget.currency', 'VND'), change('budget.scope', 'group')],
        bindings=[dict(item_no=1, paths=['budget.amount', 'budget.currency', 'budget.scope'],
                       evidence='10 triệu đồng cho cả nhóm')])
    original = args.model_dump()
    validate_bindings(question, args, '10 triệu đồng cho cả nhóm')
    assert args.model_dump() == original
    args.bindings[0].paths.append('travelers.adults')
    with pytest.raises(ValueError, match='issued field'):
        validate_bindings(question, args, '10 triệu đồng cho cả nhóm')


@pytest.mark.parametrize('together', [True, False])
def test_trip_answers_keep_extra_dates_and_interests_across_reload(together):
    components = mock_components()
    components.destination_agent = ExplicitDestinationAgent()
    graph = workflow(components, execute_handoff=True)
    data = confirmed_trip_request()
    data['trip'].update(start_date=None, end_date=None, duration_days=3)
    data['travelers'].update(adults=None, children=None)
    data['preferences'].update(transport_modes=None, pace=None, interests=['thư giãn, giảm stress'])
    data['budget'].update(amount=None, scope=None)
    first = chat(graph, 'Lập lịch', planning_call(), seed=TripRequest.model_validate(data))
    dates = 'Tôi khởi hành ngày 15/01/2027, đi 3 ngày đến hết 17/01/2027.'
    counts = 'Có 2 người lớn, không có trẻ em.'
    transport = 'Di chuyển bằng ô tô.'
    second = chat(graph, f'{dates} 1. {counts} 2. {transport}', planning_call(
        change('trip.start_date', '2027-01-15'), change('trip.end_date', '2027-01-17'),
        change('travelers.adults', 2), change('travelers.children', 0),
        change('preferences.transport_modes', ['car']), bindings=[
            dict(item_no=1, paths=['travelers.adults', 'travelers.children'], evidence=counts),
            dict(item_no=2, paths=['preferences.transport_modes'], evidence=transport)]), previous=first.run)
    assert not second.error
    restored = GraphRun.model_validate_json(second.run.model_dump_json())
    assert restored.answers_history[-1].resolved_fields == ['travelers.adults', 'travelers.children', 'preferences.transport_modes']
    assert [item.fields for item in restored.pending_questions[0].items] == [
        ['budget.amount', 'budget.scope'], ['preferences.pace']]
    assert second.request.trip.end_date.isoformat() == '2027-01-17'
    assert second.request.meta.field_sources['trip.end_date'] == 'user'

    budget = 'Ngân sách chưa chốt, tính cho cả nhóm.'
    changes = [change('budget.amount', None, 'DECLINED'), change('budget.scope', 'whole_trip')]
    bindings = [dict(item_no=1, paths=['budget.amount', 'budget.scope'], evidence=budget)]
    if not together:
        partial = chat(graph, '1. ' + budget, planning_call(*changes, bindings=bindings), previous=restored)
        assert partial.run.pending_questions[0].fields == ['preferences.pace']
        restored = partial.run
        changes, bindings = [], []
    text = 'Tôi muốn đi thư thả, ưu tiên nghỉ ngơi, ngắm thiên nhiên và cà phê, không xếp quá dày.'
    interests = ['thư giãn, giảm stress', 'nghỉ ngơi', 'ngắm thiên nhiên', 'cà phê']
    reply = f'1. {budget} 2. {text}' if together else '1. ' + text
    final = chat(graph, reply, planning_call(*changes,
        change('preferences.pace', 'relaxed'),
        change('preferences.interests', interests),
        change('preferences.taxonomy_interests', [
            dict(text=i, query=i, origin='explicit', service_tags=['cafe'] if i == 'cà phê' else [])
            for i in interests]), bindings=[*bindings,
            dict(item_no=2 if together else 1, paths=['preferences.pace', 'preferences.interests'], evidence=text)]),
        previous=restored)
    assert final.run.answers_history[-1].resolved_fields == (
        ['budget.scope', 'preferences.pace'] if together else ['preferences.pace'])
    assert final.request.preferences.interests == interests
    assert final.request.preferences.pace == 'relaxed'
    assert final.request.meta.field_decisions['budget.amount'] == 'DECLINED'
    assert not final.request.missing_fields


@pytest.mark.parametrize('covered_days', [1, 3])
def test_chat_collects_interests_and_only_asks_pace_for_uncovered_days(covered_days):
    graph = workflow(execute_handoff=True)
    data = confirmed_trip_request()
    data['budget'].update(amount=None, scope=None)
    data['preferences'].update(pace=None, interests=None)
    data['daily_preferences'] = [dict(data['daily_preferences'][0], day=n, pace_override='relaxed')
                                 for n in range(1, covered_days + 1)]
    turn = chat(graph, 'Lập lịch', planning_call(), seed=TripRequest.model_validate(data))
    groups = [item.fields for item in turn.run.pending_questions[0].items]
    expected = [['budget.amount', 'budget.scope']]
    if covered_days < 3:
        expected.append(['preferences.pace'])
    assert groups == [*expected, ['preferences.interests']]


@pytest.mark.parametrize('paths', [
    ['trip.end_date'], ['trip.duration_days', 'travelers.adults'],
    ['trip.duration_days', 'destination.city'], ['trip.duration_days', 'preferences.pace'],
])
def test_extra_fields_require_an_answer_and_cannot_claim_other_items(paths):
    from ai.orchestration.clarification_answers import InvalidAnswer, validate_bindings
    from ai.orchestration.orchestrator_contracts import PlanTripArgs

    question = attach_identity(prepare_question(QuestionSpec('trip_request', FIELDS)),
        question_id=uuid4(), episode_id=uuid4(), intent_snapshot='EXPLICIT', round=1)
    args = PlanTripArgs(action='itinerary_planning', changes=[
        change('trip.start_date', '2027-01-15'), change('trip.end_date', '2027-01-17'),
        change('travelers.adults', 2), change('destination.city', 'Đà Lạt')],
        bindings=[dict(item_no=1, paths=paths, evidence='15/01 đến 17/01'),
                  dict(item_no=2, paths=['travelers.adults'], evidence='2 người lớn')])
    with pytest.raises(InvalidAnswer, match='issued field'):
        validate_bindings(question, args, '1. 15/01 đến 17/01, 2. 2 người lớn')


def test_collection_limit_counts_groups_and_preserves_custom_confirmation():
    fields = (*FIELDS, 'budget.amount', 'budget.scope', 'preferences.pace')
    question = prepare_question(QuestionSpec('trip_request', fields))
    assert len(question.items) == 3
    assert question.items[1].fields == ['travelers.adults', 'travelers.children']
    assert question.items[2].fields == ['budget.amount', 'budget.scope']
    assert 'preferences.pace' not in question.fields
    custom = prepare_question(QuestionSpec('trip_request', ('budget.amount', 'budget.scope'),
                                           wording='Bạn đồng ý ngân sách này không?'))
    assert len(custom.items) == 1 and custom.items[0].text == 'Bạn đồng ý ngân sách này không?'


@pytest.mark.parametrize('remaining', [1, 2, 3, 4])
def test_chat_fills_each_batch_and_defers_only_the_fourth_group(remaining):
    components = mock_components()
    components.destination_agent = ExplicitDestinationAgent()
    graph = workflow(components, execute_handoff=True)
    data = confirmed_trip_request()
    data['budget'].update(amount=None, scope=None)
    if remaining >= 2:
        data['preferences']['transport_modes'] = None
    if remaining >= 3:
        data['travelers'].update(adults=None, children=None)
    if remaining == 4:
        data['trip'].update(start_date=None, end_date=None, duration_days=None)
    first = chat(graph, 'Lập lịch', planning_call(), seed=TripRequest.model_validate(data))
    assert not first.error
    question = first.run.pending_questions[0]
    assert len(question.items) == min(remaining, 3)
    if remaining < 4:
        assert question.items[-1].fields == ['budget.amount', 'budget.scope']
        return
    assert [item.fields for item in question.items] == [
        ['trip.duration_days'], ['travelers.adults', 'travelers.children'], ['preferences.transport_modes']]
    restored = GraphRun.model_validate_json(first.run.model_dump_json())
    next_turn = chat(graph, '1. 3 ngày, 2. 2 người lớn và 0 trẻ em, 3. ô tô',
        planning_call(change('trip.duration_days', 3), change('travelers.adults', 2),
            change('travelers.children', 0), change('preferences.transport_modes', ['car']),
            bindings=[dict(item_no=1, paths=['trip.duration_days'], evidence='3 ngày'),
                      dict(item_no=2, paths=['travelers.adults', 'travelers.children'],
                           evidence='2 người lớn và 0 trẻ em'),
                      dict(item_no=3, paths=['preferences.transport_modes'], evidence='ô tô')]),
        previous=restored)
    assert not next_turn.error
    followup = next_turn.run.pending_questions[0]
    assert len(followup.items) == 1 and followup.items[0].fields == ['budget.amount', 'budget.scope']
    assert next_turn.run.state.clarification_round == first.run.state.clarification_round + 1
