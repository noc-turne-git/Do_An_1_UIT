"""Build a solver scenario from an active handoff and its routing locations."""
from math import floor
from time import monotonic

from ai.agents.budget.contracts import Group, Price, PriceStatus
from ai.agents.budget.price_rules import price_rules
from ai.agents.destination.agent import constraint_areas
from ai.agents.destination.catalog import area_key
from ai.agents.recommendation.agent import banned_place_types, classifier_constraints, _hotel_amenity_requirements
from ai.agents.recommendation.features import applies, supported
from ai.logging import log_execution
from ai.workflows.planning.planning_handoff import PlanningHandoff, shared_purchase_exclusions
from ai.planning.constraints import DINING_TYPES, MEALS, map_only, cost_in_scope, transport_mode_allowed
from ai.planning.endpoint_references import resolve_endpoint_days
from ai.planning.meal_requirements import planner_meal_requirements
from ai.planning.place_references import (
    bind_meal_requirements, bind_price_limits, bind_visit_requirements, match_place_references, place_key,
    required_place_references, untyped_must_do,
)
from ai.planning.requirement_intent import (
    ROOM_CLARIFICATION, normalize_requirement_intent, room_booking_clauses,
    unresolved_requirements, unresolved_room_booking,
)
from ai.planning.routing_matrix import Coordinates, RoutingMatrixProvider, routing_quality, with_open_endpoints
from ai.planning.road_routing import OSRMRoutingMatrix, UnroutablePlace
from shared.budget_scope import requests_only_transport_cost
from shared.contracts import PlanningHotel, PlanningInput, PlanningPlace, PlanningRoomRate, PriceSnapshot, SharedPass, TravelMatrix
from shared.errors import ApplicationError
from shared.transport import selected_transport, transport_mode
from shared.planning_endpoints import VIRTUAL_END, VIRTUAL_IDS, VIRTUAL_START, day_endpoints
from shared.taxonomy import Taxonomy, planning_interest, place_taxonomies, planning_place_tags, matches_interest


def _model_score(score, *, role=None, outside_budget=False):
    scores = {rating.final_score for rating in score.ratings
              if (role is None or rating.role == role) and rating.final_score is not None}
    if len(scores) == 1:
        return floor(scores.pop() + .5)
    if not scores and outside_budget and score.normalized_place_score is not None:
        return floor(score.normalized_place_score + .5)
    return None


def _price_snapshot(item, party_size, artifact_id):
    evidence = Price.model_validate(item.model_dump(include=set(Price.model_fields))).model_dump(mode="json")
    published = item.published_price
    source_status = item.source_price_status or item.price_status
    booking = ({"min": item.booking_total_vnd, "max": item.booking_max_total_vnd}
               if item.booking_total_vnd is not None and item.booking_max_total_vnd is not None else None)
    sources = item.source_urls or (published.default_rate.source_urls if published else [])
    conditions = item.conditions or ([published.default_rate.conditions] if published else [])
    return PriceSnapshot(
        source_status=source_status, evaluated_status=item.price_status, party_size=party_size, currency="VND",
        normalized_min=item.price_min, normalized_max=item.price_max, booking_cost=booking,
        confidence=item.confidence, source_urls=sources, conditions=conditions, evidence=evidence,
        evaluation_artifact_id=artifact_id,
    )


def _shared_passes(activities, evaluated, snapshots):
    """Group scheduled visits by the ticket Agent C resolved for them."""
    members = {}
    for place in activities:
        if place.activity_role == "visit" and (key := evaluated[place.place_id].shared_cost_key):
            members.setdefault(key, []).append(place.place_id)
    passes = []
    for key, ids in sorted(members.items()):
        rule = price_rules().products.get(key)
        passes.append(SharedPass(product_key=key, place_ids=sorted(ids), cost=snapshots[ids[0]].group_cost(),
                                 valid_days=rule.valid_days if rule else 1))
    return passes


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
    # Validate endpoint identity against the original pin first. Only the
    # road-network request uses the separate access point.
    for item in handoff.budget_evaluation.places:
        if access := item.candidate.location.road_access:
            locations[item.place_id] = (access.latitude, access.longitude)
    return locations


def _check_hard_intent(handoff, request, candidates):
    if classifier_constraints(request):
        raise ApplicationError("hard_requirement_unsupported", "Clarify mandatory activities or conditions before planning")
    if skipped := untyped_must_do(request):
        # Older requests stored free text here. The itinerary text names it as not applied.
        log_execution(step="planning_input_builder", event_type="planning.legacy_must_do", phase="skipped",
                      result={"must_do": skipped})
    region = handoff.destination.selected_region
    selected_area = area_key(region.city or "") if region else None
    for constraint in request.additional_constraints:
        if (constraint.is_hard and constraint.type == "place_feature" and constraint.quantifier == "all"
                and any(applies(constraint, p) and not supported(p, constraint) for p in candidates)):
            raise ApplicationError("place_feature_unverified", "Refresh venue evidence before planning")
        if not constraint.is_hard or constraint.type not in {"require_region", "avoid_region"}:
            continue
        areas = constraint_areas(constraint.description)
        if not areas or not selected_area or (selected_area in areas) != (constraint.type == "require_region"):
            raise ApplicationError("region_requirement_unverified", "The selected destination does not verify the required region")
    avoided = {key for matches in match_place_references(request.destination.avoid_places, candidates).values()
               for key in matches}
    banned = banned_place_types(request)
    avoided.update(place.place_id for place in candidates if banned.intersection(
        [place.category, *place.types, *place.taxonomy_tags]))
    if not avoided <= set(handoff.avoid_place_ids):
        raise ApplicationError("planning_input_inconsistent", "Handoff omitted an avoided place or place type")
    matches = match_place_references(required_place_references(request), candidates)
    for reference, identifiers in matches.items():
        resolved = handoff.must_visit_resolutions.get(reference)
        if resolved is None and len(identifiers) == 1:
            resolved = identifiers[0]
        if resolved not in identifiers or resolved not in handoff.must_visit_place_ids:
            raise ApplicationError("required_place_unresolved", f"Mandatory place reference needs confirmation: {reference}")
    amenities = set(_hotel_amenity_requirements(request))
    if amenities:
        hotels = {item.place_id: item for item in candidates}
        if not handoff.lodging or not handoff.lodging.options or any(
            not amenities <= {place_key(note) for note in hotels[option.place_id].constraints.accessibility_notes}
            for option in handoff.lodging.options
        ):
            raise ApplicationError("lodging_requirement_unverified", "No lodging evidence verifies the required amenities")


def build_planning_input(handoff, *, weights, optimization, solver_config,
                         travel_time_matrix=None, travel_distance_matrix=None,
                         routing_provider: RoutingMatrixProvider | None = None,
                         interest_types=None, evaluation_artifact_id=None,
                         selected_place_ids: set[str] | None = None, travel_cost_per_km=None):
    """Project priced, compatible roles without fabricating schedule, cost or route evidence."""
    handoff = PlanningHandoff.model_validate(handoff.model_dump())
    request = normalize_requirement_intent(handoff.request)
    if room_booking_clauses(request):
        stay = handoff.lodging
        requirement = request.trip.room_requirement
        if (unresolved_room_booking(request) or request != handoff.request
                or not stay or stay.nights != request.trip.lodging_nights or not stay.options
                or any(len(option.room_occupancies) != (requirement.room_count or len(requirement.occupancies))
                       or requirement.occupancies and option.room_occupancies != requirement.occupancies
                       for option in stay.options)):
            raise ApplicationError(ROOM_CLARIFICATION, "Refresh or clarify the mandatory room count and nights")
    candidates = [item.candidate for item in handoff.budget_evaluation.places]
    _check_hard_intent(handoff, request, candidates)
    expected_prices = bind_price_limits(request, candidates, handoff.must_visit_resolutions)
    expected_meals = bind_meal_requirements(handoff.time_constraints, candidates, handoff.must_visit_resolutions)
    if (unresolved_requirements(request) or request != handoff.request
            or handoff.price_limits != expected_prices or handoff.meal_requirements != expected_meals
            or any(item not in handoff.time_constraints.meal_requirements for item in planner_meal_requirements(request))
            or any(not any(pref.is_hard and pref.value == item.text and pref.taxonomy_ids == item.taxonomy_ids
                           and pref.service_tags == item.service_tags
                           for pref in handoff.time_constraints.required_interests)
                   for item in request.preferences.taxonomy_interests if item.is_hard)):
        raise ApplicationError("requirements_need_refresh", "Refresh or clarify the saved price and meal requirements")
    exclusions = shared_purchase_exclusions(handoff.budget_evaluation, set(handoff.must_visit_place_ids),
                                           set(handoff.avoid_place_ids))
    if required := [item.place_id for item in exclusions if item.required]:
        code = next(item.reason_code for item in exclusions if item.required)
        raise ApplicationError(code, ", ".join(required))
    excluded = {item.place_id: item.reason_code for item in exclusions}
    if handoff.conflicts:
        raise ApplicationError("handoff_conflict", ", ".join(handoff.conflicts))
    if (travel_time_matrix is None) != (travel_distance_matrix is None):
        raise ApplicationError("missing_travel_matrices", "Both directional travel matrices are required")
    if any(blocker.startswith(("unresolved_included_budget_category:", "unresolved_excluded_budget_category:"))
           for blocker in handoff.blockers):
        raise ApplicationError("budget_scope_unresolved", "Agent C could not establish which charges are in scope")
    budget = handoff.request.budget.model_copy(update={
        "amount": handoff.total_group_budget_vnd, "scope": "whole_trip", "currency": "VND",
    })
    if requests_only_transport_cost(budget):
        raise ApplicationError("transport_budget_out_of_scope", "The requested budget covers only transport")
    trip_budget = handoff.budget_evaluation.trip_budget
    if (budget.amount is None and handoff.request.budget.amount is not None) or not trip_budget.party_size:
        raise ApplicationError("group_budget_unavailable", "Agent C must establish the group budget and party")
    scores = {score.place_id: score for score in handoff.scores}
    evaluated = {item.place_id: item for item in handoff.budget_evaluation.places}
    artifact_id = handoff.lineage.refs.costed_candidates_id if handoff.lineage else evaluation_artifact_id
    snapshots = {key: _price_snapshot(item, trip_budget.party_size, artifact_id) for key, item in evaluated.items()}
    avoid = set(handoff.avoid_place_ids)
    must = set(handoff.must_visit_place_ids)
    stay = handoff.lodging
    if stay is None and (handoff.request.trip.lodging_required is True or handoff.request.trip.lodging_nights):
        raise ApplicationError("lodging_unmodelable", "The active stay requires a single hotel with dated room costs")
    nights = stay.nights if stay is not None else 0
    hotels, service_lengths = [], set()
    required_hotels = {key for key in must if evaluated[key].group == Group.ACCOMMODATION}
    visit_requirements = bind_visit_requirements(request, candidates, handoff.must_visit_resolutions)
    durations = {item.place_id: item.duration_minutes for item in visit_requirements
                 if item.place_id is not None and item.duration_minutes is not None}
    if any(durations.get(item.place_id, item.duration_minutes) != item.duration_minutes
           for item in visit_requirements if item.duration_minutes is not None):
        raise ApplicationError("planning_input_inconsistent", "Two references give one venue different durations")
    if nights:
        if not stay.options or len(required_hotels) > 1:
            raise ApplicationError("lodging_unmodelable", "The active stay requires a single hotel with dated room costs")
        for option in stay.options:
            key = option.place_id
            if selected_place_ids is not None and key not in selected_place_ids:
                continue
            if key in excluded or required_hotels and key not in required_hotels:
                continue
            item = evaluated[key]
            place = item.candidate
            evidence = place.hotel_stay
            score = _model_score(scores[key], role="night", outside_budget=not cost_in_scope(budget, "accommodation"))
            if score is None:
                continue
            service_lengths.add(evidence.service_minutes)
            hotels.append(PlanningHotel(
                place_id=key, name=place.name, latitude=place.location.latitude, longitude=place.location.longitude,
                score=score, nightly_cost=option.model_nightly_cost, currency=budget.currency,
                check_in=evidence.check_in, check_out=evidence.check_out,
                service_minutes=evidence.service_minutes, service_minutes_source=evidence.service_minutes_source,
                check_in_until=evidence.check_in_until, check_out_from=evidence.check_out_from,
                check_in_policy=evidence.check_in_policy, schedule_basis=evidence.schedule_basis,
                check_in_source_url=evidence.check_in_source_url,
                breakfast_included=evidence.breakfast_included is True, breakfast_start=evidence.breakfast_start,
                breakfast_end=evidence.breakfast_end, breakfast_duration_minutes=evidence.breakfast_duration_minutes,
                room_rate=PlanningRoomRate(
                    room_occupancies=option.room_occupancies, group_per_night=option.group_per_night_vnd,
                    price_status=item.price_status, confidence=item.confidence, source_urls=item.source_urls,
                    evidence_type=item.published_price.default_rate.evidence_type,
                    dataset_sha256=item.published_price.dataset_sha256,
                ),
            ))
        if not hotels:
            raise ApplicationError("lodging_unmodelable", "The solver requires an eligible hotel")
    elif required_hotels:
        raise ApplicationError("lodging_unmodelable", "A required hotel has no active stay")

    activities = []
    hotel_ids = {hotel.place_id for hotel in hotels}
    pins, omissions = [], []
    exclusions = {}
    protected = must | (selected_place_ids or set()) | {
        item.place_id for item in [*handoff.meal_requirements, *handoff.price_limits] if item.is_hard
    }
    required_activities = must - required_hotels
    for key, item in evaluated.items():
        if selected_place_ids is not None and key not in selected_place_ids:
            exclusions[key] = "not_selected"
            continue
        if key in avoid:
            exclusions[key] = "avoided"
            continue
        if item.group == Group.ACCOMMODATION:
            if nights and key not in hotel_ids:
                exclusions[key] = excluded.get(key, "lodging_ineligible")
            continue
        if item.group not in {Group.FOOD, Group.SIGHTSEEING}:
            exclusions[key] = "unsupported_group"
            continue
        # A pier enables pickup/drop-off. It cannot pay for a shared boat
        # ticket or turn a trip to the pier into a completed island visit.
        if map_only(item.candidate) or (key in excluded and item.candidate.location.road_access):
            pin = item.candidate
            if key in protected:
                raise ApplicationError("road_route_unavailable",
                    f"{pin.name} chỉ có thể hiển thị trên bản đồ. Bạn có muốn bỏ yêu cầu ghé điểm này không?")
            pins.append(dict(place_id=key, name=pin.name, latitude=pin.location.latitude,
                             longitude=pin.location.longitude))
            exclusions[key] = "map_only"
            continue
        if key in excluded:
            exclusions[key] = excluded[key]
            continue
        if item.price_min is None or item.price_max is None:
            exclusions[key] = "price_missing"
            continue
        place = item.candidate
        category = "food" if item.group == Group.FOOD else "attraction_tickets"
        types = list(dict.fromkeys([place.category, *place.types]))
        tags = place.taxonomy_tags or place_taxonomies(place.primary_taxonomy or place.category, place.types)
        if place.primary_taxonomy == Taxonomy.hotel or not place.primary_taxonomy and place.category == "hotel":
            raise ApplicationError("invalid_activity_taxonomy", f"Hotel {key} cannot enter the activity pool")
        outside_budget = not cost_in_scope(budget, category)
        meal_scores = None
        cafe = any(rating.role == "cafe" for rating in scores[key].ratings)
        if cafe and "cafe" not in types:
            types.append("cafe")
        is_meal = (not cafe and item.group == Group.FOOD and
                   bool(DINING_TYPES.intersection([place.primary_taxonomy] if place.primary_taxonomy else types)))
        if is_meal:
            meal_scores = {
                rating.role: score for rating in scores[key].ratings if rating.role in MEALS
                and (score := _model_score(scores[key], role=rating.role, outside_budget=outside_budget)) is not None
            }
        score = (_model_score(scores[key], outside_budget=outside_budget) if meal_scores is None
                 else max(meal_scores.values(), default=None))
        if score is None or place.recommendation is None:
            exclusions[key] = "role_score_missing"
            continue
        cost = snapshots[key].group_cost()
        if cost is None:
            exclusions[key] = "normalized_price_missing"
            continue
        status = item.price_status if item.price_status in {PriceStatus.VERIFIED_FREE, PriceStatus.ESTIMATED_FREE} else "ESTIMATED"
        if cost.max == 0 and status == "ESTIMATED":
            exclusions[key] = "zero_cost_without_free_status"
            continue
        activities.append(PlanningPlace(
            dish_types=place.dish_types,
            experience_type=place.experience_type,
            place_id=key, types=types, score_places=score, meal_scores=meal_scores,
            primary_taxonomy=place.primary_taxonomy, taxonomy_tags=list(tags), activity_role="meal" if is_meal else "visit",
            budget_category=category,
            visit_duration_typical=durations.get(key, place.visit_duration.typical_minutes),
            estimated_total_cost={**cost.model_dump(), "currency": budget.currency},
            price_status=status, price_confidence_score=item.confidence, latitude=place.location.latitude,
            longitude=place.location.longitude, cluster_id=place.cluster_id, opening_hours=place.opening_hours,
            hours_known=place.hours_known, always_open=place.always_open,
            constraints=place.constraints, data_quality=place.data_quality,
            suitable_time_slots=place.recommendation.suitable_time_slots,
        ))
    if not required_activities <= {place.place_id for place in activities}:
        raise ApplicationError("required_place_unmodelable", "A required place lacks a compatible solver price or score")
    required_groups = []
    active_ids = {p.place_id for p in activities}
    for rule in request.additional_constraints:
        if rule.type == "place_feature" and rule.min_count:
            ids = sorted(p.place_id for p in candidates if p.place_id in active_ids
                         and applies(rule, p) and supported(p, rule))
            if len(ids) < rule.min_count:
                raise ApplicationError("place_feature_unverified", "Not enough priced venues with verified features")
            required_groups.append(dict(constraint_id=rule.constraint_id, place_ids=ids, min_count=rule.min_count))

    times = resolve_endpoint_days(handoff.request, handoff.time_constraints,
                                  [item.candidate for item in evaluated.values()])
    if nights:
        # A booking alone only anchors the nights actually spent at the hotel.
        # Explicit pickup/drop-off points always take precedence.
        days = []
        for day in times.days:
            defaults = {}
            if day.day == 1 and day.start_location_id is None:
                defaults['start_location_id'] = VIRTUAL_START
            if day.day == nights + 1 and day.end_location_id is None:
                defaults['end_location_id'] = VIRTUAL_END
            days.append(day.model_copy(update=defaults))
        times = times.model_copy(update={'days': days})
    endpoint_ids = {key for day in times.days for key in day_endpoints(day, nights) if key is not None}
    requested_modes = handoff.request.preferences.transport_modes
    selected = selected_transport(requested_modes)
    if selected is None or handoff.request.meta.field_sources.get("preferences.transport_modes") == "default":
        raise ApplicationError("unsupported_transport_mode" if requested_modes else "missing_transport_mode",
                               "Select one supported local transport mode")
    access_points = {key: item.candidate.location.road_access for key, item in evaluated.items()
                     if item.candidate.location.road_access is not None}
    for pin in pins:
        if pin["place_id"] in endpoint_ids and pin["place_id"] not in access_points:
            raise ApplicationError("road_route_unavailable",
                f"{pin['name']} chưa có điểm đón trả đường bộ. Bạn chọn vị trí khác nhé.")
    if travel_time_matrix is None:
        provider = OSRMRoutingMatrix(mode=selected) if routing_provider is None else routing_provider
        locations = _routing_locations(handoff, endpoint_ids - VIRTUAL_IDS)
        protected.update(endpoint_ids)
        active = {p.place_id for p in [*activities, *hotels]} | (endpoint_ids - VIRTUAL_IDS)
        hard_tags = [planning_interest(pref, interest_types or {}) for pref in
                     [*times.required_interests, *(pref for day in times.days for pref in day.preferences)]
                     if pref.is_hard]
        started = monotonic()
        deadline = started + 40
        while True:
            try:
                matrices = provider.build({key: locations[key] for key in sorted(active)})
                break
            except UnroutablePlace as exc:
                key = exc.place_id
                if key not in active or key not in evaluated or monotonic() >= deadline:
                    raise
                name = evaluated[key].candidate.name
                remaining = [p for p in activities if p.place_id != key]
                stays = [p for p in hotels if p.place_id != key]
                if (key in protected or (hotels and not stays) or (activities and not remaining)
                        or any(len(set(g["place_ids"]) - {key}) < g["min_count"] for g in required_groups)
                        or any(matches_interest(planning_place_tags(p), tags)
                               and not any(matches_interest(planning_place_tags(q), tags) for q in remaining)
                               for p in activities if p.place_id == key for tags in hard_tags if tags)):
                    raise ApplicationError("road_route_unavailable",
                        f"Không tìm được đường bộ đến {name}. Bạn có thể chọn địa điểm khác không?") from exc
                for group in required_groups:
                    group["place_ids"] = [pid for pid in group["place_ids"] if pid != key]
                activities, hotels = remaining, stays
                omissions.append(name)
                exclusions[key] = "road_route_unavailable"
                active.remove(key)
        travel_time_matrix, travel_distance_matrix = matrices.time, matrices.distance
        log_execution(step="planning_input_builder", event_type="planning.routing_timing", phase="completed",
                      result={"seconds": monotonic() - started, "locations": len(active)})

    def solver_matrix(matrix):
        payload = matrix.model_dump() if isinstance(matrix, TravelMatrix) else matrix
        validated = TravelMatrix.model_validate(payload)
        canonical = transport_mode(validated.mode)
        if canonical is not None:
            validated = validated.model_copy(update={"mode": canonical})
        return with_open_endpoints(validated, endpoint_ids)

    travel_time_matrix = solver_matrix(travel_time_matrix)
    travel_distance_matrix = solver_matrix(travel_distance_matrix)
    modeled = {item.place_id for item in [*activities, *hotels]}
    if (transport_mode(travel_time_matrix.mode) != selected or transport_mode(travel_distance_matrix.mode) != selected
            or any(not transport_mode_allowed(day, travel_time_matrix.mode) for day in times.days)):
        raise ApplicationError("unsupported_transport_mode", "Routing data does not cover the requested transport mode")
    modeled = {item.place_id for item in [*activities, *hotels]}
    if selected_place_ids is not None and modeled != selected_place_ids:
        raise ApplicationError("invalid_place_selection", "Selected places must have eligible prices and scores")
    ids = endpoint_ids | modeled
    if not (ids <= set(travel_time_matrix.locations) and ids <= set(travel_distance_matrix.locations)):
        raise ApplicationError("missing_matrix_locations", "Matrices must cover activities, hotels and day endpoints")
    invalid_required = sorted(
        place_id for i, place_id in enumerate(travel_time_matrix.locations)
        if travel_time_matrix.values[i][i] is None and place_id in endpoint_ids | required_activities
    )
    if invalid_required:
        raise ApplicationError("required_routing_coordinates_unavailable",
                               f"Invalid routing coordinates for required locations: {', '.join(invalid_required)}")
    overrides = interest_types or {}
    mapped_interests = {}

    def map_interest(pref, context):
        try:
            tags = planning_interest(pref, overrides)
        except ValueError as exc:
            raise ApplicationError("invalid_interest_taxonomy", str(exc)) from exc
        if tags:
            mapped_interests[pref.value] = list(tags)
        elif pref.is_hard:
            raise ApplicationError(
                "unmapped_required_interest", f"{context}: no planning taxonomy for {pref.value}",
            )

    for day in times.days:
        for pref in day.preferences:
            map_interest(pref, f"Day {day.day}")
    for pref in times.required_interests:
        map_interest(pref, "Trip")
    # Endpoint-only stops already get their original marker from the day.
    pins = [pin for pin in pins if pin["place_id"] not in endpoint_ids]
    revisit_counts = {}
    for item in request.revisits:
        place_id = handoff.must_visit_resolutions.get(item.place_reference)
        if place_id not in {place.place_id for place in activities}:
            raise ApplicationError("required_place_unmodelable", "Revisit venue is unavailable for scheduling")
        if place_id in revisit_counts and revisit_counts[place_id] != item.occurrences:
            raise ApplicationError("planning_input_inconsistent", "Conflicting counts for the same revisit venue")
        revisit_counts[place_id] = item.occurrences
    if request.allow_restaurant_repeats:
        optimization = optimization.model_copy(update={"allow_restaurant_repeats": True})
    quality = routing_quality(travel_time_matrix)
    log_execution(step="planning_input_builder", event_type="planning.adapter_selection", phase="completed",
                  result={"eligible_activity_ids": [place.place_id for place in activities],
                          "eligible_hotel_ids": [hotel.place_id for hotel in hotels],
                          "excluded": exclusions,
                          "routing_quality": quality.model_dump() if quality else None})
    return PlanningInput(
        candidate_exclusions=exclusions, routing_quality=quality,
        road_access_points={key: point for key, point in access_points.items() if key in ids},
        map_only_places=pins, routing_omissions=omissions, required_place_groups=required_groups,
        trip_id=handoff.trip_id, budget=budget, time_constraints=times,
        budget_guidance=trip_budget.guidance,
        candidate_places=activities, must_visit_place_ids=sorted(required_activities),
        avoid_place_ids=sorted(avoid), travel_time_matrix=travel_time_matrix,
        travel_distance_matrix=travel_distance_matrix, weights=weights, optimization=optimization,
        solver_config=solver_config, hotel_candidates=hotels, hotel_nights=nights,
        travel_cost_per_km=travel_cost_per_km,
        hotel_service_minutes=next(iter(service_lengths)) if len(service_lengths) == 1 else 15,
        interest_types=mapped_interests, price_snapshots=snapshots,
        shared_passes=_shared_passes(activities, evaluated, snapshots),
        price_limits=handoff.price_limits, meal_requirements=handoff.meal_requirements, revisit_counts=revisit_counts,
        visit_requirements=visit_requirements,
    )
