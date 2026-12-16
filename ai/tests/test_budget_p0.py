import asyncio
import json
from types import SimpleNamespace
from uuid import UUID

import pytest

from ai.agents.budget.agent import BudgetAgent
from ai.agents.budget.contracts import Group
from ai.agents.budget.demand import normalize_input
from ai.agents.llm import MockLLMAdapter
from ai.config import AISettings
from ai.orchestration.mock_workflow import fixture
from ai.orchestration.planning_handoff import prepare_planning_handoff
from ai.orchestration.request_parser import Change, ParserOutput, apply_changes, empty_request
from ai.orchestration.score_aggregation import ScoreWeights
from shared.contracts import Budget
from test_budget_agent import UnitCatalog, make_input
from test_budget_prices import published_payload, record, snapshot


@pytest.mark.parametrize("scope,canonical,basis,period,person,group", [
    ("cả đoàn cho cả chuyến", "whole_trip", "GROUP", "TRIP", 33333, 100001),
    ("mỗi người cho cả chuyến", "per_person", "PERSON", "TRIP", 100001, 300003),
    ("cả đoàn mỗi ngày", "group_per_day", "GROUP", "DAY", 66667, 200002),
    ("mỗi người/ngày", "per_person_per_day", "PERSON", "DAY", 200002, 600006),
])
def test_budget_scope_normalizes_and_multiplies_days_before_dividing(scope, canonical, basis, period, person, group):
    request = empty_request()
    request.travelers.adults, request.travelers.children = 2, 1
    request.budget = Budget.model_validate(request.budget.model_dump() | {
        "amount": 100001, "scope": scope, "includes": ["attraction_tickets", "đi lại"],
        "excludes": ["local_transport"],
    })
    assert request.budget.scope == canonical
    assert request.budget.includes == ["attraction_tickets", "local_transport"]
    data = SimpleNamespace(request=request, time_constraints=SimpleNamespace(days=[None, None]), accommodation_nights=None)
    result = normalize_input(data)
    assert (result.amount_basis, result.amount_period, result.per_person, result.total_group) == (
        basis, period, person, group)
    assert result.groups == [Group.SIGHTSEEING]
    assert "budget_exclusions_take_precedence" in result.warnings


def test_budget_unknown_scope_or_exclusion_is_reported_and_leaves_budget_unallocated():
    request = empty_request()
    request.travelers.adults, request.travelers.children = 2, 0
    request.budget.amount = 300000
    data = SimpleNamespace(request=request, time_constraints=SimpleNamespace(days=[None]), accommodation_nights=None)
    assert "budget_scope_unknown" in normalize_input(data).warnings
    request.budget.scope = "per person per night"
    assert normalize_input(data).per_person is None
    assert "unsupported_budget_scope:per person per night" in normalize_input(data).warnings
    request.budget.scope = "whole_trip"
    request.budget.excludes = ["intercity_flights"]
    assert normalize_input(data).per_person is None
    assert "unsupported_budget_category:intercity_flights" in normalize_input(data).warnings


def test_applicable_published_price_skips_llm_price_batches(snapshot):
    row = next(row for row in snapshot.rows.values() if row["agent_c_price_route"] == "LLM_ESTIMATE_IF_NEEDED")
    candidate = dict(fixture("place_candidates")[0], place_id=row["place_id"], name="Public garden",
                     category="park", types=["park"])
    data = make_input([candidate])
    catalog = UnitCatalog([record(
        row, agent_c_budget=published_payload(
            min_vnd=0, max_vnd=0, unit="VND_FREE", service_scope="public_park_or_lakeside", price_status="ESTIMATED_FREE",
        ),
    )])
    data.request.travelers.children = 0
    llm = MockLLMAdapter([TimeoutError(), TimeoutError()])
    output = asyncio.run(BudgetAgent(AISettings(), catalog, snapshot, llm=llm).evaluate(data))
    place = output.places[0]
    assert place.price_status == "ESTIMATED_FREE" and place.price_source == "SUPABASE"
    assert place.price_min == 0 and output.llm_calls["price_estimation"] == 0
    assert place.budget_score is not None


def test_parser_daily_budget_reaches_handoff_with_exclusions(snapshot):
    data = make_input([])
    changes = {"scope": "mỗi người/ngày", "amount": 100001, "includes": ["vé tham quan", "local_transport"],
               "excludes": ["đi lại"]}
    data.request = apply_changes(data.request, ParserOutput(summary="Daily budget", changes=[
        Change(path=f"budget.{field}", value_json=json.dumps(value), decision="SPECIFIED")
        for field, value in changes.items()
    ]))
    evaluation = asyncio.run(BudgetAgent(AISettings(), UnitCatalog([]), snapshot,
                                         llm=MockLLMAdapter([TimeoutError()])).evaluate(data))
    handoff = prepare_planning_handoff(UUID(int=1), data, evaluation, 1.1, ScoreWeights())
    budget = handoff.budget_evaluation.trip_budget
    assert handoff.request.budget.scope == "per_person_per_day"
    assert budget.included_groups == [Group.SIGHTSEEING]
    assert budget.amount_basis == "PERSON" and budget.amount_period == "DAY"
    assert budget.total_per_person == 100001 * len(data.time_constraints.days)
    assert handoff.total_group_budget_vnd == budget.total_per_person * budget.party_size
