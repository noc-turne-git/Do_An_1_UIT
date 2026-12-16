"""Resolve requested references consistently across recommendation and planning."""
import unicodedata


def place_key(value):
    normalized = unicodedata.normalize("NFKD", value.casefold()).replace("đ", "d")
    return " ".join("".join(ch for ch in normalized if not unicodedata.combining(ch)).split())


def resolve_places(references, places):
    places = sorted(places, key=lambda place: place.place_id)
    identifiers = {place.place_id: place.place_id for place in places}
    for place in places:
        external_id = getattr(place, "google_place_id", None)
        if external_id:
            identifiers.setdefault(external_id, place.place_id)
    names = {}
    for place in places:
        names.setdefault(place_key(place.name), place.place_id)
        source = getattr(place, "source", None)
        if source is not None and source.type == "user_requested" and source.original_name:
            names[place_key(source.original_name)] = place.place_id
    return {ref: identifiers.get(ref) or names.get(place_key(ref)) for ref in references}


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
        spellings = {place_key(place.name)}
        source = getattr(place, "source", None)
        if source is not None and source.type == "user_requested" and source.original_name:
            spellings.add(place_key(source.original_name))
        for spelling in spellings:
            for reference in by_name.get(spelling, ()):
                names[reference].add(identifier)
    return {ref: sorted(exact[ref] or external[ref] or names[ref]) for ref in references}


def resolve_budget_must_visits(data):
    refs = dict.fromkeys([*data.request.destination.must_visit, *data.must_visit_place_ids])
    if data.must_visit_resolutions is None:
        resolved = resolve_places(refs, data.places)
    else:
        matches = match_place_references(refs, data.places)
        resolved = {ref: ids[0] if len(ids) == 1 else None for ref, ids in matches.items()}
        resolved.update(data.must_visit_resolutions)
    for place in data.places:
        if place.source.type == "user_requested":
            resolved[place.place_id] = place.place_id
    return resolved
