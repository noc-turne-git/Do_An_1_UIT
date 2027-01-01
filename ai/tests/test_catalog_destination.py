import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from ai.agents.destination.agent import AreaRanking, CatalogDestinationAgent
from ai.agents.llm import MockLLMAdapter
from ai.workflows.turns import DestinationConsultation, StaleTurn
from ai.config import AISettings
from ai.workflows.request_updates import Change, RequestPatch, apply_changes
from ai.schemas.runtime import AgentResult, AgentStatus
from shared.contracts import TripRequest
from shared.errors import ApplicationError
from test_destination_resolution import request
from test_turn_processing import TurnStore, turn
from orchestrator_support import chat, change, planning_call, finish
from ai.workflows.clarification.clarification_questions import render_question
from test_graph_workflow import workflow
from ai.workflows.planning.graph_workflow import LangGraphOrchestrator
from ai.workflows.planning.mock_workflow import fixture, mock_components


class Catalog:
    async def list_areas(self):
        return ["da_lat", "nha_trang", "hoi_an"]


def resolver(monkeypatch, ranked):
    import ai.agents.destination.agent as module

    harness = AsyncMock()
    harness.run.return_value = AgentResult(status=AgentStatus.SUCCESS, events=[],
        output=AreaRanking(ranked_areas=[{"area_id": key, "reason": "Hợp sở thích"} for key in ranked]))
    monkeypatch.setattr(module, "create_agent_harness", lambda *args: harness)
    agent = CatalogDestinationAgent(AISettings(), Catalog())
    return agent, harness


def recommendation(*ids, action='none', call_id='offer'):
    return dict(kind='tools', tool_calls=[dict(name='recommend_destination', id=call_id,
        arguments=dict(changes=[change('trip.duration_days', 3)], destination_action=action,
                       ranked_areas=[dict(area_id=key, reason='Đi chơi nhẹ nhàng') for key in ids]))])


def test_greeting_uses_one_llm_and_never_reads_the_catalog():
    components = mock_components()
    catalog = AsyncMock()
    catalog.list_areas.side_effect = AssertionError('Greeting must not read catalog')
    components.destination_agent = CatalogDestinationAgent(AISettings(_env_file=None), catalog)
    reply = 'Chào bạn! Mình có thể giúp bạn lên kế hoạch du lịch.'
    llm = MockLLMAdapter([dict(kind='final', output=dict(kind='conversation', response_instruction='chào hỏi', reply=reply))])
    composer = MockLLMAdapter([])
    result = chat(workflow(components), 'hello, bạn giúp gì được', llm=llm, composer=composer)
    assert result.reply == reply and result.run is None and result.error is None
    assert len(llm.requests) == 1 and not composer.requests
    catalog.list_areas.assert_not_awaited()


def test_recommendation_verifies_live_catalog_and_retries_without_replacing_the_ranking():
    components = mock_components()
    catalog = AsyncMock()
    catalog.list_areas.return_value = ['hoi_an']
    components.destination_agent = CatalogDestinationAgent(AISettings(_env_file=None), catalog)
    llm = MockLLMAdapter([recommendation('da_lat'), recommendation('hoi_an', call_id='repair')])
    result = chat(workflow(components), 'Đi đâu?', llm=llm)
    assert result.consultation.question.options[0].option_id == 'hoi_an'
    assert len(llm.requests) == 2 and catalog.list_areas.await_count == 2
    assert llm.requests[1].messages[-2]['tool_calls'][0]['arguments']['ranked_areas'][0]['area_id'] == 'da_lat'


def test_consultation_round_trip_and_direct_choice_without_planning(monkeypatch):
    components = mock_components()
    components.destination_agent, ranker = resolver(monkeypatch, [])
    graph = workflow(components)
    llm = MockLLMAdapter([recommendation('da_lat', 'hoi_an')])
    first = chat(graph, 'Đi đâu 3 ngày?', llm=llm)
    assert first.run is None and first.tool_status == 'NEEDS_INPUT'
    assert len(llm.requests) == 1
    state = DestinationConsultation.model_validate_json(first.consultation.model_dump_json())
    refs = dict(seed=first.request, consultation=state, episode_id=state.episode_id,
                question_id=state.question.question_id)
    with pytest.raises(StaleTurn):
        chat(graph, 'Huế', destination_option_id='hue', **refs)
    direct = MockLLMAdapter([])
    choice = chat(graph, 'Đà Lạt', destination_option_id='da_lat', llm=direct, **refs)
    assert not direct.requests and choice.run is None
    assert choice.tool_status == 'DESTINATION_RESOLVED' and choice.consultation.question is None
    assert choice.consultation.resolved.selected_candidate_id == 'da_lat'
    assert choice.request.trip.duration_days == 3
    plan = chat(graph, 'Lên lịch nhé', planning_call(), seed=choice.request, consultation=choice.consultation)
    assert plan.run.itinerary_requested and plan.request.destination.city == 'Đà Lạt'
    assert plan.run.pending_questions[0].kind == 'trip_request'
    ranker.run.assert_not_awaited()


def test_consultation_rejects_repeated_options_and_accepts_combined_planning(monkeypatch):
    components = mock_components()
    components.destination_agent, ranker = resolver(monkeypatch, [])
    graph = workflow(components)
    first = chat(graph, 'Đi đâu?', recommendation('da_lat'))
    llm = MockLLMAdapter([recommendation('da_lat', action='suggest_again'),
                          recommendation('hoi_an', action='suggest_again', call_id='repair')])
    second = chat(graph, 'Chỗ khác', seed=first.request, consultation=first.consultation, llm=llm)
    assert len(llm.requests) == 2
    assert second.consultation.question.options[0].option_id == 'hoi_an'
    assert len(second.consultation.conversation.candidate_batches) == 2
    assert first.consultation.question.options[0].option_id == 'da_lat'
    with pytest.raises(StaleTurn):
        chat(graph, 'Đà Lạt', seed=second.request, consultation=second.consultation,
             question_id=first.consultation.question.question_id, episode_id=first.consultation.episode_id)
    plan = chat(graph, 'A, lên lịch nhé', planning_call(selected_option_id='hoi_an',
        bindings=[dict(item_no=1, paths=['destination.city'], evidence='A')]),
        seed=second.request, consultation=second.consultation, episode_id=second.consultation.episode_id,
        question_id=second.consultation.question.question_id)
    assert plan.run.itinerary_requested and plan.request.destination.city == 'Hội An'
    assert plan.run.pending_questions[0].kind == 'trip_request'
    ranker.run.assert_not_awaited()


def test_explicit_alias_and_unknown_city_are_checked_against_database_scope(monkeypatch):
    agent, harness = resolver(monkeypatch, [])
    data = request("EXPLICIT")
    data["destination"]["city"] = "Dalat"
    result = asyncio.run(agent.select(TripRequest.model_validate(data)))
    assert result.selected_region.city == "Đà Lạt"
    data["destination"]["city"] = "Atlantis"
    assert asyncio.run(agent.select(TripRequest.model_validate(data))).selection_status == "no_valid_candidate"
    harness.run.assert_not_awaited()


def test_delegation_filters_exclusions_and_passes_trip_profile(monkeypatch):
    agent, harness = resolver(monkeypatch, ["hoi_an"])
    data = request("DELEGATE_SELECTION")
    data["destination"]["avoid_places"] = ["Dalat"]
    data["additional_constraints"] = [
        {"type": "avoid_region", "description": "Không đi Nha Trang.", "is_hard": True}]
    result = asyncio.run(agent.select(TripRequest.model_validate(data)))
    assert result.selected_region.city == "Hội An"
    context = harness.run.await_args.args[1].input_data
    assert list(context["eligible_areas"]) == ["hoi_an"]
    assert context["trip_request"]["budget"]["amount"] == data["budget"]["amount"]
    assert context["trip_request"]["trip"]["duration_days"] == data["trip"]["duration_days"]


@pytest.mark.parametrize("ranked", [["da_lat"], ["invented"], ["hoi_an", "hoi_an"]])
def test_ranker_cannot_introduce_excluded_unknown_or_duplicate_ids(monkeypatch, ranked):
    agent, _ = resolver(monkeypatch, ranked)
    data = request("DELEGATE_SELECTION")
    data["destination"]["avoid_places"] = ["Đà Lạt"]
    with pytest.raises(ApplicationError) as caught:
        asyncio.run(agent.select(TripRequest.model_validate(data)))
    assert caught.value.code == "llm_output_invalid"


def test_no_suitable_rank_has_no_fixture_replacement(monkeypatch):
    agent, _ = resolver(monkeypatch, [])
    result = asyncio.run(agent.select(TripRequest.model_validate(request("DELEGATE_SELECTION"))))
    assert result.selection_status == "no_valid_candidate"
    assert result.selected_region is None


def test_unknown_destination_can_offer_catalog_choices_without_a_shortlist(monkeypatch):
    agent, _ = resolver(monkeypatch, ["hoi_an", "nha_trang"])
    components = mock_components()
    components.destination_agent = agent
    graph = workflow(components, persistence=TurnStore())
    first = turn(graph, TripRequest.model_validate(request("USER_UNKNOWN")))
    result = first.run
    assert result.outputs["destination_agent"].selection_status == "needs_user_choice"
    assert result.pending_questions[0].kind == "destination_choice"
    assert [option.city for option in result.pending_questions[0].options] == ["Hội An", "Nha Trang"]
    reply = render_question(result.pending_questions[0])
    assert "A. **Hội An**" in reply and "B. **Nha Trang**" in reply


def city_edit(value, city):
    return apply_changes(value, RequestPatch(changes=[
        Change(path="destination.city", value_json=json.dumps(city), decision="SPECIFIED")]))


def test_catalog_delegation_preserves_the_issued_candidate_identity(monkeypatch):

    agent, harness = resolver(monkeypatch, ["hoi_an", "nha_trang"])
    components = mock_components()
    components.destination_agent = agent
    graph = LangGraphOrchestrator(components, defaults=fixture("planner_defaults"),
                                  persistence=TurnStore(), stop_after="destination_agent")
    first = turn(graph, TripRequest.model_validate(request("USER_UNKNOWN"))).run
    option = first.pending_questions[0].options[0]
    harness.run.return_value.output = AreaRanking(ranked_areas=[
        {"area_id": "hoi_an", "reason": "Hợp sở thích"}])
    result = chat(graph, "Bạn chọn giúp mình", planning_call(
        action='selection_delegation', destination_action='delegate'), finish(), previous=first).run

    assert not result.errors
    assert not result.pending_questions
    assert "constraint_planner" not in result.visits
    selected = result.outputs["destination_agent"]
    assert selected.destination_source == "AGENT_DELEGATED"
    assert selected.selected_candidate_id == option.candidate_id
    assert selected.selected_region.city == option.city
    assert selected.selection_reason == "Hợp sở thích"


def test_selection_reasons_never_name_the_database(monkeypatch):
    agent, _ = resolver(monkeypatch, ["hoi_an"])
    chosen = asyncio.run(agent.select(TripRequest.model_validate(request("EXPLICIT"))))
    assert chosen.selection_reason == "Điểm đến có trong danh mục được hỗ trợ."
    offered = asyncio.run(agent.select(TripRequest.model_validate(request("USER_UNKNOWN"))))
    assert offered.selection_reason == "Hợp sở thích"


def test_city_edit_discards_stale_geography():
    data = request("EXPLICIT")
    data["destination"].update(city="Đà Lạt", province="Lâm Đồng", country="Việt Nam",
                               candidate_cities=["Đà Lạt"])
    data["meta"]["field_sources"]["destination.province"] = "user"
    updated = city_edit(TripRequest.model_validate(data), "Hội An")
    assert updated.destination.city == "Hội An"
    assert updated.destination.province is None
    assert not updated.destination.candidate_cities
    assert "destination.province" not in updated.meta.field_sources


def test_patch_records_hard_daily_window_for_time_planner():
    from ai.planning.constraint_planner import DeterministicConstraintPlanner, PlannerDefaults

    data = request("EXPLICIT")
    day = data["daily_preferences"][0] | {
        "day": 1, "activity_start": "09:00", "activity_end": "16:00", "return_by": None}
    parsed = apply_changes(TripRequest.model_validate(data), RequestPatch(changes=[
        Change(path="daily_preferences", value_json=json.dumps([day]), decision="SPECIFIED")]))
    edited = apply_changes(parsed, RequestPatch(changes=[
        Change(path="daily_preferences.0.activity_start", value_json='"09:30"', decision="SPECIFIED")]))
    result = DeterministicConstraintPlanner().plan(edited, PlannerDefaults.model_validate(fixture("planner_defaults")))
    window = result.days[0].activity_window
    assert (window.start.value, window.end.value) == ("09:30", "16:00")
    assert window.start.is_hard and window.end.is_hard


def test_text_confirmation_checks_snapshot_and_does_not_rank_again(monkeypatch):

    agent, harness = resolver(monkeypatch, ["nha_trang", "da_lat"])
    data = request("USER_UNKNOWN")
    data["destination"]["candidate_cities"] = ["Đà Lạt", "Nha Trang"]
    components = mock_components()
    components.destination_agent = agent
    graph = workflow(components, persistence=TurnStore())
    first = turn(graph, TripRequest.model_validate(data)).run
    assert first.pending_questions[0].kind == "destination_choice"

    option = first.pending_questions[0].options[0]
    result = chat(graph, "Mình chốt Nha Trang", planning_call(action='destination_selection',
        selected_option_id=option.option_id), finish(), previous=first).run
    selected = result.outputs["destination_agent"]
    assert selected.selected_region.city == "Nha Trang"
    assert selected.selection_method == "USER_CHOICE"
    assert selected.selected_candidate_id == option.candidate_id
    assert not result.pending_questions
    assert result.answers_history[-1].selected_option_id == option.option_id
    assert harness.run.await_count == 1


def test_place_checkpoint_rebuilds_handoff_and_never_runs_budget_on_edit(monkeypatch):
    from ai.agents.recommendation.agent import RecommendationResult
    from shared.contracts import RecommendationReport

    agent, _ = resolver(monkeypatch, [])
    data = request("EXPLICIT")
    data["trip"]["timezone"] = None
    components = mock_components()
    components.destination_agent = agent
    report = RecommendationReport(exhausted=True, request_count=0, request_limit=0,
                                  pool_size=0, quotas={}, exhausted_groups=[], warnings=[])
    components.place_agent.find = AsyncMock(return_value=RecommendationResult([], report))
    components.budget_module.estimate = AsyncMock(side_effect=AssertionError("budget called"))
    graph = LangGraphOrchestrator(components, defaults=fixture("planner_defaults"),
                                  require_destination_timezone=True, stop_after="place_agent")
    first = turn(graph, TripRequest.model_validate(data)).run

    second = chat(graph, "Đổi sang Hội An", planning_call(change('destination.city', 'Hội An')),
                  previous=first).run
    assert second.outputs["destination_agent"].selected_region.city == "Hội An"
    assert second.outputs["request_parser"].trip.timezone == "Asia/Ho_Chi_Minh"
    assert "place_agent" in second.outputs and "budget_module" not in second.visits
    assert components.place_agent.find.await_count == 2
    handoff, destination, times = components.place_agent.find.await_args.args
    assert handoff.destination.city == destination.selected_region.city == "Hội An"
    assert times.days[0].date == handoff.trip.start_date
    components.budget_module.estimate.assert_not_awaited()


def test_edit_after_unavailable_destination_keeps_workflow_and_new_turn_edits(monkeypatch):

    agent, _ = resolver(monkeypatch, [])
    data = request("EXPLICIT")
    data["destination"]["city"] = "Atlantis"
    components = mock_components()
    components.destination_agent = agent
    graph = LangGraphOrchestrator(components, defaults=fixture("planner_defaults"),
                                  stop_after="destination_agent")
    failed = turn(graph, TripRequest.model_validate(data)).run
    assert failed.state.status == "awaiting_relaxation"

    resumed = chat(graph, "Đổi sang Hội An để chụp ảnh", planning_call(
        change('destination.city', 'Hội An'), change('preferences.interests', ['photography']),
        change('preferences.taxonomy_interests', [dict(text='photography', taxonomy_ids=['photo_spot'],
                                                      origin='explicit', query='địa điểm chụp ảnh')])),
        previous=failed).run
    assert resumed.state.request_id == failed.state.request_id
    assert resumed.outputs["destination_agent"].selected_region.city == "Hội An"
    assert resumed.outputs["request_parser"].preferences.interests == ["photography"]
    assert failed.outputs["request_parser"].destination.city == "Atlantis"


def test_catalog_ranker_can_retry_ineligible_id_once(monkeypatch):
    from ai.agents.llm import MockLLMAdapter
    from ai.agents.runtime.harness import AgentHarness

    def ranking(key):
        return dict(kind='final', output=dict(ranked_areas=[dict(area_id=key, reason='Hợp sở thích')]))

    llm = MockLLMAdapter([ranking('outside'), ranking('hoi_an')])
    monkeypatch.setattr('ai.agents.destination.agent.create_agent_harness', lambda *_: AgentHarness(llm))
    agent = CatalogDestinationAgent(AISettings(_env_file=None), Catalog())
    result = asyncio.run(agent.select(TripRequest.model_validate(request('USER_UNKNOWN'))))
    assert result.candidate_regions[0].candidate_id == 'hoi_an'
    assert len(llm.requests) == 2
    feedback = llm.requests[1].messages[-1]['content']
    assert feedback['previous_output'] == ranking('outside')['output']
    assert 'eligible' in feedback['issues'][0]['msg']
