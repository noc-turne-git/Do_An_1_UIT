"""Quality causes, the stage that can fix each one, and the order between valid itineraries."""
from shared.contracts import RoutingEstimate
from shared.taxonomy import matches_interest, planning_interest, planning_place_tags
from ai.planning.routing_matrix import itinerary_routing_legs

# Why a schedule stays below 90% of the budget, from the engine's reason code.
BUDGET_CAUSES = {
    "candidate_cost_envelope_below_target": "candidates",
    "candidate_ceiling_below_target": "candidates",
    "price_range_ceiling_below_target": "price_range",
    "daily_activity_count_envelope_below_target": "constraints",
    "repeat_ceiling_below_target": "constraints",
    "quality_ceiling_below_target": "constraints",
    "below_target_under_incumbent_guardrails": "constraints",
    "no_better_value_found_at_target": "search_limit",
    "budget_search_incomplete": "search_limit",
}
BUDGET_CAUSE_TEXT = {
    "candidates": "các ứng viên hiện có không đủ mức giá để đạt mục tiêu",
    "price_range": "khoảng giá rộng nên mức giá cao nhất chạm trần trước",
    "constraints": "các ràng buộc và chất lượng của lịch không cho phép chi thêm",
    "search_limit": "chưa tìm được lịch tốt hơn trong thời gian cho phép",
}
VISIT_RULES = frozenset({"empty_day", "day_balance", "visit_shortage"})
# Cause of a finding -> stage with the means to change it. Other causes are only reported.
# Prices and limits stay the same, and another 30 s search for a spending shortfall alone
# gained at most 0.012 of plan value in 8 replays (PLANNING_REPLAN_PHASE6_20261228.md).
STAGES = {
    "no_eligible_provider": "place_agent",
    "repeat_not_allowed": "place_agent",
    "no_eligible_candidate": "place_agent",
    "candidates": "place_agent",
    "combination_not_found": "planning_engine",
    "unused_candidates": "planning_engine",
}


def budget_cause(itinerary):
    return next((BUDGET_CAUSES[code] for code in itinerary.diagnostics.warnings if code in BUDGET_CAUSES), "search_limit")


def replan_stages(validation):
    """Stages worth another pass, new data first because the engine runs again after it."""
    missing = [item for item in validation.warnings if item.rule == "meal_coverage"]
    findings = missing or [
        item for item in validation.warnings
        if item.rule in VISIT_RULES | {"budget_target"}
        # The engine already weighed a slightly light day against travel and fit.
        and not (item.rule == "visit_shortage" and item.expected == "unused_candidates")]
    stages = {}
    for item in findings:
        if stage := STAGES.get(item.expected):
            stages.setdefault(stage, []).append(f"{item.rule}:{item.expected}")
    return [(stage, sorted(set(stages[stage]))) for stage in ("place_agent", "planning_engine") if stage in stages]


def plan_value(p, itinerary, metrics):
    """The solver's own measure, recomputed from the result.

    Utility, less the charges for travel and unmet soft interests, less 0.25 for each
    share of the budget missing below 90% (expected cost).
    """
    if not p.budget.amount or p.optimization.budget_profile not in {"utilization", "economical"}:
        return metrics["utility"]
    gap = max(0, .9 - metrics["expected_cost"] / p.budget.amount)
    if p.optimization.budget_profile == "economical":
        return metrics["utility"] - min(.25, p.weights.gamma) * gap
    tags = {place.place_id: planning_place_tags(place) for place in p.candidate_places}
    missed = [not any(matches_interest(tags.get(a.place_id, ()), planning_interest(pref, p.interest_types))
                      for a in scheduled.activities)
              for day, scheduled in zip(p.time_constraints.days, itinerary.days)
              for pref in day.preferences if not pref.is_hard]
    return (metrics["utility"] - .6 * metrics["objective_components"]["T_travel"]
            - .45 * sum(missed) / max(1, len(missed)) - .25 * gap)


def itinerary_rank(itinerary, p):
    """Meals first, then value, both measured on ``p``. None if the itinerary cannot be read on it.

    ``p`` may hold a larger pool than the one the itinerary was solved from. Scores are
    normalized by the pool, so two itineraries only compare on the same input.
    """
    from ai.planning.validator import ItineraryValidator

    routing = None
    if p.travel_distance_matrix.provenance is not None:
        routing = RoutingEstimate(mode=p.travel_distance_matrix.mode, provenance=p.travel_distance_matrix.provenance,
                                  total_distance_m=0, legs=itinerary_routing_legs(p, itinerary.days))
    routed = {key for day in itinerary.days for key in
              (day.start_location_id, day.end_location_id, *(a.place_id for a in day.activities))}
    if not routed <= {*p.travel_time_matrix.locations, None}:
        return None
    adapted = itinerary.model_copy(update={
        "price_snapshots": p.price_snapshots, "map_only_places": p.map_only_places, "routing_estimate": routing,
        "road_access_points": {key: point for key, point in p.road_access_points.items() if key in routed}})
    metrics = ItineraryValidator().check(adapted, p).metrics
    if not metrics:
        return None
    meals = sum(a.kind in {"meal", "hotel_breakfast"} for day in itinerary.days for a in day.activities)
    return meals, plan_value(p, itinerary, metrics)
