"""Resolve requested references consistently across recommendation and planning."""
import unicodedata

from shared.contracts import PlaceMealRequirement, PlacePriceLimit, PlaceVisitRequirement


# Verified public names of curated records, by normalized name. They only help to
# look a record up: the requested text and the catalog name stay unchanged.
# https://crazyhouse.vn/public/biet-thu-hang-nga-va-crazy-house
# https://vinwonders.com/vi/wonderpedia/news/bang-gia-ve-vinwonders-nha-trang-cap-nhat/
PLACE_ALIASES = {
    "crazy house": "curated-da_lat-d614121bfbb6",
    "biet thu hang nga (crazy house)": "curated-da_lat-d614121bfbb6",
    "vinwonders nha trang": "curated-nha_trang-be36e430c0b9",
}


def place_key(value):
    normalized = unicodedata.normalize("NFKD", value.casefold()).replace("đ", "d")
    return " ".join("".join(ch for ch in normalized if not unicodedata.combining(ch)).split())


def reference_keys(references):
    """Keys that name the same venues as the references, with the record IDs behind their aliases."""
    keys = {place_key(reference) for reference in references}
    return keys | {PLACE_ALIASES[key] for key in keys & PLACE_ALIASES.keys()}


def resolve_places(references, places):
    return {ref: ids[0] if len(ids) == 1 else None
            for ref, ids in match_place_references(references, places).items()}


def match_place_references(references, places):
    """Prefer exact IDs and retain all distinct eligible matches for a name."""
    references = list(dict.fromkeys(references))
    exact = {ref: set() for ref in references}
    external = {ref: set() for ref in references}
    names = {ref: set() for ref in references}
    by_name = {}
    for reference in references:
        by_name.setdefault(place_key(reference), []).append(reference)
    for place in places:
        identifier = place.place_id
        if identifier in exact:
            exact[identifier].add(identifier)
        external_id = getattr(place, "google_place_id", None)
        if external_id in external:
            external[external_id].add(identifier)
        spellings = {place_key(place.name), *(name for name, key in PLACE_ALIASES.items() if key == identifier)}
        source = getattr(place, "source", None)
        if source is not None and source.type == "user_requested" and source.original_name:
            spellings.add(place_key(source.original_name))
        for spelling in spellings:
            for reference in by_name.get(spelling, ()):
                names[reference].add(identifier)
    return {ref: sorted(exact[ref] or external[ref] or names[ref]) for ref in references}


def resolve_budget_must_visits(data):
    refs = dict.fromkeys([*required_place_references(data.request), *data.must_visit_place_ids])
    matches = match_place_references(refs, data.places)
    resolved = {ref: ids[0] if len(ids) == 1 else None for ref, ids in matches.items()}
    if data.must_visit_resolutions is not None:
        resolved.update(data.must_visit_resolutions)
    explicit_intent = any(data.request.meta.field_sources.get(path) == "user"
                          for path in ("destination.must_visit", "meal_requirements", "price_limits", "revisits",
                                       "visit_requirements"))
    for place in data.places:
        if (not data.must_visit_resolutions and not explicit_intent and place.source.type == "user_requested"
                and place.source.original_name is None):
            # Historical providers emitted explicitly requested IDs without an
            # alias or request provenance. An explicit collection edit supersedes them.
            resolved[place.place_id] = place.place_id
    return resolved


def untyped_must_do(request):
    """Legacy mandatory activities that no typed field covers. The solver cannot enforce them."""
    typed = {place_key(text) for text in (
        *required_place_references(request),
        *(item.text for item in request.preferences.taxonomy_interests if item.is_hard),
    )}
    return [text for text in request.must_do if place_key(text) not in typed]


def required_place_references(request, *, visits=True):
    return list(dict.fromkeys([
        *request.destination.must_visit,
        *(item.place_reference for item in getattr(request, "revisits", ())),
        *(item.place_reference for item in [*getattr(request, "meal_requirements", ()),
                                           *getattr(request, "price_limits", ())]
          if item.is_hard and item.place_reference),
        *(item.place_reference for item in getattr(request, "visit_requirements", ())
          if visits and item.is_hard and item.place_reference),
    ]))


def bind_requirements(requirements, places, resolutions, model):
    refs = [item.place_reference for item in requirements if item.place_reference]
    matches = match_place_references(refs, places)
    resolved = {ref: ids[0] if len(ids) == 1 else None for ref, ids in matches.items()}
    for ref in matches.keys() & resolutions.keys():
        identifier = resolutions[ref]
        if identifier is not None and identifier not in matches[ref]:
            raise ValueError(f"Binding does not match the requested place: {ref}")
        resolved[ref] = identifier
    return [model(**item.model_dump(), place_id=resolved.get(item.place_reference)) for item in requirements]


def bind_price_limits(request, places, resolutions):
    return bind_requirements(request.price_limits, places, resolutions, PlacePriceLimit)


def bind_visit_requirements(request, places, resolutions):
    return bind_requirements(request.visit_requirements, places, resolutions, PlaceVisitRequirement)


def bind_meal_requirements(times, places, resolutions):
    return bind_requirements(times.meal_requirements, places, resolutions, PlaceMealRequirement)
