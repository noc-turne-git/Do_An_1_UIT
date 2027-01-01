"""Merge supplements into the effective canonical candidate pool."""
from collections import Counter

from pydantic import Field

from ai.planning.place_references import place_key, reference_keys
from shared.contracts import Minutes, Model, PlaceCandidate


class PoolMerge(Model):
    candidates: list[PlaceCandidate]
    aliases: dict[str, str] = Field(default_factory=dict)
    added_ids: list[str] = Field(default_factory=list)
    duplicate_count: Minutes = 0
    rejected_ids: list[str] = Field(default_factory=list)
    evicted_ids: list[str] = Field(default_factory=list)


def merge_candidates(base, delta, *, max_pool, max_new, must_ids=(), avoid_refs=(), coverage_ids=(), aliases=None):
    active = {place.place_id: place for place in base}
    if len(active) != len(base):
        raise ValueError("duplicate canonical IDs in active pool")
    aliases = dict(aliases or {})
    externals = {place.google_place_id: place.place_id for place in base if place.google_place_id}
    if len(externals) != sum(bool(place.google_place_id) for place in base):
        raise ValueError("conflicting external identities in active pool")
    required = set(must_ids)
    coverage = set(coverage_ids)
    avoid = reference_keys(avoid_refs)
    counts = Counter(place.place_id for place in delta)
    rejected = set()
    duplicates = 0
    additions = {}
    for place in sorted(delta, key=lambda item: (item.data_quality.source != "places_db", item.place_id)):
        identifier, external = place.place_id, place.google_place_id
        canonical = aliases.get(identifier, identifier)
        previous = active.get(canonical)
        owner = externals.get(external)
        keys = {place_key(ref) for ref in (identifier, canonical, external, place.name) if ref}
        if counts[identifier] > 1 or keys & avoid or (
            previous is not None and external and previous.google_place_id not in (None, external)
        ) or (owner and previous is not None and owner != canonical):
            rejected.add(identifier)
        elif owner or previous is not None:
            if owner and identifier != owner:
                aliases[identifier] = owner
            duplicates += 1
        else:
            additions[identifier] = place
            if external:
                externals[external] = identifier

    def retention(identifier):
        place = active.get(identifier) or additions[identifier]
        score = place.recommendation.score.place_score if place.recommendation else 0
        return identifier not in required, identifier not in coverage, -score, identifier

    accepted = set(sorted(additions, key=retention)[:max_new])
    rejected.update(additions.keys() - accepted)
    all_ids = active.keys() | accepted
    if len(required & all_ids) > max_pool:
        raise ValueError("pool capacity cannot preserve confirmed must-visit candidates")
    kept = set(sorted(all_ids, key=retention)[:max_pool])
    rejected.update(accepted - kept)
    active_unchanged = [place for place in base if place.place_id in kept]
    accepted_order = sorted(accepted & kept, key=retention)
    return PoolMerge(
        candidates=[*active_unchanged, *(additions[key] for key in accepted_order)],
        aliases={key: owner for key, owner in aliases.items() if owner in kept},
        added_ids=accepted_order,
        rejected_ids=sorted(rejected),
        duplicate_count=duplicates,
        evicted_ids=sorted(active.keys() - kept),
    )
