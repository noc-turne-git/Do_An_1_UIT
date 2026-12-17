"""Lossless input for a future adapter to the solver's PlanningInput contract."""
from collections import defaultdict
from datetime import date
from fractions import Fraction
from typing import Literal
from uuid import UUID

from pydantic import Field, model_serializer, model_validator

from ai.agents.budget.contracts import (
    BudgetDiagnostic, BudgetEvaluation, BudgetInput, Group, PositiveCount, PriceStatus, RequiredCostAssessment,
)
from ai.agents.budget.demand import normalize_input
from ai.agents.budget.coverage import availability
from ai.orchestration.score_aggregation import PlaceScores, ScoreWeights, aggregate_scores
from ai.orchestration.interaction_contracts import RouteReason
from ai.orchestration.interaction_policy import confirmed_overrun
from ai.planning.endpoint_references import resolve_endpoint_days
from ai.planning.place_references import resolve_budget_must_visits, resolve_places
from shared.contracts import (
    ArtifactReferences, Contract, CostRange, DestinationResult, Location, Minutes, Model, NonEmpty, TimeConstraints,
    TripRequest,
)
from shared.errors import ApplicationError
from shared.planning_endpoints import VIRTUAL_IDS


class HandoffLineage(Model):
    workflow_id: UUID
    input_revision: Minutes
    refs: ArtifactReferences
    stop_reason: RouteReason

    @model_validator(mode="after")
    def upstream_refs(self):
        if not all((self.refs.trip_request_id, self.refs.destination_result_id, self.refs.time_constraints_id,
                    self.refs.candidates_id, self.refs.costed_candidates_id)):
            raise ValueError("handoff requires request, destination, time, pool and evaluation refs")
        if self.refs.planning_input_id or self.refs.itinerary_id or self.refs.validation_result_id:
            raise ValueError("handoff lineage may only reference upstream artifacts")
        return self


class LodgingOption(Model):
    place_id: str
    room_occupancies: tuple[PositiveCount, ...]
    group_per_night_vnd: CostRange

    @property
    def model_nightly_cost(self):
        """Use the upper end of the estimate for the solver's fixed group charge."""
        return self.group_per_night_vnd.max


class LodgingHandoff(Model):
    schema_version: Literal["1.0"] = "1.0"
    nights: Minutes
    check_in_date: date | None
    check_out_date: date | None
    options: list[LodgingOption]
    inventory_status: Literal["UNCONFIRMED"] = "UNCONFIRMED"


class EndpointLocation(Location):
    address: str | None = None


class PlanningHandoff(Contract):
    trip_id: UUID
    request: TripRequest
    destination: DestinationResult
    time_constraints: TimeConstraints
    budget_evaluation: BudgetEvaluation
    total_group_budget_vnd: int | None
    must_visit_place_ids: list[str]
    avoid_place_ids: list[str]
    place_score_ceiling: float = Field(gt=0)
    score_weights: ScoreWeights
    scores: list[PlaceScores]
    readiness: Literal["READY", "READY_WITH_WARNINGS", "INSUFFICIENT_DATA", "USER_ACTION_REQUIRED"]
    warnings: list[str]
    blockers: list[str]
    conflicts: list[str]
    engine_blockers: list[str]
    unresolved_must_visit: list[str] = Field(default_factory=list)
    must_visit_resolutions: dict[str, str | None] = Field(default_factory=dict)
    diagnostics: list[BudgetDiagnostic] = Field(default_factory=list)
    required_cost: RequiredCostAssessment | None = None
    lineage: HandoffLineage | None = None
    lodging: LodgingHandoff | None = None
    endpoint_locations: dict[NonEmpty, EndpointLocation] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_lodging(self):
        if VIRTUAL_IDS & (self.endpoint_locations.keys() | {item.place_id for item in self.budget_evaluation.places}):
            raise ValueError("Virtual endpoints cannot identify real handoff locations")
        stay = self.lodging
        if stay is None:
            return self
        evaluated = {item.place_id: item for item in self.budget_evaluation.places}
        if stay.nights != self.budget_evaluation.trip_budget.accommodation_nights:
            raise ValueError("Lodging nights differ from the active budget evaluation")
        dates = [day.date for day in self.time_constraints.days]
        if stay.options and (not 0 < stay.nights < len(dates) or
                             (stay.check_in_date, stay.check_out_date) != (dates[0], dates[stay.nights]) or
                             (dates[stay.nights] - dates[0]).days != stay.nights):
            raise ValueError("Lodging options require the active consecutive stay dates")
        ids = [option.place_id for option in stay.options]
        if len(set(ids)) != len(ids):
            raise ValueError("Duplicate lodging option")
        for option in stay.options:
            item = evaluated.get(option.place_id)
            if (option.place_id in self.avoid_place_ids or item is None or item.group != Group.ACCOMMODATION
                    or item.place_id != item.candidate.place_id or item.candidate.hotel_stay is None
                    or not any(rating.role == "night" for rating in item.ratings)
                    or sum(option.room_occupancies) != self.budget_evaluation.trip_budget.party_size
                    or (option.group_per_night_vnd.min, option.group_per_night_vnd.max) !=
                    (item.booking_total_vnd, item.booking_max_total_vnd)
                    or item.published_price is None):
                raise ValueError("Lodging option differs from the active role, price or candidate")
            rate = item.published_price.default_rate
            rooms = len(option.room_occupancies)
            if (rate.unit != "VND_PER_ROOM_NIGHT" or rate.min_vnd is None or rate.max_vnd is None
                    or (rooms * rate.min_vnd, rooms * rate.max_vnd) !=
                    (item.booking_total_vnd, item.booking_max_total_vnd)
                    or (item.published_price.hotel_reference_occupancy is not None
                        and max(option.room_occupancies) > item.published_price.hotel_reference_occupancy)):
                raise ValueError("Lodging allocation differs from the evaluated room-night price")
        if self.scores != aggregate_scores(self.budget_evaluation.places, self.place_score_ceiling, self.score_weights):
            raise ValueError("Lodging handoff scores differ from the active evaluation")
        return self

    @model_serializer(mode="wrap")
    def compatible_payload(self, handler):
        data = handler(self)
        if self.lineage is None:
            data.pop("lineage", None)
        if self.lodging is None:
            data.pop("lodging", None)
        if not self.endpoint_locations:
            data.pop("endpoint_locations", None)
        return data


def project_lodging(upstream, evaluation, must, avoid, blockers):
    hotels = [item for item in evaluation.places if item.group == Group.ACCOMMODATION
              and item.candidate.category == "hotel"]
    trip = upstream.request.trip
    if not (hotels or trip.lodging_required is True or trip.lodging_nights is not None):
        return None
    nights = evaluation.trip_budget.accommodation_nights
    dates = [day.date for day in upstream.time_constraints.days]
    if not nights:
        return LodgingHandoff(nights=0, check_in_date=None, check_out_date=None, options=[])
    if upstream.confirmed_nights is None:
        blockers.append("lodging_nights_unconfirmed")
    elif len({hotel.place_id for hotel in hotels} & must) > 1:
        blockers.append("multiple_required_hotels")
    else:
        options = []
        for hotel in hotels:
            selection = upstream.price_selections.get(hotel.place_id)
            if (hotel.place_id in avoid or hotel.candidate.hotel_stay is None or not selection
                    or not selection.room_occupancies or hotel.booking_total_vnd is None
                    or hotel.booking_max_total_vnd is None or (hotel.published_price is None
                    or hotel.published_price.default_rate.unit != "VND_PER_ROOM_NIGHT")
                    or any(availability(hotel.candidate, day, None, 0) == "UNAVAILABLE" for day in dates[:nights])):
                continue
            options.append(LodgingOption(place_id=hotel.place_id, room_occupancies=selection.room_occupancies,
                                         group_per_night_vnd=CostRange(min=hotel.booking_total_vnd,
                                                                      max=hotel.booking_max_total_vnd)))
        if not options:
            blockers.append("no_modelable_hotel")
        elif ({hotel.place_id for hotel in hotels} & must) - {option.place_id for option in options}:
            blockers.append("required_hotel_unmodelable")
        return LodgingHandoff(nights=nights, check_in_date=dates[0], check_out_date=dates[nights],
                              options=sorted(options, key=lambda option: option.place_id))
    return LodgingHandoff(nights=nights, check_in_date=None, check_out_date=None, options=[])


def prepare_planning_handoff(trip_id, upstream: BudgetInput, evaluation: BudgetEvaluation,
                             ceiling: float, weights: ScoreWeights, *, lineage=None) -> PlanningHandoff:
    request, places = upstream.request, upstream.places
    evaluated = {item.place_id: item for item in evaluation.places}
    if (len(evaluation.places) != len(places) or evaluated.keys() != {place.place_id for place in places}
            or evaluation.recommendation_report != upstream.recommendation_report
            or any(evaluated[p.place_id].candidate != p or evaluated[p.place_id].place_score != (
                p.recommendation.score.place_score if p.recommendation else None) for p in places)):
        raise ApplicationError("planning_input_inconsistent", "Budget evaluation differs from Agent B candidates")

    budget = evaluation.trip_budget
    required = resolve_budget_must_visits(upstream)
    must = {place_id for place_id in required.values() if place_id}
    must.update(item.place_id for item in evaluation.places if item.must_visit)
    unresolved = list(dict.fromkeys([*(ref for ref, key in required.items() if key is None),
                                     *evaluation.unresolved_must_visit]))
    avoid = {place_id for place_id in resolve_places(request.destination.avoid_places, places).values() if place_id}
    warnings = [*(evaluation.recommendation_report.warnings if evaluation.recommendation_report else []), *budget.warnings]
    if evaluation.recommendation_report:
        warnings.extend(f"recommendation_group_exhausted:{group}" for group in evaluation.recommendation_report.exhausted_groups)
    blockers, conflicts = [], []
    conflicts.extend(f"unresolved_must_visit:{ref}" for ref in unresolved)
    conflicts.extend(f"must_visit_avoid_conflict:{key}" for key in sorted(must & avoid))
    if not places:
        blockers.append("no_candidates")
    if budget.total_per_person is None:
        blockers.append("per_person_budget_unavailable")
    for category in request.budget.includes:
        if f"unsupported_budget_category:{category}" in budget.warnings:
            blockers.append(f"unresolved_included_budget_category:{category}")
    for category in request.budget.excludes:
        if f"unsupported_budget_category:{category}" in budget.warnings:
            blockers.append(f"unresolved_excluded_budget_category:{category}")
    if "time_demand_constraints_unmet" in budget.warnings:
        blockers.append("time_demand_constraints_unmet")
    diagnostics = evaluation.diagnostics
    cost = evaluation.required_cost
    if cost is not None and (confirmed_overrun(cost) if lineage else cost.status == "ABOVE_ALLOWED_BUDGET"):
        conflicts.append("must_visit_minimum_above_allowed_budget")
    elif cost is None and budget.total_per_person is not None:
        # Old checkpoints carry the known minimum only in per-person VND.
        normalized = normalize_input(upstream)
        hard_cap = (Fraction(normalized.total_group, budget.party_size)
                    if normalized.total_group is not None and budget.party_size
                    and normalized.per_person == budget.total_per_person else budget.total_per_person)
        allowed = hard_cap * (1 + Fraction(str(request.budget.max_overrun_percent)) / 100)
        if Fraction(str(budget.known_must_visit_min_per_person)) > allowed:
            conflicts.append("must_visit_minimum_above_allowed_budget")

    by_role = defaultdict(list)
    for item in evaluation.places:
        if item.candidate.recommendation:
            warnings.extend(f"{item.place_id}:{message}" for message in item.candidate.recommendation.warnings)
        warnings.extend(f"{item.place_id}:{message}" for message in item.warnings)
        if item.price_status == PriceStatus.UNKNOWN:
            warnings.append(f"unknown_price:{item.place_id}")
            if (cost is None and item.place_id in must and item.group in budget.included_groups):
                blockers.append(f"must_visit_price_unknown:{item.place_id}")
        if item.place_id not in avoid:
            for rating in item.ratings:
                by_role[rating.role].append(rating)
    if cost is None:
        required_meals = {meal.type for day in upstream.time_constraints.days for meal in day.meal_windows if meal.required}
        for role in sorted(required_meals | {role for role, count in budget.demand_counts.items() if count}):
            ratings = by_role[role]
            if not ratings:
                (blockers if role in required_meals else warnings).append(f"missing_candidates_for_role:{role}")
            comparable = [r for r in ratings if r.reference_budget is not None]
            if comparable and not any(r.budget_status in {"WITHIN_REFERENCE", "PARTIAL"} for r in comparable):
                warnings.append(f"no_candidates_within_reference:{role}")
    else:
        for diagnostic in diagnostics:
            if diagnostic.severity == "CONFLICT":
                continue  # Project conflicts using the longstanding codes above.
            target = blockers if diagnostic.severity == "BLOCKER" else warnings
            role = diagnostic.role
            if diagnostic.code in {"MISSING_CANDIDATES", "CANDIDATES_UNAVAILABLE"}:
                target.append(f"missing_candidates_for_role:{role}")
            elif diagnostic.code == "ABOVE_REFERENCE":
                target.append(f"no_candidates_within_reference:{role}")
            if diagnostic.code == "PRICE_UNAVAILABLE" and diagnostic.date is None and diagnostic.missing_slots is None:
                if diagnostic.required:
                    target.extend(f"must_visit_price_unknown:{key}" for key in diagnostic.place_ids)
            else:
                suffix = ":".join(str(value) for value in (role, diagnostic.date, *diagnostic.place_ids)
                                  if value is not None)
                target.append(f"{diagnostic.code.lower()}:{suffix}" if suffix else diagnostic.code.lower())

    scores = aggregate_scores(evaluation.places, ceiling, weights)
    if places and not any(r.final_rank for place in scores for r in place.ratings):
        warnings.append("no_ranked_candidates")
    readiness = ("USER_ACTION_REQUIRED" if conflicts else "INSUFFICIENT_DATA" if blockers else
                 "READY_WITH_WARNINGS" if warnings else "READY")
    engine_blockers = []
    lodging = project_lodging(upstream, evaluation, must, avoid, engine_blockers)
    if any(item.shared_cost_key for item in evaluation.places):
        engine_blockers.append("planning_input_lacks_shared_costs")
    try:
        endpoint_days = resolve_endpoint_days(request, upstream.time_constraints, places)
    except ApplicationError as exc:
        engine_blockers.append(exc.code)
    else:
        if any(key is not None and key not in evaluated and key not in VIRTUAL_IDS
               for day in endpoint_days.days for key in (day.start_location_id, day.end_location_id)):
            engine_blockers.append("unresolved_day_endpoints")
    amount = normalize_input(upstream).total_group if budget.total_per_person is not None else None
    return PlanningHandoff(
        schema_version="1.1" if lineage else "1.0",
        trip_id=trip_id, request=request, destination=upstream.destination, time_constraints=upstream.time_constraints,
        budget_evaluation=evaluation, total_group_budget_vnd=amount, must_visit_place_ids=sorted(must),
        avoid_place_ids=sorted(avoid), place_score_ceiling=ceiling, score_weights=weights, scores=scores,
        readiness=readiness, warnings=list(dict.fromkeys(warnings)), blockers=list(dict.fromkeys(blockers)),
        conflicts=conflicts, engine_blockers=engine_blockers, unresolved_must_visit=unresolved,
        must_visit_resolutions=required, diagnostics=diagnostics, required_cost=cost, lineage=lineage, lodging=lodging,
    )
