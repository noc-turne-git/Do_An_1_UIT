"""Build a solver scenario from an active handoff and its routing locations."""
from fractions import Fraction
from math import ceil, floor

from ai.agents.budget.contracts import Group, PriceStatus
from ai.agents.recommendation.contracts import Taxonomy
from ai.orchestration.planning_handoff import PlanningHandoff
from ai.planning.constraints import cost_in_scope
from ai.planning.endpoint_references import resolve_endpoint_days
from ai.planning.routing_matrix import Coordinates, HaversineRoutingMatrix, RoutingMatrixProvider, with_open_endpoints
from shared.contracts import PlanningHotel, PlanningInput, PlanningPlace, TravelMatrix
from shared.errors import ApplicationError
from shared.planning_endpoints import VIRTUAL_IDS, day_endpoints


RELAXATION_TYPES = [Taxonomy.nature_scenery.value, Taxonomy.scenic_cafe.value, Taxonomy.wellness_spa.value]
RELAXATION_INTERESTS = {"relaxation", "thư giãn", "nghỉ dưỡng"}


def _model_score(score, *, role=None, outside_budget=False):
    scores = {rating.final_score for rating in score.ratings
              if (role is None or rating.role == role) and rating.final_score is not None}
    if len(scores) == 1:
        return floor(scores.pop() + .5)
    if not scores and outside_budget and score.normalized_place_score is not None:
        return floor(score.normalized_place_score + .5)
    return None


def _routing_locations(handoff: PlanningHandoff, endpoint_ids: set[str]) -> dict[str, Coordinates]:
    locations = {}
    for item in handoff.budget_evaluation.places:
        place = item.candidate
        if item.place_id != place.place_id or place.place_id in locations:
            raise ApplicationError("inconsistent_routing_place_id", f"Conflicting canonical ID for {item.place_id}")
        locations[place.place_id] = (place.location.latitude, place.location.longitude)
    for place_id in endpoint_ids & handoff.endpoint_locations.keys():
        endpoint = handoff.endpoint_locations[place_id]
        coordinates = (endpoint.latitude, endpoint.longitude)
        if place_id in locations and locations[place_id] != coordinates:
            raise ApplicationError("conflicting_routing_coordinates", f"Conflicting coordinates for {place_id}")
        locations[place_id] = coordinates
    if missing := sorted(endpoint_ids - locations.keys()):
        raise ApplicationError("missing_routing_coordinates", f"No handoff coordinates for {', '.join(missing)}")
    return locations


def build_planning_input(handoff, *, weights, optimization, solver_config,
                         travel_time_matrix=None, travel_distance_matrix=None,
                         routing_provider: RoutingMatrixProvider | None = None,
                         travel_cost_per_km=0, interest_types=None):
    """Project priced, compatible roles without fabricating schedule, cost or route evidence."""
    handoff = PlanningHandoff.model_validate(handoff.model_dump())
    if handoff.conflicts:
        raise ApplicationError("handoff_conflict", ", ".join(handoff.conflicts))
    if (travel_time_matrix is None) != (travel_distance_matrix is None):
        raise ApplicationError("missing_travel_matrices", "Both directional travel matrices are required")
    if any(blocker.startswith(("unresolved_included_budget_category:", "unresolved_excluded_budget_category:"))
           for blocker in handoff.blockers):
        raise ApplicationError("budget_scope_unresolved", "Agent C could not establish which charges are in scope")
    budget = handoff.request.budget.model_copy(update={"amount": handoff.total_group_budget_vnd, "scope": "whole_trip"})
    trip_budget = handoff.budget_evaluation.trip_budget
    if budget.amount is None or not trip_budget.party_size:
        raise ApplicationError("group_budget_unavailable", "Agent C must establish the group budget and party")
    scores = {score.place_id: score for score in handoff.scores}
    evaluated = {item.place_id: item for item in handoff.budget_evaluation.places}
    avoid = set(handoff.avoid_place_ids)
    must = set(handoff.must_visit_place_ids)
    stay = handoff.lodging
    if stay is None and (handoff.request.trip.lodging_required is True or handoff.request.trip.lodging_nights):
        raise ApplicationError("lodging_unmodelable", "The active stay requires a single hotel with dated room costs")
    nights = stay.nights if stay is not None else 0
    hotels, service_lengths = [], set()
    required_hotels = {key for key in must if evaluated[key].group == Group.ACCOMMODATION}
    if nights:
        if not stay.options or len(required_hotels) > 1:
            raise ApplicationError("lodging_unmodelable", "The active stay requires a single hotel with dated room costs")
        for option in stay.options:
            key = option.place_id
            if required_hotels and key not in required_hotels:
                continue
            place = evaluated[key].candidate
            evidence = place.hotel_stay
            score = _model_score(scores[key], role="night", outside_budget=not cost_in_scope(budget, "accommodation"))
            if score is None:
                continue
            service_lengths.add(evidence.service_minutes)
            hotels.append(PlanningHotel(
                place_id=key, name=place.name, latitude=place.location.latitude, longitude=place.location.longitude,
                score=score, nightly_cost=option.model_nightly_cost, currency=budget.currency,
                check_in=evidence.check_in, check_out=evidence.check_out,
                breakfast_included=evidence.breakfast_included is True, breakfast_start=evidence.breakfast_start,
                breakfast_end=evidence.breakfast_end, breakfast_duration_minutes=evidence.breakfast_duration_minutes,
            ))
        if not hotels or len(service_lengths) != 1:
            raise ApplicationError("lodging_unmodelable", "The solver requires eligible hotels with one service duration")
    elif required_hotels:
        raise ApplicationError("lodging_unmodelable", "A required hotel has no active stay")

    activities = []
    required_activities = must - required_hotels
    for key, item in evaluated.items():
        if key in avoid or item.group not in {Group.FOOD, Group.SIGHTSEEING}:
            continue
        if item.shared_cost_key or item.price_min is None or item.price_max is None:
            continue
        place = item.candidate
        category = "food" if item.group == Group.FOOD else "attraction_tickets"
        score = _model_score(scores[key], outside_budget=not cost_in_scope(budget, category))
        if score is None or place.recommendation is None:
            continue
        price_min = item.booking_total_vnd
        price_max = item.booking_max_total_vnd
        if price_min is None or price_max is None:
            price_min = floor(Fraction(str(item.price_min)) * trip_budget.party_size)
            price_max = ceil(Fraction(str(item.price_max)) * trip_budget.party_size)
        status = "VERIFIED_FREE" if item.price_status == PriceStatus.VERIFIED_FREE else "ESTIMATED"
        if price_max == 0 and status != "VERIFIED_FREE":
            continue
        activities.append(PlanningPlace(
            place_id=key, types=list(dict.fromkeys([place.category, *place.types])), score_places=score,
            visit_duration_typical=place.visit_duration.typical_minutes,
            estimated_total_cost={"min": price_min, "max": price_max, "currency": budget.currency},
            price_status=status, price_confidence_score=item.confidence, latitude=place.location.latitude,
            longitude=place.location.longitude, cluster_id=place.cluster_id, opening_hours=place.opening_hours,
        ))
    if not required_activities <= {place.place_id for place in activities}:
        raise ApplicationError("required_place_unmodelable", "A required place lacks a compatible solver price or score")

    times = resolve_endpoint_days(handoff.request, handoff.time_constraints,
                                  [item.candidate for item in evaluated.values()])
    endpoint_ids = {key for day in times.days for key in day_endpoints(day, nights) if key is not None}
    if travel_time_matrix is None:
        provider = HaversineRoutingMatrix() if routing_provider is None else routing_provider
        matrices = provider.build(_routing_locations(handoff, endpoint_ids - VIRTUAL_IDS))
        travel_time_matrix, travel_distance_matrix = matrices.time, matrices.distance

    def solver_matrix(matrix):
        payload = matrix.model_dump() if isinstance(matrix, TravelMatrix) else matrix
        return with_open_endpoints(TravelMatrix.model_validate(payload), endpoint_ids)

    travel_time_matrix = solver_matrix(travel_time_matrix)
    travel_distance_matrix = solver_matrix(travel_distance_matrix)
    ids = endpoint_ids | {item.place_id for item in [*activities, *hotels]}
    if not (ids <= set(travel_time_matrix.locations) and ids <= set(travel_distance_matrix.locations)):
        raise ApplicationError("missing_matrix_locations", "Matrices must cover activities, hotels and day endpoints")
    mapped_interests = {
        pref.value: RELAXATION_TYPES
        for day in times.days for pref in day.preferences
        if pref.value.strip().casefold() in RELAXATION_INTERESTS
    }
    mapped_interests.update(interest_types or {})
    return PlanningInput(
        trip_id=handoff.trip_id, budget=budget, time_constraints=times,
        candidate_places=activities, must_visit_place_ids=sorted(required_activities),
        avoid_place_ids=sorted(avoid), travel_time_matrix=travel_time_matrix,
        travel_distance_matrix=travel_distance_matrix, weights=weights, optimization=optimization,
        solver_config=solver_config, hotel_candidates=hotels, hotel_nights=nights,
        hotel_service_minutes=next(iter(service_lengths), 15), travel_cost_per_km=travel_cost_per_km,
        interest_types=mapped_interests,
    )
