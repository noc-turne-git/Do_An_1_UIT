from types import SimpleNamespace

from ai.agents.budget.allocation import allocate_groups, fallback_strategy, reference_budgets, roles_by_group
from ai.agents.budget.config import BudgetConfig
from ai.agents.budget.contracts import BUDGET_GROUPS, Group
from ai.agents.budget.demand import Context, DayLimit, fallback_preference, normalize_input, preference_issue
from ai.workflows.request_updates import empty_request


def test_group_allocation_and_reference_rounding():
    groups = list(BUDGET_GROUPS)
    counts = {"breakfast": 1, "lunch": 2, "dinner": 0, "cafe": 1, "snack": 0, "night": 2, "museum": 2}
    context = Context(groups, "GROUP", 4, 1_000_003, 2, {}, [])
    roles = roles_by_group(counts)
    preference = fallback_preference(context, [], {}, [])
    budgets, remainder = allocate_groups(context, preference, roles, BudgetConfig())
    assert sum(budgets.values()) + remainder == context.per_person
    assert remainder == 0
    assert set(budgets) == set(BUDGET_GROUPS)
    assert budgets[Group.FOOD] == 333334
    refs = reference_budgets(context, budgets, roles, counts, fallback_strategy(["breakfast", "lunch", "cafe", "museum"]))
    assert len([ref for ref in refs if ref.role == "cafe" and ref.group == Group.FOOD]) == 1
    for group in groups:
        assert sum(ref.count * ref.reference_budget for ref in refs if ref.group == group) <= budgets[group]
    preference.priorities[0].level = "VERY_HIGH"
    assert allocate_groups(context, preference, roles, BudgetConfig())[0][Group.FOOD] > budgets[Group.FOOD]
    context.groups = [Group.SIGHTSEEING]
    assert allocate_groups(context, preference, roles, BudgetConfig())[0][Group.SIGHTSEEING] == context.per_person
    assert allocate_groups(context, preference, roles, BudgetConfig(base_weights=dict.fromkeys(groups, 0)))[1] == context.per_person
    context.per_person = 0
    assert allocate_groups(context, preference, roles, BudgetConfig())[0][Group.SIGHTSEEING] == 0


def test_budget_scope_person_group_and_missing_party():
    req = empty_request()
    req.travelers.adults, req.travelers.children = 2, 1
    req.budget.amount = 100001
    req.budget.scope = "whole_trip"
    req.budget.includes = ["food", "transport", "tickets"]
    req.budget.excludes = ["transport"]
    data = SimpleNamespace(request=req, time_constraints=SimpleNamespace(days=[None]), accommodation_nights=None)
    context = normalize_input(data)
    assert (context.amount_basis, context.per_person, context.groups, context.nights) == (
        "GROUP", 33333, [Group.FOOD, Group.SIGHTSEEING], 0)
    req.budget.scope = "per_person"
    req.travelers.adults, req.travelers.children = 0, 0
    assert normalize_input(data).per_person == 100001
    req.budget.scope = "mỗi người cho toàn chuyến đi"
    req.budget.includes = ["đi lại"]
    assert normalize_input(data).amount_basis == "PERSON"
    req.budget.excludes = []
    assert normalize_input(data).groups == []
    assert "transport_budget_out_of_scope" in normalize_input(data).warnings
    req.budget.scope = "whole_trip"
    assert normalize_input(data).per_person is None


def test_preference_rejects_duplicate_meal_and_activity_or_time_overrun():
    config = BudgetConfig()
    context = Context(list(Group), "GROUP", 2, 100, 0, {}, [])
    limits = [DayLimit(1, 730, 830, 0, 0, 1, 2, {"lunch": (680, 800, 40)}, ("lunch",))]
    durations = {"museum": 50}
    default = fallback_preference(context, limits, durations, [])
    assert preference_issue(default, context, limits, durations, config) is None
    default.days[0].meals.append("lunch")
    assert preference_issue(default, context, limits, durations, config) == "day_1_meal_roles"
    default.days[0].meals.pop()
    default.days[0].activities *= 2
    assert preference_issue(default, context, limits, durations, config) == "day_1_activity_roles"
    default.days[0].activities = []
    default.days[0].cafe = 5
    assert preference_issue(default, context, limits, durations, config) == "day_1_activity_count"


def test_short_budget_day_can_fill_hard_activity_count_with_only_a_meal():
    config = BudgetConfig()
    context = Context(list(Group), "GROUP", 2, 100, 0, {}, [])
    limits = [DayLimit(1, 710, 760, 0, 1, 1, 1, {"lunch": (710, 760, 40)}, ("lunch",),
                       counted_meals=("lunch",), hard_maximum=1)]
    durations = {"museum": 30}
    proposal = fallback_preference(context, limits, durations, [])
    day, = proposal.days
    assert day.meals == ["lunch"] and day.activities == []
    assert preference_issue(proposal, context, limits, durations, config) is None
    day.cafe = 1
    assert preference_issue(proposal, context, limits, durations, config) == "day_1_activity_count"
