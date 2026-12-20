"""One planning service shared by chat tool calls, structured input and route continuation."""
from contextlib import nullcontext
from uuid import uuid4

from pydantic import ValidationError

from ai.agents.destination.catalog import area_key
from ai.orchestration.clarification_answers import (
    InvalidAnswer, ambiguous_unknown, validate_bindings, proposal_decision,
)
from ai.orchestration.date_normalization import InvalidCalendarDate
from ai.orchestration.destination_resolution import delegates_destination
from ai.orchestration.destination_response import trip_facts
from ai.orchestration.orchestrator_contracts import PlanTripArgs, PlanTripResult
from ai.orchestration.planning_handoff import PlanningHandoff
from ai.orchestration.request_updates import apply_changes, recommendation_request
from ai.orchestration.turns import TurnResult
from shared.contracts import AnswerHistory
from ai.logging import log_execution, trace_span


def project_result(turn):
    """Project trusted facts, never the raw graph or the solver's unaccepted attempt."""
    run = turn.run
    if run is None:
        return PlanTripResult(status='BLOCKED', error_code=turn.error or 'NO_PLANNING_RESULT')
    state, outputs = run.state, run.outputs
    request = outputs.get('request_parser') or turn.request
    result = PlanTripResult(status='CHECKPOINT', workflow_status=state.status,
        pending_fields=state.pending_fields, missing_fields=request.missing_fields if request else [],
        facts=trip_facts(request) if request else {}, error_code=turn.error)
    handoff = outputs.get('planning_input_builder')
    if run.pending_questions:
        result.status = 'NEEDS_INPUT'
    elif turn.error:
        result.status = 'BLOCKED'
    elif state.status == 'failed':
        result.status = 'FAILED'
        result.error_code = run.errors[-1].code if run.errors else 'PLANNING_FAILED'
    elif state.status == 'awaiting_relaxation':
        result.status = 'AWAITING_RELAXATION'
    elif state.status == 'completed':
        validation = outputs.get('validator')
        if (state.artifacts.itinerary_id and state.artifacts.validation_result_id
                and run.final_result and run.final_result == outputs.get('planning_engine')
                and validation and validation.is_valid
                and validation.suggested_action == 'accept'
                and run.final_result.trip_id == validation.trip_id == state.trip_id
                and run.final_result.status == 'feasible'):
            result.status = 'COMPLETED'
            result.accepted_itinerary_id = str(state.artifacts.itinerary_id)
            result.facts['summary'] = run.final_result.summary.model_dump_json()
            names = {place.place_id: place.name for place in outputs.get('place_agent', [])}
            for day in run.final_result.days[:7]:
                result.facts[str(day.date)] = ', '.join(
                    f'{a.start_time} {names.get(a.place_id, a.place_id)}' for a in day.activities[:10])[:600]
            result.warnings = [w.message[:300] for w in validation.warnings[:10]]
        else:
            result.status, result.error_code = 'FAILED', 'UNVERIFIED_RESULT'
    elif isinstance(handoff, PlanningHandoff):
        result.status = 'BLOCKED' if handoff.blockers or handoff.conflicts else 'HANDOFF_READY'
        if state.artifacts.planning_input_id:
            result.handoff_id = str(state.artifacts.planning_input_id)
        else:
            result.status, result.error_code = 'FAILED', 'MISSING_HANDOFF_ID'
        result.warnings = handoff.warnings[:12]
        result.blockers, result.conflicts = handoff.blockers[:12], handoff.conflicts[:12]
    elif run.resolved_destination and not run.itinerary_requested:
        result.status = 'DESTINATION_RESOLVED'
    return result


class InvalidTripOutput(InvalidAnswer):
    """A schema or consistency failure that the originating agent can retry."""


def _answer_for_choice(context, args, request):
    question, supplied = context.question, context.answer
    proposed = args.selected_option_id
    if proposed and supplied and supplied.selected_option_id != proposed:
        raise InvalidTripOutput('selected_option_id conflicts with the submitted answer')
    selected = supplied.selected_option_id if supplied else proposed
    if selected:
        option = next((o for o in question.options if o.option_id == selected), None) if question else None
        if not option:
            raise InvalidTripOutput('selected_option_id must belong to the active destination options')
        if args.action in {'destination_recommendation', 'selection_delegation'} or args.destination_action != 'none':
            raise InvalidTripOutput('selected_option_id conflicts with the requested destination action')
        for change in args.changes:
            field = change.path.removeprefix('destination.')
            if change.path.startswith('destination.') and field in {'city', 'province', 'country'}:
                expected = getattr(option, field)
                actual = getattr(request.destination, field)
                if change.decision != 'SPECIFIED' or area_key(actual or '') != area_key(expected or ''):
                    raise InvalidTripOutput(f'{change.path} conflicts with selected_option_id')
            if change.path == 'destination.selection_mode' and (
                    change.decision != 'SPECIFIED' or request.destination.selection_mode != 'explicit'):
                raise InvalidTripOutput('destination.selection_mode conflicts with selected_option_id')
    decision = proposal_decision(question, context.content, args.proposal_response, supplied)
    if supplied:
        return supplied
    if not selected and decision is None:
        return None
    return AnswerHistory(answer_id=uuid4(), question_id=question.question_id, episode_id=question.episode_id,
        kind=question.kind, round=question.round, asked_fields=question.fields, question=question.question,
        answer_raw=context.content, resolved_fields=['destination.city'] if selected else [],
        declared_unknown_fields=[], selected_option_id=selected, constraint_confirmed=decision,
        confirmed_proposal_id=question.constraint_proposal.proposal_id if decision is not None else None)


class PlanTripService:
    def __init__(self, graph):
        self.graph = graph

    async def run(self, request, **kwargs):
        return await self.graph.run_turn(request, **kwargs)

    async def solve(self, run, planning_input, current_date):
        # The authenticated caller has validated the route data and handoff version.
        # Keep the handoff resumable if solve is cancelled after saving the input.
        atomic = getattr(self.graph.persistence, 'tool_transaction', nullcontext)
        with atomic():
            staged = run.model_copy(deep=True)
            self.graph._save(staged, 'planning_input_builder', planning_input)
            return (await self.run(staged.outputs['request_parser'], previous=staged,
                workflow_id=staged.state.request_id, current_date=current_date)).run

    async def update(self, context, args: PlanTripArgs):
        base, question = context.update_base(), context.question
        try:
            with trace_span('answer_binding'):
                validate_bindings(question, args, context.content)
        except InvalidAnswer as exc:
            log_execution(step='answer_binding', event_type='answer.binding', phase='rejected',
                input={'question': question, 'bindings': args.bindings, 'text': context.content}, error=str(exc))
            raise InvalidTripOutput(str(exc)) from exc
        log_execution(step='answer_binding', event_type='answer.binding', phase='validated',
            result={'question_id': question.question_id if question else None,
                    'bindings': args.bindings, 'changes': args.changes})
        try:
            request = apply_changes(base, args, current_date=context.current_date)
            if args.action == 'destination_recommendation':
                request = recommendation_request(request, current_date=context.current_date)
        except ValidationError as exc:
            issues = exc.errors(include_url=False, include_context=False, include_input=False)
            detail = ' | '.join(f"{'.'.join(map(str, issue['loc']))}: {issue['msg']}" for issue in issues)
            raise InvalidTripOutput(detail) from exc
        except InvalidCalendarDate:
            raise
        except (ValueError, IndexError, KeyError, TypeError) as exc:
            raise InvalidTripOutput(f'Invalid trip changes: {exc}') from exc
        answer = _answer_for_choice(context, args, request)
        request.meta.raw_prompt = context.content
        action = args.destination_action
        if question and question.kind == 'destination_choice' and args.action == 'selection_delegation':
            action = 'delegate'
        if action == 'delegate' and not delegates_destination(context.content,
                destination_context=bool(question and question.kind == 'destination_choice')):
            raise InvalidAnswer('Delegation needs explicit user evidence')
        if question and not answer and action == 'none':
            decided = any(request.meta.field_decisions.get(path) not in (None, 'UNASKED')
                          and request.meta.field_decisions.get(path) != base.meta.field_decisions.get(path)
                          for path in question.fields)
            if not decided and request.model_dump(exclude={'meta'}) == base.model_dump(exclude={'meta'}):
                raise InvalidAnswer('No answer to the pending question')
        return await self.run(request, current_date=context.current_date, previous=context.previous,
            trip_id=context.trip_id, request_id=context.request_id, workflow_id=context.workflow_id,
            episode_id=question.episode_id if question else context.episode_id,
            question_id=question.question_id if question else None, answer=answer, answer_raw=context.content,
            expected_transitions=context.expected_transitions, from_chat=True, requested_action=args.action,
            destination_action=action, user_changed_fields=[c.path for c in args.changes])


class PlanTripTool:
    """A fresh binding per turn. Retain the authoritative result outside the model."""
    def __init__(self, service, context):
        self.service = service
        self.context = context
        self.turn = None
        self.result = None
        self.needs_item_number = False

    async def execute(self, args: PlanTripArgs) -> PlanTripResult:
        context = self.context
        validation_error = None
        if (context.question and not context.answer
                and ambiguous_unknown(context.question, context.content)):
            # A guessed binding must not consume a round or change the snapshot.
            self.needs_item_number = True
            log_execution(step='answer_binding', event_type='answer.binding', phase='ambiguous',
                result={'question_id': context.question.question_id, 'reason_code': 'missing_item_number',
                        'previous_snapshot_retained': True})
            turn = TurnResult(context.request, run=context.previous)
        elif args.action == 'read_result':
            turn = self.turn or TurnResult(context.request, run=context.previous)
        else:
            persistence = self.service.graph.persistence
            atomic = getattr(persistence, 'tool_transaction', nullcontext)
            try:
                with atomic():
                    turn = await self.service.update(context, args)
                    if turn.error == 'INVALID_ANSWER':
                        # The graph can detect a conflict after staging a checkpoint.
                        # Keep the previous snapshot and its revision intact on rejection.
                        raise InvalidAnswer('The workflow rejected this answer')
            except (InvalidAnswer, InvalidCalendarDate) as exc:
                error_code = exc.code if isinstance(exc, InvalidCalendarDate) else 'INVALID_ANSWER'
                if error_code == 'INVALID_ANSWER' and self.turn and self.turn.error in {'PAST_DATE', 'INVALID_DATE'}:
                    error_code = self.turn.error
                log_execution(step='plan_trip', event_type='answer.update', phase='rejected',
                    result={'reason_code': error_code, 'previous_snapshot_retained': True,
                            'question_id': context.question.question_id if context.question else None}, error=str(exc))
                turn = TurnResult(context.request, run=context.previous, error=error_code)
                if isinstance(exc, (InvalidTripOutput, InvalidCalendarDate)):
                    validation_error = str(exc)
        self.turn = turn
        self.result = project_result(turn)
        self.result.validation_error = validation_error
        return self.result
