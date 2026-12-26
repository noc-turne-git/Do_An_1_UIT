"""Analysis of an accepted itinerary: measurements, missing artifacts and the read-only chat path."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from pydantic import ValidationError

from ai.agents.llm import MockLLMAdapter
from ai.config import AISettings
from ai.planning.itinerary_analysis import ItineraryEvidence, analyze
from ai.planning.validator import ItineraryValidator
from ai.schemas.analysis_tools import AnalyzeItineraryArgs
from ai.schemas.place_contracts import PlaceReference
from ai.tools.itinerary.analyze_itinerary import AnalyzeItineraryTool, accepted_evidence
from ai.workflows.planning.itinerary_edit import ItineraryEdit, snapshot_accepted
from orchestrator_support import chat, finish, planning_call
from shared.contracts import CostRange, Itinerary
from test_graph_workflow import workflow
from test_itinerary_modification import graph_data, short_solves, slots, trip, visits  # noqa: F401

ALL = ['overview', 'suitability', 'explanation']


def codes(notes):
    return {note.code for note in notes}


def args(*focuses, **values):
    return AnalyzeItineraryArgs(focuses=list(focuses) or ['overview'], answer_focus='Câu hỏi', **values)


def run_tool(previous, request, *, refs=(), earlier=None):
    context = SimpleNamespace(previous=previous, place_refs=refs, earlier_itinerary=earlier)
    return asyncio.run(AnalyzeItineraryTool(context).execute(request))


def call(*focuses, call_id='a1', **values):
    return dict(kind='tools', tool_calls=[dict(id=call_id, name='analyze_itinerary', arguments=dict(
        focuses=list(focuses) or ['overview'], answer_focus='Ngày 2 có dày không?', **values))])


def replaced(evidence, **changes):
    return ItineraryEvidence(**{**evidence.__dict__, **changes})


def activity(place, kind, start, end, cost, *, status='ESTIMATED', travel=10):
    return dict(place_id=place, types=[], arrival_time=start, start_time=start, departure_time=end, kind=kind,
                travel_minutes_from_previous=travel, price_status=status,
                estimated_total_cost=None if cost is None else dict(min=cost, max=cost))


@pytest.fixture
def stored():
    """Two days as an old receipt keeps them: an itinerary and names, without planning artifacts."""
    days = [
        dict(day=1, date=None, price_status='ESTIMATED', day_total_cost=dict(min=1100, max=1100),
             start_location_id='__VIRTUAL_START__', end_location_id='hotel', return_travel_minutes=5, return_time='13:05',
             activities=[activity('museum', 'visit', '09:00', '10:00', 60, travel=None),
                         activity('hotel', 'check_in', '10:10', '10:30', 1000),
                         activity('diner', 'meal', '12:00', '13:00', 40)]),
        dict(day=2, date=None, price_status='ESTIMATED', day_total_cost=dict(min=300, max=300), start_location_id='hotel',
             end_location_id='__VIRTUAL_END__', activities=[activity('diner', 'meal', '11:00', '12:00', 300, travel=45)]),
    ]
    itinerary = Itinerary.model_validate(dict(
        trip_id='00000000-0000-4000-8000-000000000001', status='feasible', currency='VND', days=days,
        summary=dict(total_scheduled_places=4, total_cost=dict(min=1400, max=1400), price_status='ESTIMATED',
                     total_travel_minutes=70, objective_value=0, summary_message='ok'),
        dropped_places=[], relaxation_suggestions=[], selected_hotel_id='hotel', hotel_nights=1,
        diagnostics=dict(solver_status='feasible', optimality_proven=True, unsatisfied_constraints=[], warnings=[]),
        budget_cost_categories=['food', 'accommodation', 'attraction_tickets']))
    return ItineraryEvidence(itinerary=itinerary, itinerary_id='old', source='history', budget_vnd=2000,
                             names={'museum': 'Bảo tàng', 'hotel': 'Khách sạn', 'diner': 'Quán ăn'})


def test_costs_split_by_category_and_rank_days_without_lodging(stored):
    facts, findings, _, limits = analyze(stored, ['budget'])
    cost = facts.cost
    shares = {row.category: (row.known_cost.max, row.percent_of_total, row.percent_of_budget) for row in cost.categories}
    assert shares == {'attraction_tickets': (60, 4.3, 3.0), 'accommodation': (1000, 71.4, 50.0), 'food': (340, 24.3, 17.0)}
    # Day 1 is larger only because the whole stay is charged at check-in.
    assert [row.total.max for row in cost.days] == [1100, 300] and cost.most_expensive_days_excluding_lodging == [2]
    assert (cost.remaining_budget, cost.percent_of_budget, cost.lodging.total.max) == (600, 70.0, 1000)
    assert codes(findings) == {'WITHIN_BUDGET'}
    assert {'LODGING_ON_CHECK_IN_DAY', 'COST_SCOPE', 'ESTIMATED_PRICES'} <= codes(limits)
    assert 'di chuyển' in next(note.message for note in limits if note.code == 'COST_SCOPE')


def test_cost_mismatch_warns_and_keeps_every_other_section(stored):
    broken = stored.itinerary.model_copy(deep=True)
    broken.summary.total_cost = CostRange(min=9, max=9)
    facts, findings, _, _ = analyze(replaced(stored, itinerary=broken), ['overview'])
    assert 'COST_MISMATCH' in codes(findings) and not facts.cost.reconciled
    assert facts.cost.total.max == 9, 'stored values are reported, never corrected'
    assert facts.cost.percent_of_budget is None and not facts.cost.most_expensive_days_excluding_lodging
    assert all(row.percent_of_total is None for row in facts.cost.categories)
    assert facts.route.total_known_travel_minutes == 70 and len(facts.density) == 2


def test_unknown_prices_are_counted_instead_of_becoming_zero(stored):
    data = stored.itinerary.model_dump(mode='json')
    data['days'][1]['activities'][0].update(estimated_total_cost=None, price_status='UNKNOWN')
    data['days'][1].update(day_total_cost=None, price_status='UNKNOWN')
    data['summary'].update(total_cost=None, price_status='UNKNOWN')
    facts, findings, _, _ = analyze(replaced(stored, itinerary=Itinerary.model_validate(data)), ['budget'])
    food = next(row for row in facts.cost.categories if row.category == 'food')
    assert (food.known_cost.max, food.unpriced_items) == (40, 1)
    assert facts.cost.total is None and facts.cost.remaining_budget is None
    assert codes(findings) == {'UNPRICED_ITEMS'} and facts.cost.reconciled


def test_categories_outside_the_total_are_labelled(stored):
    itinerary = stored.itinerary.model_copy(deep=True)
    itinerary.budget_cost_categories = ['food', 'attraction_tickets']
    itinerary.days[0].day_total_cost = CostRange(min=100, max=100)
    itinerary.summary.total_cost = CostRange(min=400, max=400)
    cost = analyze(replaced(stored, itinerary=itinerary), ['budget'])[0].cost
    lodging = next(row for row in cost.categories if row.category == 'accommodation')
    assert cost.reconciled and not lodging.included_in_total and lodging.percent_of_total is None
    assert cost.excluded_categories == ['accommodation', 'local_transport']


def test_open_endpoints_and_missing_artifacts_become_limitations(stored):
    facts, _, _, limits = analyze(stored, ALL)
    first, second = facts.route.days
    assert (first.known_travel_minutes, first.legs_without_time) == (25, 1)
    assert (second.known_travel_minutes, second.legs_without_time) == (45, 1)
    assert second.longest_leg.from_name == 'Khách sạn' and facts.route.most_travel_days == [2]
    assert all(row.versus_target is None for row in facts.density)
    assert {'OPEN_ENDPOINTS', 'DISTANCE_NOT_RECORDED', 'NO_PACE_TARGET', 'VALIDATION_NOT_AVAILABLE',
            'SELECTION_DATA_NOT_AVAILABLE', 'SOLVER_REASON_NOT_RECORDED', 'NO_CHILD_SUITABILITY_DATA',
            'NO_CHILDREN_RECORDED', 'EARLIER_ITINERARY'} <= codes(limits)


def test_day_filter_keeps_notes_of_that_day_and_trip_totals(trip):  # noqa: F811
    evidence = accepted_evidence(trip[3])
    facts, findings, suggestions, _ = analyze(evidence, ['improvement'], day=2)
    assert [day.day for day in facts.schedule] == [2] and len(facts.cost.days) == 3
    assert {note.day for note in [*findings, *suggestions]} <= {None, 2}


def test_measurements_agree_with_the_validator_of_the_same_version(trip):  # noqa: F811
    run = trip[3]
    expected = ItineraryValidator().check(run.final_result, run.solver_input).metrics['days']
    facts = analyze(accepted_evidence(run), ['overview'])[0]
    for actual, source in zip(facts.density, expected, strict=True):
        assert (actual.visits, actual.busy_minutes, actual.rest_minutes, actual.target_visits,
                actual.preferred_max_visits) == (source['visits'], source['busy_minutes'], source['rest_minutes'],
                                                 source['visit_target'], source['preferred_visit_max'])
    assert facts.cost.reconciled and facts.cost.total == run.final_result.summary.total_cost
    assert facts.route.total_known_travel_minutes == run.final_result.summary.total_travel_minutes


def test_busy_days_are_judged_only_by_the_saved_pace(trip):  # noqa: F811
    evidence = accepted_evidence(trip[3])
    planning = evidence.solver_input.model_copy(deep=True)
    day, count = next((d.day, n) for d in evidence.itinerary.days
                      if (n := sum(a.kind == 'visit' for a in d.activities)) >= 1)
    source = next(item for item in planning.time_constraints.days if item.day == day)
    source.visit_target = source.preferred_visit_max = count - 1
    facts, findings, suggestions, _ = analyze(replaced(evidence, solver_input=planning), ['density'], day=day)
    assert facts.density[day - 1].versus_target == 'above_preferred_max'
    assert 'TOO_MANY_VISITS' in codes(findings) and 'LIGHTEN_DAY' in codes(suggestions)


def test_selection_reports_evidence_without_a_reason(trip):  # noqa: F811
    run = trip[3]
    name = visits(run)[0][1]
    facts, _, _, limits = analyze(accepted_evidence(run), ['explanation'], place_id=name)
    row = facts.places[0]
    assert row.scheduled and row.in_candidate_pool and row.required_by_user is False
    assert 1 <= row.suitability_rank <= row.suitability_compared
    assert 'SOLVER_REASON_NOT_RECORDED' in codes(limits)
    dropped = next(place.place_id for place in run.final_result.dropped_places)
    assert not analyze(accepted_evidence(run), ['explanation'], place_id=dropped)[0].places[0].scheduled


def test_tool_never_reruns_planning_or_changes_the_run(trip, monkeypatch):  # noqa: F811
    run = trip[3]
    before = run.model_dump(mode='json')
    monkeypatch.setattr(ItineraryValidator, 'check', Mock(side_effect=AssertionError('validator must not run')))
    result = run_tool(run, args(*ALL))
    assert result.status == 'COMPLETED' and result.source == 'current'
    assert result.itinerary_id == str(run.state.artifacts.itinerary_id)
    assert run.model_dump(mode='json') == before


def test_open_edit_analyzes_the_itinerary_accepted_before_it(trip):  # noqa: F811
    run = trip[3].model_copy(deep=True)
    run.edit = ItineraryEdit(accepted=snapshot_accepted(run))
    run.outputs, run.final_result, run.solver_input, run.planning_outcome = {}, None, None, None
    run.state.status = 'clarifying'
    result = run_tool(run, args('overview'))
    assert result.source == 'before_edit' and 'EDIT_IN_PROGRESS' in codes(result.limitations)
    assert result.facts.cost.total == trip[3].final_result.summary.total_cost


def test_earlier_receipt_is_used_only_without_an_accepted_run(trip, stored):  # noqa: F811
    earlier = Mock(return_value=stored)
    assert run_tool(trip[3], args('budget'), earlier=earlier).source == 'current' and not earlier.called
    unfinished = chat(workflow(), 'Lập lịch', planning_call()).run
    assert run_tool(unfinished, args('budget'), earlier=earlier).source == 'history'
    assert run_tool(unfinished, args('budget'), earlier=lambda: None).status == 'NO_ITINERARY'


def test_day_and_place_questions_that_need_the_user(trip):  # noqa: F811
    run = trip[3]
    assert '3 ngày' in run_tool(run, args('density', day=5)).message
    scheduled = [name for _, name in visits(run)]
    ambiguous = run_tool(run, args('explanation', place_name='museum'))
    if len([name for name in scheduled if 'Museum' in name]) > 1:
        assert ambiguous.status == 'NEEDS_INPUT' and scheduled[0] in ambiguous.message
    missing = run_tool(run, args('explanation', place_name='Chợ Lạ'))
    assert missing.status == 'COMPLETED' and not missing.facts.places
    assert missing.limitations[0].code == 'PLACE_NOT_RECORDED'


def test_arguments_name_at_most_one_place():
    with pytest.raises(ValidationError):
        args('explanation', reference_id='a', place_name='b')
    with pytest.raises(ValidationError):
        AnalyzeItineraryArgs(focuses=[], answer_focus='q')


def test_chat_sends_verified_facts_to_the_existing_composer(trip):  # noqa: F811
    graph, _, _, run = trip
    before = run.model_dump(mode='json')
    graph.run_turn = AsyncMock(side_effect=AssertionError('planning must not run'))
    llm = MockLLMAdapter([call('density', day=2)])
    composer = MockLLMAdapter([dict(kind='final', output=dict(text='Ngày 2 vừa phải.'))])
    turn = chat(graph, 'Ngày 2 có dày không?', previous=run, llm=llm, composer=composer)
    assert (turn.reply, turn.tool_status, turn.error, turn.planning) == ('Ngày 2 vừa phải.', 'COMPLETED', None, False)
    assert len(llm.requests) == len(composer.requests) == 1
    sent = composer.requests[0].messages[-1]['content']
    sent = json.loads(sent) if isinstance(sent, str) else sent
    assert sent['purpose'] == 'itinerary_analysis' and sent['facts']['asked_day'] == 2
    assert {'findings', 'suggestions', 'limitations'} <= sent.keys() and 'itinerary_id' not in sent
    assert turn.run.model_dump(mode='json') == before and turn.request == run.outputs['request_parser']


def test_invalid_reference_returns_to_the_orchestrator_once(trip):  # noqa: F811
    graph, _, _, run = trip
    name = visits(run)[0][1]
    ref = PlaceReference(place_id=name, name=name, reference_id='itinerary:x:1:1', source='itinerary', day=1, position=1)
    bad = call('explanation', reference_id='nope')
    llm = MockLLMAdapter([bad, call('explanation', reference_id='itinerary:x:1:1', call_id='a2')])
    turn = chat(graph, 'Sao chọn chỗ này?', previous=run, llm=llm, place_refs=(ref,))
    assert turn.tool_status == 'COMPLETED' and [t['name'] for t in llm.requests[1].tools] == ['analyze_itinerary']
    composer = MockLLMAdapter([])
    failed = chat(graph, 'Sao chọn chỗ này?', bad, call('explanation', reference_id='nope', call_id='a2'),
                  previous=run, place_refs=(ref,), composer=composer)
    assert failed.error == 'INVALID_PLACE_BINDING' and not composer.requests and failed.run == run


def test_composer_failure_is_reported(trip):  # noqa: F811
    graph, _, _, run = trip
    turn = chat(graph, 'q', call('budget'), previous=run, composer=MockLLMAdapter([]))
    assert turn.error == 'COMPOSER_FAILED' and turn.run == run


def test_tool_is_offered_only_with_a_workflow():
    llm = MockLLMAdapter([finish('conversation')])
    chat(workflow(), 'Chào', llm=llm)
    assert 'analyze_itinerary' not in {tool['name'] for tool in llm.requests[0].tools}


def test_analysis_gets_the_regular_model_time_limit(trip, monkeypatch):  # noqa: F811
    import ai.orchestration.composer as module
    limits, create = [], module.create_agent_harness
    monkeypatch.setattr(module, 'create_agent_harness',
                        lambda definition, *a, **k: limits.append(definition.limits) or create(definition, *a, **k))
    settings = AISettings(_env_file=None)
    chat(trip[0], 'q', call('budget'), previous=trip[3], settings=settings)
    chat(trip[0], 'Xem lại', planning_call(action='read_result'), finish(), previous=trip[3], settings=settings)
    assert [item.timeout for item in limits] == [settings.llm_timeout_seconds, settings.composer_timeout_seconds]


def test_one_place_question_omits_the_unrelated_schedule(stored):
    facts = analyze(stored, ['explanation'], place_id='hotel')[0]
    assert facts.schedule == [] and facts.places[0].scheduled_at == ['Ngày 1 10:10–10:30 (check_in)']
