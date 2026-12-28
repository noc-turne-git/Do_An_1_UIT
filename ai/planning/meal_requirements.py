"""Meal opportunities and matching policy shared by the planning stages."""
from ai.agents.recommendation.availability import longest_overlap
from ai.planning.place_references import place_key
from shared.contracts import MealRequirement, MealWindow, RequirementProvenance
from shared.taxonomy import Taxonomy
from shared.errors import ApplicationError


MEAL_POLICY = {
    "breakfast": MealWindow(type="breakfast", start="07:00", end="10:00", preferred_start="08:00", preferred_end="09:00", duration_minutes=25, required=False),
    "lunch": MealWindow(type="lunch", start="11:30", end="14:00", preferred_start="12:00", preferred_end="13:00", duration_minutes=40, required=False),
    "dinner": MealWindow(type="dinner", start="18:00", end="21:00", preferred_start="18:30", preferred_end="20:00", duration_minutes=40, required=False),
}


def clipped_meal(meal, start, end):
    changes = {'start': start, 'end': end}
    if meal.preferred_start is not None:
        left, right = max(start, meal.preferred_start), min(end, meal.preferred_end)
        changes.update(preferred_start=left if left <= right else None,
                       preferred_end=right if left <= right else None)
    return meal.model_copy(update=changes)


def planner_meal_requirements(request):
    requirements = list(request.meal_requirements)
    for interest in request.preferences.taxonomy_interests:
        if interest.is_hard and set(interest.taxonomy_ids) == {Taxonomy.restaurant} and not any(
                item.is_hard and item.taxonomy == Taxonomy.restaurant and item.minimum_count >= 1
                for item in requirements):
            requirements.append(MealRequirement(
                role="any", taxonomy=Taxonomy.restaurant, is_hard=True,
                provenance=RequirementProvenance(source="user", evidence=interest.text),
            ))
    return requirements


def meal_windows_for_day(defaults, requirements, day, total_days):
    windows = {meal.type: meal for meal in defaults}
    hard_times = {}
    for requirement in requirements:
        if not requirement.applies_on(day):
            continue
        roles = MEAL_POLICY if requirement.role == "any" else (requirement.role,)
        for role in roles:
            meal = windows.get(role, MEAL_POLICY[role])
            if requirement.earliest_start is not None:
                a, z = requirement.earliest_start, requirement.latest_end or "23:59"
                if requirement.is_hard:
                    if role in hard_times:
                        a, z = max(a, hard_times[role][0]), min(z, hard_times[role][1])
                    if a >= z:
                        raise ApplicationError('meal_window_conflict', 'Mandatory meal time windows conflict')
                    hard_times[role] = a, z
                    meal = meal.model_copy(update={'start': a, 'end': z, 'preferred_start': None, 'preferred_end': None})
                elif role not in hard_times:
                    meal = meal.model_copy(update={'start': min(a, meal.start), 'end': max(z, meal.end),
                                                   'preferred_start': a, 'preferred_end': z if requirement.latest_end else a})
            single_day = requirement.first_day == day == (requirement.last_day or requirement.first_day)
            required = requirement.is_hard and role == requirement.role and (single_day or total_days == 1)
            windows[role] = meal.model_copy(update={"required": meal.required or required})
    return windows.values()


def meal_matches(requirement, day, role, place_id, tags):
    return (
        role is not None and requirement.applies_on(day)
        and requirement.role in ("any", role)
        and (not requirement.place_reference or requirement.place_id == place_id)
        and (requirement.taxonomy is None or requirement.taxonomy in tags)
    )


def same_day_meal_limit(requirements, day, place_id, trip_days):
    """A named request can explicitly require this venue for multiple services."""
    named = [r for r in requirements if r.is_hard and r.place_id == place_id
             and (trip_days == 1 and r.applies_on(day) or r.first_day == day == (r.last_day or r.first_day))]
    if not named:
        return 1
    return max(1, len({r.role for r in named if r.role != "any"}),
               max(r.minimum_count for r in named))


def trip_meal_limit(p, place_id):
    """Meals one restaurant may serve over the trip. None lifts the limit.

    Repeats need the user's word: a general permission, a requested revisit, a named
    meal requirement, or an accepted itinerary that already contains them.
    """
    if p.optimization.allow_restaurant_repeats or place_id in p.revisit_counts:
        return None
    named = sum(r.minimum_count for r in p.meal_requirements if r.place_id == place_id)
    accepted = sum(item.kind == "meal" and item.place_id == place_id
                   for item in (p.baseline.activities if p.baseline else ()))
    return max(1, named, accepted)


def meal_service_fits(place, day, meal, duration):
    duration = max(duration, meal.duration_minutes)
    hours = place.opening_hours
    always_open = getattr(place, "always_open", False)
    if not (hours.weekly_schedule or hours.special_hours):
        return (not getattr(place, "hours_known", False) or always_open) and (
            longest_overlap(hours, day.date.isoweekday() if day.date else None, meal.start, meal.end,
                            local_date=day.date, always_open=True) >= duration)
    return longest_overlap(hours, day.date.isoweekday() if day.date else None, meal.start, meal.end,
                           local_date=day.date, always_open=always_open) >= duration


def named_meal_available(requirements, days, place, reference, duration):
    relevant = [r for r in requirements if r.is_hard and r.place_reference and reference and
                place_key(r.place_reference) == place_key(reference)]
    return all(sum(r.role in {"any", meal.type} and meal_service_fits(place, day, meal, duration)
                   for day in days if r.applies_on(day.day) for meal in day.meal_windows) >= r.minimum_count
               for r in relevant)
