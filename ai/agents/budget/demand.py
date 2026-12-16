"""Interpret budget scope and constrain daily demand to the existing time plan."""
from collections import Counter
from dataclasses import dataclass
from zoneinfo import ZoneInfo

from ai.planning.place_references import place_key
from shared.contracts import clock_minutes

from .contracts import ActivityDemand, DayProposal, Group, GroupPriority, PreferenceAnalysis, Priority
from .prices import FOOD_ROLES, MEALS

GROUP_ALIASES = {
    Group.FOOD: {"food", "dining", "meal", "meals", "coffee", "cafe", "an uong", "an", "ca phe"},
    Group.ACCOMMODATION: {"accommodation", "lodging", "hotel", "hotels", "stay", "luu tru", "khach san", "tien phong"},
    Group.SIGHTSEEING: {"sightseeing", "tickets", "ticket", "admission", "activities", "entertainment",
                        "attractions", "tham quan", "ve tham quan", "vui choi"},
    Group.TRANSPORT: {"transport", "transportation", "travel", "di chuyen", "di lai", "van chuyen",
                      "chi phi di lai", "xe"},
}
PERSON_SCOPE = {"per person", "per traveler", "per traveller", "per capita", "moi nguoi", "theo dau nguoi",
                "tren dau nguoi", "mot nguoi", "tren nguoi"}
DEFAULT_MEALS = {"breakfast": (360, 570, 25), "lunch": (660, 825, 40), "dinner": (1020, 1260, 40)}


def canonical(value):
    return place_key(value).replace("-", " ").replace("_", " ").replace("/", " ")


def budget_group(value):
    label = canonical(value)
    return next((group for group, aliases in GROUP_ALIASES.items() if label in aliases), None)


@dataclass
class Context:
    groups: list[Group]
    amount_basis: str
    party_size: int | None
    per_person: int | None
    nights: int
    locked_priorities: dict[Group, Priority]
    warnings: list[str]


def normalize_input(data):
    budget = data.request.budget
    travelers = data.request.travelers
    included = set(Group) if not budget.includes else {budget_group(x) for x in budget.includes}
    excluded = {budget_group(x) for x in budget.excludes}
    groups = [group for group in Group if group in included and group not in excluded]
    warnings = [f"unsupported_budget_category:{x}" for x in dict.fromkeys(budget.includes + budget.excludes)
                if budget_group(x) is None]
    if (included & excluded) - {None}:
        warnings.append("budget_exclusions_take_precedence")
    scope = canonical(budget.scope or "")
    basis = "PERSON" if scope in {"person", "individual"} or any(
        f" {phrase} " in f" {scope} " for phrase in PERSON_SCOPE
    ) else "GROUP"
    size = (travelers.adults or 0) + (travelers.children or 0)
    if not size or travelers.adults is None or travelers.children is None:
        size = None
        warnings.append("party_size_unknown_or_invalid")
    total = budget.amount
    if budget.currency.upper() != "VND":
        warnings.append("unsupported_budget_currency")
        total = None
    elif total is None:
        warnings.append("budget_amount_unknown")
    elif basis == "GROUP":
        total = total // size if size else None
    nights = data.accommodation_nights
    if nights is None:
        nights = len(data.time_constraints.days) - 1
    locked = {}
    for key, value in (budget.preferences or {}).items():
        group = budget_group(key)
        level = canonical(value).replace(" ", "_").upper()
        if group and level in Priority.__members__:
            locked[group] = Priority(level)
    return Context(groups, basis, size, total, nights, locked, warnings)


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

    def payload(self):
        return vars(self)


def day_limits(data):
    days = data.time_constraints.days
    trip = data.request.trip
    timezone = trip.timezone or (days and data.places and data.places[0].opening_hours.timezone) or "UTC"
    zone = ZoneInfo(timezone)
    boundaries = [bound.datetime.astimezone(zone) if bound.datetime else None
                  for bound in (trip.arrival, trip.departure)]
    result = []
    for day in days:
        window = day.activity_window
        start, end = clock_minutes(window.start.value), clock_minutes(window.end.value)
        arrival, departure = boundaries
        if arrival:
            if day.date < arrival.date():
                start = 1440
            elif day.date == arrival.date():
                start = max(start, arrival.hour * 60 + arrival.minute + bool(arrival.second or arrival.microsecond))
        if departure:
            if day.date > departure.date():
                end = 0
            elif day.date == departure.date():
                end = min(end, departure.hour * 60 + departure.minute)
        meal_options = {}
        required = set()
        for meal in day.meal_windows:
            role = canonical(meal.type)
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
        for role, interval in DEFAULT_MEALS.items():
            meal_options.setdefault(role, interval)
        meal_options = {role: (max(start, lo), min(end, hi), duration)
                        for role, (lo, hi, duration) in meal_options.items()
                        if role in required or min(end, hi) - max(start, lo) >= duration}
        caps = day.target_activity_count
        result.append(DayLimit(day.day, start, end, day.rest_minutes.value, caps.min.value if caps.min.is_hard else 0,
                               caps.target.value, caps.max.value, meal_options, tuple(sorted(required))))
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


def preference_issue(preference, context, limits, durations, config, *, locked_nights=None):
    priorities = {row.group: row.level for row in preference.priorities}
    days = {row.day: row for row in preference.days}
    if (len(preference.priorities) != len(Group) or set(priorities) != set(Group)
            or any(priorities[group] != level for group, level in context.locked_priorities.items())):
        return "priority_coverage"
    if len(days) != len(preference.days) or set(days) != {limit.day for limit in limits}:
        return "day_coverage"
    if (preference.lodging_nights > context.nights
            or (locked_nights is not None and preference.lodging_nights != locked_nights)):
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
        if not limit.minimum <= total <= limit.maximum:
            return f"day_{limit.day}_activity_count"
        minutes = (proposal.snack * config.snack_minutes + proposal.cafe * config.cafe_minutes
                   + sum(durations[key] * n for key, n in activities.items()))
        if minutes > max(0, time_left(limit, meals)) or (meals and time_left(limit, meals) < 0):
            return f"day_{limit.day}_available_minutes"
    return None


def fallback_preference(context, limits, durations, needs):
    days = []
    ordered = sorted(durations, key=lambda role: (durations[role], role))
    for limit in limits:
        meals = []
        for role in sorted(limit.meal_windows, key=lambda role: (role not in limit.required, MEALS.index(role))):
            if time_left(limit, [*meals, role]) >= 0:
                meals.append(role)
        remaining = max(0, time_left(limit, meals))
        activities = Counter()
        for _ in range(min(limit.target, limit.maximum, remaining // min(durations.values(), default=1441))):
            feasible = [role for role in ordered if durations[role] <= remaining]
            if not feasible:
                break
            role = min(feasible, key=lambda item: (activities[item], durations[item], item))
            activities[role] += 1
            remaining -= durations[role]
        days.append(DayProposal(day=limit.day, meals=meals, snack=0, cafe=0,
                                activities=[ActivityDemand(role=key, count=n) for key, n in activities.items()]))
    return PreferenceAnalysis(priorities=[GroupPriority(group=group, level=context.locked_priorities.get(group, Priority.NORMAL))
                                          for group in Group], days=days, lodging_nights=context.nights,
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
