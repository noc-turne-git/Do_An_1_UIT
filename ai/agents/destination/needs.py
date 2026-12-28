"""Read-only view of a TripRequest that separates requirements from preferences.

Every value is copied from fields the user already confirmed. Nothing here is
written back to the request or inferred from its text.
"""
from shared.contracts import CHILD_AGES_FIELD, TRIP_COLLECTION_FIELDS

_DETAIL = {"provenance", "is_hard", "origin", "query"}


def _rows(items):
    return [item.model_dump(mode="json", exclude=_DETAIL, exclude_none=True, exclude_defaults=True) for item in items]


def _split(items):
    return _rows(item for item in items if item.is_hard), _rows(item for item in items if not item.is_hard)


def _filled(values):
    return {key: value for key, value in values.items() if value not in (None, [], {}, "")}


def answered_fields(request):
    """Trip fields the user has answered or declined. Agents must not ask for them again."""
    fields = [path for path in TRIP_COLLECTION_FIELDS if not request.should_ask(path)]
    if request.travelers.children is not None and not request.should_ask(CHILD_AGES_FIELD):
        fields.append(CHILD_AGES_FIELD)
    return fields


def normalize_needs(request):
    destination, trip, travelers = request.destination, request.trip, request.travelers
    details = {item.text: item for item in request.preferences.taxonomy_interests}
    interests = request.preferences.interests or []
    hard_interests = [text for text in interests if text in details and details[text].is_hard]
    conditions = _split(request.additional_constraints)
    visits, limits, meals = (_split(items) for items in (
        request.visit_requirements, request.price_limits, request.meal_requirements))
    return _filled({
        "required": _filled({
            "must_visit": destination.must_visit, "avoid_places": destination.avoid_places,
            "interests": hard_interests, "conditions": conditions[0], "visits": visits[0], "price_limits": limits[0],
        }),
        "preferred": _filled({
            "areas": destination.preferred_areas, "interests": [text for text in interests if text not in hard_interests],
            "conditions": conditions[1], "visits": visits[1], "price_limits": limits[1],
        }),
        "meals": _filled({"required": meals[0], "preferred": meals[1], "omitted": _rows(request.omitted_meals)}),
        "party": _filled({
            "adults": travelers.adults, "children": travelers.children, "children_ages": travelers.children_ages,
            "children_heights_cm": travelers.children_heights_cm,
            "children_ages_incomplete": travelers.missing_child_ages or None,
        }),
        "lodging": _filled({
            "required": trip.lodging_required, "nights": trip.lodging_nights, "preferences": trip.lodging_preferences,
            "rooms": trip.room_requirement and trip.room_requirement.model_dump(mode="json", exclude_defaults=True),
        }),
        "answered_fields": answered_fields(request),
    })


def repeated_questions(request, result):
    """Fields a destination result asks for although the user already settled them."""
    answered = set(answered_fields(request))
    return sorted({field for item in result.information_requests or () for field in item.fields} & answered)


def contradictions(request, changed):
    """Typed fields of one patch that cannot all hold. ``changed`` limits the check to fields it touched."""
    trip, travelers, days = request.trip, request.travelers, request.trip.duration_days
    touched = {".".join(path.split(".")[:2]) for path in changed} | {path.split(".")[0] for path in changed}
    issues = []
    if touched & {"travelers.children", "travelers.children_ages", "travelers.children_heights_cm"}:
        if travelers.children is None and (travelers.children_ages or travelers.children_heights_cm):
            issues.append("travelers.children is required when child ages or heights are given")
    if touched & {"trip.lodging_required", "trip.lodging_nights", "trip.room_requirement"}:
        if trip.lodging_required is False and trip.room_requirement:
            issues.append("trip.room_requirement conflicts with trip.lodging_required=false")
        if trip.lodging_required and trip.lodging_nights == 0:
            issues.append("trip.lodging_nights=0 conflicts with trip.lodging_required=true")
    if touched & {"meal_requirements", "omitted_meals"}:
        if days and any(item.day and item.day > days for item in request.omitted_meals):
            issues.append(f"omitted_meals names a day after day {days}, the last day of the trip")
        for index, need in enumerate(request.meal_requirements):
            if days and max(need.first_day or 1, need.last_day or 1) > days:
                issues.append(f"meal_requirements.{index} names a day after day {days}, the last day of the trip")
                continue
            omitted = {item.day for item in request.omitted_meals if item.role == need.role}
            last = need.last_day or days
            wanted = set(range(need.first_day or 1, last + 1)) if last else set()
            if need.is_hard and (None in omitted or wanted and len(wanted - omitted) < need.minimum_count
                                 and wanted & omitted):
                issues.append(f"meal_requirements.{index} requires a {need.role} that omitted_meals skips")
    return issues
