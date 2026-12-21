"""Candidate coverage for budget demand. This check does not schedule an itinerary."""
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import date

from ai.agents.recommendation.availability import longest_overlap

from .contracts import BudgetDiagnostic, Group, PriceStatus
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
    if not hours.weekly_schedule and not special and not candidate.always_open:
        return "UNAVAILABLE" if candidate.hours_known else "UNCONFIRMED"
    start_clock = f"{start // 60:02d}:{start % 60:02d}"
    end_clock = f"{end // 60:02d}:{end % 60:02d}"
    return (("AVAILABLE" if day is not None else "UNCONFIRMED")
            if longest_overlap(hours, day.isoweekday() if day else None, start_clock, end_clock,
                                            local_date=day, always_open=candidate.always_open)
            >= minutes else "UNAVAILABLE")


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


def coverage_diagnostics(data, limits, preference, config, evaluated, profiles, avoid, references, groups):
    by_role = defaultdict(list)
    for item in evaluated:
        group, role, _ = profiles[item.place_id]
        # Keep closed venues in the raw service pool so the diagnostic can
        # distinguish a missing service from a service outside opening hours.
        services = item.candidate.supported_meals
        roles = services if services is not None else MEALS
        for name in roles if role == "meal" else (role,):
            by_role[group, name].append(item)
    by_reference = {(ref.group, ref.role): ref.reference_budget for ref in references}
    slots = list(demand_slots(data, limits, preference, config))
    night_dates = [slot.date for slot in slots if slot.role == "night" and slot.date is not None]
    unavailable_for_stay = {
        item.place_id for item in by_role[Group.ACCOMMODATION, "night"]
        if any(availability(item.candidate, date, None, 0) == "UNAVAILABLE" for date in night_dates)
    }
    pools = []
    for slot in slots:
        raw = by_role[slot.group, slot.role]
        options, unconfirmed = [], []
        for item in raw:
            if item.place_id in avoid or slot.role == "night" and item.place_id in unavailable_for_stay:
                continue
            duration = slot.duration
            if slot.group == Group.SIGHTSEEING:
                duration = max(duration, item.candidate.visit_duration.min_minutes)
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
    daily_activity = defaultdict(int)
    daily_priced_activity = defaultdict(int)
    trip_activity = 0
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
        if slot.day is not None and slot.role not in (*MEALS, "night"):
            # A maximum trip-wide matching can leave equivalent gaps on
            # different days. Use per-day capacity for hard day minima.
            daily_activity[slot.day] += min(slot.count, available)
            daily_priced_activity[slot.day] += min(slot.count, len(priced))
            trip_activity += covered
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

    for day, limit in zip(data.time_constraints.days, limits, strict=True):
        covered = daily_activity[day.day]
        if covered < limit.minimum:
            diagnostics.append(BudgetDiagnostic(code="INSUFFICIENT_CANDIDATE_COVERAGE", severity="BLOCKER",
                required=True, role="activities", date=day.date, window_minutes=(limit.start, limit.end),
                missing_slots=limit.minimum - covered))
        elif daily_priced_activity[day.day] < limit.minimum:
            diagnostics.append(BudgetDiagnostic(code="PRICE_UNAVAILABLE", severity="BLOCKER",
                required=True, role="activities", date=day.date, window_minutes=(limit.start, limit.end),
                missing_slots=limit.minimum - daily_priced_activity[day.day], facts_to_confirm=["applicable_price"]))
    required_activities = sum(minima.values())
    if trip_activity < required_activities:
        diagnostics.append(BudgetDiagnostic(code="INSUFFICIENT_CANDIDATE_COVERAGE", severity="BLOCKER",
            required=True, role="activities", missing_slots=required_activities - trip_activity))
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


PRICE_FACTS = {
    "published_audience_details_required": ("children_ages", "tariff_audience"),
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


def must_visit_availability(data, limits, item, role, nights):
    if role == "night" and not nights:
        return None
    days = list(zip(data.time_constraints.days, limits, strict=True))
    if role == "night":
        days = days[:nights] if nights == len(days) - 1 else days
    states = []
    for day, limit in days:
        if role == "meal":
            states.extend(availability(item.candidate, day.date, (start, end), duration)
                          for name, (start, end, duration) in limit.meal_windows.items()
                          if item.candidate.supported_meals is None or name in item.candidate.supported_meals)
        else:
            states.append(availability(item.candidate, day.date, None if role == "night" else (limit.start, limit.end),
                                      0 if role == "night" else max(1, item.candidate.visit_duration.min_minutes)))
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
