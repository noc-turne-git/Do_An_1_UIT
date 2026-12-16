import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from ai.agents.destination.agent import AreaRanking, CatalogDestinationAgent
from ai.config import AISettings
from ai.orchestration.request_parser import Change, ParserOutput, apply_changes
from ai.schemas.runtime import AgentResult, AgentStatus
from shared.contracts import TripRequest
from shared.errors import ApplicationError
from test_destination_resolution import request
from test_turn_processing import TurnStore, turn
from test_graph_workflow import workflow
from ai.orchestration.graph_workflow import LangGraphOrchestrator
from ai.orchestration.mock_workflow import fixture, mock_components
from ai.orchestration.destination_response import DestinationWording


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
    agent.confirmation = AsyncMock(return_value=DestinationWording(
        opening="Đã chọn điểm đến.", summary_intro="Thông tin chuyến đi:"))
    return agent, harness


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
    assert caught.value.code == "destination_llm_output_invalid"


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
    assert "1. **Hội An**" in first.reply and "2. **Nha Trang**" in first.reply


def city_edit(value, city):
    return apply_changes(value, ParserOutput(summary="Đổi điểm đến", changes=[
        Change(path="destination.city", value_json=json.dumps(city), decision="SPECIFIED")]))


def test_catalog_delegation_preserves_the_issued_candidate_identity(monkeypatch):
    from ai.orchestration.turns import ParsedTurn

    agent, harness = resolver(monkeypatch, ["hoi_an", "nha_trang"])
    components = mock_components()
    components.destination_agent = agent
    graph = LangGraphOrchestrator(components, defaults=fixture("planner_defaults"),
                                  persistence=TurnStore(), stop_after="destination_agent")
    first = turn(graph, TripRequest.model_validate(request("USER_UNKNOWN"))).run
    option = first.pending_questions[0].options[0]
    harness.run.return_value.output = AreaRanking(ranked_areas=[
        {"area_id": "hoi_an", "reason": "Hợp sở thích"}])
    parser = AsyncMock(side_effect=lambda previous, *args: ParsedTurn(previous))

    result = turn(graph, previous=first, content="Bạn chọn giúp mình", parser=parser).run

    assert not result.errors
    assert not result.pending_questions
    assert "constraint_planner" not in result.visits
    selected = result.outputs["destination_agent"]
    assert selected.destination_source == "AGENT_DELEGATED"
    assert selected.selected_candidate_id == option.candidate_id
    assert selected.selected_region.city == option.city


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


def test_parser_records_hard_daily_window_for_time_planner():
    from ai.planning.constraint_planner import DeterministicConstraintPlanner, PlannerDefaults

    data = request("EXPLICIT")
    day = data["daily_preferences"][0] | {
        "day": 1, "activity_start": "09:00", "activity_end": "16:00", "return_by": None}
    parsed = apply_changes(TripRequest.model_validate(data), ParserOutput(summary="Khung giờ", changes=[
        Change(path="daily_preferences", value_json=json.dumps([day]), decision="SPECIFIED")]))
    edited = apply_changes(parsed, ParserOutput(summary="Đổi giờ", changes=[
        Change(path="daily_preferences.0.activity_start", value_json='"09:30"', decision="SPECIFIED")]))
    result = DeterministicConstraintPlanner().plan(edited, PlannerDefaults.model_validate(fixture("planner_defaults")))
    window = result.days[0].activity_window
    assert (window.start.value, window.end.value) == ("09:30", "16:00")
    assert window.start.is_hard and window.end.is_hard


def test_text_confirmation_checks_snapshot_and_does_not_rank_again(monkeypatch):
    from ai.orchestration.turns import ParsedTurn

    agent, harness = resolver(monkeypatch, ["nha_trang", "da_lat"])
    data = request("USER_UNKNOWN")
    data["destination"]["candidate_cities"] = ["Đà Lạt", "Nha Trang"]
    components = mock_components()
    components.destination_agent = agent
    graph = workflow(components, persistence=TurnStore())
    first = turn(graph, TripRequest.model_validate(data)).run
    assert first.pending_questions[0].kind == "destination_choice"

    async def parser(previous, content, question, run):
        assert question.question_id == first.pending_questions[0].question_id
        return ParsedTurn(city_edit(previous, "Nha Trang"))

    result = turn(graph, previous=first, content="Mình chốt Nha Trang", parser=parser).run
    selected = result.outputs["destination_agent"]
    assert selected.selected_region.city == "Nha Trang"
    assert selected.selection_method == "USER_CHOICE"
    option = first.pending_questions[0].options[0]
    assert selected.selected_candidate_id == option.candidate_id
    assert not result.pending_questions
    assert result.answers_history[-1].selected_option_id == option.option_id
    assert harness.run.await_count == 1


def test_place_checkpoint_rebuilds_handoff_and_never_runs_budget_on_edit(monkeypatch):
    from ai.agents.recommendation.agent import RecommendationResult
    from ai.orchestration.turns import ParsedTurn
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

    async def parser(previous, content, question, run):
        return ParsedTurn(city_edit(previous, "Hội An"))

    second = turn(graph, previous=first, content="Đổi sang Hội An", parser=parser).run
    assert second.outputs["destination_agent"].selected_region.city == "Hội An"
    assert second.outputs["request_parser"].trip.timezone == "Asia/Ho_Chi_Minh"
    assert "place_agent" in second.outputs and "budget_module" not in second.visits
    assert components.place_agent.find.await_count == 2
    handoff, destination, times = components.place_agent.find.await_args.args
    assert handoff.destination.city == destination.selected_region.city == "Hội An"
    assert times.days[0].date == handoff.trip.start_date
    components.budget_module.estimate.assert_not_awaited()


def test_edit_after_unavailable_destination_keeps_workflow_and_new_turn_edits(monkeypatch):
    from ai.orchestration.turns import ParsedTurn

    agent, _ = resolver(monkeypatch, [])
    data = request("EXPLICIT")
    data["destination"]["city"] = "Atlantis"
    components = mock_components()
    components.destination_agent = agent
    graph = LangGraphOrchestrator(components, defaults=fixture("planner_defaults"),
                                  stop_after="destination_agent")
    failed = turn(graph, TripRequest.model_validate(data)).run
    assert failed.state.status == "awaiting_relaxation"

    async def parser(previous, content, question, run):
        assert previous.destination.city == "Atlantis"
        updated = apply_changes(previous, ParserOutput(summary="Đổi yêu cầu", changes=[
            Change(path="destination.city", value_json='"Hội An"', decision="SPECIFIED"),
            Change(path="preferences.interests", value_json='["photography"]', decision="SPECIFIED"),
        ]))
        return ParsedTurn(updated)

    resumed = turn(graph, previous=failed, content="Đổi sang Hội An để chụp ảnh", parser=parser).run
    assert resumed.state.request_id == failed.state.request_id
    assert resumed.outputs["destination_agent"].selected_region.city == "Hội An"
    assert resumed.outputs["request_parser"].preferences.interests == ["photography"]
    assert failed.outputs["request_parser"].destination.city == "Atlantis"
