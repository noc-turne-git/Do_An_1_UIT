"""Pure pool-level and per-place scoring."""
from math import floor, ceil, log1p

from shared.contracts import PlaceScore


def pool_cap(counts, *, cap_floor=500, percentile=.95):
    ordered = sorted(count for count in counts if count is not None and count >= 0)
    if len(ordered) < 10:
        return cap_floor
    index = (len(ordered) - 1) * percentile
    low, high = floor(index), ceil(index)
    return max(cap_floor, ordered[low] + (ordered[high] - ordered[low]) * (index - low))


# A missing observation is unknown, not bad. It ranks below a typical rated venue
# and above a poorly rated one. A stored count of zero stays zero.
UNRATED_QUALITY = .7
UNKNOWN_POPULARITY = .3
MATCHED_NEED, OTHER_NEED = .8, .5


def quality(rating, count, *, prior=4.2, prior_count=50):
    if rating is None:
        return UNRATED_QUALITY
    if count is None:
        return prior / 5
    return (count * rating + prior_count * prior) / (count + prior_count) / 5


def popularity(count, cap):
    if count is None:
        return UNKNOWN_POPULARITY
    return min(1., log1p(count) / log1p(cap))


def need_relevance(matched, similarity=None):
    """Fit to the stated interests. Structured tags count as much as text similarity."""
    need = MATCHED_NEED if matched else OTHER_NEED
    return need if similarity is None else (need + similarity) / 2


def score(rating, count, cap, relevance, availability, must_visit, settings):
    components = (
        quality(rating, count, prior=settings.place_score_c, prior_count=settings.place_score_m),
        popularity(count, cap),
        relevance,
        availability,
    )
    base = sum(weight * component for weight, component in zip(settings.place_score_weights, components))
    bonus = settings.place_score_must_visit_bonus if must_visit else 0.
    return PlaceScore(quality=components[0], popularity=components[1], relevance=relevance,
                      availability=availability, base_score=base, bonus=bonus, place_score=base + bonus)


def export_score(value):
    return round(100 * max(0., min(1., value)))
