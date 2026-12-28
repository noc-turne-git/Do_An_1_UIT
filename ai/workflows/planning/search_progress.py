"""Measure search progress against the original slot and price comparison basis."""
from typing import Literal

from ai.agents.budget.contracts import Group, PriceStatus
from ai.agents.budget.coverage import availability
from ai.schemas.interaction_contracts import OutcomeStatus, SearchPurpose
from shared.contracts import Minutes, Model, clock_minutes


class TargetMetrics(Model):
    eligible: Minutes = 0
    priced: Minutes = 0
    within_reference: Minutes = 0
    identity_resolved: bool = False


def target_metrics(target, evaluation, times=None):
    if evaluation is None:
        return TargetMetrics()
    if target.purpose == SearchPurpose.RESOLVE_MUST_VISIT:
        return TargetMetrics(identity_resolved=bool(
            evaluation.must_visit_resolutions.get(target.must_visit_reference)))
    if (times is not None and target.purpose == SearchPurpose.COVERAGE and target.required
            and target.role == "activities" and target.date is None
            and (minimum := sum(day.target_activity_count.min.value for day in times.days
                                if day.target_activity_count.min.is_hard))):
        # Agent C matches distinct places across all days. Extra IDs can leave
        # that matching unchanged, even when their opening hours overlap a slot.
        missing = max((item.missing_slots or 0 for item in evaluation.diagnostics
                       if item.code == "INSUFFICIENT_CANDIDATE_COVERAGE" and item.required
                       and item.role == "activities" and item.date is None), default=0)
        return TargetMetrics(eligible=max(0, minimum - missing))
    eligible, priced, within = set(), set(), set()
    windows = []
    if target.date is not None and target.window_minutes is not None:
        windows = [(target.date, target.window_minutes)]
    elif times is not None:
        windows = [(day.date, (clock_minutes(day.activity_window.start.value),
                               clock_minutes(day.activity_window.end.value))) for day in times.days
                   if target.date is None or day.date == target.date]
    for place in evaluation.places:
        if target.group is not None and place.group != target.group:
            continue
        if target.same_place_id and place.place_id != target.same_place_id:
            continue
        if target.role == "activities" and place.group != Group.SIGHTSEEING:
            continue
        if target.role not in {"activities", "must_visit"} and not any(
            rating.role == target.role for rating in place.ratings
        ):
            continue
        if target.role == "night":
            stay = evaluation.trip_budget.accommodation_nights
            if not times or not 0 < stay < len(times.days):
                continue
            dates = [day.date for day in times.days[:stay]]
            if (target.date is not None and target.date not in dates or
                    any(availability(place.candidate, date, None, 0) == "UNAVAILABLE" for date in dates)):
                continue
            # An indicative price can improve the cost basis, while reception hours
            # and a new ID alone cannot establish inventory coverage.
            if place.booking_total_vnd is None or place.booking_max_total_vnd is None:
                continue
        if windows and target.role != "night":
            duration = place.candidate.visit_duration.min_minutes
            if not any(availability(place.candidate, day, window, duration) != "UNAVAILABLE"
                       for day, window in windows):
                continue
        if target.role != "night":
            eligible.add(place.place_id)
        if place.price_status == PriceStatus.UNKNOWN or place.price_min is None or place.price_max is None:
            continue
        if target.price_range_vnd is not None and place.price_max < target.price_range_vnd.min:
            continue
        unit = place.comparison_unit or place.price_unit
        if target.comparison_unit is not None and unit != target.comparison_unit:
            continue
        priced.add(place.place_id)
        if target.reference_vnd is not None and place.price_max <= target.reference_vnd:
            within.add(place.place_id)
    return TargetMetrics(eligible=len(eligible), priced=len(priced), within_reference=len(within))


def assess_progress(target, outcome, accepted_ids, before, after) -> Literal[
    "PROGRESSED", "NO_PROGRESS", "UNSUPPORTED", "QUOTA_EXHAUSTED",
]:
    if outcome.status in {OutcomeStatus.UNSUPPORTED, OutcomeStatus.QUOTA_EXHAUSTED}:
        return outcome.status.value
    if not set(outcome.place_ids).intersection(accepted_ids):
        return "NO_PROGRESS"
    if target.purpose == SearchPurpose.RESOLVE_MUST_VISIT:
        changed = after.identity_resolved and not before.identity_resolved
    elif target.purpose == SearchPurpose.WITHIN_REFERENCE:
        changed = after.within_reference > before.within_reference
    elif target.purpose in {SearchPurpose.PRICED_ALTERNATIVE, SearchPurpose.RECHECK_SAME_PLACE,
                            SearchPurpose.SUPPLY_GAP}:
        changed = after.priced > before.priced
    else:
        changed = after.eligible > before.eligible
    return "PROGRESSED" if changed else "NO_PROGRESS"
