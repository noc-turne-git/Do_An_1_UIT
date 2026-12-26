"""Estimate the cost of chosen places without touching the trip or its workflow.

Prices come from Agent C's catalog and rules. The handler never calls an LLM.
Omitted facts fall back to the latest estimate in the chat, then to TripRequest.
"""
from ai.agents.budget.contracts import confirmed_lodging_nights
from ai.agents.budget.quote import MINIMUM_AREA_SAMPLES, area_meal_rate, is_lodging, quote_place, total_items
from ai.agents.destination.catalog import AREA_CITIES, area_key
from ai.schemas.cost_tools import (
    TOOL_NAME, AreaMealCost, CostItem, CostParty, CostValidationError, EstimatePlaceCostArgs, EstimatePlaceCostResult,
)
from ai.schemas.place_contracts import (
    CostContext, CostPlaceFact, PlaceBatchResult, PlaceDetailField, PlaceDetailsArgs, PlaceReference, PlaceSelector,
)
from ai.tools.places.get_place_details import PlaceDetailsTool
from shared.errors import ApplicationError

TOOL_TIMEOUT_SECONDS = 15


def failed(code, *, retryable=False, **details):
    return EstimatePlaceCostResult(status='FAILED', error_code=code, retryable=retryable, **details)


class EstimatePlaceCostTool:
    def __init__(self, context, reader, resolver, budget_agent):
        self.context = context
        self.place_tool = PlaceDetailsTool(context, reader, resolver)
        self.catalog = budget_agent.catalog
        self.metadata = budget_agent.metadata.rows

    async def execute(self, args: EstimatePlaceCostArgs) -> EstimatePlaceCostResult:
        try:
            return await (self._places(args) if args.places is not None else self._area(args))
        except ApplicationError as exc:
            if exc.code not in {'places_db_unavailable', 'CATALOG_UNAVAILABLE'}:
                raise
            return failed('CATALOG_UNAVAILABLE', retryable=True)

    async def _places(self, args):
        raw = await self.place_tool.execute(PlaceDetailsArgs(
            places=[PlaceSelector(**{key: getattr(place, key) for key in PlaceSelector.model_fields})
                    for place in args.places], fields=[PlaceDetailField.PRICE]))
        if not isinstance(raw, PlaceBatchResult):
            binding = raw.validation_error
            return failed(raw.error_code or 'INVALID_PLACE_RESULT', retryable=raw.retryable,
                          validation_error=CostValidationError(**binding.model_dump()) if binding else None)
        if len(raw.items) != len(args.places):
            # The lookup merges repeats, which would hide one requested quantity.
            answered = {item.request_index for item in raw.items}
            index = next(i for i in range(1, len(args.places) + 1) if i not in answered)
            return failed('DUPLICATE_PLACE', retryable=True, validation_error=CostValidationError(
                code='DUPLICATE_PLACE', field='places', request_index=index))
        if any(item.result.error_code == 'CATALOG_UNAVAILABLE' for item in raw.items):
            return failed('CATALOG_UNAVAILABLE', retryable=True)

        party = self._party(args)
        found, facts = {}, []
        for item in raw.items:
            if item.result.status == 'FOUND':
                place, request = item.result.place, args.places[item.request_index - 1]
                found[item.request_index] = place
                facts.append(CostPlaceFact(nights=request.nights, meals=request.meals, reference=PlaceReference(
                    place_id=place.place_id, name=place.name, area_id=place.area_id, address=place.address,
                    external_id=place.external_id, reference_id=f'cost:{place.place_id}'[:256], source='catalog')))
        records = {row.place_id: row for row in await self.catalog.fetch_prices(
            [place.place_id for place in found.values()])}
        lodging = {key for key, row in records.items() if is_lodging(row, self.metadata.get(key))}

        nights_source = None
        for index, fact in enumerate(facts):
            key = fact.reference.place_id
            nights, source = self._nights(fact) if key in lodging else (None, None)
            meals = None if key in lodging else fact.meals or self._previous_quantity(key, 'meals')
            facts[index] = fact.model_copy(update={'nights': nights, 'meals': meals})
            nights_source = source or nights_source
        rooms, occupancies, rooms_source = self._rooms(args, party) if party and lodging else (None, (), None)
        pending = [args.places[item.request_index - 1] for item in raw.items if item.result.status != 'FOUND']
        shared = {field: {value for place in [*facts, *pending] if (value := getattr(place, field))}
                  for field in ('nights', 'meals')}
        context = self._context(args, party, places=facts,
                                **{field: values.pop() for field, values in shared.items() if len(values) == 1},
                                room_count=rooms if rooms_source != 'trip' else None)

        choices = [choice for item in raw.items if item.result.status == 'NEEDS_CHOICE' and not item.result.has_more
                   for choice in item.result.choices]
        needs = []
        if any(item.result.status == 'NEEDS_INPUT' or item.result.has_more for item in raw.items):
            vague = [item.result.reason for item in raw.items if item.result.status == 'NEEDS_INPUT']
            needs.append('area' if all(reason == 'AREA_REQUIRED' for reason in vague) else 'place')
        if party is None:
            needs.append('party')
        if any(fact.reference.place_id in lodging and fact.nights is None for fact in facts):
            needs.append('nights')
        if choices or needs:
            status = 'NEEDS_CHOICE' if choices else 'NEEDS_INPUT'
            return EstimatePlaceCostResult(status=status, party=party, needs=needs, choices=choices,
                context=context.model_copy(update={'pending': 'choice' if choices else 'input'}))

        quantities = {fact.reference.place_id: fact for fact in facts}
        items, keys = [], []
        for item in raw.items:
            place = found.get(item.request_index)
            record = records.get(place.place_id) if place else None
            if record is None:
                items.append(CostItem(place_id=place.place_id if place else None, status='UNPRICED',
                    name=place.name if place else item.label or f'Địa điểm {item.request_index}',
                    missing='price' if place else
                    'not_found' if item.result.status == 'NOT_FOUND' else 'invalid_price'))
                keys.append(None)
                continue
            fact = quantities[place.place_id]
            quote, key = quote_place(record, self.metadata.get(place.place_id), party, nights=fact.nights,
                                     meals=fact.meals or 1, room_count=rooms, occupancies=occupancies,
                                     visit_date=context.visit_date or self.context.current_date)
            items.append(quote)
            keys.append(key)
        items, total, known = total_items(items, keys)
        return EstimatePlaceCostResult(
            status='COMPLETED' if total[0] is not None else 'PARTIAL', party=party, nights_source=nights_source,
            rooms_source=(rooms_source or 'default') if lodging else None, items=items,
            total_min=total[0], total_max=total[1], known_min=known[0], known_max=known[1], context=context)

    async def _area(self, args):
        previous, request = self.context.cost_context, args.area_meals
        area = area_key(request.area) if request.area else previous.meal_area if previous else None
        if not area and self.context.request.destination.city:
            area = area_key(self.context.request.destination.city)
        party = self._party(args)
        meals_per_day = request.meals_per_day or (previous.meals_per_day if previous else None) or 1
        days = request.days or (previous.days if previous else None) or 1
        known_area = area if area in AREA_CITIES else None
        context = self._context(args, party, meal_area=known_area, meals_per_day=meals_per_day, days=days)
        needs = [*([] if known_area else ['area']), *([] if party else ['party'])]
        if needs:
            return EstimatePlaceCostResult(status='NEEDS_INPUT', scope='area', party=party, needs=needs,
                                           context=context.model_copy(update={'pending': 'input'}))
        count, low, high = area_meal_rate(await self.catalog.fetch_area_food_prices(area), self.metadata)
        portions = party.total * meals_per_day * days
        total = (low * portions, high * portions) if low is not None else (None, None)
        return EstimatePlaceCostResult(
            status='COMPLETED' if low is not None else 'PARTIAL', scope='area', party=party, context=context,
            total_min=total[0], total_max=total[1], known_min=total[0], known_max=total[1],
            area_meals=AreaMealCost(area_id=area, sample_count=count, minimum_samples=MINIMUM_AREA_SAMPLES,
                                    unit_min=low, unit_max=high, meals_per_day=meals_per_day, days=days))

    def _party(self, args):
        """Newest facts first. A bare total reuses a known composition only when it matches."""
        previous, travelers = self.context.cost_context, self.context.request.travelers
        known = []
        if previous and previous.adults is not None:
            known.append(CostParty(adults=previous.adults, children=previous.children or 0,
                                   children_ages=previous.children_ages, source='previous'))
        elif previous and previous.party_size:
            known.append(CostParty(adults=previous.party_size, children=0, source='previous', composition_assumed=True))
        if travelers.adults is not None and travelers.adults + (travelers.children or 0) > 0:
            known.append(CostParty(adults=travelers.adults, children=travelers.children or 0,
                                   children_ages=travelers.children_ages, source='trip'))
        adults, children, size = args.adults, args.children, args.party_size
        if adults is None and children is None and size is None:
            return known[0] if known else None
        if size is not None and adults is None and children is None:
            match = next((party for party in known if party.total == size and not party.composition_assumed), None)
            return match or CostParty(adults=size, children=0, source='user', composition_assumed=True)
        if size is not None:
            adults = size - children if adults is None else adults
            children = size - adults
        elif adults is None:
            if not known:
                return None
            adults = known[0].adults
        if children is None and previous and previous.adults is None:
            children = previous.children  # Stated before the adult count was known.
        children = children or 0
        ages = args.children_ages
        if ages is None:
            ages = next((party.children_ages for party in known if party.children == children), [])
        return CostParty(adults=adults, children=children, children_ages=ages, source='user') if adults + children else None

    def _previous_quantity(self, place_id, field):
        """Reuse this place's quantity, or the one shared by every place in the last estimate."""
        previous = self.context.cost_context
        if previous is None:
            return None
        values = {fact.reference.place_id: getattr(fact, field) for fact in previous.places}
        return values.get(place_id) or getattr(previous, field)

    def _nights(self, fact):
        if fact.nights:
            return fact.nights, 'user'
        previous = self._previous_quantity(fact.reference.place_id, 'nights')
        if previous:
            return previous, 'previous'
        trip = self.context.request.trip
        days = trip.duration_days or ((trip.end_date - trip.start_date).days + 1
                                      if trip.start_date and trip.end_date else None)
        nights = confirmed_lodging_nights(trip, None, trip_days=days)
        return (nights, 'trip') if nights else (None, None)

    def _rooms(self, args, party):
        if args.room_count:
            return args.room_count, (), 'user'
        previous = self.context.cost_context
        if previous and previous.room_count and previous.party_size == party.total:
            return previous.room_count, (), 'previous'
        stored = self.context.request.trip.room_requirement
        travelers = self.context.request.travelers
        if stored and party.total == (travelers.adults or 0) + (travelers.children or 0) and stored.fits_party(party.total):
            return stored.room_count, stored.occupancies, 'trip'
        return None, (), None

    def _context(self, args, party, **facts):
        previous = self.context.cost_context
        if party is None:
            counts = dict(children=args.children, children_ages=args.children_ages or [])
        elif party.composition_assumed:
            counts = dict(party_size=party.total)
        else:
            counts = dict(party_size=party.total, adults=party.adults, children=party.children,
                          children_ages=party.children_ages)
        facts = {'room_count': args.room_count, **facts}
        if previous:
            # A question about another place or meals keeps what the user already said.
            for field in ('nights', 'meals', 'meal_area', 'meals_per_day', 'days'):
                facts.setdefault(field, getattr(previous, field))
            facts.setdefault('places', previous.places)
            if facts['room_count'] is None and previous.party_size == counts.get('party_size'):
                facts['room_count'] = previous.room_count
        return CostContext(**counts, **facts, visit_date=args.visit_date or (previous.visit_date if previous else None)
                           or self.context.request.trip.start_date, trip_facts=self.context.trip_cost_facts)
