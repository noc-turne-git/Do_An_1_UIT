"""Compile structured interests and the time budget into provider queries."""
from shared.taxonomy import TERMS, Taxonomy as CatalogTaxonomy
from .contracts import DINING, QueryGroup, Taxonomy
from .selection import group_caps, retention_order


def build_groups(request, dining, others, min_avg, *, google_city=None):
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
    for tag in (Taxonomy.nature_scenery, Taxonomy.culture_history, Taxonomy.photo_spot):
        add(tag, origin="diversity")

    selected = []
    for is_food, cap in zip((True, False), group_caps(dining, others, min_avg)):
        block = [g for g in groups.values() if (g.taxonomy in DINING) == is_food]
        block.sort(key=lambda g: (g.taxonomy not in mandatory, *retention_order(g)))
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
