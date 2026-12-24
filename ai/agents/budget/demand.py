"""Interpret budget scope and constrain daily demand to the existing time plan."""
from collections import Counter
from dataclasses import dataclass
from ai.planning.time_boundaries import effective_minutes, local_boundaries
from ai.planning.meal_requirements import MEAL_POLICY
from ai.planning.scheduling_policy import day_bounds

from shared.budget_scope import budget_category, budget_label, canonical_budget_scope, category_selected, requests_transport_cost
from shared.contracts import clock_minutes

from .contracts import BUDGET_GROUPS, ActivityDemand, DayProposal, Group, GroupPriority, PreferenceAnalysis, Priority, confirmed_lodging_nights
from .prices import FOOD_ROLES, MEALS

GROUP_BY_CATEGORY = {
    "food": Group.FOOD,
    "accommodation": Group.ACCOMMODATION,
    "attraction_tickets": Group.SIGHTSEEING,
    "local_transport": Group.TRANSPORT,
}
DEFAULT_MEALS = {role: (clock_minutes(meal.start), clock_minutes(meal.end), meal.duration_minutes)
                 for role, meal in MEAL_POLICY.items()}


def budget_group(value):
    return GROUP_BY_CATEGORY.get(budget_category(value))


@dataclass
class Context:
    groups: list[Group]
    amount_basis: str | None
    party_size: int | None
    per_person: int | None
    nights: int
    locked_priorities: dict[Group, Priority]
    warnings: list[str]
    amount_period: str | None = None
    total_group: int | None = None


def normalize_input(data):
    budget = data.request.budget
    travelers = data.request.travelers
    included = set(Group) if not budget.includes else {budget_group(x) for x in budget.includes}
    excluded = {budget_group(x) for x in budget.excludes}
    groups = [group for category, group in GROUP_BY_CATEGORY.items()
              if group in BUDGET_GROUPS and category_selected(budget, category)]
    warnings = [f"unsupported_budget_category:{x}" for x in dict.fromkeys(budget.includes + budget.excludes)
                if budget_group(x) is None and x != "all"]
    if requests_transport_cost(budget):
        warnings.append("transport_budget_out_of_scope")
    if (included & excluded) - {None}:
        warnings.append("budget_exclusions_take_precedence")
    scope = canonical_budget_scope(budget.scope)
    basis = ("PERSON" if scope.startswith("per_person") else "GROUP") if scope else None
    period = ("DAY" if scope.endswith("per_day") else "TRIP") if scope else None
    size = (travelers.adults or 0) + (travelers.children or 0)
    if not size or travelers.adults is None or travelers.children is None:
        size = None
        warnings.append("party_size_unknown_or_invalid")
    total = budget.amount
    if budget.currency.upper() != "VND":
        warnings.append("unsupported_budget_currency")
        total = None
    if budget.amount is None:
        warnings.append("budget_amount_unknown")
    if scope is None:
        warnings.append("budget_scope_unknown" if budget.scope is None else f"unsupported_budget_scope:{budget.scope}")
        total = None
    if any(budget_group(x) is None and x != "all" for x in budget.excludes):
        total = None
    if total is not None and period == "DAY":
        total *= len(data.time_constraints.days)
    per_person = total
    total_group = total
    if total is not None:
        if basis == "GROUP":
            per_person = total // size if size else None
        else:
            total_group = total * size if size else None
    nights = confirmed_lodging_nights(
        data.request.trip, data.accommodation_nights, trip_days=len(data.time_constraints.days))
    locked = {}
    for key, value in (budget.preferences or {}).items():
        group = budget_group(key)
        level = budget_label(value).replace(" ", "_").upper()
        if group in BUDGET_GROUPS and level in Priority.__members__:
            locked[group] = Priority(level)
    return Context(groups, basis, size, per_person, nights, locked, warnings, period, total_group)


@dataclass
class DayLimit:
    day: int
    start: int
    end: int
    rest: int
    minimum: int
    target: int
    maximum: int
    meal_windows: dict[str, tuple[int, int, int]]
    required: tuple[str, ...]
    counted_meals: tuple[str, ...] | None = None
    hard_maximum: int | None = None

    def activity_count(self, visits, meals):
        roles = self.counted_meals if self.counted_meals is not None else self.meal_windows
        return visits + sum(role in roles for role in meals)

    def payload(self):
        return vars(self)


def day_limits(data):
    days = data.time_constraints.days
    trip = data.request.trip
    timezone = trip.timezone or (days and data.places and data.places[0].opening_hours.timezone) or "UTC"
    boundaries = local_boundaries(trip, timezone)
    result = []
    for day in days:
        start, end = effective_minutes(day, *boundaries, total_days=len(days))
        meal_options = {}
        required = set()
        for meal in day.meal_windows:
            role = budget_label(meal.type)
            if role in MEALS:
                interval = (clock_minutes(meal.start), clock_minutes(meal.end), meal.duration_minutes)
                # TimeConstraints can contain multiple alternatives for a meal. Keep the
                # required option first, then the longest feasible window.
                previous = meal_options.get(role)
                usable = min(end, interval[1]) - max(start, interval[0]) - interval[2]
                previous_usable = min(end, previous[1]) - max(start, previous[0]) - previous[2] if previous else -1441
                if previous is None or (meal.required, usable) > (role in required, previous_usable):
                    meal_options[role] = interval
                if meal.required:
                    required.add(role)
        if not (data.time_constraints.authoritative_meal_windows or data.time_constraints.meal_requirements
                or data.request.omitted_meals):
            for role, interval in DEFAULT_MEALS.items():
                meal_options.setdefault(role, interval)
        meal_options = {role: (max(start, lo), min(end, hi), duration)
                        for role, (lo, hi, duration) in meal_options.items()
                        if role in required or min(end, hi) - max(start, lo) >= duration}
        caps = day.target_activity_count
        exact = caps.target.value if caps.target.is_hard else None
        minimum = exact if exact is not None else caps.min.value if caps.min.is_hard else 0
        maximum = exact if exact is not None else caps.max.value if caps.max.is_hard else None
        result.append(DayLimit(day.day, start, end, day.rest_minutes.value, minimum,
                               caps.target.value, caps.max.value, meal_options, tuple(sorted(required)),
                               tuple(meal.type for meal in day.meal_windows), maximum))
    return result


def time_left(limit, meals):
    remaining = limit.end - limit.start - limit.rest
    end = limit.start
    for role in MEALS:
        if role not in meals:
            continue
        start, latest, duration = limit.meal_windows[role]
        end = max(end, start) + duration
        if end > min(latest, limit.end):
            return -1
        remaining -= duration
    return remaining


def preference_issue(preference, context, limits, durations, config):
    priorities = {row.group: row.level for row in preference.priorities}
    days = {row.day: row for row in preference.days}
    if (len(preference.priorities) != len(BUDGET_GROUPS) or priorities.keys() != set(BUDGET_GROUPS)
            or any(priorities[group] != level for group, level in context.locked_priorities.items())):
        return "priority_coverage"
    if len(days) != len(preference.days) or set(days) != {limit.day for limit in limits}:
        return "day_coverage"
    if preference.lodging_nights != context.nights:
        return "lodging_nights"
    for limit in limits:
        proposal = days[limit.day]
        meals = set(proposal.meals)
        activities = {row.role: row.count for row in proposal.activities}
        total = proposal.snack + proposal.cafe + sum(activities.values())
        if len(meals) != len(proposal.meals) or not set(limit.required) <= meals <= limit.meal_windows.keys():
            return f"day_{limit.day}_meal_roles"
        if len(activities) != len(proposal.activities) or not activities.keys() <= durations.keys():
            return f"day_{limit.day}_activity_roles"
        count = limit.activity_count(total, meals)
        maximum = limit.hard_maximum if limit.counted_meals is not None else limit.maximum
        if count < limit.minimum or (maximum is not None and count > maximum):
            return f"day_{limit.day}_activity_count"
        minutes = (proposal.snack * config.snack_minutes + proposal.cafe * config.cafe_minutes
                   + sum(durations[key] * n for key, n in activities.items()))
        if minutes > max(0, time_left(limit, meals)) or (meals and time_left(limit, meals) < 0):
            return f"day_{limit.day}_available_minutes"
    return None


def hard_time_conflict(days, limits):
    for day, limit in zip(days, limits, strict=True):
        required = [meal for meal in day.meal_windows if meal.required]
        if not required:
            continue
        start, end = day_bounds(day)
        if limit.hard_maximum is not None and len(required) > limit.hard_maximum:
            return True
        rest = day.rest_minutes.value if day.rest_minutes.is_hard else 0
        if rest + sum(meal.duration_minutes for meal in required) > end - start or any(
                min(end, clock_minutes(meal.end)) - max(start, clock_minutes(meal.start)) < meal.duration_minutes
                for meal in required):
            return True
    return False


def fallback_preference(context, limits, durations, needs, *, meal_requirements=()):
    days = []
    ordered = sorted(durations, key=lambda role: (durations[role], role))
    chosen = {limit.day: list(limit.required) for limit in limits}
    for requirement in meal_requirements:
        if not requirement.is_hard:
            continue
        covered = sum(requirement.role in {"any", role}
                      for limit in limits if requirement.applies_on(limit.day) for role in chosen[limit.day])
        for limit in limits:
            if not requirement.applies_on(limit.day):
                continue
            for role in MEALS:
                if covered >= requirement.minimum_count:
                    break
                meals = chosen[limit.day]
                if (requirement.role in {"any", role} and role in limit.meal_windows
                        and role not in meals and time_left(limit, [*meals, role]) >= 0):
                    meals.append(role)
                    covered += 1
    for limit in limits:
        meals = chosen[limit.day] if meal_requirements else []
        maximum = limit.hard_maximum if limit.counted_meals is not None else limit.maximum
        for role in sorted(limit.meal_windows, key=lambda role: (role not in limit.required, MEALS.index(role))):
            if (role not in meals and time_left(limit, [*meals, role]) >= 0
                    and (role in limit.required or maximum is None
                         or limit.activity_count(0, [*meals, role]) <= maximum)):
                meals.append(role)
        remaining = max(0, time_left(limit, meals))
        activities = Counter()
        meal_count = limit.activity_count(0, meals)
        target = max(limit.target, limit.minimum - meal_count)
        if maximum is not None:
            target = min(target, maximum - meal_count)
        for _ in range(min(target, remaining // min(durations.values(), default=1441))):
            feasible = [role for role in ordered if durations[role] <= remaining]
            if not feasible:
                break
            role = min(feasible, key=lambda item: (activities[item], durations[item], item))
            activities[role] += 1
            remaining -= durations[role]
        days.append(DayProposal(day=limit.day, meals=meals, snack=0, cafe=0,
                                activities=[ActivityDemand(role=key, count=n) for key, n in activities.items()]))
    return PreferenceAnalysis(priorities=[GroupPriority(group=group, level=context.locked_priorities.get(group, Priority.NORMAL))
                                          for group in BUDGET_GROUPS], days=days, lodging_nights=context.nights,
                              special_needs=needs)


def demand_counts(preference, nights):
    counts = {role: 0 for role in FOOD_ROLES}
    counts["night"] = nights
    for day in preference.days:
        for meal in day.meals:
            counts[meal] += 1
        counts["snack"] += day.snack
        counts["cafe"] += day.cafe
        for activity in day.activities:
            counts[activity.role] = counts.get(activity.role, 0) + activity.count
    return counts


def include_required_visit(preference, roles, context, limits, durations, config):
    """Reserve one use in the estimate when a hard cap otherwise has no rated visit."""
    if not roles or any(row.role in roles for day in preference.days for row in day.activities):
        return preference
    for day in reversed(preference.days):
        replaceable = sorted(day.activities, key=lambda row: (-durations[row.role], row.role))
        for role in sorted(roles, key=lambda role: (durations[role], role)):
            new_use = ActivityDemand(role=role, count=1)
            options = [[*day.activities, new_use]]
            for old in replaceable:
                options.append([row for row in day.activities if row.role != old.role]
                               + ([old.model_copy(update={"count": old.count - 1})] if old.count > 1 else [])
                               + [new_use])
            for activities in options:
                changed = day.model_copy(update={"activities": activities})
                result = preference.model_copy(update={"days": [
                    changed if entry.day == day.day else entry for entry in preference.days
                ]})
                if preference_issue(result, context, limits, durations, config) is None:
                    return result
    return preference
