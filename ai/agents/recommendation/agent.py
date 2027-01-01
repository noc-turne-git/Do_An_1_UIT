"""Deterministic recommendation with optional verification of scoped venue evidence."""
from collections import Counter, deque
from dataclasses import replace
import json
import logging

import httpx

from ai.agents.destination.agent import excluded_areas
from ai.agents.destination.catalog import AREA_CITIES, area_key
from ai.agents.llm import LLMRequest, ProviderError, TransientLLMError
from ai.agents.llm.openai import OpenAILLMAdapter
from ai.agents.runtime.context import execution_identity
from ai.logging import log_execution
from ai.schemas.interaction_contracts import (
    InitialRecommendationResult, PoolEvidence, ProviderUsageEvidence, RecommendationCode,
    RecommendationIssue, ReferenceEvidence, ScopeEvidence, SearchUsage,
)
from ai.planning.place_references import (
    match_place_references, place_key, reference_keys, required_place_references, resolve_places,
)
from ai.planning.endpoint_references import endpoint_matches, endpoint_references
from shared.contracts import PlaceCandidate, RecommendationReport
from shared.errors import ApplicationError
from shared.experience_types import requested_types
from shared.taxonomy import Taxonomy as CatalogTaxonomy, interest_taxonomies, matches_interest, place_taxonomies, place_services
from .availability import availability, fits_operational_day
from .contracts import DINING, Match, Taxonomy
from .features import applies, supported, verify_features
from .search_plan import build_groups
from .embeddings import embed_texts, embedding_client
from .google_places import GoogleHTTP, GooglePlacesProvider
from .limiter import GoogleLimiter, TripAllowance
from .scoring import export_score, need_relevance, pool_cap, score
from .selection import (
    ORDER, allocate_demand, demand, fit_supply, priority_order, reserve_required_meals, select, selection_key,
    split_repeats, variety_cap,
)

logger = logging.getLogger(__name__)
DETERMINISTIC_CONSTRAINTS = {"avoid_place_type", "avoid_region", "require_region"}


def classifier_constraints(request):
    from ai.planning.requirement_intent import is_price_limit

    return {item.description for item in request.additional_constraints
            if item.is_hard and item.type not in DETERMINISTIC_CONSTRAINTS | {"lodging_requirement"}
            and not is_price_limit(item) and not (item.type == "place_feature" and item.scope)}


def _hotel_amenity_requirements(request):
    from ai.planning.requirement_intent import (
        legacy_room_nights, normalize_requirement_intent, unresolved_room_booking,
    )

    for constraint in request.additional_constraints:
        if not constraint.is_hard or constraint.type != "lodging_requirement":
            continue
        description = place_key(constraint.description)
        # A booking clause is represented by the effective stay and room requirement.
        if legacy_room_nights(constraint) and not unresolved_room_booking(normalize_requirement_intent(request)):
            continue
        yield description


def reference_conflict():
    return ApplicationError("place_reference_conflict",
        "Một địa điểm xuất hiện cả trong danh sách bắt buộc ghé và danh sách cần tránh.")


def check_reference_conflict(destination):
    if ({place_key(ref) for ref in destination.must_visit}
            & {place_key(ref) for ref in destination.avoid_places}):
        raise reference_conflict()


def banned_place_types(request):
    banned_types = {place_key(c.description).replace(" ", "_") for c in request.additional_constraints
                    if c.is_hard and c.type == "avoid_place_type" and not c.taxonomy_ids}
    banned_types.update(tag.value for value in tuple(banned_types) for tag in interest_taxonomies(value))
    banned_types.update(tag.value for c in request.additional_constraints
                        if c.is_hard and c.type == "avoid_place_type" for tag in c.taxonomy_ids)
    return banned_types


def place_filter(request, days, excluded):
    avoid = reference_keys(request.destination.avoid_places)
    banned_types = banned_place_types(request)
    lodging_requirements = set(_hotel_amenity_requirements(request))

    def keep(place):
        keys = {place_key(value) for value in (place.name, place.place_id, place.google_place_id) if value}
        if place.primary_type == "hotel" and lodging_requirements:
            documented = {place_key(note) for note in place.accessibility_notes}
            if not lodging_requirements <= documented:
                return False
        return (place.place_id not in excluded
                and (place.primary_type != "hotel" or place.google_place_id not in excluded) and not keys & avoid
                and not banned_types.intersection((*place.types, *place.taxonomy_tags, place.primary_type))
                and place.business_status not in {"CLOSED_PERMANENTLY", "CLOSED_TEMPORARILY"}
                and (place.primary_type == "hotel" or fits_operational_day(place, days, 1)))

    return keep, banned_types


def check_resolved_conflict(required, avoided, places, issues=None):
    matches = match_place_references(avoided, places)
    if issues is None:
        if set(required.values()).intersection(key for ids in matches.values() for key in ids):
            raise reference_conflict()
        return
    for reference, identifier in required.items():
        conflicts = [ref for ref, ids in matches.items() if identifier in ids]
        if conflicts:
            evidence = ReferenceEvidence(reference=reference, match_ids=[identifier], avoid_references=conflicts)
            issue = RecommendationIssue(code=RecommendationCode.MUST_VISIT_AVOID_CONFLICT, reference=reference,
                                        place_ids=[identifier], evidence=evidence)
            if issue not in issues:
                issues.append(issue)
            required[reference] = None


class RecommendationResult(list[PlaceCandidate]):
    """List contract with diagnostics available even when the pool is empty."""
    def __init__(self, places: list[PlaceCandidate], report: RecommendationReport, issues=()):
        super().__init__(places)
        self.report = report
        self.issues = list(issues)


def initial_recommendation(places, *, issues=()):
    """Adapt legacy ports using only evidence available in their typed output."""
    report = getattr(places, "report", None)
    signals = [*getattr(places, "issues", ()), *issues]
    if not places and not any(item.code in (
        RecommendationCode.SCOPE_METADATA_INVALID, RecommendationCode.SCOPE_EXTENSION_REQUIRED,
    ) for item in signals):
        signals.append(RecommendationIssue(code=RecommendationCode.EMPTY_POOL,
                                           evidence=PoolEvidence(candidate_count=0)))
    if report is not None:
        counts = Counter(place.category for place in places if place.source.type != "user_requested")
        for group in sorted(report.exhausted_groups):
            signals.append(RecommendationIssue(
                code=RecommendationCode.TAXONOMY_SHORTAGE, group_or_taxonomy=group,
                evidence=PoolEvidence(candidate_count=counts[group], group_or_taxonomy=group),
            ))
        if report.request_limit and report.request_count >= report.request_limit:
            signals.append(RecommendationIssue(
                code=RecommendationCode.PROVIDER_QUOTA,
                evidence=ProviderUsageEvidence(provider="google_places",
                                               usage=SearchUsage(provider_attempts=report.request_count)),
            ))
    return InitialRecommendationResult(places=list(places), report=report, issues=signals)


def reference_issue(issues, code, ref, identifiers=()):
    if issues is not None:
        signals = RecommendationIssue(code=code, reference=ref, place_ids=list(identifiers),
                                      evidence=ReferenceEvidence(reference=ref, match_ids=list(identifiers)))
        if signals not in issues:
            issues.append(signals)


def resolve_for_recommendation(refs, places, issues):
    if issues is None:
        return resolve_places(refs, places)
    matches = match_place_references(refs, places)
    for ref, identifiers in matches.items():
        if len(identifiers) > 1:
            reference_issue(issues, RecommendationCode.UNRESOLVED_MUST_VISIT, ref, identifiers)
    return {ref: ids[0] if len(ids) == 1 else None for ref, ids in matches.items()}


async def structured(llm, prompt, data, schema, validate):
    error = None
    for attempt in range(2):
        messages = [
            {"role": "system", "content": prompt},
            {"role": "user", "content": json.dumps(data, ensure_ascii=False, separators=(',', ':'))},
        ]
        if error:
            messages.append({"role": "user", "content": json.dumps(error, ensure_ascii=False, separators=(',', ':'))})
        try:
            response = await llm.respond(LLMRequest(messages=messages, tools=[],
                                                   output_schema=schema.model_json_schema()))
        except ProviderError as exc:
            if exc.code == "INVALID_LLM_RESPONSE":
                error = {"code": exc.code, "action": "Return the requested JSON schema"}
                continue
            raise ApplicationError("place_llm_provider_unavailable", "Venue verification failed") from exc
        except (TimeoutError, TransientLLMError) as exc:
            raise ApplicationError("place_llm_provider_unavailable", "Venue verification failed") from exc
        try:
            return validate(response.output)
        except ValueError as exc:
            error = {"code": "place_llm_output_invalid", "detail": str(exc)[:1200],
                     "previous_output": response.output, "action": "Correct the invalid output once"}
    raise ApplicationError("place_llm_output_invalid", error.get("detail", error["code"]))


def merge_round(pool, results, mandatory, query_groups, keep, round_index=0):
    best = {}
    for group, places in results:
        for rank, place in enumerate(places):
            if place.place_id in pool or not keep(place):
                continue
            match = Match(place, group.taxonomy, rank, mandatory.get(place.place_id), round_index)
            key = (rank, -query_groups[group.taxonomy].priority, ORDER[group.taxonomy])
            if place.place_id not in best or key < best[place.place_id][0]:
                best[place.place_id] = key, match
    pool.update((identifier, entry[1]) for identifier, entry in best.items())


def candidate_limit(group, quotas):
    quota = quotas[group.taxonomy]
    return quota + (3 * quota + 9) // 10


# Read this many times the group limit so that other experience types and dishes are visible.
VARIETY_RETRIEVAL = 3
# Score at least this many places per sightseeing group. Retrieval order is semantic, so a
# small quota would otherwise drop the best-rated places before scoring.
MIN_SCORED_VISITS = 10


def exempt_experiences(request):
    """Experience types the traveller asked for. Variety never limits them."""
    found = set()
    for interest in request.preferences.taxonomy_interests:
        found |= requested_types(interest.taxonomy_ids, interest.text)
    for item in request.visit_requirements:
        if item.taxonomy:
            found |= requested_types([item.taxonomy])
    return found


def trim_pool(pool, groups, quotas):
    result = {identifier: match for identifier, match in pool.items() if match.must_visit}
    for group in groups:
        entries = sorted((m for m in pool.values() if m.taxonomy == group.taxonomy and not m.must_visit),
                         key=lambda m: (m.round_index, m.rank))
        result.update((m.place.place_id, m) for m in entries[:candidate_limit(group, quotas)])
    return result


class GoogleRecommendationAgent:
    def __init__(self, settings, usage_counter=None, *, catalog=None):
        self.settings = settings
        self.limiter = GoogleLimiter(usage_counter, settings)
        self.catalog = catalog
        self.favorite_lookup = None

    async def find(self, request, destination, time_constraints, *, max_candidates, exclude_place_ids):
        return await self._recommend(request, destination, time_constraints,
                                     max_candidates, exclude_place_ids)

    async def find_initial(self, request, destination, time_constraints, *, max_candidates, exclude_place_ids):
        region = destination.selected_region
        if destination.selection_status != "selected" or not region or not request.trip.timezone:
            return initial_recommendation([], issues=[RecommendationIssue(
                code=RecommendationCode.SCOPE_METADATA_INVALID,
                evidence=ScopeEvidence(current_area_id=area_key(region.city) if region else None),
            )])
        try:
            places = await self._recommend(request, destination, time_constraints,
                                           max_candidates, exclude_place_ids, typed=True)
        except ApplicationError as exc:
            if exc.code != "place_reference_conflict":
                raise
            avoids = {place_key(ref) for ref in request.destination.avoid_places}
            conflicts = [ref for ref in required_place_references(request) if place_key(ref) in avoids]
            if not conflicts:
                raise
            return initial_recommendation([], issues=[RecommendationIssue(
                code=RecommendationCode.MUST_VISIT_AVOID_CONFLICT, reference=ref,
                evidence=ReferenceEvidence(reference=ref),
            ) for ref in conflicts])
        current = area_key(region.city)
        proposals = sorted({area_key(name) for name in request.destination.preferred_areas} & AREA_CITIES.keys()
                           - ({current} | excluded_areas(request)))
        issues = [RecommendationIssue(
            code=RecommendationCode.SCOPE_EXTENSION_REQUIRED, area_id=current,
            evidence=ScopeEvidence(current_area_id=current, proposed_area_ids=proposals),
        )] if proposals else []
        return initial_recommendation(places, issues=issues)

    def supplemental_capabilities(self):
        from .supplemental import supplemental_capabilities

        return supplemental_capabilities(self)

    def supplemental_usage(self, target_count):
        if self.catalog is None:
            return SearchUsage(provider_attempts=target_count)
        return SearchUsage(catalog_queries=target_count)

    async def search_supplemental(self, request):
        from .supplemental import search_supplemental

        return await search_supplemental(self, request)

    async def _recommend(self, request, destination, time_constraints, max_candidates, exclude_place_ids, *, typed=False):
        settings = self.settings
        check_reference_conflict(request.destination)
        if self.catalog is None and self.limiter.counter is None:
            raise ApplicationError("google_usage_not_configured", "Recommendation B requires the shared Google Maps usage counter")
        if self.catalog is None and (not settings.google_maps_api_key or not settings.google_maps_api_key.get_secret_value().strip()):
            raise ApplicationError("google_maps_not_configured", "GOOGLE_MAPS_API_KEY is required")
        region = destination.selected_region
        if destination.selection_status != "selected" or not region or not request.trip.timezone:
            raise ApplicationError("place_destination_incomplete", "A selected destination and local timezone are required")
        if area_key(region.city) in excluded_areas(request):
            raise ApplicationError("place_destination_excluded", "Điểm đến đã chọn nằm trong danh sách loại trừ.")
        options = {"issues": []} if typed else {}
        args = request, region, time_constraints.days, max_candidates, set(exclude_place_ids)
        if self.catalog is not None:
            return await self._find(None, None, *args, **options)
        async with httpx.AsyncClient(timeout=settings.execution_timeout(settings.llm_timeout_seconds), trust_env=True) as client:
            return await self._find(None, client, *args, **options)

    async def _verify(self, request, ranked, sources, warnings, llm=None):
        async def ask(prompt, data, schema, validate):
            if llm is not None:
                return await structured(llm, prompt, data, schema, validate)
            settings = self.settings
            key = settings.openai_api_key or settings.llm_api_key
            model = settings.openai_model or settings.llm_model
            if settings.llm_provider != "openai" or not key or not model or model == "mock-model":
                raise ApplicationError("place_llm_not_configured", "Venue evidence needs a configured LLM")
            adapter = OpenAILLMAdapter(model=model, api_key=key.get_secret_value(), base_url=settings.openai_base_url,
                timeout=settings.execution_timeout(settings.llm_timeout_seconds),
                include_encrypted_reasoning=settings.openai_include_encrypted_reasoning)
            try:
                return await structured(adapter, prompt, data, schema, validate)
            finally:
                await adapter.aclose()
        return await verify_features(request, ranked, sources, ask, warnings)

    async def _find(self, llm, client, request, region, days, limit, excluded, *, issues=None):
        from ai.planning.meal_requirements import named_meal_available

        check_reference_conflict(request.destination)
        settings = self.settings
        dining, others = demand(days, settings.place_pool_alpha, settings.place_pool_single_day_alpha)
        supply = await self._activity_supply(region.city, request, excluded)
        plan = build_groups(request, dining, others, settings.min_avg_per_group,
                            google_city=region.city if self.catalog is None else None, supply=supply)
        interests = request.preferences.taxonomy_interests
        interest_groups = [[*i.taxonomy_ids, *i.service_tags] for i in interests]
        requested_tags = list(dict.fromkeys(t for tags in interest_groups for t in tags))
        hard_groups = [tags for i, tags in zip(interests, interest_groups) if i.is_hard]
        hard_groups.extend([limit.taxonomy] for limit in request.price_limits
                           if limit.is_hard and limit.quantifier == "at_least" and limit.taxonomy)
        hard_groups.extend([meal.taxonomy] for meal in request.meal_requirements if meal.is_hard and meal.taxonomy)
        hard_groups.extend([item.taxonomy or item.service_tag] for item in request.visit_requirements
                           if item.is_hard and item.place_reference is None)
        exempt = exempt_experiences(request)
        quotas = fit_supply(plan, allocate_demand(plan, dining, others), supply, variety_cap(len(days)), exempt)
        groups = sorted((g for g in plan if quotas[g.taxonomy]), key=priority_order)
        warnings = []
        options = {"issues": issues} if issues is not None else {}
        if self.catalog is not None:
            allowance = TripAllowance(0)
            matches = await self._collect_catalog(region.city, request, days, groups, quotas, excluded,
                                                  warnings, interest_groups=interest_groups, exempt=exempt,
                                                  min_scored=MIN_SCORED_VISITS if supply else 0, **options)
        else:
            identity = execution_identity.get() or {}
            allowance = TripAllowance(2 * len(plan), trip_id=identity.get("trip_id"))
            provider = GooglePlacesProvider(GoogleHTTP(client, settings, self.limiter, allowance),
                                            request.trip.timezone, settings.place_min_rating)
            area = ", ".join(dict.fromkeys(part for part in (region.city, region.province, region.country) if part))
            matches = await self._collect(provider, settings.places_destination_viewport, request,
                                          region.city, area, days, groups, quotas, excluded, warnings, **options)
        values = [match for match in matches.values() if match.taxonomy != Taxonomy.hotel]
        hard_constraints = classifier_constraints(request)
        if hard_constraints:
            warnings.append("hard_requirement_unsupported")
        eligible = []
        for match in values:
            if hard_constraints:
                if match.must_visit:
                    warnings.append(f"blocked_must_visit: {match.must_visit} (hard_constraint)")
                    reference_issue(issues, RecommendationCode.BLOCKED_MUST_VISIT,
                                    match.must_visit, [match.place.place_id])
                continue
            place = match.place
            duration = place.visit_duration.typical_minutes if place.visit_duration else 60
            if (not fits_operational_day(place, days, duration) or
                    not named_meal_available(request.meal_requirements, days, place, match.must_visit, duration)):
                if match.must_visit:
                    warnings.append(f"blocked_must_visit: {match.must_visit} (unavailable)")
                    reference_issue(issues, RecommendationCode.BLOCKED_MUST_VISIT,
                                    match.must_visit, [match.place.place_id])
                continue
            eligible.append(match)
        cap = pool_cap((m.place.user_rating_count for m in eligible), cap_floor=settings.place_score_v_cap_floor,
                       percentile=settings.place_score_percentile)
        scored = [self._export(m, None, cap, days, requested_tags=requested_tags) for m in eligible]
        hotels = [match for match in matches.values() if match.taxonomy == Taxonomy.hotel]
        ranked = [*scored, *self._hotel_exports(hotels, request)]
        verified = await self._verify(request, ranked, {key: m.place for key, m in matches.items()}, warnings, llm)
        kept = {p.place_id for p in verified}
        for match in matches.values():
            if match.must_visit and match.place.place_id not in kept and not any(
                    issue.reference == match.must_visit for issue in issues or ()):
                reference_issue(issues, RecommendationCode.BLOCKED_MUST_VISIT, match.must_visit, [match.place.place_id])
        hotel_pool = [p for p in verified if p.category == "hotel"]
        activities = [p for p in verified if p.category != "hotel"]
        reserved = {p.place_id for p in verified if p.source.type == "user_requested"}
        endpoint_ids = {key for ids in endpoint_matches(request, verified).values() for key in ids}
        reserved.update(p.place_id for p in verified if p.location.road_access and p.place_id in endpoint_ids)
        for rule in request.additional_constraints:
            if rule.type == "place_feature" and rule.min_count:
                candidates = sorted((p for p in activities if applies(rule, p) and supported(p, rule)),
                                    key=lambda p: (p.place_id not in reserved, -p.recommendation.score.place_score))
                reserved.update(p.place_id for p in candidates[:rule.min_count])
                if len(candidates) < rule.min_count:
                    warnings.append(f"feature_shortage:{rule.constraint_id}")
        for group in hard_groups:
            candidates = [p for p in verified if matches_interest((*p.taxonomy_tags, *place_services(p)), group)]
            if candidates and not any(p.place_id in reserved for p in candidates):
                reserved.add(max(candidates, key=lambda p: p.recommendation.score.place_score).place_id)
        if hotel_pool and not any(p.place_id in reserved for p in hotel_pool):
            reserved.add(hotel_pool[0].place_id)
        if len(reserved) > limit:
            raise ApplicationError("place_candidate_limit", "Mandatory places exceed the candidate limit")
        reserve_required_meals(activities, days, reserved, limit)
        for tags in interest_groups:
            if len(reserved) >= limit:
                break
            pool = [p for p in activities if matches_interest((*p.taxonomy_tags, *place_services(p)), tags)]
            if pool and not any(p.place_id in reserved for p in pool):
                reserved.add(max(pool, key=lambda p: p.recommendation.score.place_score).place_id)
        hotel_min = sum(p.place_id in reserved for p in hotel_pool)
        bonus = self.settings.place_score_favorite_bonus
        favorite_ids = ()
        if self.catalog is not None and self.favorite_lookup is not None and bonus:
            candidate_ids = [p.place_id for p in verified
                             if p.place_id not in reserved and p.source.type != "user_requested"]
            favorite_ids = self.favorite_lookup(candidate_ids)
        chosen, quotas = select(activities, groups, quotas, limit - hotel_min, reserved_ids=reserved,
                                favorite_ids=favorite_ids, favorite_bonus=bonus, days=days,
                                exempt_types=exempt)
        if hotel_pool:
            hotel_pool.sort(key=lambda p: p.place_id not in reserved)
            hotel_slots = limit - len(chosen)
            if favorite_ids:
                # Keep required hotels first and preserve the original order of selected hotels.
                optional = sorted(hotel_pool[hotel_min:], key=lambda p: selection_key(
                    p, favorite_ids=favorite_ids, favorite_bonus=bonus, reserved_ids=reserved))
                selected_ids = {p.place_id for p in optional[:hotel_slots - hotel_min]}
                chosen.extend(p for p in hotel_pool if p.place_id in reserved or p.place_id in selected_ids)
            else:
                chosen.extend(hotel_pool[:hotel_slots])
            quotas[Taxonomy.hotel] = sum(p.category == "hotel" and p.source.type != "user_requested" for p in chosen)
        result = self._result(chosen, quotas, allowance, warnings)
        chosen_ids = {place.place_id for place in chosen}
        eligible_ids = {match.place.place_id for match in eligible}
        log_execution(step="place_agent", event_type="recommendation.selection", phase="completed", result={
            "selected_ids": sorted(chosen_ids), "reserved_ids": sorted(reserved),
            "availability_or_constraint_exclusions": sorted({m.place.place_id for m in values} - eligible_ids),
            "verification_exclusions": sorted({p.place_id for p in ranked} - kept),
            "quota_exclusions": sorted(kept - chosen_ids),
        })
        result.issues = issues or []
        return result

    async def _activity_supply(self, city, request, excluded):
        """Count what the destination offers, or None when the source cannot be counted."""
        query = getattr(self.catalog, "activity_supply", None)
        if query is None:
            return None
        rows = await query(city, excluded=excluded, banned_types=banned_place_types(request),
                           min_rating=max(3., self.settings.place_min_rating))
        return {Taxonomy(tag): types for tag, types in rows.items()}

    async def _collect_catalog(self, city, request, days, groups, quotas, excluded, warnings, *,
                               issues=None, interest_groups=(), exempt=(), min_scored=0):
        settings = self.settings
        timezone = request.trip.timezone
        has_places, vector_schema = await self.catalog.embedding_status(city, settings.place_embedding_model)
        if not has_places:
            warnings.append("place_catalog_empty")
        if vector_schema is None:
            warnings.append("embedding_missing")
        refs = required_place_references(request)
        avoid_refs = request.destination.avoid_places
        places = await self.catalog.fetch_references(city, timezone, [*refs, *avoid_refs, *endpoint_references(request)])
        hotels = await self._hotel_rows(city, request, days, excluded, semantic=True) if issues is not None else []
        places = [*places, *hotels]
        required = resolve_for_recommendation(refs, places, issues)
        check_resolved_conflict(required, avoid_refs, places, issues)
        mandatory = {identifier: ref for ref, identifier in required.items() if identifier}
        warnings.extend(f"unresolved_must_visit: {ref}" for ref, identifier in required.items() if not identifier)
        for ref, identifier in required.items():
            if not identifier and not any(issue.reference == ref for issue in issues or ()):
                reference_issue(issues, RecommendationCode.UNRESOLVED_MUST_VISIT, ref)
        avoided_ids = {identifier for keys in match_place_references(avoid_refs, places).values()
                       for identifier in keys}
        keep, banned_types = place_filter(request, days, excluded | avoided_ids)
        endpoint_ids = {key for ids in endpoint_matches(request, places).values() for key in ids}
        pool = {}
        for place in places:
            ref = mandatory.get(place.place_id)
            if ref and keep(place):
                pool[place.place_id] = Match(place, Taxonomy(place.primary_type), 0, ref)
            elif ref:
                warnings.append(f"blocked_must_visit: {ref} (candidate_filter)")
                reference_issue(issues, RecommendationCode.BLOCKED_MUST_VISIT, ref, [place.place_id])
            elif place.location.road_access and place.place_id in endpoint_ids and keep(place):
                pool[place.place_id] = Match(place, Taxonomy(place.primary_type), 0)
        ambiguous_ids = {
            identifier for matches in match_place_references(refs, places).values() if len(matches) > 1
            for identifier in matches
        }
        for index, hotel in enumerate(hotels):
            if keep(hotel) and hotel.place_id not in ambiguous_ids:
                pool.setdefault(hotel.place_id, Match(hotel, Taxonomy.hotel, index))
        embeddings = [None] * len(groups)
        if vector_schema is not None and groups:
            try:
                async with embedding_client(settings) as client:
                    embeddings = await embed_texts(client, settings, [group.queries[0] for group in groups])
            except ApplicationError as exc:
                if exc.code != "place_embedding_unavailable" or not exc.retryable:
                    raise
                logger.warning("Using taxonomy and rating after a temporary embedding failure: %s", exc)
                warnings.append("embedding_fallback")
                vector_schema = None
        seen = excluded | avoided_ids | pool.keys()
        retrieved = {}
        query_taxonomies = {group.taxonomy.value for group in groups}
        spare, repeats = [], Counter()
        for group, embedding in zip(groups, embeddings):
            primary = group.taxonomy.value
            alternatives = dict.fromkeys(
                tag.value for tags in interest_groups if primary in tags for tag in tags
                if isinstance(tag, CatalogTaxonomy) and tag != CatalogTaxonomy.hotel and tag.value not in query_taxonomies
            )
            wanted = candidate_limit(group, quotas)
            if group.taxonomy not in DINING:
                wanted = max(wanted, min_scored)
            for tag in (primary, *alternatives):
                candidates = await self.catalog.fetch_candidates_by_taxonomy(
                    city, timezone, tag, limit=wanted * VARIETY_RETRIEVAL,
                    excluded=seen, banned_types=banned_types, min_rating=max(3., settings.place_min_rating),
                    embedding=embedding, embedding_model=settings.place_embedding_model, vector_schema=vector_schema,
                )
                accepted = False
                if len(candidates) > wanted:
                    rows = [p for p in candidates if p.place_id not in seen and keep(p)]
                    used, cap = Counter(), variety_cap(len(days))
                    varied, held = split_repeats(rows, wanted, cap, used, exempt)
                    fillers = held[:wanted - len(varied)]
                    repeats[group.taxonomy in DINING] += len(fillers)
                    chosen_ids = {p.place_id for p in (*varied, *fillers)}
                    others, _ = split_repeats(held[len(fillers):], len(held), cap, used, exempt)
                    spare.extend((rank, group, p) for rank, p in enumerate(others, wanted))
                    candidates = [p for p in candidates if p.place_id in chosen_ids or p.place_id in seen or not keep(p)]
                for rank, place in enumerate(candidates):
                    if place.place_id in seen:
                        continue
                    seen.add(place.place_id)
                    accepted_place = keep(place)
                    retrieved[place.place_id] = {
                        "taxonomy": tag, "retrieval_rank": rank,
                        "outcome": "retained" if accepted_place else "candidate_filter",
                    }
                    if accepted_place:
                        pool[place.place_id] = Match(place, group.taxonomy, rank)
                        accepted = True
                if accepted:
                    break
        # A group made of repeats lends its surplus to varied venues of other groups.
        for rank, group, place in sorted(spare, key=lambda entry: (entry[0], ORDER[entry[1].taxonomy])):
            dining = group.taxonomy in DINING
            if repeats[dining] and place.place_id not in seen:
                seen.add(place.place_id)
                pool[place.place_id] = Match(place, group.taxonomy, rank)
                retrieved[place.place_id] = {"taxonomy": group.taxonomy.value, "retrieval_rank": rank,
                                             "outcome": "retained_for_variety"}
                repeats[dining] -= 1
        log_execution(step="place_agent", event_type="recommendation.retrieval", phase="completed",
                      result={"catalog_candidates": retrieved})
        return pool

    async def _hotel_rows(self, city, request, days, excluded, *, semantic=False):
        query = getattr(self.catalog, "fetch_hotel_offers", None)
        trip = request.trip
        if not query or not self._needs_hotel(request, days):
            return []
        params = {}
        preferences = [trip.lodging_preferences] if trip.lodging_preferences else []
        preferences.extend(rule.description for rule in request.additional_constraints
                           if rule.type == "place_feature" and rule.scope in {"lodging", "place"})
        if semantic and preferences:
            model = self.settings.place_embedding_model
            _, schema = await self.catalog.embedding_status(city, model, hotels=True)
            if schema:
                try:
                    async with embedding_client(self.settings) as client:
                        vector, = await embed_texts(client, self.settings, [" · ".join(preferences)])
                    params.update(embedding=vector, embedding_model=model, vector_schema=schema)
                except ApplicationError as exc:
                    if exc.code != "place_embedding_unavailable" or not exc.retryable:
                        raise
                    logger.warning("Using hotel catalog ratings after an embedding failure: %s", exc)
        return await query(city, trip.timezone, excluded=excluded, **params)

    @staticmethod
    def _needs_hotel(request, days):
        from ai.agents.budget.contracts import confirmed_lodging_nights
        return (confirmed_lodging_nights(request.trip, None, trip_days=len(days)) or 0) > 0

    def _hotel_exports(self, matches, request):
        settings = self.settings
        cap = pool_cap((match.place.user_rating_count for match in matches),
                       cap_floor=settings.place_score_v_cap_floor, percentile=settings.place_score_percentile)
        need = place_key(request.trip.lodging_preferences or "")
        hotels = []
        for match in matches:
            place = match.place
            documented = place_key(" ".join([place.name, place.description or "", *place.accessibility_notes]))
            relevance = place.semantic_relevance
            if relevance is None:
                relevance = 1. if need and need in documented else .5
            value = score(place.rating, place.user_rating_count, cap, relevance, .5, bool(match.must_visit), settings)
            hotels.append(PlaceCandidate(
                place_id=place.place_id, google_place_id=place.google_place_id, name=place.name,
                category="hotel", types=list(place.types), google_maps_url=None, rating=place.rating,
                primary_taxonomy=CatalogTaxonomy.hotel, taxonomy_tags=[CatalogTaxonomy.hotel],
                user_rating_count=place.user_rating_count, business_status=place.business_status,
                photos=[], location=place.location, opening_hours=place.opening_hours,
                hours_known=place.hours_known, always_open=place.always_open,
                visit_duration={"min_minutes": 0, "typical_minutes": 0, "max_minutes": 0, "source": "lodging"},
                suitability={"score_places": export_score(value.place_score), "matched_interests": [],
                             "reason": "Lodging Place Score"},
                constraints={"reservation_required": place.reservation_required,
                             "accessibility_notes": list(place.accessibility_notes)},
                cluster_id=None, data_quality={"source": "places_db", "opening_hours_verified": place.opening_hours_verified,
                                               "last_verified_at": place.last_verified_at},
                source={"type": "user_requested" if match.must_visit else "agent_suggested",
                        "original_name": match.must_visit},
                recommendation={"score": value, "indoor_outdoor": "unknown", "suitable_time_slots": [],
                                "group_suitability": [], "confidence": 0., "warnings": ["lodging_inventory_unconfirmed"]},
                hotel_stay=place.hotel_stay,
            ))
        return sorted(hotels, key=lambda place: (place.source.type != "user_requested",
                                                -place.recommendation.score.place_score, place.place_id))

    async def _collect(self, provider, viewport, request, city, area, days, groups, quotas, excluded, warnings, *, issues=None):
        required = required_place_references(request)
        avoid_refs = request.destination.avoid_places
        passes_constraints, _ = place_filter(request, days, excluded)

        def text_query(query):
            # The validated plan already includes the city, usually at the end.
            words = query.split()
            city_words = len(city.split())
            if place_key(" ".join(words[-city_words:])) == place_key(city):
                group = " ".join(words[:-city_words])
                if place_key(group).endswith(" tai"):
                    group = group.rsplit(" ", 1)[0]
                if group:
                    return f"{group} tại {area}"
            return f"{query}, {area}"

        def keep(place):
            return passes_constraints(place) and (place.place_id in mandatory or
                place.rating is None or place.rating >= provider.min_rating)

        query_groups = {group.taxonomy: group for group in groups}
        pool = {}
        initial = []
        pending = {g.taxonomy: deque((query, None) for query in g.queries[1:]) for g in groups}
        seen_pages = {g.taxonomy: set() for g in groups}

        def enqueue_page(taxonomy, query, token):
            page = query, token
            if token and page not in seen_pages[taxonomy]:
                pending[taxonomy].append(page)
                seen_pages[taxonomy].add(page)

        for group in groups:
            places, token = await provider.search(text_query(group.queries[0]), city, viewport)
            initial.append((group, places))
            enqueue_page(group.taxonomy, group.queries[0], token)

        initial_places = [p for _, places in initial for p in places]
        found = resolve_for_recommendation(required, initial_places, issues)
        check_resolved_conflict(found, avoid_refs, initial_places, issues)
        mandatory = {identifier: name for name, identifier in found.items() if identifier}
        merge_round(pool, initial, mandatory, query_groups, keep)
        unresolved = []
        for ref, identifier in found.items():
            if identifier:
                if identifier not in pool:
                    warnings.append(f"blocked_must_visit: {ref} (candidate_filter)")
                    reference_issue(issues, RecommendationCode.BLOCKED_MUST_VISIT, ref, [identifier])
                continue
            if issues and any(issue.reference == ref and issue.place_ids for issue in issues):
                continue
            places = await provider.resolve_required(ref, city, area, viewport)
            exact = resolve_for_recommendation([ref], places, issues)[ref]
            if not exact:
                unresolved.append(ref)
                continue
            identity = {ref: exact}
            check_resolved_conflict(identity, avoid_refs, places, issues)
            if identity[ref] is None:
                continue
            place = next(p for p in places if p.place_id == exact)
            if not passes_constraints(place):
                warnings.append(f"blocked_must_visit: {ref} (candidate_filter)")
                reference_issue(issues, RecommendationCode.BLOCKED_MUST_VISIT, ref, [exact])
                continue
            previous = pool.get(exact)
            if previous:
                pool[exact] = replace(previous, must_visit=ref)
            else:
                taxonomy = next((tag for tag in Taxonomy if tag.value in place.types),
                                Taxonomy.restaurant if "food" in place.types else Taxonomy.culture_history)
                pool[exact] = Match(place, taxonomy, 0, ref)

        round_index = 0
        while any(pending.values()):
            round_index += 1
            counts = Counter(m.taxonomy for m in pool.values() if not m.must_visit)
            results = []
            for group in groups:
                remaining = pending[group.taxonomy]
                if counts[group.taxonomy] >= quotas[group.taxonomy]:
                    remaining.clear()
                elif remaining:
                    query, token = remaining.popleft()
                    places, next_token = await provider.search(text_query(query), city, viewport, token=token)
                    results.append((group, places))
                    enqueue_page(group.taxonomy, query, next_token)
            backup_places = [p for _, places in results for p in places]
            found_in_backups = resolve_for_recommendation(unresolved, backup_places, issues)
            check_resolved_conflict(found_in_backups, avoid_refs, backup_places, issues)
            unresolved = [ref for ref, identifier in found_in_backups.items() if not identifier]
            mandatory.update((identifier, ref) for ref, identifier in found_in_backups.items() if identifier)
            merge_round(pool, results, mandatory, query_groups, keep, round_index=round_index)
            warnings.extend(f"blocked_must_visit: {ref} (candidate_filter)"
                            for ref, identifier in found_in_backups.items() if identifier and identifier not in pool)
        warnings.extend(f"unresolved_must_visit: {ref}" for ref in unresolved)
        for ref in unresolved:
            if not any(issue.reference == ref for issue in issues or ()):
                reference_issue(issues, RecommendationCode.UNRESOLVED_MUST_VISIT, ref)
        return trim_pool(pool, groups, quotas)

    def _export(self, match, classification, cap, days, *, requested_tags=()):
        place = match.place
        tags = place_taxonomies(place.primary_type, place.taxonomy_tags or (*place.types, match.taxonomy.value))
        primary = place_taxonomies(place.primary_type, ())
        matched = [tag.value for tag in requested_tags if tag in (*tags, *place_services(place))]
        duration = place.visit_duration.typical_minutes if place.visit_duration else 60
        relevance = need_relevance(matched, place.semantic_relevance)
        available = availability(place, days, duration)
        value = score(place.rating, place.user_rating_count, cap, relevance, available,
                      bool(match.must_visit), self.settings)
        warnings = ["must_visit_unavailable"] if match.must_visit and available == 0 else []
        if not place.visit_duration:
            warnings.append("visit_duration_estimated")
        return PlaceCandidate(
            place_id=place.place_id, google_place_id=place.google_place_id if self.catalog is not None else place.place_id,
            name=place.name,
            supported_meals=list(place.supported_meals) if place.supported_meals is not None else None,
            dish_types=list(place.dish_types) if place.dish_types is not None else None,
            experience_type=place.experience_type,
            category=match.taxonomy.value, types=list(place.types), google_maps_url=None,
            primary_taxonomy=primary[0] if primary else None, taxonomy_tags=list(tags),
            rating=place.rating, user_rating_count=place.user_rating_count, business_status=place.business_status,
            photos=[], location=place.location, opening_hours=place.opening_hours,
            hours_known=place.hours_known, always_open=place.always_open,
            visit_duration=place.visit_duration or {"min_minutes": duration, "typical_minutes": duration, "max_minutes": duration,
                            "source": "estimated", "confidence": 0.},
            suitability={"score_places": export_score(value.place_score),
                         "matched_interests": matched,
                         "reason": "Recommendation place score"},
            constraints={"reservation_required": place.reservation_required,
                         "accessibility_notes": list(place.accessibility_notes)}, cluster_id=None,
            data_quality={"source": "places_db" if self.catalog is not None else "google_places",
                          "opening_hours_verified": place.hours_known if self.catalog is None else place.opening_hours_verified,
                          "last_verified_at": place.last_verified_at},
            source={"type": "user_requested" if match.must_visit else "agent_suggested",
                    "original_name": match.must_visit},
            recommendation={"score": value, "indoor_outdoor": "unknown",
                            "suitable_time_slots": [], "group_suitability": [], "confidence": 0.,
                            "price_level": place.price_level, "warnings": warnings})

    @staticmethod
    def _result(places, quotas, allowance, warnings):
        counts = Counter(p.category for p in places if p.source.type != "user_requested")
        short = [tag.value for tag, quota in quotas.items() if counts[tag] < quota]
        report = {"exhausted": bool(short) or allowance.exhausted, "request_count": allowance.used,
                  "request_limit": allowance.limit, "pool_size": sum(quotas.values()),
                  "quotas": {tag.value: quota for tag, quota in quotas.items()}, "exhausted_groups": short,
                  "warnings": warnings}
        for place in places:
            details = place.recommendation
            details.warnings = list(dict.fromkeys([*details.warnings, *warnings]))
        logger.info("Place recommendation requests=%d limit=%d exhausted=%s",
                    allowance.used, allowance.limit, report["exhausted"])
        return RecommendationResult(places, RecommendationReport.model_validate(report))
