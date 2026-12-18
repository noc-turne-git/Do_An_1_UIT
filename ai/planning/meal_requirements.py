"""Meal opportunities and matching policy shared by the planning stages."""
from ai.agents.recommendation.availability import longest_overlap
from ai.planning.place_references import place_key
from shared.contracts import MealRequirement, MealWindow, RequirementProvenance
from shared.taxonomy import Taxonomy


MEAL_POLICY = {
    "breakfast": MealWindow(type="breakfast", start="06:00", end="09:30", duration_minutes=25, required=False),
    "lunch": MealWindow(type="lunch", start="11:00", end="13:45", duration_minutes=40, required=False),
    "dinner": MealWindow(type="dinner", start="17:00", end="21:00", duration_minutes=40, required=False),
}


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
    for requirement in requirements:
        if not requirement.applies_on(day):
            continue
        roles = MEAL_POLICY if requirement.role == "any" else (requirement.role,)
        for role in roles:
            meal = windows.get(role, MEAL_POLICY[role])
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


def meal_service_fits(place, day, meal, duration):
    duration = max(duration, meal.duration_minutes)
    hours = place.opening_hours
    always_open = getattr(place, "always_open", False)
    if not (hours.weekly_schedule or hours.special_hours):
        return (not getattr(place, "hours_known", False) or always_open) and (
            longest_overlap(hours, day.date.isoweekday(), meal.start, meal.end,
                            local_date=day.date, always_open=True) >= duration)
    return longest_overlap(hours, day.date.isoweekday(), meal.start, meal.end,
                           local_date=day.date, always_open=always_open) >= duration


def named_meal_available(requirements, days, place, reference, duration):
    relevant = [r for r in requirements if r.is_hard and r.place_reference and reference and
                place_key(r.place_reference) == place_key(reference)]
    return all(sum(r.role in {"any", meal.type} and meal_service_fits(place, day, meal, duration)
                   for day in days if r.applies_on(day.day) for meal in day.meal_windows) >= r.minimum_count
               for r in relevant)
