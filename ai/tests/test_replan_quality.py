"""Shared repeat policy, quality causes, and bounded replanning that keeps the best itinerary."""
import asyncio
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from ai.planning import quality
from ai.planning.engine import CPSATPlanningEngine
from ai.planning.meal_requirements import trip_meal_limit
from ai.planning.scheduling_policy import visit_gap_rule
from ai.planning.solvers.alns import RouteSearch
from ai.planning.solvers.cp_sat import build_model
from ai.planning.validator import ItineraryValidator
from ai.tests.test_planning_handoff import build, candidate, chat_replan_request, evaluated, graph_data  # noqa: F401
from shared.contracts import AnswerHistory, Finding, MealWindow, PlanningInput

TODAY = date(2026, 11, 4)


@pytest.fixture
def trip():
    return PlanningInput.model_validate_json(
        (Path(__file__).parent/'fixtures/planning_quality.json').read_text(encoding='utf-8'))


def finding(rule, expected, **values):
    return Finding(type=rule+"_warning", rule=rule, severity="soft", message=rule, expected=expected, **values)


@pytest.mark.parametrize("visits,target,fullest,rule", [
    (0, 4, 4, "empty_day"), (2, 4, 4, "day_balance"), (1, 4, 2, "visit_shortage"),
    (3, 4, 4, None), (4, 4, 6, None), (0, 0, 3, None), (0, None, 3, None),
])
def test_visit_gaps_name_one_rule_per_day(visits, target, fullest, rule):
    assert visit_gap_rule(visits, target, fullest) == rule


@pytest.mark.parametrize("findings,stages", [
    ([finding("meal_coverage", "no_eligible_provider"), finding("budget_target", "search_limit")], ["place_agent"]),
    ([finding("meal_coverage", "repeat_not_allowed")], ["place_agent"]),
    ([finding("meal_coverage", "combination_not_found")], ["planning_engine"]),
    ([finding("day_balance", "unused_candidates"), finding("budget_target", "candidates")], ["place_agent", "planning_engine"]),
    ([finding("day_balance", "unused_candidates")], ["planning_engine"]),
    ([finding("visit_shortage", "unused_candidates"), finding("budget_target", "search_limit")], []),
    ([finding("budget_target", "price_range")], []), ([finding("budget_target", "constraints")], []),
    ([finding("diversity", None)], []),
])
def test_each_cause_returns_to_the_stage_that_can_change_it(findings, stages):
    assert [stage for stage, _ in quality.replan_stages(SimpleNamespace(warnings=findings))] == stages


def test_every_budget_reason_of_the_engine_has_a_cause():
    from ai.planning.engine import PROVEN_BUDGET_REASONS
    assert PROVEN_BUDGET_REASONS.keys() <= quality.BUDGET_CAUSES.keys()


def test_repeats_need_permission_a_revisit_or_an_accepted_itinerary(trip):
    key = next(p.place_id for p in trip.candidate_places if p.activity_role == "meal" or p.meal_scores)
    assert trip_meal_limit(trip, key) == 1
    trip.baseline = SimpleNamespace(activities=[SimpleNamespace(kind="meal", place_id=key)] * 2)
    assert trip_meal_limit(trip, key) == 2
    trip.baseline = None
    trip.revisit_counts = {key: 2}
    assert trip_meal_limit(trip, key) is None
    trip.revisit_counts = {}
    trip.optimization.allow_restaurant_repeats = True
    assert trip_meal_limit(trip, key) is None


def test_route_search_treats_an_unrequested_repeat_as_a_broken_rule(trip):
    search = RouteSearch(build_model(trip))
    hotel = next(iter(search.hotels))
    days = search.construct(hotel)
    key = next(k for k in days[0] if search.nodes[0][k].kind == "meal")
    other = next(di for di in range(1, len(days)) if key in search.nodes[di])
    kept = tuple(k for k in days[other] if search.nodes[other][k].meal != search.nodes[0][key].meal)
    missing = (*days[:other], kept, *days[other+1:])
    repeated = (*days[:other], (*kept, key), *days[other+1:])
    assert search.trip_cost(hotel, repeated)[0] > search.trip_cost(hotel, missing)[0]


def test_rank_matches_the_engine_and_survives_a_larger_pool(trip):
    trip.optimization.budget_profile = "utilization"
    trip.solver_config.time_limit_seconds = 3
    result = CPSATPlanningEngine().solve(trip)
    meals, value = quality.itinerary_rank(result.itinerary, trip)
    assert value == pytest.approx(quality.plan_value(trip, result.itinerary, result.metrics))
    assert ItineraryValidator().check(result.itinerary, trip, metrics=result.metrics).validation.is_valid
    larger = trip.model_copy(deep=True)
    extra = next(p for p in larger.candidate_places if p.activity_role != "meal" and not p.meal_scores).model_copy(
        deep=True, update={"place_id": "extra"})
    larger.candidate_places.append(extra)
    for matrix in (larger.travel_time_matrix, larger.travel_distance_matrix):
        matrix.locations.append("extra")
        for row in matrix.values:
            row.append(5)
        matrix.values.append([5] * len(matrix.locations))
    assert quality.itinerary_rank(result.itinerary, larger)[0] == meals


@pytest.mark.parametrize("second_is_better", [True, False])
def test_an_accepted_itinerary_gets_one_engine_round_and_the_better_one_is_published(
        graph_data, chat_replan_request, monkeypatch, second_is_better):
    monkeypatch.setattr(quality, "replan_stages", lambda _: [("planning_engine", ["day_balance:unused_candidates"])])
    ranks = iter([(1, 0.), (1, .1 if second_is_better else 0.)])
    monkeypatch.setattr(quality, "itinerary_rank", lambda *_: next(ranks))
    run = asyncio.run(build(graph_data, execute_handoff=True).run_turn(chat_replan_request, current_date=TODAY)).run
    assert run.planning_outcome == "completed" and run.state.status == "completed", run.explanation
    assert [attempt.random_seed for attempt in run.attempts] == [42, 43]
    chosen = run.attempts[int(second_is_better)]
    assert run.state.artifacts.itinerary_id == chosen.itinerary_id
    assert run._best is None and not run._replanned
    assert type(run).model_validate_json(run.model_dump_json()).final_result == run.final_result


def test_no_round_starts_without_time_for_a_full_solve(graph_data, chat_replan_request, monkeypatch):
    monkeypatch.setattr(quality, "replan_stages", lambda _: [("planning_engine", ["day_balance:unused_candidates"])])
    graph = build(graph_data, execute_handoff=True, handoff_timeout_seconds=20)
    run = asyncio.run(graph.run_turn(chat_replan_request, current_date=TODAY)).run
    assert run.planning_outcome == "completed" and len(run.attempts) == 1


@pytest.mark.parametrize("failure", ["solver", "timeout"])
def test_a_failed_round_publishes_the_accepted_itinerary(graph_data, chat_replan_request, monkeypatch, failure):
    monkeypatch.setattr(quality, "replan_stages", lambda _: [("planning_engine", ["day_balance:unused_candidates"])])
    original = CPSATPlanningEngine.plan

    async def plan(self, planning_input, **kwargs):
        if planning_input.solver_config.random_seed != 42:
            raise TimeoutError if failure == "timeout" else RuntimeError("solver crashed")
        return await original(self, planning_input, **kwargs)

    monkeypatch.setattr(CPSATPlanningEngine, "plan", plan)
    run = asyncio.run(build(graph_data, execute_handoff=True).run_turn(chat_replan_request, current_date=TODAY)).run
    assert run.planning_outcome == "completed" and run.final_result is not None
    assert [attempt.result for attempt in run.attempts] == ["accepted", "error"]
    assert run.state.artifacts.itinerary_id == run.attempts[0].itinerary_id


@pytest.fixture
def two_dinners(graph_data, chat_replan_request):  # noqa: F811
    """Two long days with dinner and a single restaurant."""
    from ai.schemas.interaction_contracts import SearchPurpose, SearchUsage

    components, agent = graph_data
    days = components.constraint_planner.build.return_value.days
    assert len(days) == 3  # Day 2 ends at noon.
    for index, day in enumerate(days):
        day.meal_windows = [MealWindow(type="dinner", start="18:00", end="21:00", duration_minutes=40,
                                       required=False)] if index != 1 else []
    restaurant, = components.place_agent.find.return_value
    restaurant.always_open = True
    components.place_agent.supplemental_capabilities = lambda: {(SearchPurpose.COVERAGE, "dinner")}
    components.place_agent.supplemental_usage = lambda count: SearchUsage(catalog_queries=count)
    return components, agent, restaurant


def supplemental(found):
    from ai.schemas.interaction_contracts import SearchUsage, SupplementalSearchResult, TargetOutcome

    async def search(batch):
        ids = [place.place_id for place in found]
        return SupplementalSearchResult(
            operation_id=batch.operation_id, input_revision=batch.input_revision, pool_artifact_id=batch.pool_artifact_id,
            candidates=found, usage=SearchUsage(catalog_queries=1), outcomes=[TargetOutcome(
                target_id=target.target_id, status="FOUND" if ids else "NO_MATCH", place_ids=ids,
                reason_code=None if ids else "NO_ELIGIBLE_MATCH") for target in batch.targets])
    return AsyncMock(side_effect=search)


def test_a_repeat_first_searches_for_another_restaurant(graph_data, chat_replan_request, two_dinners):
    components, agent, restaurant = two_dinners
    other = restaurant.model_copy(update={"place_id": "second", "name": "Second venue", "google_place_id": None})
    components.place_agent.search_supplemental = supplemental([other])
    run = asyncio.run(build(graph_data, execute_handoff=True, interactions_enabled=True).run_turn(
        chat_replan_request, current_date=TODAY)).run
    assert run.planning_outcome == "completed", run.explanation
    served = [a.place_id for day in run.final_result.days for a in day.activities if a.kind == "meal"]
    assert sorted(served) == ["restaurant", "second"]
    assert agent.evaluate.await_count == 2 and run.repair_rounds == 1


@pytest.mark.parametrize("confirmed", [True, False])
def test_without_another_restaurant_the_user_decides_on_the_repeat(
        graph_data, chat_replan_request, two_dinners, confirmed):
    components, agent, _ = two_dinners
    components.place_agent.search_supplemental = supplemental([])
    graph = build(graph_data, execute_handoff=True, interactions_enabled=True)
    run = asyncio.run(graph.run_turn(chat_replan_request, current_date=TODAY)).run
    assert run.final_result is None and run.state.status == "clarifying"
    question, = run.pending_questions
    proposal = question.constraint_proposal
    assert proposal.proposed_values == {"allow_restaurant_repeats": True}
    assert "ăn lại" in question.question
    answer = AnswerHistory(
        answer_id=uuid4(), question_id=question.question_id, episode_id=question.episode_id, kind=question.kind,
        round=question.round, asked_fields=question.fields, question=question.question,
        answer_raw="Có" if confirmed else "Không", resolved_fields=question.fields, declared_unknown_fields=[],
        confirmed_proposal_id=proposal.proposal_id, constraint_confirmed=confirmed)
    resumed = asyncio.run(graph.run_turn(
        chat_replan_request, current_date=TODAY, previous=type(run).model_validate_json(run.model_dump_json()), answer=answer,
        question_id=question.question_id, episode_id=question.episode_id)).run
    assert resumed.outputs["request_parser"].allow_restaurant_repeats is confirmed
    if confirmed:
        assert resumed.planning_outcome == "completed", resumed.explanation
        assert sum(a.kind == "meal" for day in resumed.final_result.days for a in day.activities) == 2
        assert agent.evaluate.await_count == 1  # A permission changes no price.
    else:
        assert resumed.final_result is None and resumed.state.status == "awaiting_relaxation"


def test_mandatory_meals_without_enough_restaurants_ask_for_the_repeat(
        graph_data, chat_replan_request, two_dinners):
    components, _, _ = two_dinners
    for day in components.constraint_planner.build.return_value.days:
        for meal in day.meal_windows:
            meal.required = True
    components.place_agent.search_supplemental = supplemental([])
    run = asyncio.run(build(graph_data, execute_handoff=True, interactions_enabled=True).run_turn(
        chat_replan_request, current_date=TODAY)).run
    question, = run.pending_questions
    assert question.constraint_proposal.proposed_values == {"allow_restaurant_repeats": True}
    components.place_agent.search_supplemental.assert_awaited_once()
    assert run.final_result is None and run.outputs["planning_engine"].status == "infeasible"


def test_mandatory_meals_are_matched_across_roles(trip):
    from ai.planning.preflight import meals_needing_repeats

    restaurants = [p for p in trip.candidate_places if p.meal_scores]
    slots = [(day.day, meal.type) for day in trip.time_constraints.days for meal in day.meal_windows]
    for day in trip.time_constraints.days:
        for meal in day.meal_windows:
            meal.required = True
    served = [s for s in slots if any(s[1] in p.meal_scores for p in restaurants)]
    assert len(meals_needing_repeats(trip)) >= max(0, len(served) - len(restaurants))
    trip.optimization.allow_restaurant_repeats = True
    assert meals_needing_repeats(trip) == []
