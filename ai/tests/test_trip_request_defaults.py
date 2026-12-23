import pytest

from ai.workflows.clarification.clarification_policy import ClarificationPolicy
from ai.workflows.clarification.clarification_questions import QuestionSpec
from ai.workflows.planning.trip_request_defaults import apply_trip_defaults
from ai.workflows.planning.mock_workflow import fixture
from shared.contracts import TripRequest
from shared.errors import ApplicationError
from test_graph_workflow import workflow, execute


def policy():
    return ClarificationPolicy(max_clarification_rounds=1, preference_defaults=dict(
        approved_by='test-owner', interests=['history'], pace='relaxed', transport_modes=['walk']))


def request():
    data = fixture('trip_request')
    data['travelers']['children'] = None
    data['preferences'] = dict(interests=None, pace=None, transport_modes=None)
    data['budget']['amount'] = None
    return TripRequest.model_validate(data)


def apply(value, specs, **kwargs):
    return apply_trip_defaults(value, specs, policy=policy(), exhausted=True,
                              question_open=False, **kwargs)


def test_defaults_are_scoped_and_preserve_constraints():
    value = request()
    spec = QuestionSpec('trip_request', ('travelers.children', 'budget.amount',
        'preferences.interests', 'preferences.pace', 'trip.start_date'))
    result = apply(value, [spec])
    assert result.travelers.children == 0 and result.preferences.pace == 'relaxed'
    assert result.budget.amount == 6_000_000
    assert result.meta.field_sources.get('budget.amount') == 'default'
    assert result.trip == value.trip and result.additional_constraints == value.additional_constraints
    assert result.meta.field_sources['preferences.pace'] == 'default'
    assert value.preferences.pace is None and result.preferences.transport_modes is None
    assert apply(value, [QuestionSpec('destination_info', spec.fields)]) == value


@pytest.mark.parametrize('exhausted,open_question', [(False, False), (True, True)])
def test_last_question_must_be_processed_before_defaults(exhausted, open_question):
    value = request()
    assert apply_trip_defaults(value, [QuestionSpec('trip_request', ('travelers.children',))],
        policy=policy(), exhausted=exhausted, question_open=open_question) == value


@pytest.mark.parametrize('path', ['travelers.adults', 'preferences.transport_modes'])
def test_never_default_fails_safely(path):
    data = request().model_dump()
    group, key = path.split('.')
    data[group][key] = None
    with pytest.raises(ApplicationError, match='Required trip information'):
        apply(TripRequest.model_validate(data), [QuestionSpec('trip_request', (path,))])


def test_declined_interests_can_remain_null_after_clarification_exhaustion():
    data = request().model_dump()
    data['meta']['field_decisions']['preferences.interests'] = 'DECLINED'
    data['meta']['field_sources']['preferences.interests'] = 'user'
    value = TripRequest.model_validate(data)
    result = apply_trip_defaults(value, [QuestionSpec('trip_request', ('preferences.interests',))],
        policy=ClarificationPolicy(), exhausted=True, question_open=False)
    assert result == value
    assert result.preferences.interests is None


def test_optional_dates_are_not_defaulted_after_refusal_or_exhaustion():
    data = request().model_dump()
    data['trip'].update(start_date=None, end_date=None)
    data['meta']['field_decisions'].update({'trip.start_date': 'DECLINED', 'trip.end_date': 'DECLINED'})
    value = TripRequest.model_validate(data)
    result = apply(value, [QuestionSpec('trip_request', ('trip.start_date', 'trip.end_date'))])
    assert result == value
    assert result.trip.start_date is None and result.trip.end_date is None


def test_declined_pace_uses_approved_default_and_preserves_decline():
    from ai.planning.constraint_planner import DeterministicConstraintPlanner, PlannerDefaults

    data = fixture('trip_request')
    data['preferences']['pace'] = None
    data['meta'].setdefault('field_decisions', {})['preferences.pace'] = 'DECLINED'
    data['meta']['field_sources']['preferences.pace'] = 'user'
    value = TripRequest.model_validate(data)
    specs = [QuestionSpec('trip_request', ('preferences.pace',))]
    result = apply_trip_defaults(value, specs, policy=ClarificationPolicy(),
                                 exhausted=False, question_open=False)
    assert result.preferences.pace == 'thư thả'
    assert result.meta.field_decisions['preferences.pace'] == 'DECLINED'
    assert result.meta.field_sources['preferences.pace'] == 'default'
    assert value.preferences.pace is None
    times = DeterministicConstraintPlanner().plan(result, PlannerDefaults.model_validate(fixture('planner_defaults')))
    assert all(day.pace.value == 'thư thả' and not day.pace.is_hard for day in times.days)
    assert apply_trip_defaults(value, specs, policy=ClarificationPolicy(),
                               exhausted=False, question_open=True) == value


def test_unspecified_or_explicit_pace_is_preserved():
    for decision, pace in [('UNASKED', None), ('SPECIFIED', 'nhanh')]:
        data = fixture('trip_request')
        data['preferences']['pace'] = pace
        data['meta'].setdefault('field_decisions', {})['preferences.pace'] = decision
        data['meta']['field_sources']['preferences.pace'] = 'user'
        value = TripRequest.model_validate(data)
        result = apply_trip_defaults(value, [QuestionSpec('trip_request', ('preferences.pace',))],
            policy=ClarificationPolicy(), exhausted=False, question_open=False)
        assert result == value


@pytest.mark.parametrize('scope,expected', [
    ('whole_trip', 6_000_000), ('per_person', 3_000_000),
    ('group_per_day', 2_000_000), ('per_person_per_day', 1_000_000), (None, 6_000_000)])
def test_declined_budget_uses_daily_policy_without_rewriting_user_decisions(scope, expected):
    from ai.workflows.destination.response import trip_facts
    from ai.workflows.request_updates import RequestPatch, Change, apply_changes
    data = fixture('trip_request')
    data['budget'].update(amount=None, scope=scope, currency='VND')
    data['meta'].setdefault('field_decisions', {})['budget.amount'] = 'DECLINED'
    data['meta']['field_sources']['budget.amount'] = 'user'
    value = TripRequest.model_validate(data)
    original = value.model_dump()
    specs = [QuestionSpec('trip_request', ('budget.amount', 'budget.scope'))]
    result = apply_trip_defaults(value, specs, policy=ClarificationPolicy(),
                                 exhausted=False, question_open=False)
    assert result.budget.amount == expected
    assert result.meta.field_sources['budget.amount'] == 'default'
    assert result.meta.field_decisions['budget.amount'] == 'DECLINED'
    assert 'mặc định' in trip_facts(result)['budget']
    assert value.model_dump() == original
    restored = TripRequest.model_validate_json(result.model_dump_json())
    assert restored.budget.amount == expected
    explicit = apply_changes(restored, RequestPatch(changes=[
        Change(path='budget.amount', value_json='9000000', decision='SPECIFIED')]))
    assert apply_trip_defaults(explicit, specs, policy=ClarificationPolicy(),
        exhausted=False, question_open=False).budget.amount == 9_000_000
    assert explicit.meta.field_sources['budget.amount'] == 'user'


def test_default_budget_recomputes_for_changed_party_and_leaves_foreign_currency_untouched():
    from ai.workflows.request_updates import RequestPatch, Change, apply_changes
    data = fixture('trip_request')
    data['budget'].update(amount=None, scope='whole_trip')
    data['meta'].setdefault('field_decisions', {})['budget.amount'] = 'DECLINED'
    specs = [QuestionSpec('trip_request', ('budget.amount',))]
    result = apply_trip_defaults(TripRequest.model_validate(data), specs, policy=ClarificationPolicy(),
                                exhausted=False, question_open=False)
    changed = apply_changes(result, RequestPatch(changes=[
        Change(path='travelers.adults', value_json='3', decision='SPECIFIED')]))
    assert apply_trip_defaults(changed, specs, policy=ClarificationPolicy(),
        exhausted=False, question_open=False).budget.amount == 9_000_000
    data['budget']['currency'] = 'USD'
    foreign = apply_trip_defaults(TripRequest.model_validate(data), specs, policy=ClarificationPolicy(),
                                 exhausted=False, question_open=False)
    assert foreign.budget.amount is None


def test_unanswered_budget_is_asked_before_default_and_custom_rate_is_configurable():
    data = fixture('trip_request')
    data['budget'].update(amount=None, scope=None)
    data['meta'].setdefault('field_decisions', {})['budget.amount'] = 'UNASKED'
    specs = [QuestionSpec('trip_request', ('budget.amount', 'budget.scope'))]
    value = TripRequest.model_validate(data)
    assert apply_trip_defaults(value, specs, policy=ClarificationPolicy(),
        exhausted=False, question_open=False).budget.amount is None
    custom = ClarificationPolicy(default_budget_vnd_per_person_per_day=500_000)
    result = apply_trip_defaults(value, specs, policy=custom, exhausted=True, question_open=False)
    assert result.budget.amount == 3_000_000
    assert result.budget.scope == 'whole_trip'
    result.budget.currency = 'USD'
    assert apply_trip_defaults(result, specs, policy=custom,
        exhausted=False, question_open=False).budget.amount is None


def test_known_adults_default_unstated_children_and_allow_later_correction():
    from ai.workflows.request_updates import apply_changes, RequestPatch, Change
    value = request()
    assert value.travelers.children == 0
    assert value.meta.field_sources['travelers.children'] == 'default'
    assert not value.should_ask('travelers.children')
    assert 'travelers.children' not in value.missing_fields
    updated = apply_changes(value, RequestPatch(changes=[
        Change(path='travelers.children', value_json='1', decision='SPECIFIED'),
        Change(path='travelers.children_ages', value_json='[8]', decision='SPECIFIED')]))
    assert updated.travelers.children == 1 and updated.travelers.children_ages == [8]
    assert updated.meta.field_sources['travelers.children'] == 'user'


def test_children_default_preserves_explicit_unknown_and_unknown_adults():
    payload = fixture('trip_request')
    payload['travelers'].update(children=None)
    payload['meta'].setdefault('field_decisions', {})['travelers.children'] = 'DECLINED'
    assert TripRequest.model_validate(payload).travelers.children is None
    payload['meta']['field_decisions'].pop('travelers.children')
    payload['travelers']['adults'] = None
    assert TripRequest.model_validate(payload).travelers.children is None
