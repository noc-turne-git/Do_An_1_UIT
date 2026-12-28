"""Search the place catalog without touching the trip or its workflow.

Structured filters are hard conditions. An embedding is requested only for a
semantic_query, and only to rank places that already passed every filter.
"""
import asyncio
from collections import Counter, OrderedDict
from datetime import datetime
from math import log
from time import monotonic
from uuid import uuid4
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from ai.agents.destination.catalog import AREA_CITIES, PROVINCES, area_key
from ai.agents.destination.timezone import VIETNAM_TIMEZONE
from ai.agents.recommendation.availability import opening_intervals
from ai.agents.recommendation.embeddings import embed_texts, embedding_client
from ai.agents.recommendation.scoring import pool_cap, popularity, quality
from ai.logging import log_execution
from ai.schemas.place_contracts import (
    ALL_INTERESTS, PlaceDetailField, PlaceDetailsArgs, PlaceReference, SearchAnchor, SearchContext, SearchCriteria,
)
from ai.schemas.search_tools import (
    DEFAULT_LIMIT, DEFAULT_RADIUS_KM, TOOL_NAME, SearchItem, SearchPlacesArgs, SearchPlacesResult,
    SearchValidationError,
)
from ai.tools.places.get_place_details import PlaceDetailsTool
from shared.contracts import clock_minutes
from shared.errors import ApplicationError
from shared.taxonomy import place_services, term_key

TOOL_TIMEOUT_SECONDS = 30
EMBEDDING_TIMEOUT_SECONDS = 6
VECTOR_CACHE_SIZE = 128
DROPPED_FIELDS = {'semantic_query': ('semantic_query', 'keywords'), 'max_price_vnd': ('max_price_vnd', 'max_price_exclusive'),
                  'near': ('near', 'radius_km'), 'use_preferences': ('use_preferences', 'interest_ids'), 'open_hours': ('open_now', 'open_on', 'open_time')}
RANK_OFFSET = 60  # The usual reciprocal rank fusion constant.
_vectors = OrderedDict()


async def embed_query(settings, query):
    """Embed one query. "Show me more" repeats the same query, so keep recent vectors."""
    key = settings.place_embedding_base_url, settings.place_embedding_model, query
    if key in _vectors:
        _vectors.move_to_end(key)
        return _vectors[key]
    async with embedding_client(settings) as client:
        [vector] = await embed_texts(client.with_options(max_retries=0), settings, [query])
    _vectors[key] = vector
    if len(_vectors) > VECTOR_CACHE_SIZE:
        _vectors.popitem(last=False)
    return vector


def failed(code, *, field=None, valid_reference_ids=(), retryable=False):
    error = SearchValidationError(code=code, field=field, valid_reference_ids=list(valid_reference_ids)) if field else None
    return SearchPlacesResult(status='FAILED', error_code=code, retryable=retryable or error is not None,
                              validation_error=error)


def catalog_areas(value):
    """Map a city or province name to the catalog areas it covers."""
    keys = [area_key(part) for part in (value, *value.split(','))]
    if city := next((key for key in keys if key in AREA_CITIES), None):
        return [city]
    return sorted(area for area, provinces in PROVINCES.items() if provinces.intersection(keys))


def keyword_scores(hits, phrases):
    """Weigh the whole phrases found in each place's own text. Rare phrases count more."""
    phrases = {term_key(phrase) for phrase in phrases} - {''}
    found = {}
    for hit in hits:
        content = f' {term_key(hit.place.name)} | {term_key(hit.place.description or "")} '
        found[hit.place.place_id] = [phrase for phrase in phrases if f' {phrase} ' in content]
    counts = Counter(phrase for matches in found.values() for phrase in matches)
    return {key: sum(log(1 + len(hits) / counts[phrase]) for phrase in matches) for key, matches in found.items()}


def ranks(scores):
    """Give equal scores the same position."""
    ordered = sorted(set(scores.values()), reverse=True)
    return {key: ordered.index(value) for key, value in scores.items()}


class SearchPlacesTool:
    def __init__(self, context, reader, resolver, settings, *, preferences=None, favorites=None, embed=embed_query,
                 now=None):
        self.context = context
        self.reader = reader
        self.details = PlaceDetailsTool(context, reader, resolver)
        self.settings = settings
        self.preferences = preferences
        self.favorites = favorites
        self.embed = embed
        self.now = now or (lambda: datetime.now(ZoneInfo(VIETNAM_TIMEZONE)))

    async def execute(self, args: SearchPlacesArgs) -> SearchPlacesResult:
        try:
            return await self._search(args)
        except ApplicationError as exc:
            if exc.code != 'CATALOG_UNAVAILABLE':
                raise
            return failed('CATALOG_UNAVAILABLE', retryable=True)

    async def _search(self, args):
        given = args.model_dump(exclude_none=True, include=set(SearchCriteria.model_fields))
        previous = None
        if args.continue_previous:
            previous = self.context.search_context
            if previous is None:
                return failed('NO_PREVIOUS_SEARCH', field='continue_previous')
        kept = previous.criteria.model_dump(exclude_none=True) if previous else {}
        dropped = {name for item in args.drop_criteria or () for name in DROPPED_FIELDS.get(item, (item,))}
        if args.semantic_query is not None:
            dropped.add('keywords')  # They described the previous quality.
        if args.use_preferences is False:
            dropped.add('interest_ids')
        if args.interest_ids is not None:
            dropped.add('categories')  # They described the previous interests.
            known = self.context.search_context.interest_options if self.context.search_context else []
            valid = [ALL_INTERESTS, *(option.id for option in known)]
            if not set(args.interest_ids) <= set(valid):
                return failed('INVALID_INTEREST_SELECTION', field='interest_ids', valid_reference_ids=valid)
        kept = {key: value for key, value in kept.items() if key not in dropped}
        try:
            criteria = SearchCriteria.model_validate({**kept, **given})
        except ValidationError:
            # A new bound can contradict one kept from the previous search.
            return failed('INVALID_CRITERIA', field='price')

        # A new area replaces the previous anchor. A new anchor replaces both.
        anchor = previous.anchor if previous and args.area is None and 'near' not in dropped else None
        if 'near' in dropped and criteria.area is None:
            criteria = criteria.model_copy(update={'area': AREA_CITIES.get(previous.anchor.reference.area_id)
                                                   if previous.anchor else None})
        if args.near is not None:
            anchor = await self._anchor(args.near, criteria)
            if isinstance(anchor, SearchPlacesResult):
                return anchor
            criteria = criteria.model_copy(update={'area': args.area})
        area_id = None
        if criteria.area or (anchor is None and criteria.name_query is None):
            area = criteria.area or self.context.request.destination.city
            areas = catalog_areas(area) if area else []
            if area and not areas:
                return self._empty(criteria, anchor, reason='AREA_NOT_IN_CATALOG')
            if len(areas) != 1:
                return self._needs('area', criteria, anchor)
            [area_id] = areas
            criteria = criteria.model_copy(update={'area': AREA_CITIES[area_id]})

        wants_interests = criteria.use_preferences or criteria.interest_ids is not None
        interests = self._interests() if wants_interests else []
        if (len(interests) > 1 and criteria.interest_ids is None and args.continue_previous != 'more'
                and not (criteria.categories or criteria.semantic_query or criteria.name_query)):
            return SearchPlacesResult(status='NEEDS_INPUT', needs='interests', context=SearchContext(
                criteria=criteria, anchor=anchor, interest_options=interests, pending='interests'))
        categories, preferred, warnings = self._preferences(criteria, interests)
        if wants_interests and not (categories or preferred or criteria.semantic_query or criteria.name_query):
            return self._needs('criteria', criteria, anchor, warnings=warnings)
        shown = list(previous.shown_ids) if previous else []
        skipped = shown if args.continue_previous == 'more' else []
        hits = await self.reader.search_places(
            area_id=area_id, categories=categories,
            name_query=term_key(criteria.name_query) if criteria.name_query else None,
            origin=(anchor.latitude, anchor.longitude) if anchor else None,
            radius_km=(criteria.radius_km or DEFAULT_RADIUS_KM) if anchor else None,
            min_rating=criteria.min_rating, embedding_model=self.settings.place_embedding_model,
            exclude_ids=[*skipped, *([anchor.reference.place_id] if anchor else [])])
        hits, counts = self._price(hits, criteria)
        hits, counts['hours_unknown'] = self._open(hits, criteria)
        ordered, mode, counts['quality_unknown'] = await self._rank(hits, criteria, preferred, warnings, near=anchor)

        limit = criteria.limit or DEFAULT_LIMIT
        chosen = ordered[:limit]
        group = uuid4().hex
        references = [PlaceReference(
            place_id=hit.place.place_id, name=hit.place.name, area_id=hit.place.area_id, address=hit.place.address,
            external_id=hit.place.external_id, reference_id=f'search:{group}:{index}', source='catalog',
            position=index) for index, hit in enumerate(chosen, 1)]
        context = SearchContext(criteria=criteria, anchor=anchor, # An exhausted follow-up keeps the earlier numbered results.
                                results=references or (previous.results if previous else []), has_more=len(ordered) > limit,
                                interest_options=interests,
                                shown_ids=list(dict.fromkeys([*shown, *(ref.place_id for ref in references)])))
        log_execution(step=TOOL_NAME, event_type='places.search', phase='completed', result={
            'mode': mode, 'criteria': criteria.model_dump(mode='json', exclude_none=True), 'matches': len(ordered),
            'result_ids': [ref.place_id for ref in references], 'skipped_shown': len(skipped), 'warnings': warnings,
            **counts})
        return SearchPlacesResult(
            status='COMPLETED' if chosen else 'NO_RESULTS', mode=mode, area_id=area_id, warnings=warnings,
            items=[SearchItem(place=hit.place.model_copy(update={'opening_hours': None}), distance_km=hit.distance_km)
                   for hit in chosen],
            total_matches=len(ordered), skipped_shown=len(skipped), requested_limit=limit, context=context, **counts)

    @staticmethod
    def _empty(criteria, anchor=None, **details):
        return SearchPlacesResult(status='NO_RESULTS', context=SearchContext(criteria=criteria, anchor=anchor), **details)

    @staticmethod
    def _needs(field, criteria, anchor=None, **details):
        return SearchPlacesResult(status='NEEDS_INPUT', needs=field,
                                  context=SearchContext(criteria=criteria, anchor=anchor), **details)

    async def _anchor(self, selector, criteria):
        found = await self.details.execute(PlaceDetailsArgs(
            **selector.model_dump(), fields=[PlaceDetailField.COORDINATES, PlaceDetailField.ADDRESS]))
        if found.status == 'NEEDS_CHOICE' and not found.has_more:
            return SearchPlacesResult(status='NEEDS_CHOICE', choices=found.choices,
                                      context=SearchContext(criteria=criteria))
        if found.status in {'NEEDS_INPUT', 'NEEDS_CHOICE'}:
            return self._needs('anchor', criteria)
        if found.status == 'NOT_FOUND':
            return self._empty(criteria, reason='ANCHOR_NOT_FOUND')
        if found.status == 'FAILED':
            binding = found.validation_error
            return failed(found.error_code, retryable=found.retryable, field=f'near.{binding.field}' if binding else None,
                          valid_reference_ids=binding.valid_reference_ids if binding else ())
        place = found.place
        if place.latitude is None or place.longitude is None:
            return self._empty(criteria, reason='ANCHOR_WITHOUT_COORDINATES')
        return SearchAnchor(latitude=place.latitude, longitude=place.longitude, reference=PlaceReference(
            place_id=place.place_id, name=place.name, area_id=place.area_id, address=place.address,
            external_id=place.external_id, reference_id=f'search:near:{place.place_id}'[:256], source='catalog'))

    def _interests(self):
        return list(self.preferences() or ()) if self.preferences is not None else []

    @staticmethod
    def _preferences(criteria, interests):
        """Saved preferences pick the categories when none is given. Otherwise they only affect the order."""
        categories = list(criteria.categories or ())
        if not criteria.use_preferences and criteria.interest_ids is None:
            return categories, frozenset(), []
        picked = criteria.interest_ids or [ALL_INTERESTS]
        tags = frozenset(tag.value for option in interests if picked == [ALL_INTERESTS] or option.id in picked
                         for tag in option.categories)
        if categories and not tags.intersection(categories):
            tags = frozenset()
        return categories or sorted(tags), tags, [] if tags or criteria.interest_ids and categories else ['PREFERENCES_UNAVAILABLE']

    @staticmethod
    def _price(hits, criteria):
        low, high = criteria.min_price_vnd, criteria.max_price_vnd
        counts = {'price_unknown': 0, 'price_straddles': 0}
        if low is None and high is None:
            return hits, counts

        def below(value):
            return high is None or (value < high if criteria.max_price_exclusive else value <= high)

        kept = []
        for hit in hits:
            price = hit.place.price
            if price is None or price.min is None or price.max is None or price.currency != 'VND':
                counts['price_unknown'] += 1
            elif below(price.max) and (low is None or price.min >= low):
                kept.append(hit)  # The whole published range must meet the condition.
            elif below(price.min) and (low is None or price.max >= low):
                counts['price_straddles'] += 1
        return kept, counts

    def _open(self, hits, criteria):
        if not (criteria.open_now or criteria.open_on or criteria.open_time):
            return hits, 0
        now = self.now()
        day = now.date() if criteria.open_now else criteria.open_on or now.date()
        clock = f'{now:%H:%M}' if criteria.open_now else criteria.open_time
        start, end = (clock_minutes(clock), clock_minutes(clock) + 1) if clock else (0, 1440)
        kept, unknown = [], 0
        for hit in hits:
            hours = hit.place.opening_hours
            if hours is None:
                unknown += 1
                continue
            schedule = hours.model_copy(update={'weekly_schedule': hours.weekly_schedule or [],
                                                'special_hours': hours.special_hours or []})
            if opening_intervals(schedule, day.isoweekday(), start, end, local_date=day):
                kept.append(hit)
        return kept, unknown

    async def _rank(self, hits, criteria, preferred, warnings, *, near):
        mode, unknown = 'filter', 0
        signals = []
        if criteria.semantic_query and hits:
            distances = await self._distances(hits, criteria.semantic_query, warnings)
            mode = 'hybrid' if distances else 'keyword'
            words = keyword_scores(hits, criteria.keywords or [criteria.semantic_query])
            # Without a comparable vector or a matching phrase there is no evidence at all.
            evident = [hit for hit in hits if hit.place.place_id in distances or words[hit.place.place_id] > 0]
            unknown, hits = len(hits) - len(evident), evident
            warnings.append('QUALITY_UNVERIFIED')
            if distances:
                signals.append(ranks({hit.place.place_id: -distances.get(hit.place.place_id, 2.) for hit in hits}))
            signals.append(ranks({hit.place.place_id: words[hit.place.place_id] for hit in hits}))
        if not hits:
            return [], mode, unknown

        cap = pool_cap([hit.place.rating_count for hit in hits], cap_floor=self.settings.place_score_v_cap_floor,
                       percentile=self.settings.place_score_percentile)
        merit = {hit.place.place_id: .6 * quality(hit.place.rating, hit.place.rating_count)
                 + .4 * popularity(hit.place.rating_count, cap) for hit in hits}
        scores = merit
        if signals:
            if near:
                signals.append(ranks({hit.place.place_id: -hit.distance_km for hit in hits}))
            scores = {key: (sum(RANK_OFFSET / (RANK_OFFSET + signal[key]) for signal in signals)
                            + .1 * merit[key]) / (len(signals) + .1) for key in merit}
        liked = self.favorites(list(scores)) if self.favorites is not None else ()
        bonus = self.settings.place_score_favorite_bonus
        name = f' {term_key(criteria.name_query)} ' if criteria.name_query else None

        def boosted(hit):
            place = hit.place
            tags = {*(place.taxonomy_tags or ()), *(tag.value for tag in place_services_of(place))}
            return (scores[place.place_id] + bonus * (place.place_id in liked) + bonus * bool(preferred & tags))

        def order(hit):
            place, price = hit.place, hit.place.price
            first = ()
            if criteria.sort_by == 'price':
                known = price is not None and price.min is not None
                first = (not known, price.min if known else 0, (price.max or price.min) if known else 0)
            elif criteria.sort_by == 'rating':
                first = (-(place.rating or 0), -(place.rating_count or 0))
            elif near and (criteria.sort_by == 'distance' or not signals):
                first = (round(hit.distance_km, 3),)
            # A venue with that name comes before one that only has it in the address.
            named = name is not None and name in f' {term_key(place.name)} '
            return (*first, not named, -boosted(hit), place.place_id)

        return sorted(hits, key=order), mode, unknown

    async def _distances(self, hits, query, warnings):
        ids = [hit.place.place_id for hit in hits if hit.embedded]
        if not ids:
            warnings.append('EMBEDDING_MISSING')
            return {}
        started = monotonic()
        try:
            async with asyncio.timeout(EMBEDDING_TIMEOUT_SECONDS):
                vector = await self.embed(self.settings, query)
        except (ApplicationError, TimeoutError) as exc:
            error = getattr(exc, 'code', 'EMBEDDING_TIMEOUT')
            log_execution(step=TOOL_NAME, event_type='places.embedding', phase='failed', error=error,
                          result={'fallback': 'keyword', 'seconds': round(monotonic() - started, 2)})
            warnings.append('EMBEDDING_UNAVAILABLE')
            return {}
        return await self.reader.search_distances(ids, vector, self.settings.place_embedding_model)


def place_services_of(place):
    return place_services(place.model_copy(update={'types': place.types or []}))
