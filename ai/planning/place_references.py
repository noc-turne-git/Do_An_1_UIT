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


def resolve_budget_must_visits(data):
    refs = dict.fromkeys([*data.request.destination.must_visit, *data.must_visit_place_ids])
    resolved = resolve_places(refs, data.places)
    for place in data.places:
        if place.source.type == "user_requested":
            resolved[place.place_id] = place.place_id
    return resolved
