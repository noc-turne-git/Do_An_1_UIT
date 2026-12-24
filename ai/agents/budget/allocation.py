"""Group and per-use allocation in whole VND per person."""
from decimal import Decimal, localcontext

from .contracts import BUDGET_GROUPS, BudgetRole, Group, Priority, SpendingStrategy, SpendingWeight, Unit
from .prices import FOOD_ROLES

PRIORITY_FACTORS = {
    Priority.VERY_HIGH: Decimal("1.50"), Priority.HIGH: Decimal("1.25"), Priority.NORMAL: Decimal("1.00"),
    Priority.LOW: Decimal(".75"), Priority.VERY_LOW: Decimal(".50"),
}


def roles_by_group(counts):
    groups = {Group.FOOD: [role for role in FOOD_ROLES if counts[role]],
              Group.ACCOMMODATION: ["night"] if counts["night"] else [],
              Group.SIGHTSEEING: sorted(role for role, n in counts.items() if n and role not in (*FOOD_ROLES, "night"))}
    return groups


def allocate_groups(context, preference, roles, config, demand_costs=None):
    budgets = dict.fromkeys(BUDGET_GROUPS, 0)
    priorities = {entry.group: entry.level for entry in preference.priorities}
    weights = {
        group: Decimal(str(config.base_weights[group])) * PRIORITY_FACTORS[priorities[group]]
        for group in context.groups if roles[group]
    }
    if demand_costs and all(group in demand_costs for group in weights) and any(
            demand_costs[group] and weight for group, weight in weights.items()):
        # Use comparable catalog prices times the trip's demand when every active
        # category has evidence. Keep the configured priors for sparse catalogs.
        weights = {group: weight * demand_costs[group] for group, weight in weights.items()}
    total = sum(weights.values())
    if context.per_person is None:
        return budgets, None
    if total <= 0:
        return budgets, context.per_person
    with localcontext() as decimal_context:
        decimal_context.prec = max(50, len(str(context.per_person)) + 40)
        shares = {group: Decimal(context.per_person) * weight / total for group, weight in weights.items()}
        for group, share in shares.items():
            budgets[group] = int(share)
        remainder = context.per_person - sum(budgets.values())
        ranks = sorted((group for group in shares if weights[group]),
                       key=lambda group: (-(shares[group] - budgets[group]), group.value))
        for group in ranks[:remainder]:
            budgets[group] += 1
    return budgets, context.per_person - sum(budgets.values())


def strategy_roles(groups, roles):
    return [role for group in groups if group != Group.ACCOMMODATION for role in roles[group]]


def valid_strategy(strategy, expected, config):
    return (len(strategy.weights) == len(expected) and {row.role for row in strategy.weights} == set(expected)
            and all(config.min_strategy_weight <= row.weight <= config.max_strategy_weight
                    and row.reasoning.strip() for row in strategy.weights))


def fallback_strategy(roles):
    return SpendingStrategy(weights=[SpendingWeight(role=role, weight=1, reasoning="Equal cost-weight fallback")
                                     for role in roles])


def reference_budgets(context, budgets, roles, counts, strategy):
    weights = {row.role: Decimal(str(row.weight)) for row in strategy.weights}
    output = []
    for group in context.groups:
        denominator = sum(counts[role] * weights.get(role, Decimal(1)) for role in roles[group])
        for role in roles[group]:
            weight = weights.get(role, Decimal(1))
            amount = None
            if context.per_person is not None and denominator > 0:
                with localcontext() as decimal_context:
                    decimal_context.prec = max(50, len(str(budgets[group])) + 40)
                    amount = int(Decimal(budgets[group]) * weight / denominator)
            unit = Unit.NIGHT if role == "night" else Unit.MEAL if role in FOOD_ROLES and role != "cafe" else Unit.VISIT
            output.append(BudgetRole(group=group, role=role, count=counts[role], weight=float(weight),
                                     price_unit=unit, reference_budget=amount))
    return output
