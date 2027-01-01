"""Translate Agent C evidence into bounded, scoped requests for Agent B."""
from collections import defaultdict
import re

from ai.workflows.planning.dependency_invalidation import fingerprint
from ai.agents.budget.contracts import Group
from ai.agents.budget.supply import VISIT
from ai.schemas.interaction_contracts import RouteReason, SearchPurpose, SearchTarget
from ai.workflows.planning.interaction_policy import SearchOpportunity
from ai.planning.place_references import place_key, reference_keys
from ai.planning.configuration import budget_profile
from ai.planning.quality import VISIT_RULES
from ai.planning.scheduling_policy import day_bounds
from shared.contracts import clock_minutes
from shared.taxonomy import Taxonomy, planning_interest


_SLOT_DIAGNOSTICS = {
    "MISSING_CANDIDATES": (SearchPurpose.COVERAGE, RouteReason.COVERAGE),
    "CANDIDATES_UNAVAILABLE": (SearchPurpose.COVERAGE, RouteReason.COVERAGE),
    "INSUFFICIENT_CANDIDATE_COVERAGE": (SearchPurpose.COVERAGE, RouteReason.COVERAGE),
    "PRICE_UNAVAILABLE": (SearchPurpose.PRICED_ALTERNATIVE, RouteReason.PRICED_ALTERNATIVE),
    "PRICE_NOT_COMPARABLE": (SearchPurpose.PRICED_ALTERNATIVE, RouteReason.PRICED_ALTERNATIVE),
    "ABOVE_REFERENCE": (SearchPurpose.WITHIN_REFERENCE, RouteReason.OPTIONAL_REFERENCE),
    "REFERENCE_OVERRUN_RISK": (SearchPurpose.WITHIN_REFERENCE, RouteReason.OPTIONAL_REFERENCE),
}


_MEAL_SHORTAGE = re.compile(r"meal_provider_missing: day (\d+) has no usable (breakfast|lunch|dinner) provider")


def missing_meal_slots(details):
    return [(int(match[1]), match[2]) for detail in details if (match := _MEAL_SHORTAGE.fullmatch(detail))]


def work_key(revision, purpose, group, role, day, window, area, required_ref):
    scope = (area.area_id, area.region, area.timezone, sorted(area.approved_subarea_ids))
    return fingerprint((revision, purpose, group, role, day, window, scope, required_ref))


def _opportunity(revision, target, reason, capabilities):
    key = work_key(revision, target.purpose, target.group, target.role, target.date,
                   target.window_minutes, target.area, target.must_visit_reference or target.same_place_id)
    return SearchOpportunity(work_key=key, reason=reason, supported=(target.purpose, target.role) in capabilities,
                             target=target.model_copy(update={"target_id": key}))


def empty_pool_target(revision, area, capabilities, *, required_count=1):
    target = SearchTarget(target_id="empty_pool", purpose=SearchPurpose.COVERAGE, role="activities",
                          requested_count=required_count, required=True, area=area,
                          diagnostic_keys=["EMPTY_POOL"])
    return _opportunity(revision, target, RouteReason.COVERAGE, capabilities)


def solver_search_targets(itinerary, times, places, area, revision, capabilities, *, aliases=(), findings=()):
    """Keep only shortages that the supplemental provider can query by role."""
    days = {day.day: day for day in times.days}
    excluded = sorted({identifier for p in places for identifier in (p.place_id, p.google_place_id)
                       if identifier} | set(aliases))
    targets = {}
    missing_details = [f"meal_provider_missing: day {item.day} has no usable {item.actual} provider"
                       for item in findings if item.rule == "meal_coverage"]
    missing_details += [f"candidate_shortage: day {item.day} cannot supply {item.actual + 1} activities"
                        for item in findings if item.rule in VISIT_RULES and item.expected == "no_eligible_candidate"]
    for detail in [*itinerary.diagnostics.unsatisfied_constraints, *missing_details]:
        day = None
        window = None
        if match := _MEAL_SHORTAGE.fullmatch(detail):
            day = days.get(int(match[1]))
            if day is None:
                continue
            roles = [match[2]]
            meal = next((meal for meal in day.meal_windows if meal.type == match[2]), None)
            if not meal:
                continue
            start, end = day_bounds(day)
            window = max(start, clock_minutes(meal.start)), min(end, clock_minutes(meal.end))
        elif match := re.fullmatch(r"candidate_shortage: day (\d+) cannot supply \d+ activities", detail):
            day = days.get(int(match[1]))
            if day is None:
                continue
            roles = ["activities"]
            window = day_bounds(day)
        elif match := re.fullmatch(r"interest_provider_missing: (trip|day \d+) interest (.+) needs \d+ providers or slots, at most \d+ can be used", detail):
            if match[1] == "trip":
                preferences = times.required_interests
            else:
                day = days.get(int(match[1].split()[-1]))
                if day is None:
                    continue
                preferences = day.preferences
                window = day_bounds(day)
            pref = next((pref for pref in preferences if pref.is_hard and pref.value == match[2]), None)
            if pref is None:
                continue
            roles = ["night" if tag == Taxonomy.hotel else getattr(tag, "value", tag)
                     for tag in planning_interest(pref, {})]
            if not roles:
                continue
        elif detail.startswith("hotel_unavailable:"):
            roles = ["night"]
        else:
            continue
        if window and window[0] >= window[1]:
            continue
        for target_role in roles:
            target = SearchTarget(
                target_id="solver", purpose=SearchPurpose.COVERAGE, role=target_role, required=True,
                date=day.date if day and target_role != "night" else None,
                window_minutes=window if day and day.date and target_role != "night" else None,
                area=area, excluded_place_ids=excluded, requested_count=1,
                diagnostic_keys=[detail.split(":", 1)[0]],
            )
            opportunity = _opportunity(revision, target, RouteReason.COVERAGE, capabilities)
            targets[opportunity.work_key] = opportunity
    return list(targets.values())


def supply_gap_targets(evaluation, budget_input, area, revision, capabilities, *, aliases=None, limit=3):
    """Turn Agent C's shortages into searches. A second round is stopped by the search quota.

    Lodging is left out because the first pass already reads every hotel of the area.
    Only the ``limit`` largest shortages are returned, so that they all fit in that single batch.
    """
    known = {place.place_id for place in budget_input.places} | set(aliases or {})
    known.update(place.google_place_id for place in budget_input.places if place.google_place_id)
    excluded = sorted(known | set(budget_input.request.destination.avoid_places))
    opportunities, sizes = {}, {}
    # The price range is the stricter need, so it replaces a plain shortage of the same role.
    for gap in sorted(evaluation.supply_gaps, key=lambda item: item.price_per_person_vnd is not None):
        role = "activities" if gap.role == VISIT else gap.role
        if gap.group == Group.ACCOMMODATION or (SearchPurpose.SUPPLY_GAP, role) not in capabilities:
            continue
        previous = opportunities.get(role)
        target = SearchTarget(
            target_id="supply_gap", purpose=SearchPurpose.SUPPLY_GAP, group=gap.group, role=role,
            requested_count=max(gap.missing, previous.target.requested_count if previous else 0),
            price_range_vnd=gap.price_per_person_vnd,
            comparison_unit=gap.price_unit if gap.price_per_person_vnd else None, area=area,
            excluded_place_ids=excluded, required=False,
            diagnostic_keys=sorted({gap.reason, *(previous.target.diagnostic_keys if previous else ())}),
        )
        opportunities[role] = _opportunity(revision, target, RouteReason.SUPPLY_GAP, capabilities)
        sizes[role] = gap.shortfall_group_vnd or 0, target.requested_count
    largest = sorted(opportunities, key=lambda role: (-sizes[role][0], -sizes[role][1], role))
    return [opportunities[role] for role in largest[:limit]]


def build_search_targets(evaluation, budget_input, area, revision, capabilities, *, aliases=None):
    """Keep the slot and comparison basis tied to the effective input of C."""
    days = {day.date: day for day in budget_input.time_constraints.days if day.date is not None}
    previous_ids = {place.place_id for place in budget_input.places}
    previous_ids.update(place.google_place_id for place in budget_input.places if place.google_place_id)
    previous_ids.update(aliases or {})
    excluded = sorted(previous_ids | set(budget_input.request.destination.avoid_places))
    refs = defaultdict(list)
    for reference in evaluation.trip_budget.references:
        refs[reference.group, reference.role].append(reference)
    targets = {}
    noncomparable = set()
    mandatory = {item.place_id: item for item in evaluation.places if item.must_visit}
    economical = budget_profile(budget_input.request.budget) == "economical"
    for diagnostic in evaluation.diagnostics:
        role = diagnostic.role
        if diagnostic.code not in _SLOT_DIAGNOSTICS or not role:
            continue
        if diagnostic.must_visit_reference is not None:
            continue
        if (budget_input.time_constraints.authoritative_meal_windows and not economical and not diagnostic.required
                and diagnostic.code in {"ABOVE_REFERENCE", "REFERENCE_OVERRUN_RISK"}):
            continue
        # Per-venue warnings are evidence, not a shortage. C emits a separate
        # missing_slots diagnostic if no priced alternative covers a demand slot.
        if (diagnostic.code == "PRICE_UNAVAILABLE" and not diagnostic.required
                and diagnostic.missing_slots is None and diagnostic.date is None
                and len(diagnostic.place_ids) == 1
                and any(other.group == diagnostic.group and other.price_min is not None
                        and other.price_max is not None and any(
                            rating.role == role or (role == "meal" and rating.role in {"breakfast", "lunch", "dinner"})
                            for rating in other.ratings) for other in evaluation.places)):
            continue
        purpose, reason = _SLOT_DIAGNOSTICS[diagnostic.code]
        must_price = (diagnostic.code == "PRICE_UNAVAILABLE" and diagnostic.required
                      and diagnostic.missing_slots is None and len(diagnostic.place_ids) == 1
                      and diagnostic.place_ids[0] in mandatory)
        if must_price:
            identifier = diagnostic.place_ids[0]
            item = mandatory[identifier]
            avoid_keys = reference_keys(budget_input.request.destination.avoid_places)
            keys = {place_key(ref) for ref in (identifier, item.candidate.name, item.candidate.google_place_id) if ref}
            if not avoid_keys.intersection(keys):
                target = SearchTarget(
                    target_id=diagnostic.code, purpose=SearchPurpose.RECHECK_SAME_PLACE, role="must_visit",
                    group=diagnostic.group, requested_count=1, area=area, same_place_id=identifier,
                    diagnostic_keys=[diagnostic.code], required=True,
                )
                candidate = _opportunity(revision, target, RouteReason.REQUIRED_PRICE_FACTS, capabilities)
                targets[candidate.work_key] = candidate
            continue
        date = diagnostic.date if role != "night" else None
        day = days.get(date)
        # Duration-only trips have daily windows without calendar dates. Search
        # across the trip in that case; B still receives all daily constraints
        # and C checks coverage again after the supplemental candidates return.
        window = diagnostic.window_minutes if date is not None else None
        if date is not None and not day:
            continue
        if window is not None and day is not None:
            start = max(window[0], clock_minutes(day.activity_window.start.value))
            end = min(window[1], clock_minutes(day.activity_window.end.value))
            if start >= end:
                continue
            window = (start, end)
        matched = refs[diagnostic.group, role]
        unit = matched[0].price_unit if len(matched) == 1 else None
        reference = diagnostic.reference_vnd if unit is not None else None
        if reference is None:
            unit = None
        if purpose == SearchPurpose.WITHIN_REFERENCE and reference is None:
            continue
        target = SearchTarget(
            target_id=diagnostic.code, purpose=purpose, role=role, group=diagnostic.group,
            date=date, window_minutes=window if date is not None else None, area=area,
            requested_count=max(1, diagnostic.missing_slots or 0),
            reference_vnd=reference, comparison_unit=unit,
            excluded_place_ids=excluded, required=diagnostic.required and reason != RouteReason.OPTIONAL_REFERENCE,
            diagnostic_keys=[diagnostic.code],
        )
        candidate = _opportunity(revision, target, reason, capabilities)
        if candidate.work_key in noncomparable:
            continue
        previous = targets.get(candidate.work_key)
        if previous:
            old = previous.target
            # Several diagnostics can describe the same shortage. Keep the largest shortfall.
            target = candidate.target.model_copy(update={
                "requested_count": max(old.requested_count, target.requested_count),
                "required": old.required or target.required,
                "diagnostic_keys": sorted(set(old.diagnostic_keys + target.diagnostic_keys)),
                "reference_vnd": target.reference_vnd if target.reference_vnd == old.reference_vnd else None,
                "comparison_unit": (target.comparison_unit if target.reference_vnd == old.reference_vnd
                                    and target.comparison_unit == old.comparison_unit else None),
            })
            if target.comparison_unit is None:
                target = target.model_copy(update={"reference_vnd": None})
            if target.purpose == SearchPurpose.WITHIN_REFERENCE and target.reference_vnd is None:
                targets.pop(candidate.work_key)
                noncomparable.add(candidate.work_key)
                continue
            candidate = candidate.model_copy(update={"target": target})
        targets[candidate.work_key] = candidate
    return [targets[key] for key in sorted(targets)]
