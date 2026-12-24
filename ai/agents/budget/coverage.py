"""Candidate coverage for budget demand. This check does not schedule an itinerary."""
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import date

from ai.agents.recommendation.availability import opening_intervals
from ai.planning.constraints import DINING_TYPES, map_only
from ai.planning.scheduling_policy import day_bounds
from shared.contracts import clock_minutes

from .contracts import BudgetDiagnostic, Group, PriceStatus
from .hotel_prices import has_room_night_evidence
from .prices import MEALS


@dataclass
class DemandSlot:
    group: Group
    role: str
    date: date | None
    window: tuple[int, int] | None
    duration: int
    count: int
    required: bool
    day: int | None = None


def demand_slots(data, limits, preference, config):
    proposals = {proposal.day: proposal for proposal in preference.days}
    for day, limit in zip(data.time_constraints.days, limits, strict=True):
        proposal = proposals[day.day]
        for role in MEALS:
            if role in proposal.meals or role in limit.required:
                start, end, duration = limit.meal_windows[role]
                if role in limit.required:
                    meal = next(meal for meal in day.meal_windows if meal.type == role and meal.required)
                    first, last = day_bounds(day)
                    start, end = max(first, clock_minutes(meal.start)), min(last, clock_minutes(meal.end))
                yield DemandSlot(Group.FOOD, role, day.date, (start, end), duration, 1, role in limit.required, day.day)
        window = (limit.start, limit.end)
        for role, count, duration in (("snack", proposal.snack, config.snack_minutes),
                                      ("cafe", proposal.cafe, config.cafe_minutes)):
            if count:
                yield DemandSlot(Group.FOOD, role, day.date, window, duration, count, False, day.day)
        for activity in proposal.activities:
            yield DemandSlot(Group.SIGHTSEEING, activity.role, day.date, window, 1, activity.count, False, day.day)
    if preference.lodging_nights == len(limits) - 1:
        for day in data.time_constraints.days[:preference.lodging_nights]:
            yield DemandSlot(Group.ACCOMMODATION, "night", day.date, None, 0, 1, True, day.day)
    elif preference.lodging_nights:
        # Upstream confirmed a number of paid nights but did not specify their dates.
        yield DemandSlot(Group.ACCOMMODATION, "night", None, None, 0, preference.lodging_nights, True)


def availability(candidate, day, window, minutes):
    if candidate.business_status in {"CLOSED_PERMANENTLY", "CLOSED_TEMPORARILY"}:
        return "UNAVAILABLE"
    hours = candidate.opening_hours
    special = [period for period in hours.special_hours if period.date == day]
    if window is None:
        # Opening hours for reception are not evidence of overnight inventory.
        return "UNAVAILABLE" if special and all(period.is_closed for period in special) else "UNCONFIRMED"
    start, end = window
    if end - start < minutes:
        return "UNAVAILABLE"
    windows = opening_intervals(hours, day.isoweekday() if day else None, start, end,
                                local_date=day, always_open=candidate.always_open)
    if any(close - open_ >= minutes for open_, close in windows):
        return "AVAILABLE" if day is not None else "UNCONFIRMED"
    if not (candidate.hours_known or hours.weekly_schedule or special or candidate.always_open):
        return "UNCONFIRMED"
    return "UNAVAILABLE"


def match_distinct(options):
    """Maximum matching across dates for visits that need distinct places."""
    owners = {}
    matched = {}
    for slot in range(len(options)):
        queue = deque([slot])
        predecessors = {}
        seen = {slot}
        while queue:
            current = queue.popleft()
            for key in options[current]:
                if key in predecessors:
                    continue
                predecessors[key] = current
                if key not in owners:
                    while key is not None:
                        target = predecessors[key]
                        owners[key] = target
                        key, matched[target] = matched.get(target), key
                    queue.clear()
                    break
                if owners[key] not in seen:
                    seen.add(owners[key])
                    queue.append(owners[key])
    return matched


def hotel_breakfasts(day, window, hotels, nights):
    if not 2 <= day.day <= nights + 1:
        return []
    result = []
    for item in hotels:
        stay = item.candidate.hotel_stay
        if stay and stay.breakfast_included and (
                min(window[1], clock_minutes(stay.breakfast_end))
                - max(window[0], clock_minutes(stay.breakfast_start)) >= stay.breakfast_duration_minutes):
            result.append(item)
    return result


def hard_count_diagnostics(days, limits, visits, by_role, hotels, nights, eligible):
    """Check necessary capacity using actual solver roles and distinct visit IDs."""
    diagnostics = []
    trip_options = []
    trip_demand = 0
    for day, limit in zip(days, limits, strict=True):
        if not limit.minimum:
            continue
        start, end = day_bounds(day)
        meal_slots = 0
        for meal in day.meal_windows:
            window = max(start, clock_minutes(meal.start)), min(end, clock_minutes(meal.end))
            providers = by_role[Group.FOOD, meal.type]
            if (meal.type == "breakfast" and hotel_breakfasts(day, window, hotels, nights)) or any(
                    availability(item.candidate, day.date, window,
                                 max(item.candidate.visit_duration.typical_minutes, meal.duration_minutes))
                    != "UNAVAILABLE" for item in providers if eligible(item)):
                meal_slots += 1
        needed = max(0, limit.minimum - meal_slots)
        if not needed:
            continue
        options = [item.place_id for item in visits if eligible(item) and availability(
            item.candidate, day.date, (start, end), item.candidate.visit_duration.typical_minutes) != "UNAVAILABLE"]
        if len(options) < needed:
            diagnostics.append(BudgetDiagnostic(code="INSUFFICIENT_CANDIDATE_COVERAGE", severity="BLOCKER",
                required=True, role="activities", date=day.date,
                window_minutes=(start, end) if start < end else None, missing_slots=needed - len(options)))
        trip_options.extend([options] * min(needed, len(options)))
        trip_demand += needed
    if not diagnostics and len(matched := match_distinct(trip_options)) < trip_demand:
        diagnostics.append(BudgetDiagnostic(code="INSUFFICIENT_CANDIDATE_COVERAGE", severity="BLOCKER",
            required=True, role="activities", missing_slots=trip_demand - len(matched)))
    return diagnostics


def coverage_diagnostics(data, limits, preference, config, evaluated, profiles, avoid, references, groups):
    by_role = defaultdict(list)
    visits = []
    for item in evaluated:
        group, role, _ = profiles[item.place_id]
        # Keep closed venues in the raw service pool so the diagnostic can
        # distinguish a missing service from a service outside opening hours.
        services = item.candidate.supported_meals
        roles = services if services is not None else (
            () if item.candidate.data_quality.source == "places_db" else MEALS)
        for name in roles if role == "meal" else (role,):
            by_role[group, name].append(item)
        primary = item.candidate.primary_taxonomy
        types = (primary,) if primary else (item.candidate.category, *item.candidate.types)
        if group == Group.SIGHTSEEING or group == Group.FOOD and (
                role == "cafe" or not DINING_TYPES.intersection(types)):
            visits.append(item)
    by_reference = {(ref.group, ref.role): ref.reference_budget for ref in references}
    slots = list(demand_slots(data, limits, preference, config))
    night_dates = [slot.date for slot in slots if slot.role == "night" and slot.date is not None]
    unavailable_for_stay = {
        item.place_id for item in by_role[Group.ACCOMMODATION, "night"]
        if any(availability(item.candidate, date, None, 0) == "UNAVAILABLE" for date in night_dates)
    }
    mandatory_hotels = {item.place_id for item in by_role[Group.ACCOMMODATION, "night"] if item.must_visit}
    hotels = [item for item in by_role[Group.ACCOMMODATION, "night"]
              if item.place_id not in avoid and item.place_id not in unavailable_for_stay
              and data.confirmed_nights is not None and has_room_night_evidence(item)
              and (not mandatory_hotels or item.place_id in mandatory_hotels)]
    days = {day.day: day for day in data.time_constraints.days}
    # An included breakfast occupies the same slot as a restaurant breakfast.
    slots = [slot for slot in slots if slot.role != "breakfast" or not hotel_breakfasts(
        days[slot.day], slot.window, hotels, preference.lodging_nights)]
    pools = []
    for slot in slots:
        raw = by_role[slot.group, slot.role]
        options, unconfirmed = [], []
        for item in raw:
            if item.place_id in avoid or slot.role == "night" and item.place_id in unavailable_for_stay:
                continue
            duration = slot.duration
            if slot.group == Group.SIGHTSEEING or slot.role in MEALS:
                duration = max(duration, item.candidate.visit_duration.typical_minutes)
            state = availability(item.candidate, slot.date, slot.window, duration)
            if state != "UNAVAILABLE":
                options.append(item)
            if state == "UNCONFIRMED":
                unconfirmed.append(item.place_id)
        pools.append((raw, options, unconfirmed))

    # Sightseeing demand uses distinct places across the trip. Dining and
    # lodging can reuse a venue on different days or for different service roles.
    minima = {day.day: limit.minimum for day, limit in zip(data.time_constraints.days, limits, strict=True)}
    indices = sorted((index for index, slot in enumerate(slots) if slot.group == Group.SIGHTSEEING),
                     key=lambda index: not minima[slots[index].day])
    assigned = visit_coverage(slots, pools, indices, lambda item: True)
    priced_visits = visit_coverage(slots, pools, indices, lambda item: item.group not in groups or usable_price(item))

    diagnostics = []
    for index, (slot, (raw, options, unconfirmed)) in enumerate(zip(slots, pools, strict=True)):
        reference = by_reference.get((slot.group, slot.role))
        available = len(options)
        covered = (assigned[index] if slot.group == Group.SIGHTSEEING else
                   slot.count if slot.role == "night" and available else min(slot.count, available))
        required = slot.required and (slot.group != Group.ACCOMMODATION or slot.group in groups
                                      or data.confirmed_nights is not None or data.request.trip.lodging_required is True)
        details = dict(required=required, group=slot.group, role=slot.role, date=slot.date,
                       window_minutes=slot.window, available_candidates=available - len(unconfirmed),
                       unconfirmed_candidates=len(unconfirmed), reference_vnd=reference)
        severity = "BLOCKER" if required else "WARNING"
        if covered < slot.count:
            code = ("MISSING_CANDIDATES" if not raw else "CANDIDATES_UNAVAILABLE" if not available
                    else "INSUFFICIENT_CANDIDATE_COVERAGE")
            diagnostics.append(BudgetDiagnostic(code=code, severity=severity, **details,
                missing_slots=slot.count - covered, place_ids=sorted(item.place_id for item in raw)))
        if not available:
            continue
        if len(unconfirmed) > available - min(slot.count, available):
            diagnostics.append(BudgetDiagnostic(code="AVAILABILITY_UNCONFIRMED", severity="WARNING", **details,
                place_ids=sorted(unconfirmed), facts_to_confirm=[
                    "lodging_inventory" if slot.role == "night" else "opening_hours",
                    *(["lodging_dates"] if slot.role == "night" and slot.date is None else []),
                ]))
        priced = [item for item in options if slot.group not in groups or usable_price(item)]
        priced_slots = (priced_visits[index] if slot.group == Group.SIGHTSEEING else
                        slot.count if slot.role == "night" and priced else len(priced))
        if slot.group not in groups:
            continue
        comparable = [next((rating.budget_status for rating in item.ratings
                            if rating.role == slot.role), "NO_REFERENCE") for item in priced]
        if priced_slots < covered:
            diagnostics.append(BudgetDiagnostic(code="PRICE_UNAVAILABLE", severity=severity, **details,
                missing_slots=covered - priced_slots,
                place_ids=sorted(item.place_id for item in options if not usable_price(item)),
                facts_to_confirm=["applicable_price"]))
        if reference is not None and comparable:
            compatible = [status for status in comparable if status != "NO_REFERENCE"]
            if not compatible:
                diagnostics.append(BudgetDiagnostic(code="PRICE_NOT_COMPARABLE", severity=severity, **details,
                    place_ids=sorted(item.place_id for item in priced)))
            elif all(status == "ABOVE_REFERENCE" for status in compatible):
                diagnostics.append(BudgetDiagnostic(code="ABOVE_REFERENCE", severity="WARNING", **details,
                    place_ids=sorted(item.place_id for item in priced)))
            elif "PARTIAL" in compatible and "WITHIN_REFERENCE" not in compatible:
                diagnostics.append(BudgetDiagnostic(code="REFERENCE_OVERRUN_RISK", severity="WARNING", **details,
                    place_ids=sorted(item.place_id for item in priced)))

    def schedulable(item):
        return item.place_id not in avoid and not map_only(item.candidate)

    hard_gaps = hard_count_diagnostics(data.time_constraints.days, limits, visits, by_role, hotels,
                                       preference.lodging_nights, schedulable)
    diagnostics.extend(hard_gaps)
    if not hard_gaps and any(limit.minimum for limit in limits):
        def priced(item):
            return schedulable(item) and (item.group not in groups or usable_price(item))

        unpriced_gaps = hard_count_diagnostics(data.time_constraints.days, limits, visits, by_role,
                                              list(filter(priced, hotels)), preference.lodging_nights, priced)
        diagnostics.extend(item.model_copy(update={"code": "PRICE_UNAVAILABLE",
                                                   "facts_to_confirm": ["applicable_price"]})
                           for item in unpriced_gaps)
    return diagnostics


def visit_coverage(slots, pools, indices, eligible):
    visit_indices, visit_options = [], []
    for index in indices:
        ids = [item.place_id for item in pools[index][1] if eligible(item)]
        count = min(slots[index].count, len(ids))
        visit_indices.extend([index] * count)
        visit_options.extend([ids] * count)
    assigned = defaultdict(int)
    for match in match_distinct(visit_options):
        assigned[visit_indices[match]] += 1
    return assigned


def usable_price(item):
    return (item.price_status != PriceStatus.UNKNOWN and item.price_min is not None
            and item.price_max is not None and item.price_unit is not None)


def unpriced_meal_provider(evaluation, day, role, avoid):
    """A venue can serve this meal in time and only its price is missing."""
    meal = next((meal for meal in day.meal_windows if meal.type == role), None)
    if meal is None:
        return False
    first, last = day_bounds(day)
    window = max(first, clock_minutes(meal.start)), min(last, clock_minutes(meal.end))
    return any(
        item.group == Group.FOOD and not usable_price(item) and item.place_id not in avoid
        and any(rating.role == role for rating in item.ratings)
        and availability(item.candidate, day.date, window, max(
            meal.duration_minutes, item.candidate.visit_duration.typical_minutes)) != "UNAVAILABLE"
        for item in evaluation.places)


PRICE_FACTS = {
    "published_audience_details_required": ("tariff_audience",),
    "published_child_ages_required": ("children_ages",),
    "published_access_scenario_estimate": ("service_scope",),
    "published_shared_purchase_required": ("pass_purchase", "service_scope", "rate_index"),
    "published_tariff_selection_required": ("rate_index", "tariff_audience"),
    "published_service_scope_required": ("service_scope",),
    "published_service_details_required": ("service_scope", "conditions_confirmed"),
    "published_conditions_required": ("conditions_confirmed",),
    "published_diner_count_required": ("party_size", "actual_attendees"),
    "published_group_size_required": ("actual_attendees",),
    "published_room_allocation_required": ("room_occupancies",),
    "published_monument_selection_required": ("eligible_monuments",),
    "published_tour_outside_trip_window": ("service_date", "service_time_window"),
    "conditional_service_or_tariff_required": ("service_scope", "rate_index", "conditions_confirmed"),
    "shared_tariff_confirmation_required": ("pass_purchase", "service_scope"),
}


def price_diagnostic(item, role):
    published = item.published_price
    facts = {fact for warning in item.warnings for fact in PRICE_FACTS.get(warning, ())}
    if published and any("calculation_inputs_required" in warning for warning in item.warnings):
        inputs = published.resolution.calculation.get("required_inputs")
        if isinstance(inputs, list):
            facts.update(name for name in inputs if isinstance(name, str))
    conditions = [*item.conditions, *item.warnings]
    if published:
        conditions.append(published.default_rate.conditions)
    return BudgetDiagnostic(code="PRICE_UNAVAILABLE", severity="BLOCKER" if item.must_visit else "WARNING",
        required=item.must_visit, group=item.group, role=role, place_ids=[item.place_id],
        unmet_conditions=list(dict.fromkeys(conditions)), facts_to_confirm=sorted(facts))


def must_visit_availability(data, item, role, nights):
    if role == "night" and not nights:
        return None
    days = data.time_constraints.days
    if role == "night":
        days = days[:nights] if nights == len(days) - 1 else days
    states = []
    for day in days:
        first, last = day_bounds(day)
        typical = item.candidate.visit_duration.typical_minutes
        if role == "meal":
            states.extend(availability(item.candidate, day.date,
                                       (max(first, clock_minutes(meal.start)), min(last, clock_minutes(meal.end))),
                                       max(typical, meal.duration_minutes))
                          for meal in day.meal_windows if item.candidate.supported_meals is None
                          or meal.type in item.candidate.supported_meals)
        else:
            states.append(availability(item.candidate, day.date, None if role == "night" else (first, last),
                                       0 if role == "night" else typical))
    unavailable = all(state == "UNAVAILABLE" for state in states)
    if role == "night" and nights == len(data.time_constraints.days) - 1:
        unavailable = "UNAVAILABLE" in states
    if unavailable:
        return BudgetDiagnostic(code="MUST_VISIT_UNAVAILABLE", severity="BLOCKER", required=True,
            group=item.group, role=role, place_ids=[item.place_id])
    if "AVAILABLE" not in states:
        return BudgetDiagnostic(code="AVAILABILITY_UNCONFIRMED", severity="WARNING", required=True,
            group=item.group, role=role, place_ids=[item.place_id],
            facts_to_confirm=["lodging_inventory" if role == "night" else "opening_hours"])
    return None
