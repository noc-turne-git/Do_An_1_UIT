from datetime import datetime

import pytest

from ai.workflows.planning.mock_workflow import fixture
from ai.planning.constraint_planner import DeterministicConstraintPlanner, PlannerDefaults, ConstraintPlanningError
from ai.planning.meal_requirements import MEAL_POLICY
from shared.contracts import DailyPreference, MealRequirement, TripRequest
from shared.errors import ApplicationError


def request():
    r = TripRequest.model_validate(fixture('trip_request'))
    r.trip.arrival.datetime = r.trip.departure.datetime = None
    r.daily_preferences = []
    return r


def defaults():
    return PlannerDefaults(activity_start='08:00', activity_end='22:00', min_activities=0,
                           target_activities=2, max_activities=4, rest_minutes=60,
                           meal_windows=list(MEAL_POLICY.values()))


@pytest.mark.parametrize('pace,target,maximum,rest,gap', [('relaxed',3,4,90,60),('balanced',4,5,60,30),('active',5,7,45,20)])
def test_mapper_projects_approved_pace_without_changing_agent_request(pace,target,maximum,rest,gap):
    from ai.planning.scheduling_policy import gap_allowance

    r = request()
    r.preferences.pace = pace
    before = r.model_dump_json()
    times = DeterministicConstraintPlanner().plan(r, defaults())
    assert r.model_dump_json() == before
    for day in times.days:
        assert (day.visit_target, day.preferred_visit_max, day.rest_minutes.value) == (target,maximum,rest)
        assert day.target_activity_count.target.value == target
        assert gap_allowance(day) == gap
        assert (day.availability.start, day.availability.end) == ('08:00','22:00')
        dinner = next(m for m in day.meal_windows if m.type=='dinner')
        assert (dinner.start,dinner.end,dinner.preferred_start,dinner.preferred_end) == ('18:00','21:00','18:30','20:00')


def test_daily_user_times_and_rest_override_defaults():
    r = request()
    r.preferences.pace = 'active'
    fields = {k:None for k in DailyPreference.model_fields if k != 'day'}
    fields.update(activity_start='06:00',activity_end='18:00',rest_minutes=20,target_activities=1)
    r.daily_preferences = [DailyPreference(day=1,**fields)]
    for key,value in fields.items():
        if value is not None: r.meta.field_sources['daily_preferences.0.'+key]='user'
    times = DeterministicConstraintPlanner().plan(r,defaults())
    day=times.days[0]
    assert day.rest_minutes.value==20 and day.rest_minutes.is_hard
    assert day.visit_target==1
    assert day.availability.start=='06:00' and day.availability.end=='18:00'


def timed_meal(**extra):
    return MealRequirement(role='dinner',first_day=1,minimum_count=1,is_hard=True,
                           earliest_start='17:00',latest_end='18:00',
                           provenance={'source':'user','evidence':'Dinner between 17:00 and 18:00'},**extra)


def test_explicit_early_dinner_is_preserved_instead_of_replaced_by_default():
    r=request(); r.meal_requirements=[timed_meal()]
    before=r.model_dump_json()
    times=DeterministicConstraintPlanner().plan(r,defaults())
    meal=next(m for m in times.days[0].meal_windows if m.type=='dinner')
    assert (meal.start,meal.end,meal.required)==('17:00','18:00',True)
    assert r.model_dump_json()==before


def test_conflicting_meal_windows_stop_instead_of_last_value_winning():
    r=request()
    first=timed_meal()
    second=first.model_copy(update={'earliest_start':'19:00','latest_end':'20:00'})
    r.meal_requirements=[first,second]
    with pytest.raises(ApplicationError) as caught:
        DeterministicConstraintPlanner().plan(r,defaults())
    assert caught.value.code=='meal_window_conflict'


def test_arrival_before_default_start_does_not_make_predawn_activity_available():
    r=request()
    r.trip.arrival.datetime=datetime.fromisoformat(f'{r.trip.start_date}T06:00:00+07:00')
    r.meta.field_sources['trip.arrival.datetime']='user'
    day=DeterministicConstraintPlanner().plan(r,defaults()).days[0]
    assert day.availability.start=='08:00'


def test_explicit_early_departure_creates_a_bounded_exception_to_normal_day_hours():
    r=request()
    r.trip.departure.datetime=datetime.fromisoformat(f'{r.trip.end_date}T05:30:00+07:00')
    r.meta.field_sources['trip.departure.datetime']='user'
    day=DeterministicConstraintPlanner().plan(r,defaults()).days[-1]
    assert day.availability.end=='05:30'
    assert day.activity_window.end.is_hard
    assert not day.meal_windows
    assert day.visit_target == 0


def test_undated_days_keep_arrival_and_departure_clock_constraints_on_trip_boundaries():
    r = request()
    r.trip.arrival.datetime = datetime.fromisoformat(f'{r.trip.start_date}T12:00:00+07:00')
    r.trip.departure.datetime = datetime.fromisoformat(f'{r.trip.end_date}T17:00:00+07:00')
    r.trip.start_date = r.trip.end_date = None
    r.meta.field_sources.update({'trip.arrival.datetime': 'user', 'trip.departure.datetime': 'user'})
    before = r.model_dump_json()
    times = DeterministicConstraintPlanner().plan(r, defaults())
    assert r.model_dump_json() == before
    assert all(day.date is None for day in times.days)
    assert times.days[0].availability.start == '12:00'
    assert times.days[1].availability.start == '08:00'
    assert times.days[1].availability.end == '22:00'
    assert times.days[-1].availability.end == '17:00'


def test_unknown_pace_requires_clarification_and_preserves_agent_output():
    r=request(); r.preferences.pace='unknown_pace'
    before=r.model_dump_json()
    with pytest.raises(ConstraintPlanningError) as caught:
        DeterministicConstraintPlanner().plan(r,defaults())
    assert 'preferences.pace' in caught.value.pending_fields
    assert r.model_dump_json()==before


def test_legacy_approved_vietnamese_pace_is_used_without_rewriting_the_value():
    r=request(); r.preferences.pace='thư thả'
    before=r.model_dump_json()
    times=DeterministicConstraintPlanner().plan(r,defaults())
    assert times.days[0].pace.value=='thư thả'
    assert times.days[0].visit_target==3 and times.days[0].rest_minutes.value==90
    assert r.model_dump_json()==before


def test_start_only_meal_keeps_raw_requirement_without_inventing_end():
    from ai.planning.meal_requirements import meal_windows_for_day
    meal = timed_meal( ).model_dump()
    meal['latest_end'] = None
    original = MealRequirement.model_validate(meal)
    assert original.latest_end is None
    windows = list(meal_windows_for_day(MEAL_POLICY.values(), [original], 1, 2))
    assert next(m for m in windows if m.type=='dinner').start == '17:00'
    assert original.latest_end is None


@pytest.mark.parametrize('pace,end,target', [
    ('relaxed', '15:00', 2), ('balanced', '15:00', 2), ('active', '15:00', 3), ('active', '12:00', 2),
])
def test_partial_day_visit_target_rounds_up(pace, end, target):
    r = request()
    r.preferences.pace = pace
    fields = {k: None for k in DailyPreference.model_fields if k != 'day'}
    fields.update(activity_start='09:00', activity_end=end)
    r.daily_preferences = [DailyPreference(day=1, **fields)]
    for key in ('activity_start', 'activity_end'):
        r.meta.field_sources['daily_preferences.0.' + key] = 'user'
    day = DeterministicConstraintPlanner().plan(r, defaults()).days[0]
    assert day.visit_target == day.target_activity_count.target.value == target
