"""Lossless input for a future adapter to the solver's PlanningInput contract."""
from collections import defaultdict
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import Field

from ai.agents.budget.contracts import BudgetEvaluation, BudgetInput, PriceStatus
from ai.orchestration.score_aggregation import PlaceScores, ScoreWeights, aggregate_scores
from ai.planning.place_references import resolve_places
from shared.contracts import Contract, DestinationResult, TimeConstraints, TripRequest
from shared.errors import ApplicationError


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


def prepare_planning_handoff(trip_id, upstream: BudgetInput, evaluation: BudgetEvaluation,
                             ceiling: float, weights: ScoreWeights) -> PlanningHandoff:
    request, places = upstream.request, upstream.places
    evaluated = {item.place_id: item for item in evaluation.places}
    if (len(evaluation.places) != len(places) or evaluated.keys() != {place.place_id for place in places}
            or evaluation.recommendation_report != upstream.recommendation_report
            or any(evaluated[p.place_id].candidate != p or evaluated[p.place_id].place_score != (
                p.recommendation.score.place_score if p.recommendation else None) for p in places)):
        raise ApplicationError("planning_input_inconsistent", "Budget evaluation differs from Agent B candidates")

    budget = evaluation.trip_budget
    required = resolve_places(request.destination.must_visit, places)
    must = {place_id for place_id in required.values() if place_id}
    must.update(item.place_id for item in evaluation.places if item.must_visit or item.candidate.source.type == "user_requested")
    avoid = {place_id for place_id in resolve_places(request.destination.avoid_places, places).values() if place_id}
    warnings = [*(evaluation.recommendation_report.warnings if evaluation.recommendation_report else []), *budget.warnings]
    if evaluation.recommendation_report:
        warnings.extend(f"recommendation_group_exhausted:{group}" for group in evaluation.recommendation_report.exhausted_groups)
    blockers, conflicts = [], []
    conflicts.extend(f"unresolved_must_visit:{ref}" for ref, key in required.items() if key is None)
    conflicts.extend(f"must_visit_avoid_conflict:{key}" for key in sorted(must & avoid))
    if not places:
        blockers.append("no_candidates")
    if budget.total_per_person is None:
        blockers.append("per_person_budget_unavailable")
    for category in request.budget.includes:
        if f"unsupported_budget_category:{category}" in budget.warnings:
            blockers.append(f"unresolved_included_budget_category:{category}")
    if "time_demand_constraints_unmet" in budget.warnings:
        blockers.append("time_demand_constraints_unmet")
    if budget.total_per_person is not None:
        allowed = Decimal(budget.total_per_person) * (1 + Decimal(str(request.budget.max_overrun_percent)) / 100)
        if Decimal(str(budget.known_must_visit_min_per_person)) > allowed:
            conflicts.append("must_visit_minimum_above_allowed_budget")

    by_role = defaultdict(list)
    for item in evaluation.places:
        if item.candidate.recommendation:
            warnings.extend(f"{item.place_id}:{message}" for message in item.candidate.recommendation.warnings)
        warnings.extend(f"{item.place_id}:{message}" for message in item.warnings)
        if item.price_status == PriceStatus.UNKNOWN:
            warnings.append(f"unknown_price:{item.place_id}")
            if item.place_id in must and item.group in budget.included_groups:
                blockers.append(f"must_visit_price_unknown:{item.place_id}")
        if item.place_id not in avoid:
            for rating in item.ratings:
                by_role[rating.role].append(rating)
    required_meals = {meal.type for day in upstream.time_constraints.days for meal in day.meal_windows if meal.required}
    for role in sorted(required_meals | {role for role, count in budget.demand_counts.items() if count}):
        ratings = by_role[role]
        if not ratings:
            (blockers if role in required_meals else warnings).append(f"missing_candidates_for_role:{role}")
        comparable = [r for r in ratings if r.reference_budget is not None]
        if comparable and not any(r.budget_status in {"WITHIN_REFERENCE", "PARTIAL"} for r in comparable):
            warnings.append(f"no_candidates_within_reference:{role}")

    scores = aggregate_scores(evaluation.places, ceiling, weights)
    if places and not any(r.final_rank for place in scores for r in place.ratings):
        warnings.append("no_ranked_candidates")
    readiness = ("USER_ACTION_REQUIRED" if conflicts else "INSUFFICIENT_DATA" if blockers else
                 "READY_WITH_WARNINGS" if warnings else "READY")
    engine_blockers = ["planning_engine_unimplemented", "missing_travel_time_matrix",
                       "missing_travel_distance_matrix", "planning_input_lacks_role_scores_and_shared_costs"]
    if any(not day.start_location_id or not day.end_location_id for day in upstream.time_constraints.days):
        engine_blockers.append("unresolved_day_endpoints")
    amount = request.budget.amount if budget.total_per_person is not None else None
    if budget.amount_basis == "PERSON":
        amount = amount * budget.party_size if amount is not None and budget.party_size else None
    return PlanningHandoff(
        trip_id=trip_id, request=request, destination=upstream.destination, time_constraints=upstream.time_constraints,
        budget_evaluation=evaluation, total_group_budget_vnd=amount, must_visit_place_ids=sorted(must),
        avoid_place_ids=sorted(avoid), place_score_ceiling=ceiling, score_weights=weights, scores=scores,
        readiness=readiness, warnings=list(dict.fromkeys(warnings)), blockers=blockers, conflicts=conflicts,
        engine_blockers=engine_blockers,
    )
