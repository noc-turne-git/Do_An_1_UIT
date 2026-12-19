"""Join an owned Agent B/C handoff with caller-provided route data for CP-SAT."""
from math import ceil
from uuid import UUID

from fastapi import HTTPException
from pydantic import Field

from ai.agents.budget.contracts import Group, PriceStatus, Unit
from ai.orchestration.planning_handoff import PlanningHandoff
from ai.planning.constraints import opening_windows
from app.models.workspace import Input, Label
from shared.contracts import PlanningInput, PlanningPlace, TravelMatrix
from shared.taxonomy import PLANNING_TAXONOMIES, interest_taxonomies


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
        if day.transport_mode.is_hard and routes.travel_time_matrix.mode not in day.transport_mode.value:
            raise HTTPException(422, 'Transport mode conflicts with the trip')
    for matrix in (routes.travel_time_matrix, routes.travel_distance_matrix):
        if set(matrix.locations) != locations or any(row[i] or max(row) > 2**31 - 1
                                                     for i, row in enumerate(matrix.values)):
            raise HTTPException(422, 'Route matrices must cover selected places and endpoints with zero diagonals')
    evaluation = handoff.budget_evaluation
    party = evaluation.trip_budget.party_size
    if not party or handoff.total_group_budget_vnd is None or handoff.request.budget.currency != 'VND':
        raise HTTPException(422, 'A VND budget and party size are required')
    scores = {item.place_id: item for item in handoff.scores}
    prices = {item.place_id: item for item in evaluation.places}
    places = []
    try:
        for pid in routes.place_ids:
            item = prices.get(pid)
            if (not item or item.group not in {Group.SIGHTSEEING, Group.FOOD}
                    or item.price_unit not in {Unit.VISIT, Unit.MEAL}
                    or item.shared_cost_key or item.shared_product_key or item.booking_total_vnd is not None
                    or item.price_status in {PriceStatus.UNKNOWN, PriceStatus.UNVERIFIED}
                    or item.price_min is None or item.price_max is None):
                raise HTTPException(422, f'An individual visit or meal price is required for {pid}')
            candidate = item.candidate
            ranking = scores[pid]
            score = max((r.final_score for r in ranking.ratings if r.final_score is not None),
                        default=ranking.normalized_place_score)
            if score is None:
                raise HTTPException(422, f'No usable score for {pid}')
            for day in times.days:
                opening_windows(candidate.opening_hours, day.date)
            places.append(PlanningPlace(place_id=pid, types=candidate.types, score_places=round(score),
                taxonomy_tags=candidate.taxonomy_tags, primary_taxonomy=candidate.primary_taxonomy,
                latitude=candidate.location.latitude, longitude=candidate.location.longitude,
                visit_duration_typical=candidate.visit_duration.typical_minutes, cluster_id=candidate.cluster_id,
                opening_hours=candidate.opening_hours, price_confidence_score=item.confidence,
                price_status='VERIFIED_FREE' if item.price_status == PriceStatus.VERIFIED_FREE else 'ESTIMATED',
                estimated_total_cost=dict(min=ceil(item.price_min * party), max=ceil(item.price_max * party),
                                          currency='VND')))
        if len({p.opening_hours.timezone for p in places}) > 1:
            raise HTTPException(422, 'Select places in a single timezone')
        types = {kind for place in places for kind in place.types}
        interests = {}
        for day in times.days:
            for pref in day.preferences:
                if pref.value not in interests:
                    matched = {kind for pid in selected
                               if pref.value in prices[pid].candidate.suitability.matched_interests
                               for kind in prices[pid].candidate.types}
                    default_tags = pref.taxonomy_ids or list(interest_taxonomies(pref.value))
                    interests[pref.value] = routes.interest_types.get(pref.value,
                        default_tags or sorted((matched | ({pref.value} & types)) & PLANNING_TAXONOMIES))
                if pref.is_hard and not any(set(interests[pref.value]).intersection(
                        place.taxonomy_tags + place.types) for place in places):
                    raise HTTPException(422, f'No selected place type matches required interest: {pref.value}')
        return PlanningInput(trip_id=run.state.trip_id, time_constraints=times,
            interest_types=interests,
            budget=handoff.request.budget.model_dump() | {'amount': handoff.total_group_budget_vnd, 'scope': 'trip'},
            candidate_places=places, must_visit_place_ids=handoff.must_visit_place_ids,
            avoid_place_ids=handoff.avoid_place_ids, travel_time_matrix=routes.travel_time_matrix,
            travel_distance_matrix=routes.travel_distance_matrix, travel_cost_per_km=routes.travel_cost_per_km,
            weights=dict(alpha=.55, beta=.15, gamma=.15, delta=.15, normalized=True),
            optimization=dict(objective='maximize_total_utility', allow_optional_places_to_be_skipped=True,
                              cost_basis_hard_limit='max', cost_basis_objective='midpoint'),
            solver_config=dict(time_limit_seconds=15, random_seed=1, max_retries=1, num_workers=1))
    except (ValueError, KeyError) as exc:
        raise HTTPException(422, 'Check route units, ordering, prices, hours and candidate data') from exc
