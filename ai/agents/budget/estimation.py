"""Grounded price retrieval and output validation."""
from dataclasses import dataclass
from functools import lru_cache
import json
from math import hypot, isfinite
from statistics import median

from ai.planning.place_references import place_key

from .contracts import CatalogPrice, Price, PriceStatus, Unit
from .prices import profile

# Names only provide a secondary service/tier signal within a matching taxonomy.
SEGMENTS = {
    "noodle_shop": ("bun", "pho", "hu tieu", "mi quang", "cao lau", "mi cay", "banh canh"),
    "rice_shop": ("com", "chao", "xoi"),
    "street_meal": ("banh mi", "banh xeo", "banh khot", "banh can", "banh cuon", "banh uot", "nem nuong"),
    "buffet": ("buffet",),
    "hotel_restaurant": ("hotel", "resort", "fine dining"),
    "shared_meal": ("lau", "hai san", "nuong", "seafood"),
    "coffee": ("coffee", "cafe", "ca phe"),
    "show": ("show", "roi nuoc", "theatre", "theater"),
}
GENERIC_TYPES = {"point_of_interest", "establishment", "food", "tourist_attraction", "store"}


def segment(name, types):
    haystack = f" {place_key(name)} " + " ".join(f" {code.replace('_', ' ')} " for code in types)
    return next((key for key, terms in SEGMENTS.items() if any(f" {term} " in haystack for term in terms)), None)


@lru_cache(maxsize=512)
def normalized_embedding(raw):
    try:
        values = json.loads(raw)
        if not isinstance(values, list) or not all(type(x) in (int, float) and isfinite(x) for x in values):
            return ()
        norm = hypot(*values)
        return tuple(x / norm for x in values) if norm > 0 and isfinite(norm) else ()
    except (ValueError, TypeError, OverflowError):
        return ()


@dataclass
class Reference:
    record: CatalogPrice
    price: Price
    scope: str

    def payload(self, similarity):
        return {
            "place_id": self.record.place_id, "name": self.record.name, "area": self.record.area_id,
            "taxonomy": self.record.primary_taxonomy, "features": self.record.types,
            "segment": segment(self.record.name, self.record.types), "scope": self.scope,
            "similarity": similarity, "price_min": self.price.price_min, "price_max": self.price.price_max,
            "price_unit": self.price.comparison_unit or self.price.price_unit, "sources": self.price.source_urls,
        }


def similarity(place, catalog, unit, scope, sample):
    other = sample.record
    if (other.place_id == place.place_id or place_key(other.name) == place_key(place.name)
            or (sample.price.comparison_unit or sample.price.price_unit) != unit or sample.scope != scope):
        return 0
    target_taxonomy = (catalog.primary_taxonomy if catalog else None) or place.primary_taxonomy or place.category
    target_types = set(place.types) | set(catalog.types if catalog else ())
    other_types = set(other.types)
    target_segment, sample_segment = segment(place.name, target_types), segment(other.name, other_types)
    if unit == Unit.MEAL and (target_segment is None or target_segment != sample_segment):
        return 0
    if target_segment and sample_segment and target_segment != sample_segment:
        return 0
    if target_taxonomy == other.primary_taxonomy:
        score = .7
    elif target_taxonomy in other.taxonomy_tags and target_segment == sample_segment and target_segment:
        score = .65
    else:
        return 0
    if catalog and catalog.area_id and catalog.area_id == other.area_id:
        score += .1
    if target_segment and target_segment == sample_segment:
        score += .1
    if (target_types & other_types) - GENERIC_TYPES:
        score += .05
    if (catalog and catalog.embedding and other.embedding and catalog.embedding_model
            and catalog.embedding_model == other.embedding_model):
        left, right = normalized_embedding(catalog.embedding), normalized_embedding(other.embedding)
        if left and len(left) == len(right):
            cosine = sum(x * y for x, y in zip(left, right))
            if cosine >= .7:
                score += .05
    return round(score, 2)


def reference_scope(role, metadata, selection):
    if selection and selection.service_scope:
        return selection.service_scope
    if selection and selection.outside_standard_scope:
        return None
    if role == "meal":
        return "main_dish_meal"
    if role == "cafe":
        return "cafe_visit"
    if role == "snack":
        return "snack_serving"
    if role == "night":
        return "lodging_night"
    if metadata and metadata.get("normalized_scope"):
        return metadata["normalized_scope"]
    if role == "theme_park_entertainment" or role == "island_boat_tour":
        return None
    return "admission"


def can_estimate(metadata, selection, children):
    if children != 0:
        return False
    policy = metadata["llm_estimation_policy"] if metadata else "WHEN_NEEDED"
    if policy in {"WHEN_NEEDED", "IF_OUTSIDE_SCOPE_AND_NO_TARIFF"}:
        return True
    return (policy == "ONLY_IF_NO_MATCHING_TARIFF_AND_SCOPE_KNOWN" and selection is not None
            and selection.conditions_confirmed and selection.service_scope is not None)


def select_samples(place, catalog, unit, scope, references, config):
    if scope is None:
        return {}
    ranked = [(sample, similarity(place, catalog, unit, scope, sample)) for sample in references
              if sample.price.price_min is not None and sample.price.price_min > 0 and sample.price.source_urls]
    ranked.sort(key=lambda pair: (-pair[1], pair[0].record.place_id))
    unique = {}
    names = set()
    for sample, score in ranked:
        key = place_key(sample.record.name), sample.record.area_id
        if score >= config.minimum_similarity and key not in names:
            unique[sample.record.place_id] = (sample, score)
            names.add(key)
        if len(unique) == config.reference_limit:
            break
    return unique


def accept_estimate(result, samples, unit, config):
    ids = result.reference_place_ids
    lo, hi = result.estimated_price_min, result.estimated_price_max
    if (result.estimation_status != "ESTIMATED" or result.price_unit != unit or lo is None or hi is None
            or not 0 < lo <= hi <= config.max_estimated_price_vnd or not result.reasoning.strip()
            or len(ids) < config.minimum_references or len(set(ids)) != len(ids) or not set(ids) <= samples.keys()
            or result.similarity < config.minimum_similarity):
        return None
    chosen = [samples[key] for key in ids]
    if (result.similarity > max(score for _, score in chosen)
            or lo < min(sample.price.price_min for sample, _ in chosen)
            or hi > max(sample.price.price_max for sample, _ in chosen)):
        return None
    return Price(price_min=lo, price_max=hi, price_unit=unit, price_status=PriceStatus.ESTIMATED, confidence=.7,
                 source_urls=sorted({url for sample, _ in chosen for url in sample.price.source_urls}),
                 price_estimation_evidence=result)


def sample_stats(samples):
    # Keep free coverage separate from typical paid price.
    paid = [p for p in samples if p.price_min > 0]
    return {
        "sample_count": len(samples), "paid_count": len(paid),
        "free_count": sum(p.price_status == PriceStatus.VERIFIED_FREE for p in samples),
        "estimated_free_count": sum(p.price_status == PriceStatus.ESTIMATED_FREE for p in samples),
        "median_paid_min": median(p.price_min for p in paid) if paid else None,
        "median_paid_max": median(p.price_max for p in paid) if paid else None,
        "paid_low": min((p.price_min for p in paid), default=None),
        "paid_high": max((p.price_max for p in paid), default=None),
    }
