from uuid import uuid4

import pytest

from ai.workflows.clarification.clarification_questions import (QuestionSpec, render_question,
    prepare_question, specifications)
from ai.workflows.planning.workflow_state import StateMachine, WorkflowRun
from shared.contracts import (ConstraintProposal, DestinationResult, WorkflowState)


def choice_spec():
    result = DestinationResult(request_type='IMPLICIT', selected_region=None,
        selection_status='needs_user_choice', selection_reason='Choose',
        candidate_regions=[dict(city='Hue', candidate_id='c2', rank=2, reason='History'),
                           dict(city='Da Lat', candidate_id='c1', rank=1, reason='Weather')],
        missing_fields=[])
    return specifications(result)[0]


def test_choice_builder_preserves_canonical_options_and_kind():
    spec = choice_spec()
    built = prepare_question(spec)
    assert built.question.startswith('1. ') and built.options == list(spec.options)
    assert built.status == 'legacy' and built.question_id is None
    assert built.items[0].fields == ['destination.city']
    assert render_question(built).splitlines()[1:] == ['A. **Da Lat** — Weather', 'B. **Hue** — History']
    built.options[0].city = 'Changed after fallback'
    assert spec.options[0].city == 'Hue'


def test_destination_info_can_request_non_destination_fields_and_preserve_proposal():
    proposal = ConstraintProposal(proposal_id='p1', fields=['budget.amount'],
        current_values={'budget.amount': 3000000},
        proposed_values={'budget.amount': 5000000}, reason='No candidates')
    result = DestinationResult(request_type='INSUFFICIENT', selected_region=None,
        selection_status='no_valid_candidate', selection_reason='No match',
        candidate_regions=[], missing_fields=['budget.amount'],
        recovery=dict(reason='No match', fields=['budget.amount'],
                      constraint_proposal=proposal.model_dump()))
    spec = specifications(result)[0]
    assert spec.kind == 'destination_info' and spec.fields == ('budget.amount',)
    fallback = prepare_question(spec)
    assert '5000000' in fallback.question
    assert fallback.constraint_proposal == proposal
    assert not fallback.options and fallback.question_id is None
    without_original = proposal.model_copy(update={'current_values': None})
    with pytest.raises(ValueError, match='current values'):
        QuestionSpec('destination_info', ('budget.amount',),
                     constraint_proposal=without_original)


def test_issued_destination_question_uses_its_own_budget():
    run = WorkflowRun(state=WorkflowState(request_id=uuid4(), trip_id=uuid4(),
        status='parsing', current_step='request_parser', completed_steps=[],
        artifacts={}, clarification_round=0, destination_round=0,
        pending_fields=[], retry_count=0))
    sm = StateMachine(run)
    from shared.contracts import TripRequest
    from support import confirmed_trip_request
    issued = sm.issue_question(choice_spec(), request=TripRequest.model_validate(confirmed_trip_request()))
    assert run.state.destination_round == 1 and run.state.clarification_round == 0
    assert issued.question_id is not None
    assert run.pending_questions[0].options == list(choice_spec().options)
