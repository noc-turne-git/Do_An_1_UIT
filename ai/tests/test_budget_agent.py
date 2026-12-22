import asyncio
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from ai.agents.budget.agent import BudgetAgent
from ai.agents.budget.contracts import BudgetEvaluation, BudgetInput
from ai.agents.budget.demand import day_limits, normalize_input
from ai.agents.budget.scoring import fit_score
from ai.agents.llm import MockLLMAdapter
from ai.config import AISettings
from ai.workflows.planning.mock_workflow import fixture
from test_budget_prices import record, snapshot


class UnitCatalog:
    def __init__(self, rows):
        self.rows = rows
        self.queries = []

    async def fetch_prices(self, place_ids, *, taxonomies=None):
        self.queries.append((set(place_ids), taxonomies))
        return [row for row in self.rows if row.place_id in place_ids]


def make_input(places):
    return BudgetInput(request=fixture("trip_request"), destination=fixture("destination_result"),
                       time_constraints=fixture("time_constraints"), places=places)


def test_budget_agent_keeps_undated_days_distinct(snapshot):
    from ai.agents.budget.contracts import PriceTripContext

    row = next(r for r in snapshot.rows.values() if r['primary_taxonomy'] == 'museum'
               and r['agent_c_price_route'] == 'DIRECT')
    candidate = dict(fixture('place_candidates')[0], place_id=row['place_id'], primary_taxonomy='museum',
                     taxonomy_tags=['museum'], types=['museum'])
    data = make_input([candidate])
    data.request.trip.start_date = data.request.trip.end_date = None
    for day in data.time_constraints.days:
        day.date = None
    data = BudgetInput.model_validate(data.model_dump())
    before = data.model_dump()
    agent = BudgetAgent(AISettings(), UnitCatalog([record(row)]), snapshot,
                        llm=MockLLMAdapter([TimeoutError(), TimeoutError()]))
    output = asyncio.run(agent.evaluate(data))
    assert BudgetEvaluation.model_validate_json(output.model_dump_json()) == output
    assert data.model_dump() == before
    context = data.context_for_prices(((540, 1200),) * 3, party_size=2, nights=2)
    assert isinstance(context, PriceTripContext) and context.dates == (None, None, None)


@pytest.mark.parametrize("days,explicit,confirmed,required,expected", [
    (1, None, None, None, 0), (3, None, None, None, 2), (5, None, None, None, 4),
    (3, 1, None, None, 1), (3, 0, None, None, 0),
    (3, None, 0, None, 0), (3, None, 1, None, 1),
    (3, 1, 2, None, 1), (3, None, 2, False, 0),
])
def test_lodging_default_agrees_with_budget_and_preserves_explicit_choices(
        days, explicit, confirmed, required, expected):
    data = make_input([])
    template = data.time_constraints.days[0]
    data.time_constraints.days = [
        template.model_copy(update={"day": n + 1, "date": template.date + timedelta(days=n)})
        for n in range(days)]
    data.request.trip.end_date = data.time_constraints.days[-1].date
    data.request.trip.duration_days = days
    data.request.daily_preferences = [day for day in data.request.daily_preferences if day.day <= days]
    data.request.trip.lodging_nights = explicit
    data.request.trip.lodging_required = required
    data.accommodation_nights = confirmed
    original = data.model_dump()
    assert data.confirmed_nights == normalize_input(data).nights == expected
    assert data.model_dump() == original
    restored = BudgetInput.model_validate_json(data.model_dump_json())
    assert restored.confirmed_nights == expected


def test_default_nights_recompute_after_trip_days_change():
    data = make_input([])
    assert data.confirmed_nights == 2
    data.time_constraints.days = data.time_constraints.days[:1]
    assert data.confirmed_nights == normalize_input(data).nights == 0
    assert data.request.trip.lodging_nights is None


# The helper is shared only among tests.
make_input.__test__ = False


def test_score_full_partial_fixed_free_and_risk():
    assert fit_score(100, 200, 500, 1) == fit_score(50, 70, 80, 1) == 100
    assert fit_score(100, 200, 150, .7) == pytest.approx(77)
    assert fit_score(100, 200, 100, .5) == 55
    assert fit_score(100, 100, 100, 1) == 100
    assert fit_score(100, 100, 50, 1) == 30
    assert fit_score(0, 0, 0, 1) == 100
    assert fit_score(100, 100, 0, .7) == 0


def test_meal_windows_require_compatible_service():
    from shared.meal_services import supported_meals

    data = make_input([fixture("place_candidates")[0]])
    place = data.places[0]
    place.opening_hours.weekly_schedule.clear()
    place.opening_hours.special_hours.clear()
    limits = day_limits(data)
    for key in ("candidate-da_lat-76d333e69a46", "candidate-da_nang-c6cec497cc96"):
        place.supported_meals = supported_meals(key, None)
        assert BudgetAgent._meals_for(place, data, limits) == ["lunch", "dinner"]
    place.supported_meals = supported_meals("curated-da_lat-0b979b893269", "main_dish_meal")
    assert BudgetAgent._meals_for(place, data, limits) == ["breakfast"]
    place.supported_meals = supported_meals("unknown", None)
    assert not BudgetAgent._meals_for(place, data, limits)
    assert supported_meals("other", "shared_seafood_meal") == ["lunch", "dinner"]


@pytest.mark.parametrize('requested,with_quote,expected_min', [(False, True, 140000), (False, False, 65000), (True, True, 65000)])
def test_brunch_service_needs_a_distinct_meal_quote(snapshot, requested, with_quote, expected_min):
    from shared.taxonomy import ServiceTag
    from shared.contracts import InterestConstraint
    from ai.agents.budget.contracts import CatalogPrice, Unit

    candidate = fixture('place_candidates')[0]
    candidate.update(place_id='brunch', name='Brunch Café', category='restaurant', types=['cafe', 'food'],
                     primary_taxonomy='restaurant', taxonomy_tags=['restaurant'], supported_meals=['breakfast'])
    data = make_input([candidate])
    data.request.travelers.children = 0
    data.request.budget.includes = ['food']
    data.places[0].opening_hours.weekly_schedule.clear()
    data.places[0].opening_hours.special_hours.clear()
    for day in data.time_constraints.days:
        day.preferences = [InterestConstraint(value='cafe', service_tags=[ServiceTag.cafe], is_hard=False)] if requested else []
    price = dict(scope='cafe_visit', currency='VND', unit=Unit.VISIT, min=65000, max=90000)
    if with_quote:
        price['meal_option'] = dict(scope='main_dish_meal', currency='VND', unit=Unit.MEAL,
                                    min=140000, max=330000, source_urls=['https://example.org/menu'])
    row = CatalogPrice(place_id='brunch', name='Brunch Café', area_id=None, category='restaurant',
                       primary_taxonomy='restaurant', types=['cafe'], taxonomy_tags=['restaurant'], price=price)
    agent = BudgetAgent(AISettings(), UnitCatalog([row]), snapshot, llm=MockLLMAdapter([TimeoutError(), TimeoutError()]))
    item, = asyncio.run(agent.evaluate(data)).places
    assert item.price_min == expected_min
    assert item.price_unit == (Unit.MEAL if expected_min == 140000 else Unit.VISIT)
    assert row.price['min'] == 65000


def test_arrival_departure_clip_meals_across_days():
    data = make_input([])
    data.request.trip.arrival.datetime = datetime.fromisoformat("2026-11-14T12:30:00+07:00")
    data.request.trip.departure.datetime = datetime.fromisoformat("2026-11-16T11:00:00+07:00")
    first, _, last = day_limits(data)
    assert first.start == 750 and "breakfast" not in first.meal_windows
    assert last.end == 660 and "lunch" not in last.meal_windows and "dinner" not in last.meal_windows


def test_agent_preserves_must_visit_and_ranks_with_fallback(snapshot):
    museum = [r for r in snapshot.rows.values() if r["primary_taxonomy"] == "museum"
              and r["agent_c_price_route"] == "DIRECT" and 0 < r["normalized_min_vnd"]][:2]
    all_ids = [r["place_id"] for r in museum] + ["missing-museum", "optional-missing"]
    source = fixture("place_candidates")[0]
    ranking_scores = [1.018, .95314, 1.03, .75]
    candidates = []
    for index, key in enumerate(all_ids):
        candidate = deepcopy(source)
        candidate.update(place_id=key, name=f"Museum {index}", category="museum", types=["museum"],
                         source={"type": "user_requested" if index in (0, 1, 2) else "agent_suggested"},
                         recommendation={"score": {"quality": .8, "popularity": .8, "relevance": .8,
                             "availability": .8, "base_score": .8, "bonus": 0, "place_score": ranking_scores[index]},
                             "indoor_outdoor": "indoor", "suitable_time_slots": [],
                             "group_suitability": [], "confidence": 1})
        candidates.append(candidate)
    data = make_input(candidates)
    data.request.budget.amount = 10
    data.request.budget.includes = ["tickets"]
    catalog = UnitCatalog([record(row) for row in museum])
    llm = MockLLMAdapter([TimeoutError()])
    agent = BudgetAgent(AISettings(), catalog, snapshot, llm=llm)
    output = asyncio.run(agent.evaluate(data))
    assert BudgetEvaluation.model_validate_json(output.model_dump_json()) == output
    assert catalog.queries[0] == (set(all_ids), None)
    assert output.llm_calls == {"budget_preferences": 1, "price_estimation": 0, "spending_strategy": 0}
    assert "budget_preferences:LLM_TIMEOUT" in output.trip_budget.warnings
    attempt, = output.llm_attempts
    assert (attempt.task, attempt.attempt, attempt.outcome, attempt.error_code) == (
        "budget_preferences", 1, "FAILED", "LLM_TIMEOUT")
    assert "must_visit_minimum_above_total_budget" in output.trip_budget.warnings
    indexed = {item.place_id: item for item in output.places}
    for index, key in enumerate(all_ids):
        assert indexed[key].candidate == data.places[index]
        assert indexed[key].place_score == ranking_scores[index]
    for key in all_ids[:2]:
        assert indexed[key].must_visit
        assert indexed[key].budget_score is not None
        assert "must_visit_above_total_budget" in indexed[key].warnings
        assert "must_visit_above_reference" in indexed[key].warnings
    assert indexed[all_ids[0]].budget_rank == 1
    assert indexed[all_ids[1]].budget_rank == 2
    assert indexed["missing-museum"].must_visit
    assert "must_visit_price_unknown" in indexed["missing-museum"].warnings
    assert indexed["missing-museum"].budget_score is indexed["missing-museum"].budget_rank is None
    assert indexed["optional-missing"].budget_score is indexed["optional-missing"].budget_rank is None


def test_shared_minimum_deduplicates(snapshot):
    from types import SimpleNamespace
    from ai.agents.budget.contracts import Group
    from ai.agents.budget.scoring import required_costs

    context = SimpleNamespace(groups=[Group.SIGHTSEEING], amount_basis="PERSON", per_person=150, nights=0)
    child = SimpleNamespace(must_visit=True, group=Group.SIGHTSEEING, price_min=100, price_max=100,
                            price_status="VERIFIED_PRICE", shared_cost_key="pass-1", place_id="child",
                            warnings=[], booking_total_vnd=None)
    parent = SimpleNamespace(must_visit=True, group=Group.SIGHTSEEING, price_min=100, price_max=100,
                             price_status="VERIFIED_PRICE", shared_cost_key="pass-1", place_id="parent",
                             warnings=[], booking_total_vnd=None)
    warnings = []
    assert required_costs([child, parent], context, warnings, 0).known_min_vnd == 100
    assert not warnings
    parent.shared_cost_key = "another-purchase"
    assert required_costs([child, parent], context, warnings, 0).known_min_vnd == 200
    assert "must_visit_minimum_above_total_budget" in warnings



def test_batched_estimation_keeps_valid_output_and_discards_invalid_evidence(snapshot):
    from ai.agents.budget.contracts import Group

    direct = [row for row in snapshot.rows.values() if row["primary_taxonomy"] == "museum"
              and row["normalized_scope"] == "admission" and row["normalized_min_vnd"] and row["normalized_min_vnd"] > 0]
    targets = [row for row in snapshot.rows.values() if row["primary_taxonomy"] == "museum"
               and row["agent_c_price_route"] == "LLM_ESTIMATE_IF_NEEDED"][:2]
    candidates = [dict(fixture("place_candidates")[0], name=f"Target museum {index}", category="museum",
                       types=["museum"], place_id=row["place_id"]) for index, row in enumerate(targets)]
    catalog = UnitCatalog([record(row).model_copy(update={"name": f"Museum sample {index}"})
                           for index, row in enumerate(direct + targets)])
    data = make_input(candidates)
    data.request.budget.includes = ["tickets"]

    class StructuredUnitLLM:
        async def respond(self, request):
            from ai.agents.llm import LLMResponse

            payload = request.messages[-1]["content"]
            if "targets" in payload:
                estimates = []
                assert len(payload["targets"]) == 2
                for index, target in enumerate(payload["targets"]):
                    references = target["references"][:2]
                    estimates.append({
                        "place_id": target["place_id"],
                        "reference_place_ids": [r["place_id"] for r in references] if index == 0 else ["fabricated"],
                        "estimated_price_min": max(r["price_min"] for r in references),
                        "estimated_price_max": max(r["price_max"] for r in references),
                        "price_unit": target["price_unit"], "estimation_status": "ESTIMATED",
                        "reasoning": "Comparable museum admissions.", "similarity": .7,
                    })
                output = {"places": estimates}
            elif "locked_priorities" in payload:
                output = {
                    "priorities": [{"group": group, "level": "NORMAL"} for group in Group],
                    "days": [{"day": day["day"], "meals": [], "snack": 0, "cafe": 0,
                              "activities": [{"role": "museum", "count": 1}]} for day in payload["days"]],
                    "lodging_nights": payload["lodging_nights"], "special_needs": [],
                }
            else:
                output = {"weights": [{"role": "museum", "weight": 1.2, "reasoning": "Admission."}]}
            return LLMResponse(kind="final", output=output)

    result = asyncio.run(BudgetAgent(AISettings(), catalog, snapshot, llm=StructuredUnitLLM()).evaluate(data))
    assert len(catalog.queries) == 2
    assert result.llm_calls == {"budget_preferences": 1, "price_estimation": 1, "spending_strategy": 0}
    priced, unknown = result.places
    assert priced.price_estimation_evidence and priced.budget_rank == 1
    assert priced.price_status == "ESTIMATED" and priced.confidence == .7
    assert unknown.price_status == "UNKNOWN" and unknown.budget_score is None
    assert result.trip_budget.warnings == []
