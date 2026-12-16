"""Budget fit and deterministic ranking by spend role."""
from collections import defaultdict
from fractions import Fraction

from .contracts import EvaluatedPlace, Group, Rating


def fit_score(lo, hi, budget, confidence):
    if budget >= hi:
        raw = 100
    elif budget >= lo:
        raw = 60 + 40 * (budget - lo) / (hi - lo)
    else:
        raw = 60 * budget / lo
    return max(0, raw - 10 * (1 - confidence))


def rate(role, price, reference, in_scope):
    amount = reference.reference_budget if reference else None
    if not in_scope:
        return Rating(role=role, budget_status="OUT_OF_SCOPE")
    if price.price_min is None or price.price_max is None or price.price_unit is None:
        return Rating(role=role, reference_budget=amount, budget_status="UNKNOWN_PRICE")
    if amount is None or price.price_unit != reference.price_unit:
        return Rating(role=role, budget_status="NO_REFERENCE")
    status = ("WITHIN_REFERENCE" if amount >= price.price_max else
              "PARTIAL" if amount >= price.price_min else "ABOVE_REFERENCE")
    return Rating(role=role, reference_budget=amount, budget_status=status,
                  budget_score=fit_score(price.price_min, price.price_max, amount, price.confidence))


def evaluate_places(candidates, profiles, prices, references, context, must, meal_roles):
    by_role = {(ref.group, ref.role): ref for ref in references}
    ranks = defaultdict(list)
    evaluated = []
    for candidate in candidates:
        key = candidate.place_id
        group, role, _ = profiles[key]
        price = prices[key]
        roles = (meal_roles[key] or ["meal"]) if role == "meal" else [role]
        in_scope = group in context.groups and group != Group.TRANSPORT
        required = key in must
        score = candidate.recommendation.score.place_score if candidate.recommendation else None
        ratings = [rate(r, price, by_role.get((group, r)), in_scope) for r in roles]
        item = EvaluatedPlace(**price.model_dump(), place_id=key, candidate=candidate, group=group,
                              place_score=score, must_visit=required, ratings=ratings,
                              budget_status=ratings[0].budget_status)
        evaluated.append(item)
        for rating in item.ratings:
            if rating.budget_score is not None:
                ranks[group, rating.role].append((item, rating))
    for pairs in ranks.values():
        pairs.sort(key=lambda pair: (-pair[1].budget_score,
                                     -(pair[0].place_score if pair[0].place_score is not None else float("-inf")),
                                     pair[0].place_id))
        for rank, (_, rating) in enumerate(pairs, 1):
            rating.budget_rank = rank
    for item in evaluated:
        best = min(item.ratings, key=lambda r: (r.budget_score is None, -(r.budget_score or 0),
                                                r.budget_rank or 0, r.role))
        item.reference_budget = best.reference_budget
        item.budget_score = best.budget_score
        item.budget_rank = best.budget_rank
        item.budget_status = best.budget_status
        if not item.must_visit or item.group == Group.TRANSPORT:
            continue
        if item.price_min is None:
            item.warnings.append("must_visit_price_unknown")
        if any(r.budget_status == "ABOVE_REFERENCE" for r in item.ratings):
            item.warnings.append("must_visit_above_reference")
    return sorted(evaluated, key=lambda p: (p.group, p.budget_rank is None, p.budget_rank or 0, p.place_id))


def must_visit_total(evaluated, context, warnings):
    charges = {}
    for item in evaluated:
        if (not item.must_visit or item.group not in context.groups or item.group == Group.TRANSPORT
                or item.price_min is None):
            continue
        key = ("pass", item.shared_cost_key) if item.shared_cost_key else ("place", item.place_id)
        if item.booking_total_vnd is not None and context.party_size:
            minimum = Fraction(item.booking_total_vnd, context.party_size)
        else:
            minimum = Fraction(str(item.price_min))
        if item.group == Group.ACCOMMODATION:
            minimum *= context.nights
        charges[key] = max(charges.get(key, 0), minimum)
        if context.per_person is not None and minimum > context.per_person:
            item.warnings.append("must_visit_above_total_budget")
    total = sum(charges.values(), Fraction())
    if context.per_person is not None and total > context.per_person:
        warnings.append("must_visit_minimum_above_total_budget")
    return int(total) if total.denominator == 1 else float(total)
