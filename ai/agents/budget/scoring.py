"""Budget fit and deterministic ranking by spend role."""
from collections import defaultdict
from fractions import Fraction

from .contracts import EvaluatedPlace, Group, PriceStatus, Rating, RequiredCostAssessment


def fit_score(lo, hi, budget, confidence):
    if budget >= hi:
        raw = 100
    elif budget >= lo:
        raw = 60 + 40 * (budget - lo) / (hi - lo)
    else:
        raw = 60 * budget / lo
    return max(0, raw - 10 * (1 - confidence))


def rate(role, price, reference, in_scope, spending_profile="utilization"):
    amount = reference.reference_budget if reference else None
    if not in_scope:
        return Rating(role=role, budget_status="OUT_OF_SCOPE")
    if price.price_min is None or price.price_max is None or price.price_unit is None:
        return Rating(role=role, reference_budget=amount, budget_status="UNKNOWN_PRICE")
    if amount is None or (price.comparison_unit or price.price_unit) != reference.price_unit:
        return Rating(role=role, budget_status="NO_REFERENCE")
    status = ("WITHIN_REFERENCE" if amount >= price.price_max else
              "PARTIAL" if amount >= price.price_min else "ABOVE_REFERENCE")
    score = fit_score(price.price_min, price.price_max, amount, price.confidence)
    if spending_profile == "economical" and amount > 0:
        midpoint = (price.price_min + price.price_max) / 2
        score = max(0, score - 20 * min(1, midpoint / amount))
    return Rating(role=role, reference_budget=amount, budget_status=status, budget_score=score)


def complete_visit_references(references, profiles):
    """Use the same group's per-visit envelope for alternative visit roles.

    This is deterministic budget arithmetic. It never changes preference output
    or adds demand counts to the agent's proposed activities.
    """
    from .contracts import BudgetRole, Unit
    result = list(references)
    existing = {(r.group, r.role) for r in references}
    for group, role, unit in sorted(set(profiles.values())):
        if group != Group.SIGHTSEEING or unit != Unit.VISIT or (group, role) in existing:
            continue
        peers = [r for r in references if r.group == group and r.price_unit == unit
                 and r.reference_budget is not None and r.count > 0]
        if peers:
            amount = sum(r.reference_budget*r.count for r in peers)//sum(r.count for r in peers)
            result.append(BudgetRole(group=group, role=role, count=0, weight=0,
                                     price_unit=unit, reference_budget=amount))
            existing.add((group, role))
    return result


def evaluate_places(candidates, profiles, prices, references, context, must, meal_roles, spending_profile="utilization"):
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
        ratings = [rate(r, price, by_role.get((group, r)), in_scope, spending_profile) for r in roles]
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


def required_costs(evaluated, context, warnings, max_overrun_percent, unresolved=()):
    by_group = context.amount_basis == "GROUP" and context.party_size is not None
    cap = context.total_group if by_group else context.per_person
    factor = context.party_size if by_group else 1
    allowed = cap * (1 + Fraction(str(max_overrun_percent)) / 100) if cap is not None else None
    charges = {}
    unpriced = []
    for item in evaluated:
        if not item.must_visit or item.group not in context.groups:
            continue
        nights = context.nights if item.group == Group.ACCOMMODATION else 1
        if not nights:
            continue
        if item.group == Group.TRANSPORT or item.price_min is None or item.price_max is None:
            unpriced.append(item.place_id)
            continue
        key = ("pass", item.shared_cost_key) if item.shared_cost_key else ("place", item.place_id)
        if item.booking_total_vnd is not None and context.party_size:
            maximum = item.booking_max_total_vnd
            bounds = (Fraction(item.booking_total_vnd, context.party_size),
                      Fraction(maximum if maximum is not None else item.booking_total_vnd, context.party_size))
        else:
            bounds = (Fraction(str(item.price_min)), Fraction(str(item.price_max)))
        minimum, maximum = (amount * nights * factor for amount in bounds)
        confirmed = minimum if item.price_status in {
            PriceStatus.VERIFIED, PriceStatus.VERIFIED_PRICE, PriceStatus.VERIFIED_FREE, PriceStatus.DOCUMENTED_PRICE,
        } else 0
        previous_min, previous_max, previous_confirmed = charges.get(key, (0, 0, 0))
        charges[key] = max(previous_min, minimum), max(previous_max, maximum), max(previous_confirmed, confirmed)
        if cap is not None and minimum > cap:
            item.warnings.append("must_visit_above_total_budget")
    minimum = sum((lo for lo, _, _ in charges.values()), Fraction())
    maximum = sum((hi for _, hi, _ in charges.values()), Fraction())
    confirmed = sum((lo for _, _, lo in charges.values()), Fraction())
    if cap is not None and minimum > cap:
        warnings.append("must_visit_minimum_above_total_budget")
    status = ("ABOVE_ALLOWED_BUDGET" if allowed is not None and confirmed > allowed else
              "OVERRUN_RISK" if allowed is not None and maximum > allowed else
              "INCOMPLETE" if allowed is None or unpriced or unresolved else "NO_KNOWN_OVERRUN")
    return RequiredCostAssessment(basis="GROUP" if by_group else "PERSON", budget_vnd=cap, allowed_vnd=allowed,
                                  known_min_vnd=minimum, known_max_vnd=maximum, confirmed_min_vnd=confirmed,
                                  unpriced_place_ids=sorted(unpriced), status=status)


def per_person_minimum(assessment, party_size):
    amount = assessment.known_min_vnd
    if assessment.basis == "GROUP" and party_size:
        amount /= party_size
    return int(amount) if amount.denominator == 1 else float(amount)
