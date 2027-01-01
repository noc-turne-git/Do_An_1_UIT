"""A raised budget upgrades the accepted itinerary instead of returning it unchanged."""
import pytest
from ortools.sat.python import cp_model

from ai.planning.constraints import spending_floor
from ai.planning.solvers.cp_sat import build_model
from ai.workflows.planning.itinerary_edit import raised_spending_target
from test_itinerary_modification import edit, short_solves, trip  # noqa: F401
from test_major_attractions import accepted, places, solve
from test_major_attractions import trip as solver_trip
from test_planning_handoff import graph_data  # noqa: F401


def expected_cost(result):
    return result.metrics["expected_cost"]


def solver_case(**baseline_updates):
    """An accepted plan without the park, whose ticket is the way to spend more."""
    plan, baseline = accepted([1, 2])
    cost = plan.summary.total_cost
    spent = (cost.min + cost.max) // 2
    # A 90-minute park is not a major attraction, so only the target asks for it.
    return plan, spent, solver_trip(minutes=90, baseline=baseline | baseline_updates)


def test_the_target_makes_the_solver_spend_more_and_the_plan_stays_valid():
    _, spent, _ = solver_case()
    plan, _, p = solver_case(spending_target_vnd=spent + 300_000)
    result = solve(p)  # Also checked by the independent validator.
    assert expected_cost(result) >= spent + 300_000
    assert places(result.itinerary) != places(plan)
    assert result.metrics["total_cost"]["max"] <= p.budget.amount


def test_an_unreachable_target_falls_back_to_what_the_candidates_allow():
    _, spent, p = solver_case(spending_target_vnd=1_800_000)
    built = build_model(p)
    built.model.maximize(built.cost_midpoint_twice)
    richest = cp_model.CpSolver()
    richest.parameters.max_time_in_seconds = 10
    assert richest.solve(built.model) == cp_model.OPTIMAL
    reachable = richest.objective_value / 2
    assert reachable < 1_800_000
    cost = expected_cost(solve(p))
    assert cost >= spending_floor(int(reachable)) and cost >= spent


def test_fixed_days_stay_as_they_are_under_a_raised_budget():
    plan, baseline = accepted([2])
    for item in baseline["activities"]:
        if item["day"] == 1:
            item["keep"] = "day"
    p = solver_trip(minutes=90, baseline=baseline | {"fixed_days": [1], "spending_target_vnd": 1_500_000})

    def first_day(itinerary):
        return {(a.place_id, a.kind) for a in itinerary.days[0].activities if a.kind in {"visit", "meal"}}
    assert first_day(solve(p).itinerary) == first_day(plan)


@pytest.mark.parametrize("factor, raised", [(1.5, True), (.9, False)])
def test_only_a_raise_sets_a_target(trip, factor, raised):  # noqa: F811
    graph, _, _, run = trip
    before = run.solver_input.budget.amount
    cost = run.final_result.summary.total_cost
    budget = run.outputs["request_parser"].budget.model_dump(mode="json")
    amount = int(budget["amount"] * factor)
    after = edit(graph, run, **{"budget__amount": amount}).run
    assert after.planning_outcome == "completed", after.explanation
    target = after.solver_input.baseline.spending_target_vnd
    if not raised:
        assert target is None
        return
    new = after.solver_input.budget.amount
    assert target == min((cost.min + cost.max) * new // (2 * before), 9 * new // 10)


def test_other_edits_set_no_target(trip):  # noqa: F811
    graph, _, _, run = trip
    after = edit(graph, run, destination__avoid_places=["Museum A"]).run
    assert after.solver_input.baseline.spending_target_vnd is None
    assert "spending_target_vnd" not in after.solver_input.model_dump()["baseline"]


def test_a_larger_group_or_a_longer_trip_is_not_an_upgrade(trip):  # noqa: F811
    _, _, _, run = trip
    old, before = run.solver_input, run.outputs["request_parser"]
    new = old.model_copy(update={"budget": old.budget.model_copy(update={"amount": old.budget.amount * 2})})
    assert raised_spending_target(run.final_result, before, before, old, new)
    larger = before.model_copy(update={"travelers": before.travelers.model_copy(
        update={"adults": before.travelers.adults + 1})})
    assert raised_spending_target(run.final_result, before, larger, old, new) is None
    times = new.time_constraints
    shorter = new.model_copy(update={"time_constraints": times.model_copy(update={"days": times.days[:-1]})})
    assert raised_spending_target(run.final_result, before, before, old, shorter) is None
