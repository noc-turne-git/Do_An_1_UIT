"""Read-only supplemental queries resolved with Agent B's candidate pipeline."""
from collections import Counter

import httpx

from ai.agents.recommendation.agent import classifier_constraints, exempt_experiences, place_filter
from ai.agents.recommendation.availability import opening_intervals
from ai.agents.recommendation.contracts import Match, Taxonomy
from ai.agents.recommendation.features import verify_features
from ai.agents.recommendation.google_places import GoogleHTTP, GooglePlacesProvider, in_destination
from ai.agents.recommendation.limiter import TripAllowance
from ai.agents.recommendation.scoring import pool_cap
from ai.agents.recommendation.selection import split_repeats, variety_cap
from ai.agents.destination.catalog import AREA_CITIES, area_key
from ai.agents.budget.price_rules import price_rules
from ai.schemas.interaction_contracts import (
    OutcomeStatus, SearchPurpose, SearchUsage, SupplementalSearchResult, TargetOutcome,
)
from ai.planning.place_references import match_place_references
from ai.planning.constraints import map_only
from ai.planning.meal_requirements import named_meal_available
from ai.planning.scheduling_policy import day_bounds
from shared.contracts import clock_minutes
from shared.taxonomy import CANONICAL_IDS, DINING, SERVICE_TYPES, place_services


_ROLE_TAXONOMY = {
    "breakfast": Taxonomy.local_food,
    "lunch": Taxonomy.local_food,
    "dinner": Taxonomy.restaurant,
    "meal": Taxonomy.restaurant,
    "cafe": Taxonomy.cafe,
    "snack": Taxonomy.street_food,
    "activities": Taxonomy.culture_history,
    **{tag.value: tag for tag in Taxonomy if tag != Taxonomy.hotel},
}


def supplemental_capabilities(agent):
    if agent.catalog is None and (agent.limiter.counter is None or not agent.settings.google_maps_api_key):
        return set()
    purposes = {SearchPurpose.COVERAGE}
    if hasattr(agent.catalog, "fetch_supplemental_candidates"):
        purposes.update({SearchPurpose.PRICED_ALTERNATIVE, SearchPurpose.WITHIN_REFERENCE})
    capabilities = {
        (purpose, role) for role, taxonomy in _ROLE_TAXONOMY.items() for purpose in purposes
        if agent.catalog is None or taxonomy.value in CANONICAL_IDS or taxonomy.value in SERVICE_TYPES
    }
    capabilities.add((SearchPurpose.RESOLVE_MUST_VISIT, "must_visit"))
    if agent.catalog is not None:
        capabilities.add((SearchPurpose.RECHECK_SAME_PLACE, "must_visit"))
    if hasattr(agent.catalog, "fetch_gap_candidates"):
        capabilities.update((SearchPurpose.SUPPLY_GAP, role) for role in ("activities", "breakfast", "lunch", "dinner"))
    if hasattr(agent.catalog, "fetch_hotel_offers"):
        capabilities.update({(SearchPurpose.COVERAGE, "night"), (SearchPurpose.PRICED_ALTERNATIVE, "night")})
    return capabilities


def _valid_days(request, target):
    if target.date is None:
        return request.time_constraints.days
    selected = next(day for day in request.time_constraints.days if day.date == target.date)
    if target.window_minutes is None:
        return [selected]
    start, end = target.window_minutes
    window = selected.activity_window.model_copy(deep=True)
    first, last = day_bounds(selected)
    left, right = max(start, first), min(end, last)
    window.start.value = f"{left // 60:02}:{left % 60:02}"
    window.end.value = f"{right // 60:02}:{right % 60:02}"
    window.start.is_hard = window.end.is_hard = True
    return [selected.model_copy(update={"activity_window": window})]


def _fits_target(row, days, role, *, catalog):
    if map_only(row):
        return False
    duration = row.visit_duration.typical_minutes if row.visit_duration else 60
    if role not in {"breakfast", "lunch", "dinner"}:
        if role == "activities":
            if row.primary_type in DINING and "cafe" not in place_services(row):
                return False
        elif role not in (*row.taxonomy_tags, *place_services(row)):
            return False
        return any(b - a >= duration for day in days for a, b in opening_intervals(
            row.opening_hours, day.date.isoweekday() if day.date else None, *day_bounds(day),
            local_date=day.date, always_open=row.always_open))
    if ((row.supported_meals is None and catalog)
            or (row.supported_meals is not None and role not in row.supported_meals)):
        return False
    for day in days:
        meal = next((meal for meal in day.meal_windows if meal.type == role), None)
        if meal is None:
            continue
        start, end = day_bounds(day)
        left, right = max(start, clock_minutes(meal.start)), min(end, clock_minutes(meal.end))
        if any(b - a >= max(duration, meal.duration_minutes) for a, b in opening_intervals(
                row.opening_hours, day.date.isoweekday() if day.date else None, left, right,
                local_date=day.date, always_open=row.always_open)):
            return True
    return False


def _schedulable(row):
    """Agent C cannot schedule a venue whose sailing time is unknown, so do not spend a slot on it."""
    return not price_rules().needs_boat(
        row.place_id, scope=row.service_scope, types=row.types,
        visit_minutes=row.visit_duration.typical_minutes if row.visit_duration else 0)


async def search_supplemental(agent, request):
    if agent.catalog is not None or not supplemental_capabilities(agent):
        return await _search(agent, request)
    quota = request.quota.provider_attempts_remaining
    allowance = TripAllowance(limit=quota, trip_id=str(request.trip_id) if request.trip_id else None,
                             shared_trip_limit=request.provider_trip_limit)
    async with httpx.AsyncClient(timeout=agent.settings.execution_timeout(agent.settings.llm_timeout_seconds), trust_env=True) as client:
        provider = GooglePlacesProvider(GoogleHTTP(client, agent.settings, agent.limiter, allowance, supplemental=True),
                                        request.request.trip.timezone, agent.settings.place_min_rating)
        return await _search(agent, request, provider=provider, allowance=allowance)


async def _search(agent, request, *, provider=None, allowance=None):
    candidates = {}
    outcomes = []
    queries = 0
    capabilities = supplemental_capabilities(agent)
    unverified_constraints = classifier_constraints(request.request)
    interests = list(dict.fromkeys(tag for item in request.request.preferences.taxonomy_interests
                                   for tag in (*item.taxonomy_ids, *item.service_tags)))
    for target in request.targets:
        solver_target = target.solver_shortage
        gap = target.purpose == SearchPurpose.SUPPLY_GAP
        if (target.purpose, target.role) not in capabilities or unverified_constraints:
            outcomes.append(TargetOutcome(target_id=target.target_id, status="UNSUPPORTED",
                                          reason_code="UNSUPPORTED_ROLE"))
            continue
        primary_area = area_key(target.area.region.city)
        query_area = target.area.area_id
        secondary = query_area != primary_area
        if (target.area.timezone != request.request.trip.timezone
            or (secondary and (provider or query_area not in target.area.approved_subarea_ids or query_area not in AREA_CITIES))):
            outcomes.append(TargetOutcome(target_id=target.target_id, status="UNSUPPORTED",
                                          reason_code="UNSUPPORTED_AREA"))
            continue
        remaining = request.quota.max_new_candidates - len(candidates)
        if provider:
            exhausted = allowance.used >= allowance.limit or allowance.upstream_exhausted
        else:
            exhausted = queries >= request.quota.catalog_queries_remaining
        cap_reason = "PROVIDER_CAP" if provider else "CATALOG_CAP"
        if exhausted or remaining <= 0:
            outcomes.append(TargetOutcome(target_id=target.target_id, status="QUOTA_EXHAUSTED",
                                          reason_code=cap_reason))
            continue
        city = AREA_CITIES[query_area] if secondary else target.area.region.city
        timezone = target.area.timezone
        days = _valid_days(request, target)
        excluded = set(target.excluded_place_ids)
        if gap:  # Lunch and dinner share most venues, so each shortage gets its own.
            excluded.update(candidates)
        keep, banned = place_filter(request.request, days, excluded)
        reference = target.same_place_id or target.must_visit_reference
        if target.role == "night":
            queries += 1
            rows = await agent._hotel_rows(city, request.request, request.time_constraints.days, excluded)
            rows = [row for row in rows if keep(row) and (
                target.purpose == SearchPurpose.COVERAGE or row.price_record_present)]
        elif provider is not None:
            viewport = agent.settings.places_destination_viewport
            area = ", ".join(dict.fromkeys(part for part in (city, target.area.region.province,
                                                             target.area.region.country) if part))
            if reference:
                rows = await provider.resolve_required(reference, city, area, viewport)
            else:
                role = _ROLE_TAXONOMY[target.role].value.replace("_", " ")
                rows, _ = await provider.search(f"{role} tại {area}", city, viewport)
            if not rows and allowance.upstream_exhausted:
                outcomes.append(TargetOutcome(target_id=target.target_id, status="QUOTA_EXHAUSTED",
                                              reason_code=cap_reason))
                continue
            rows = [row for row in rows if in_destination(row, city, None)]
            matches = match_place_references([reference], rows)[reference] if reference else []
            if reference:
                rows = [row for row in rows if row.place_id in matches]
        elif reference:
            queries += 1
            hotel_scope = {"include_hotels": True} if hasattr(agent.catalog, "fetch_hotel_offers") and (
                agent._needs_hotel(request.request, request.time_constraints.days)) else {}
            rows = await agent.catalog.fetch_references(city, timezone, [reference], **hotel_scope)
            matches = match_place_references([reference], rows)[reference]
            rows = [row for row in rows if row.place_id in matches]
        elif gap:
            queries += 1
            # Share the batch allowance, then read extra rows to choose varied venues from.
            remaining = max(1, remaining // (len(request.targets) - len(outcomes)))
            rows = await agent.catalog.fetch_gap_candidates(
                city, timezone, meal=None if target.role == "activities" else target.role,
                interests=interests, limit=3 * min(remaining, target.requested_count), excluded=excluded,
                banned_types=banned, min_rating=max(3., agent.settings.place_min_rating),
                price_range=target.price_range_vnd, comparison_unit=target.comparison_unit)
            rows = [row for row in rows if _schedulable(row)]
        else:
            queries += 1
            taxonomy = _ROLE_TAXONOMY[target.role]
            query = getattr(agent.catalog, "fetch_supplemental_candidates", None)
            shortlist = target.requested_count
            if solver_target and target.role in {"breakfast", "lunch", "dinner"}:
                shortlist += (3 * shortlist + 9) // 10
            filters = dict(limit=min(remaining, shortlist), excluded=excluded,
                           banned_types=banned, min_rating=max(3., agent.settings.place_min_rating))
            if query:
                rows = await query(city, timezone, taxonomy.value, **filters,
                                   prefer_price=target.purpose != SearchPurpose.COVERAGE,
                                   reference_vnd=target.reference_vnd, comparison_unit=target.comparison_unit)
            else:
                rows = await agent.catalog.fetch_candidates_by_taxonomy(city, timezone, taxonomy.value, **filters)
        rows = list({row.place_id: row for row in rows if keep(row) and row.google_place_id not in excluded}.values())
        sources = {row.place_id: row for row in rows}
        hotel_rows = {row.place_id: row for row in rows if row.primary_type == "hotel"}
        hotel_matches = [Match(row, Taxonomy.hotel, index,
                               target.must_visit_reference if reference and len(matches) == 1 else None)
                         for index, row in enumerate(hotel_rows.values())]
        hotels = agent._hotel_exports(hotel_matches, request.request) if hotel_matches else []
        hotels = hotels[:min(remaining, target.requested_count)]
        rows = [row for row in rows if row.place_id not in hotel_rows and (
            not (solver_target or gap or target.purpose == SearchPurpose.COVERAGE
                 and any(meal.type == target.role for day in days for meal in day.meal_windows))
            or _fits_target(row, days, target.role, catalog=agent.catalog is not None))]
        row_limit = remaining - len(hotels)
        if solver_target:
            row_limit = min(row_limit, target.requested_count)
        if gap:
            row_limit = min(row_limit, target.requested_count)
            varied, held = split_repeats(rows, row_limit, variety_cap(len(days)), Counter(),
                                         exempt_experiences(request.request))
            rows = [*varied, *held]
        rows = rows[:row_limit]
        cap = request.popularity_cap or pool_cap(
            (row.user_rating_count for row in rows), cap_floor=agent.settings.place_score_v_cap_floor,
            percentile=agent.settings.place_score_percentile)
        ids, price_evidence = [], {}
        for place in hotels:
            candidates.setdefault(place.place_id, place)
            ids.append(place.place_id)
            price_evidence[place.place_id] = (
                "CATALOG_RECORD_PRESENT" if hotel_rows[place.place_id].price_record_present else "NOT_OBSERVED")
        for index, row in enumerate(rows):
            taxonomy = (_ROLE_TAXONOMY.get(row.primary_type) if reference or gap else _ROLE_TAXONOMY[target.role])
            if taxonomy is None and provider:
                taxonomy = Taxonomy.restaurant if "food" in row.types else Taxonomy.culture_history
            if taxonomy is None:
                continue
            must = target.must_visit_reference if reference and len(matches) == 1 else None
            duration = row.visit_duration.typical_minutes if row.visit_duration else 60
            if not named_meal_available(request.request.meal_requirements, days, row,
                                        target.must_visit_reference, duration):
                continue
            place = agent._export(Match(row, taxonomy, index, must), None, cap, days, requested_tags=interests)
            candidates.setdefault(place.place_id, place)
            ids.append(place.place_id)
            price_evidence[place.place_id] = "CATALOG_RECORD_PRESENT" if row.price_record_present else "NOT_OBSERVED"
        # Supplemental searches reserve no model calls. Reuse structured evidence
        # and never admit an unverified candidate under a universal requirement.
        warnings = []
        verified = await verify_features(request.request, [candidates[pid] for pid in ids], sources, None, warnings)
        accepted = {p.place_id for p in verified}
        for pid in set(ids) - accepted:
            candidates.pop(pid)
            price_evidence.pop(pid)
        ids = [pid for pid in ids if pid in accepted]
        status = (OutcomeStatus.FOUND if len(ids) >= target.requested_count else
                  OutcomeStatus.PARTIAL if ids else OutcomeStatus.NO_MATCH)
        reason = "CLASSIFIER_CAP" if "feature_review_limit" in warnings else "NO_ELIGIBLE_MATCH"
        outcomes.append(TargetOutcome(target_id=target.target_id, status=status, place_ids=ids, price_evidence=price_evidence,
                                      reason_code=None if ids else reason))
    result = SupplementalSearchResult(
        operation_id=request.operation_id, input_revision=request.input_revision,
        pool_artifact_id=request.pool_artifact_id, candidates=list(candidates.values()),
        outcomes=outcomes, usage=SearchUsage(catalog_queries=queries, provider_attempts=allowance.used if allowance else 0),
    )
    return result.validate_for(request)
