"""Validate structured LLM output independently of the transport."""
import re

from ai.planning.place_references import place_key
from .contracts import DINING, Classifications, QueryPlan, Taxonomy
from .selection import retention_order

PRIORITIES = {"explicit": (.8, 1), "inferred": (.4, .6), "diversity": (.2, .3), "default": (.5, .5)}
VIETNAMESE = re.compile(r"[ăâđêôơưàáảãạèéẻẽẹìíỉĩịòóỏõọùúủũụỳýỷỹỵấầẩẫậắằẳẵặếềểễệốồổỗộớờởỡợứừửữự]", re.I)
LOCAL_TERMS = {"quán", "chợ", "hồ", "đồi", "ăn", "vườn", "bảo", "cà", "chùa", "biển"}


def validate_plan(payload, area, maximum_groups, *, catalog_caps=None):
    plan = QueryPlan.model_validate(payload)
    groups = plan.groups
    tags = {g.taxonomy for g in groups}
    if Taxonomy.hotel in tags:
        raise ValueError("Lodging uses a separate candidate pool")
    if len(tags) != len(groups) or (catalog_caps is None and len(tags) > maximum_groups):
        raise ValueError("Return distinct taxonomy groups within the group limit")
    if not tags & DINING or not tags - DINING:
        raise ValueError("Include both dining and sightseeing groups")
    if catalog_caps is None and sum(g.origin == "diversity" for g in groups) > 3:
        raise ValueError("Use at most three diversity groups")
    seen = set()
    for group in groups:
        if group.origin == "default" and group.taxonomy not in DINING:
            raise ValueError("Default priority applies only to dining")
        low, high = PRIORITIES[group.origin]
        combined = 1.
        for priority in group.evidence_priorities:
            if not low <= priority <= high:
                raise ValueError("Evidence priority outside the requested origin range")
            combined *= 1 - priority
        if catalog_caps is not None:
            if len(group.queries) != 1 or not group.queries[0].strip():
                raise ValueError("Return one short semantic query per group")
            group.queries = [group.queries[0].strip()]
            group.priority = 1 - combined
            continue
        if abs(group.priority - (1 - combined)) > .001:
            raise ValueError("Priority must equal 1 minus the product of 1 minus each evidence priority")
        queries = []
        for query in group.queries:
            key = place_key(query)
            area_key = place_key(area)
            if not 2 <= len(query.split()) <= 6 or f" {area_key} " not in f" {key} ":
                raise ValueError("Each query needs 2–6 words including the destination city")
            if key not in seen:
                queries.append(query.strip())
                seen.add(key)
        if len(queries) < 2 or not any(
            any(word.casefold() in LOCAL_TERMS or VIETNAMESE.search(word)
                for word in query.split() if place_key(word) not in place_key(area).split())
            for query in queries
        ):
            raise ValueError("Use a distinct primary and backup and include a Vietnamese query per group")
        group.queries = queries
        group.priority = 1 - combined
    if catalog_caps is None:
        return groups
    retained = []
    required_diversity = set()
    for dining, cap in zip((True, False), catalog_caps):
        block = [g for g in groups if (g.taxonomy in DINING) == dining]
        selected = sorted(block, key=retention_order)[:cap]
        if not selected:
            raise ValueError("Each block needs enough quota for one group")
        if selected[0].origin == "diversity":
            required_diversity.add(selected[0].taxonomy)
        retained.extend(selected)
    extra_diversity = [g.taxonomy for g in sorted(retained, key=retention_order)
                       if g.origin == "diversity" and g.taxonomy not in required_diversity]
    allowed_diversity = required_diversity | set(extra_diversity[:3 - len(required_diversity)])
    return [g for g in retained if g.origin != "diversity" or g.taxonomy in allowed_diversity]


def validate_classifications(payload, place_ids, hard_constraints=()):
    if not isinstance(payload, dict) or set(payload) != {"places"} or not isinstance(payload["places"], list):
        raise ValueError("Expected a places array")
    entries = []
    for row in payload["places"]:
        if not isinstance(row, dict) or not isinstance(row.get("place_id"), str):
            raise ValueError("Each classification requires a place_id")
        if row["place_id"] in place_ids:
            if hard_constraints and not {"violated_constraints", "unverified_constraints"} <= row.keys():
                raise ValueError("Include the assessment of hard constraints for each place")
            entries.append(row)
    result = Classifications.model_validate({"places": entries})
    by_id = {p.place_id: p for p in result.places}
    if len(by_id) != len(entries) or by_id.keys() != place_ids:
        raise ValueError("Classify each requested place exactly once")
    if any((set(p.violated_constraints) | set(p.unverified_constraints)) - set(hard_constraints)
           or set(p.violated_constraints).intersection(p.unverified_constraints) for p in result.places):
        raise ValueError("Copy only supplied hard constraint descriptions")
    return by_id
