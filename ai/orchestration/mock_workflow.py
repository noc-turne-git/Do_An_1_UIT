"""Offline, deterministic adapters. No solver, business validator or external API."""
import json
from dataclasses import dataclass
from pathlib import Path

from ai.agents import interfaces as api
from shared.errors import ApplicationError
from shared.contracts import (
    BudgetResult, DestinationResult, Itinerary, PlaceCandidate, PlanningInput,
    TripRequest, ValidationResult,
)
from ai.planning.constraint_planner import DeterministicConstraintPlanner
from ai.planning.place_references import match_place_references, resolve_places

FIXTURES = Path(__file__).resolve().parents[2] / "shared" / "samples"


def fixture(name):
    filename = "mock_workflow_itinerary.json" if name == "itinerary" else f"{name}.json"
    return json.loads((FIXTURES / filename).read_text(encoding="utf-8"))


class MockRequestParser:
    async def parse(self, prompt, *, current_date, context, previous_request=None):
        # Already structured input; deliberately does not interpret natural language.
        return TripRequest.model_validate(context["trip_request"])


class MockDestinationAgent:
    async def select(self, request, *, context=None):
        result = fixture("destination_result")
        context = context or {}
        if request.destination.selection_intent == 'EXPLICIT':
            if request.destination.city != result['selected_region']['city']:
                raise ApplicationError("mock_fixture_unsupported", "Mock catalog supports only the fixture destination")
        elif context.get('delegated_candidate_ids'):
            candidates = context['candidates']
            candidate = next(c for c in candidates if c['candidate_id'] in context['delegated_candidate_ids'])
            result.update(selected_region={key: candidate.get(key) for key in ('city', 'province', 'country')},
                selected_candidate_id=candidate['candidate_id'], selection_reason=candidate['reason'])
        else:
            from ai.orchestration.destination_resolution import normalized_text
            rejected = {normalized_text(c['city']) for c in context.get('conversation', context).get('rejected_candidates', [])}
            cities = request.destination.candidate_cities or [result['selected_region']['city']]
            candidates = [dict(city=c, country=request.destination.country, province=request.destination.province, reason='Có trong dữ liệu gợi ý minh họa.',
                candidate_id=f'mock-{index}', rank=index)
                for index, c in enumerate(cities, 1) if normalized_text(c) not in rejected]
            result.update(request_type='IMPLICIT', selected_region=None,
                selection_status='needs_user_choice' if candidates else 'no_valid_candidate',
                candidate_regions=candidates, choice_question=(
                    'Bạn thích điểm đến nào? Mình cũng có thể chọn giúp hoặc gợi ý lại theo nhu cầu của bạn.'),
                selection_reason='Danh sách điểm đến minh họa.' if candidates else
                    'Dữ liệu minh họa hiện chưa có điểm đến khác phù hợp để gợi ý.')
        return DestinationResult.model_validate(result)


class MockPlaceAgent:
    async def find(self, request, destination, time_constraints, *, max_candidates, exclude_place_ids):
        if destination.selected_region.city != fixture('destination_result')['selected_region']['city']:
            raise ApplicationError('mock_fixture_unsupported', 'Mock places support only the fixture destination')
        return [PlaceCandidate.model_validate(p) for p in fixture("place_candidates")
                if p["place_id"] not in exclude_place_ids][:max_candidates]


class MockBudgetModule:
    async def estimate(self, request, places, *, must_visit_place_ids):
        ids = {p.place_id for p in places}
        if request.budget.currency != "VND":
            raise ApplicationError("mock_fixture_unsupported", "Mock costs are VND only")
        return BudgetResult(places=[p for p in fixture("costed_place_candidates") if p["place_id"] in ids],
                            missing_costs=[], budget_reason="Fixed mock costs; no price lookup")


class MockPlanningInputBuilder:
    async def build(self, trip_id, request, destination, time_constraints, places, costs, *, configuration):
        data = fixture("planning_input")
        if {p.place_id for p in places} != {p.place_id for p in costs.places}:
            raise ApplicationError("planning_input_inconsistent", "Place and cost IDs differ")
        # Mock joining only; endpoints and matrices are explicit fixture data.
        times = time_constraints.model_dump(mode="json")
        for day in times["days"]:
            day["start_location_id"] = day["start_location_id"] or "hotel"
            day["end_location_id"] = day["end_location_id"] or "hotel"
        by_id = {p.place_id: p for p in costs.places}
        data.update(trip_id=trip_id, budget=request.budget.model_dump(), time_constraints=times)
        data["candidate_places"] = [dict(
            place_id=p.place_id, types=p.types, score_places=p.suitability.score_places,
            visit_duration_typical=p.visit_duration.typical_minutes,
            estimated_total_cost=by_id[p.place_id].estimated_total_cost,
            price_status=by_id[p.place_id].price_status,
            price_confidence_score=by_id[p.place_id].price_confidence_score,
            latitude=p.location.latitude, longitude=p.location.longitude,
            cluster_id=p.cluster_id, opening_hours=p.opening_hours) for p in places]
        must = resolve_places(request.destination.must_visit, places)
        avoid = match_place_references(request.destination.avoid_places, places)
        data["must_visit_place_ids"] = list(dict.fromkeys(identifier or name for name, identifier in must.items()))
        data["avoid_place_ids"] = list(dict.fromkeys(identifier for name, identifiers in avoid.items()
                                                    for identifier in (identifiers or [name])))
        if set(configuration) - {"weights", "optimization", "solver_config"}:
            raise ApplicationError("planning_input_inconsistent", "Mock configuration may only set weights, optimization and solver_config")
        if configuration:
            data.update(configuration)
        return PlanningInput.model_validate(data)


class MockPlanningEngine:
    async def plan(self, planning_input):
        data = fixture("itinerary")
        # Do not present a fixture for a different trip as a computed solution.
        expected = fixture("planning_input")
        reference_times = fixture('time_constraints_policy')
        for day in reference_times['days']:
            day['start_location_id'] = day['start_location_id'] or 'hotel'
            day['end_location_id'] = day['end_location_id'] or 'hotel'
        expected['time_constraints'] = reference_times
        if (planning_input.time_constraints.model_dump(mode="json") != expected["time_constraints"]
                or [p.place_id for p in planning_input.candidate_places] != [p["place_id"] for p in expected["candidate_places"]]):
            raise ApplicationError("mock_fixture_unsupported", "Engine fixture requires the sample dates, constraints and places")
        data["trip_id"] = planning_input.trip_id
        data["diagnostics"]["warnings"].append("MOCK: handwritten fixture; no optimization performed")
        return Itinerary.model_validate(data)


class MockValidator:
    async def validate(self, itinerary, planning_input, *, low_price_confidence=0.5):
        data = fixture("validation_result")
        data["trip_id"] = planning_input.trip_id
        data["recomputed"]["budget_limit"] = planning_input.budget.amount
        # checked_rules is fixture data, NOT evidence of executing business rules.
        return ValidationResult.model_validate(data)


class MockExplainer:
    async def explain(self, itinerary, validation):
        return itinerary.summary.summary_message


@dataclass
class Components:
    request_parser: api.RequestParser
    destination_agent: api.DestinationAgent
    constraint_planner: api.ConstraintPlanner
    place_agent: api.PlaceAgent
    budget_module: api.BudgetModule
    planning_input_builder: api.PlanningInputBuilder
    planning_engine: api.PlanningEngine
    validator: api.Validator
    explainer: api.Explainer


def mock_components():
    return Components(MockRequestParser(), MockDestinationAgent(), DeterministicConstraintPlanner(),
                      MockPlaceAgent(), MockBudgetModule(), MockPlanningInputBuilder(),
                      MockPlanningEngine(), MockValidator(), MockExplainer())
