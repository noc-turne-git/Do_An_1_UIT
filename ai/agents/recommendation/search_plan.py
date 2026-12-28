"""Compile structured interests and the time budget into provider queries."""
from shared.taxonomy import TERMS, Taxonomy as CatalogTaxonomy
from .contracts import DINING, QueryGroup, Taxonomy
from .selection import ORDER, ORIGINS, group_caps


# Without catalog counts (Google search), these broad groups add variety.
DEFAULT_DIVERSITY = (Taxonomy.nature_scenery, Taxonomy.culture_history, Taxonomy.photo_spot)
# With catalog counts, keep about this many slots per sightseeing group.
SLOTS_PER_GROUP = 3


def build_groups(request, dining, others, min_avg, *, google_city=None, supply=None):
    """List the search groups: stated interests, dining, then sightseeing groups for variety.

    ``supply`` counts the destination's places as {taxonomy: {experience type: places}}.
    Every group with places can then add variety, those with more experience types first.
    """
    groups = {}
    mandatory = set()
    texts = {}

    def add(tag, query=None, *, origin="default", required=False):
        tag = Taxonomy(tag)
        if tag == Taxonomy.hotel:
            return  # Lodging has its own query and inventory.
        label = TERMS[CatalogTaxonomy(tag.value)][0] if tag != Taxonomy.cafe else "Quán cà phê"
        priority = 1. if required else {"explicit": .9, "inferred": .6, "default": .5, "diversity": .25}[origin]
        if required:
            mandatory.add(tag)
        if query:
            texts.setdefault(tag, {})[query] = None
        if tag not in groups or groups[tag].priority < priority:
            groups[tag] = QueryGroup(taxonomy=tag, priority=priority, origin=origin,
                                     evidence_priorities=[priority], queries=[label])

    mapped = set()
    free = []
    for intent in request.preferences.taxonomy_interests:
        mapped.add(intent.text)
        tags = [*intent.taxonomy_ids, *intent.service_tags]
        if not tags:
            free.append(intent.query or intent.text)
        for tag in tags:
            add(tag, intent.query or intent.text, origin=intent.origin or "explicit", required=intent.is_hard)
    # Old snapshots and form submissions may only carry raw, soft interests.
    free.extend(i for i in request.preferences.interests or () if i not in mapped)
    for item in [*request.meal_requirements, *request.price_limits]:
        if item.taxonomy:
            add(item.taxonomy, origin="explicit", required=item.is_hard)
    for item in request.visit_requirements:
        if tag := item.taxonomy or item.service_tag:
            add(tag, origin="explicit", required=item.is_hard)
    for item in request.additional_constraints:
        if item.type == "place_feature":
            for tag in item.service_tags:
                add(tag, item.description, origin="explicit", required=bool(item.min_count))
    for tag in (Taxonomy.local_food, Taxonomy.restaurant):
        add(tag)
    for tag in supply or DEFAULT_DIVERSITY:
        add(tag, origin="diversity")

    def breadth(group):
        types = (supply or {}).get(group.taxonomy, {})
        return -len(types), -sum(types.values())

    selected = []
    food_cap, visit_cap = group_caps(dining, others, min_avg)
    if supply:
        visit_cap = max(visit_cap, others // SLOTS_PER_GROUP)
    for is_food, cap in ((True, food_cap), (False, visit_cap)):
        block = [g for g in groups.values() if (g.taxonomy in DINING) == is_food]
        block.sort(key=lambda g: (g.taxonomy not in mandatory, -ORIGINS[g.origin], -g.priority, *breadth(g),
                                  ORDER[g.taxonomy]))
        selected.extend(block[:max(cap, sum(g.taxonomy in mandatory for g in block))])
    for group in selected:
        label = group.queries[0]
        phrases = list(texts.get(group.taxonomy, ())) or [label]
        for rule in request.additional_constraints:
            if rule.type != "place_feature":
                continue
            if (rule.scope == "place" or rule.scope == "activity" and group.taxonomy not in DINING
                    or rule.scope == "meal" and group.taxonomy in DINING):
                phrases.append(rule.description)
        query = " · ".join(dict.fromkeys([*phrases, *free]))
        if google_city:
            group.queries = list(dict.fromkeys([f"{query} {google_city}", f"{label} {google_city}"]))
        else:
            group.queries = [query]
    return selected
