"""Deterministic normalization only; no scheduling or external services."""
from datetime import timedelta
from shared.taxonomy import interest_taxonomies

from pydantic import Field, ValidationError

from shared.errors import ApplicationError
from shared.contracts import (
    Clock, DestinationResult, MealWindow, Minutes, Model, TimeConstraints,
    TripRequest, clock_minutes,
)
from ai.planning.meal_requirements import clipped_meal, meal_windows_for_day, planner_meal_requirements
from ai.planning.scheduling_policy import PACE_PROFILES, day_bounds, full_day
from ai.planning.requirement_intent import ROOM_CLARIFICATION, unresolved_requirements
from ai.planning.time_boundaries import clip_time_constraints


class PlannerDefaults(Model):
    """Explicit caller defaults; approved pace policy lives in scheduling_policy."""
    activity_start: Clock | None = None
    activity_end: Clock | None = None
    min_activities: Minutes | None = None
    target_activities: Minutes | None = None
    max_activities: Minutes | None = None
    rest_minutes: Minutes | None = None
    pace: str | None = None
    transport_modes: list[str] | None = None  # Legacy configuration only.
    interests: list[str] | None = None
    meal_windows: list[MealWindow] = Field(default_factory=list)
    # Orchestrator sets this only after clarification is exhausted/accepted.
    allow_preference_defaults: bool = False

    def permits_preference_default(self, source):
        return self.allow_preference_defaults or source == "user"


def missing_planner_preferences(request: TripRequest, defaults: PlannerDefaults) -> list[str]:
    """Trip-wide preferences needed before building the daily constraints."""
    trip = request.trip
    duration = trip.duration_days
    if trip.start_date and trip.end_date:
        duration = (trip.end_date - trip.start_date).days + 1
    daily_paces = sum(day.pace_override is not None for day in request.daily_preferences)
    fields = []
    for name in ("pace", "interests"):
        path = f"preferences.{name}"
        if name == "pace" and duration and daily_paces == duration:
            continue
        if name == "interests" and request.preferences.has_unmapped_required_interest:
            fields.append(path)
            continue
        if name == 'pace' and request.preferences.pace is not None and request.preferences.pace not in PACE_PROFILES:
            fields.append(path)
            continue
        if getattr(request.preferences, name) is not None:
            continue
        if getattr(defaults, name) is None or not defaults.permits_preference_default(
                request.meta.field_sources.get(path)):
            fields.append(path)
    return fields


class MealConflict(Model):
    """A required meal that the hours of one day leave no room for."""
    day: int
    role: str
    meal_start: Clock
    meal_end: Clock
    duration_minutes: Minutes
    activity_start: Clock
    activity_end: Clock


class PlannerIssue(Model):
    code: str
    fields: list[str]
    message: str
    day: int | None = None
    meal_conflicts: list[MealConflict] = Field(default_factory=list, exclude_if=lambda value: not value)


class ConstraintPlanningError(ApplicationError):
    def __init__(self, issues: list[PlannerIssue]):
        self.issues = issues
        self.pending_fields = list(dict.fromkeys(
            field for issue in issues if issue.code == "missing_required_field" for field in issue.fields
        ))
        super().__init__("constraint_planning_failed", "; ".join(issue.message for issue in issues))

    def as_dict(self) -> dict[str, object]:
        return {"code": self.code, "pending_fields": self.pending_fields,
                "issues": [issue.model_dump() for issue in self.issues]}


def actionable_time_fields(request, issues):
    """Return editable TripRequest paths when all planner findings can be answered."""
    daily = {value.day: (index, value) for index, value in enumerate(request.daily_preferences)}
    fields = []
    for issue in issues:
        if issue.code in {"trip_boundary_conflict", "missing_required_field"} and issue.fields:
            fields.extend(issue.fields)
            continue
        if issue.code != "conflicting_constraints" or issue.day not in daily:
            return []
        index, preference = daily[issue.day]
        names = {"activity_start", "activity_end", "return_by", "rest_minutes"}
        editable = [f"daily_preferences.{index}.{name}" for name in sorted(names)
                    if getattr(preference, name) is not None
                    and request.meta.field_sources.get(f"daily_preferences.{index}.{name}") == "user"]
        if not editable:
            return []
        fields.extend(editable)
    return list(dict.fromkeys(fields))


class DeterministicConstraintPlanner:
    async def build(self, request: TripRequest, destination: DestinationResult,
                    *, defaults: dict[str, object]) -> TimeConstraints:
        """Adapter matching agents.interfaces.ConstraintPlanner; destination is not needed."""
        return self.plan(request, PlannerDefaults.model_validate(defaults))

    def plan(self, request: TripRequest, defaults: PlannerDefaults) -> TimeConstraints:
        if issue := unresolved_requirements(request):
            if issue == ROOM_CLARIFICATION:
                raise ApplicationError(issue, "Clarify the mandatory room count and nights before planning")
            raise ApplicationError(issue, "Clarify the mandatory price or meal requirement before planning")
        issues: list[PlannerIssue] = []

        def issue(code, fields, message, day=None, meal_conflicts=()):
            issues.append(PlannerIssue(code=code, fields=fields, message=message, day=day,
                                       meal_conflicts=list(meal_conflicts)))

        def meal_conflict(day, meal, start, end):
            return MealConflict(day=day, role=meal.type, meal_start=meal.start, meal_end=meal.end,
                                duration_minutes=meal.duration_minutes, activity_start=start, activity_end=end)

        def omitted(role, day):
            return any(skip.role == role and skip.day in (None, day) for skip in request.omitted_meals)

        trip = request.trip
        duration = trip.duration_days
        if trip.start_date and trip.end_date:
            duration = (trip.end_date - trip.start_date).days + 1
        if duration is None:
            issue("missing_required_field", ["trip.duration_days"], "Trip duration is required")
        if issues:
            raise ConstraintPlanningError(issues)
        start_date = trip.start_date
        if start_date is None and trip.end_date is not None:
            start_date = trip.end_date - timedelta(days=duration - 1)
        meal_requirements = planner_meal_requirements(request)
        by_day = {pref.day: (index, pref) for index, pref in enumerate(request.daily_preferences)}
        sources = request.meta.field_sources
        interest_details = {item.text: item for item in request.preferences.taxonomy_interests}
        interests_declined = (request.preferences.interests is None and defaults.interests is None
                              and request.meta.field_decisions.get("preferences.interests") == "DECLINED")
        required_interests = [
            {"value": item.text, "is_hard": True, "taxonomy_ids": item.taxonomy_ids,
             "service_tags": item.service_tags}
            for item in interest_details.values() if item.is_hard
        ]
        if request.preferences.has_unmapped_required_interest:
            issue("missing_required_field", ["preferences.interests"],
                  "Hãy làm rõ loại hoạt động bắt buộc trong chuyến đi.")
            raise ConstraintPlanningError(issues)
        days = []
        meal_configs = {}

        def resolve(value, path, default, *, preference=False, day=None):
            source = sources.get(path)
            if value is not None:
                if source is None:
                    issue("missing_source", [path], f"Missing field_sources entry for {path}", day)
                return {"value": value, "is_hard": source == "user"}
            # A user-declared unknown isn't asked again, but still needs an explicit usable default.
            permitted = not preference or defaults.permits_preference_default(source)
            if default is None or not permitted:
                code = "unknown_required_value" if source == "user" else "missing_required_field"
                issue(code, [path], f"No authorized default for {path}", day)
                return None
            return {"value": default, "is_hard": False}

        for number in range(1, duration + 1):
            index, daily = by_day.get(number, (None, None))

            def daily_value(name):
                path = f"daily_preferences.{index}.{name}" if daily else f"daily_preferences[day={number}].{name}"
                return resolve(getattr(daily, name) if daily else None, path,
                               getattr(defaults, name), day=number)

            start = daily_value("activity_start")
            # return_by is itself a usable upper boundary when activity_end is absent.
            end = (None if daily and daily.activity_end is None and daily.return_by is not None
                   else daily_value("activity_end"))
            if daily and daily.return_by is not None:
                deadline = resolve(daily.return_by, f"daily_preferences.{index}.return_by", None, day=number)
                # The output has one end boundary: a soft earlier preference must
                # never hide a later hard deadline (and vice versa).
                if (end is None or (deadline["is_hard"] and not end["is_hard"])
                        or (deadline["is_hard"] == end["is_hard"] and deadline["value"] < end["value"])):
                    end = deadline
            counts = {key: daily_value(name) for key, name in
                      (("min", "min_activities"), ("target", "target_activities"), ("max", "max_activities"))}
            if counts["target"]:
                counts["target"]["is_hard"] = False
            rest = daily_value("rest_minutes")
            if daily and daily.pace_override is not None:
                pace = resolve(daily.pace_override, f"daily_preferences.{index}.pace_override", None, day=number)
            else:
                pace = resolve(request.preferences.pace, "preferences.pace", defaults.pace, preference=True, day=number)
            if pace:
                # Pace describes a preference. The concrete windows, counts and rest
                # constraints carry the enforceable scheduling terms.
                pace["is_hard"] = False
            profile = PACE_PROFILES.get(pace['value']) if pace else None
            if pace and profile is None:
                path = f'daily_preferences.{index}.pace_override' if daily and daily.pace_override else 'preferences.pace'
                issue('missing_required_field', [path], 'Choose a scheduling pace: relaxed, balanced, or active', number)
            if profile and all(counts.values()):
                if daily is None or daily.rest_minutes is None:
                    rest = {'value': profile[3], 'is_hard': False}
            transport = resolve(request.preferences.transport_modes, "preferences.transport_modes",
                                None, preference=True, day=number)
            interests = (None if interests_declined else
                         resolve(request.preferences.interests, "preferences.interests", defaults.interests,
                                 preference=True, day=number))
            if not all([start, end, rest, pace, transport, *counts.values()]) or (
                    interests is None and not interests_declined):
                continue
            meals = []
            meal_config = tuple(meal_windows_for_day(defaults.meal_windows, meal_requirements, number, duration)
                                if meal_requirements else defaults.meal_windows)
            meal_configs[number] = meal_config
            # A local arrival/departure can replace a soft default on the first/last day.
            meal_start = None if number == 1 and trip.arrival.datetime and not start["is_hard"] else start["value"]
            meal_end = None if number == duration and trip.departure.datetime and not end["is_hard"] else end["value"]
            for meal in meal_config:
                if omitted(meal.type, number):
                    if meal.required:
                        issue("conflicting_constraints", ["omitted_meals", "meal_requirements"],
                              "A required meal is also marked to be skipped", number)
                    continue
                left = max(meal_start or meal.start, meal.start)
                right = min(meal_end or meal.end, meal.end)
                fits = left <= right and clock_minutes(right) - clock_minutes(left) >= meal.duration_minutes
                if meal.required and not fits:
                    hard_left = max(start["value"], meal.start) if start["is_hard"] else meal.start
                    hard_right = min(end["value"], meal.end) if end["is_hard"] else meal.end
                    if clock_minutes(hard_right) - clock_minutes(hard_left) < meal.duration_minutes:
                        issue("conflicting_constraints", ["meal_windows", "activity_window"],
                              "Required configured meal does not fit hard activity window", number,
                              [meal_conflict(number, meal, start["value"], end["value"])]
                              if any(r.is_hard and r.role == meal.type and r.applies_on(number)
                                     for r in meal_requirements) else ())
                    else:
                        meals.append(clipped_meal(meal, hard_left, hard_right))
                if fits:
                    meals.append(clipped_meal(meal, left, right))
            if rest["is_hard"] and start["is_hard"] and end["is_hard"]:
                if rest["value"] > clock_minutes(end["value"]) - clock_minutes(start["value"]):
                    issue("conflicting_constraints", ["rest_minutes", "activity_window"],
                          "Hard rest exceeds hard activity window", number)
            timed_meals = [r for r in meal_requirements if r.is_hard and r.earliest_start is not None and r.applies_on(number)]
            available_start = (start['value'] if start['is_hard'] else
                               min(['08:00', *(r.earliest_start for r in timed_meals)]))
            available_end = (end['value'] if end['is_hard'] else
                             max(['22:00', *(r.latest_end or "23:59" for r in timed_meals)]))
            days.append({"day": number, "date": start_date + timedelta(days=number - 1) if start_date else None,
                         "activity_window": {"start": start, "end": end}, "target_activity_count": counts,
                         "pace": pace, "transport_mode": transport, "meal_windows": meals,
                         "rest_minutes": rest,
                         "availability": {'start': available_start, 'end': available_end},
                         "visit_target": (daily.target_activities if daily and daily.target_activities is not None
                                          else profile[0] if profile else None),
                         "preferred_visit_max": profile[1] if profile else None,
                         "preferred_busy_minutes": profile[2] if profile else None,
                         "preferences": [
                             {"value": interest, "is_hard": False,
                              "service_tags": interest_details[interest].service_tags if interest in interest_details else [],
                              "taxonomy_ids": (interest_details[interest].taxonomy_ids
                                               if interest in interest_details else interest_taxonomies(interest))}
                             for interest in (interests["value"] if interests is not None else [])
                             if interest not in interest_details or not interest_details[interest].is_hard
                         ]})
            if profile and (daily is None or daily.target_activities is None):
                counts['target']['value'] = min(counts['max']['value'], max(counts['min']['value'], profile[0]))
        if issues:
            raise ConstraintPlanningError(issues)
        try:
            times = clip_time_constraints(request, TimeConstraints(
                days=days, required_interests=required_interests, meal_requirements=meal_requirements,
                authoritative_meal_windows=True,
            ))
            for day in times.days:
                _, daily = by_day.get(day.day, (None, None))
                if (daily and daily.target_activities is not None) or day.visit_target is None:
                    continue
                start, end = day_bounds(day)
                if not full_day(start, end):
                    daytime_minutes = max(0, min(end, 22 * 60) - max(start, 8 * 60))
                    # Round up so a kept stop does not use the whole target of a short day.
                    day.visit_target = -(-day.visit_target * daytime_minutes // (14 * 60))
                counts = day.target_activity_count
                if daily is None or daily.max_activities is None:
                    counts.max.value = max(counts.max.value, day.visit_target)
                counts.target.value = min(counts.max.value, max(counts.min.value, day.visit_target))
            if meal_requirements:
                for requirement in meal_requirements:
                    opportunities = sum(
                        requirement.role in {meal.type, "any"}
                        for day in times.days if requirement.applies_on(day.day) for meal in day.meal_windows
                    )
                    if requirement.is_hard and opportunities < requirement.minimum_count:
                        issue("meal_window_unavailable", ["meal_requirements"], "Required meal does not fit the trip window",
                              meal_conflicts=[
                                  meal_conflict(day.day, meal, day.activity_window.start.value, day.activity_window.end.value)
                                  for day in times.days if requirement.applies_on(day.day)
                                  for meal in meal_configs[day.day]
                                  if requirement.role in {meal.type, "any"} and not omitted(meal.type, day.day)
                                  and meal.type not in {window.type for window in day.meal_windows}])
                if issues:
                    raise ConstraintPlanningError(issues)
            return times
        except ValidationError as exc:
            raise ConstraintPlanningError([
                PlannerIssue(code="conflicting_constraints", fields=[".".join(map(str, error["loc"]))],
                             message=error["msg"]) for error in exc.errors()
            ]) from exc
