"""Join an owned Agent B/C handoff with caller-provided route data for CP-SAT."""
from uuid import UUID

from fastapi import HTTPException
from pydantic import Field

from ai.planning.handoff_adapter import build_planning_input
from ai.planning.configuration import budget_profile
from ai.workflows.planning.planning_handoff import PlanningHandoff
from ai.planning.constraints import opening_windows
from app.models.workspace import Input, Label
from shared.contracts import TravelMatrix
from shared.errors import ApplicationError
from shared.taxonomy import Taxonomy, matches_interest, planning_interest, planning_place_tags


class Endpoints(Input):
    start_location_id: Label
    end_location_id: Label


class RouteData(Input):
    handoff_id: UUID
    place_ids: list[Label] = Field(min_length=1, max_length=100)
    endpoints: list[Endpoints] = Field(min_length=1, max_length=31)
    travel_time_matrix: TravelMatrix
    travel_distance_matrix: TravelMatrix
    travel_cost_per_km: int = Field(ge=0, le=10_000_000, strict=True)
    interest_types: dict[Label, list[Label]] = Field(default_factory=dict, max_length=100)


def planning_input(run, routes: RouteData):
    handoff = run.outputs.get('planning_input_builder')
    if (run.state.status != 'planning' or not isinstance(handoff, PlanningHandoff)
            or run.state.artifacts.planning_input_id != routes.handoff_id):
        raise HTTPException(409, 'A current planning handoff is required')
    if handoff.blockers or handoff.conflicts:
        raise HTTPException(409, 'Resolve handoff issues first: ' + ', '.join(handoff.blockers + handoff.conflicts))
    times = handoff.time_constraints.model_copy(deep=True)
    selected = set(routes.place_ids)
    if (len(routes.endpoints) != len(times.days) or len(selected) != len(routes.place_ids)
            or not set(handoff.must_visit_place_ids) <= selected or selected.intersection(handoff.avoid_place_ids)):
        raise HTTPException(422, 'Check days, unique place IDs, required and excluded places')
    if len(times.days) * len(selected)**2 > 100_000:
        raise HTTPException(422, 'Select fewer places for this trip length')
    locations = set(selected)
    for day, ends in zip(times.days, routes.endpoints, strict=True):
        for key, value in ends.model_dump().items():
            if getattr(day, key) not in (None, value):
                raise HTTPException(422, 'Day endpoints conflict with the trip')
            setattr(day, key, value)
            locations.add(value)
    for matrix in (routes.travel_time_matrix, routes.travel_distance_matrix):
        if set(matrix.locations) != locations or any(row[i] not in (0, None)
                                                     for i, row in enumerate(matrix.values)):
            raise HTTPException(422, 'Route matrices must cover selected locations with zero or unavailable diagonals')
    evaluation = handoff.budget_evaluation
    party = evaluation.trip_budget.party_size
    if (not party or handoff.request.budget.currency != 'VND' or
            handoff.total_group_budget_vnd is None and handoff.request.budget.amount is not None):
        raise HTTPException(422, 'A VND budget and party size are required')
    try:
        # Validate bindings against the complete handoff before projecting the
        # caller's subset. Never drop a required price, meal or lodging constraint.
        scenario = build_planning_input(
            handoff.model_copy(update={'time_constraints': times}),
            selected_place_ids=selected, evaluation_artifact_id=run.state.artifacts.costed_candidates_id,
            interest_types=routes.interest_types, travel_time_matrix=routes.travel_time_matrix,
            travel_distance_matrix=routes.travel_distance_matrix, travel_cost_per_km=routes.travel_cost_per_km,
            weights=dict(alpha=.55, beta=.15, gamma=.15, delta=.15, normalized=True),
            optimization=dict(objective='maximize_total_utility', allow_optional_places_to_be_skipped=True,
                              budget_profile=budget_profile(handoff.request.budget),
                              prefer_meals=times.authoritative_meal_windows,
                              cost_basis_hard_limit='max', cost_basis_objective='midpoint'),
            solver_config=dict(time_limit_seconds=15, random_seed=1, max_retries=1, num_workers=1))
        for day, ends in zip(scenario.time_constraints.days, routes.endpoints, strict=True):
            if any(getattr(day, key) != value for key, value in ends.model_dump().items()):
                raise HTTPException(422, 'Day endpoints conflict with the trip')
            for place in scenario.candidate_places:
                opening_windows(place.opening_hours, day.date)
            for pref in day.preferences:
                tags = planning_interest(pref, scenario.interest_types)
                hotel_match = (scenario.hotel_candidates and day.day <= scenario.hotel_nights + 1
                               and Taxonomy.hotel in tags)
                if pref.is_hard and not hotel_match and not any(
                        matches_interest(planning_place_tags(place), tags) for place in scenario.candidate_places):
                    raise HTTPException(422, f'No selected place type matches required interest: {pref.value}')
        if len({p.opening_hours.timezone for p in scenario.candidate_places}) > 1:
            raise HTTPException(422, 'Select places in a single timezone')
        return scenario
    except ApplicationError as exc:
        raise HTTPException(422, exc.message, headers={"X-Planning-Reason": exc.code}) from exc
    except (ValueError, KeyError) as exc:
        raise HTTPException(422, 'Check route units, ordering, prices, hours and candidate data') from exc
