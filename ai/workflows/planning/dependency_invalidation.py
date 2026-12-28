"""Stage input projections used to retain compatible workflow artifacts."""
import hashlib
import json

from pydantic import BaseModel, TypeAdapter

from ai.agents.destination.agent import excluded_areas
from ai.agents.destination.catalog import AREA_CITIES, area_key
from ai.planning.place_references import match_place_references
from ai.planning.requirement_intent import unresolved_requirements
from shared.contracts import DestinationResult, TripRequest
from shared.taxonomy import planning_place_tags


def _json_value(value):
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    return TypeAdapter(object).dump_python(value, mode="json")


def fingerprint(value):
    encoded = json.dumps(_json_value(value), ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _request_payload(request):
    return request.model_dump(mode="json", exclude={"meta", "missing_fields"})


def _binding(request):
    destination = request.destination
    return (
        destination.city, destination.province, destination.country, destination.selection_intent,
        destination.selection_authority, destination.selection_mode, destination.destination_source,
        tuple(sorted(excluded_areas(request) & (set(AREA_CITIES) | {area_key(destination.city or "")}))),
        request.trip.timezone,
        tuple((constraint.type, constraint.description) for constraint in request.additional_constraints
              if constraint.is_hard and constraint.type in {"avoid_region", "require_region"}),
    )


def semantic_request(previous: TripRequest, proposed: TripRequest, *, retain_prompt=True):
    """Strip display-only parser changes from otherwise equivalent edits."""
    if _request_payload(previous) != _request_payload(proposed):
        return proposed
    if (previous.meta.field_sources != proposed.meta.field_sources
        or previous.meta.field_decisions != proposed.meta.field_decisions):
        return proposed
    if not retain_prompt and " ".join(previous.meta.raw_prompt.split()) != " ".join(proposed.meta.raw_prompt.split()):
        return proposed
    return previous


def destination_projection(request, destination: DestinationResult | None):
    if destination is not None and destination.selection_status == "selected":
        return _binding(request)
    return (_request_payload(request), request.meta.raw_prompt, request.meta.field_sources,
            request.meta.field_decisions)


def planner_projection(request, destination, defaults):
    data = _request_payload(request)
    preferences = data["preferences"]
    # The planner only uses sources from preference/day fields that it reads.
    source_prefixes = ("daily_preferences.", "preferences.pace", "preferences.transport_modes", "preferences.interests",
                       "trip.arrival.datetime", "trip.departure.datetime")
    sources = {key: value for key, value in request.meta.field_sources.items() if key.startswith(source_prefixes)}
    trip = data["trip"]
    return (
        destination, {name: trip[name] for name in ("start_date", "end_date", "timezone", "arrival", "departure")},
        {name: preferences.get(name) for name in ("pace", "transport_modes", "interests", "taxonomy_interests")},
        data["daily_preferences"], data.get("meal_requirements"), unresolved_requirements(request), sources, defaults,
        *([data["omitted_meals"]] if data.get("omitted_meals") else []),
    )


def recommendation_projection(request, destination, time_constraints, scope=None):
    data = _request_payload(request)
    projection = (
        destination, time_constraints, scope, data["destination"], data["travelers"],
        data["preferences"], data["must_do"], data["additional_constraints"], data.get("price_limits"),
        data.get("meal_requirements"),
        *([data["revisits"]] if data.get("revisits") else []),
    )
    lodging = {key: value for key, value in data["trip"].items() if key.startswith("lodging_")}
    return (*projection, lodging) if lodging else projection


def missing_visit_targets(request, pool):
    """Mandatory visit targets that the active pool cannot serve yet."""
    required = [item for item in request.visit_requirements if item.is_hard]
    matches = match_place_references([item.place_reference for item in required if item.place_reference], pool)
    missing = [reference for reference, found in matches.items() if len(found) != 1]
    for item in required:
        if item.place_reference is None:
            found = sum((item.taxonomy or item.service_tag) in planning_place_tags(place) for place in pool)
            if found < item.minimum_count:
                missing.append(str(item.taxonomy or item.service_tag))
    return missing


def budget_projection(request, destination, time_constraints, pool, facts):
    # Visit times and permitted repeats do not change prices. New venues enter through the pool.
    payload = _request_payload(request)
    payload.pop("visit_requirements", None)
    payload.pop("allow_restaurant_repeats", None)
    return (payload, " ".join(request.meta.raw_prompt.split()),
            destination, time_constraints, pool, facts)


def handoff_projection(request, destination, time_constraints, pool, evaluation, weights, ceiling):
    return request, destination, time_constraints, pool, evaluation, weights, ceiling
