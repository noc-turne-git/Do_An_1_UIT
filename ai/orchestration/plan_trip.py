"""One planning service shared by chat tool calls, structured input and route continuation."""
from contextlib import nullcontext
import json
from uuid import uuid4

from pydantic import ValidationError

from ai.agents.destination.agent import AreaRanking
from ai.agents.destination.catalog import area_key
from ai.orchestration.clarification_answers import (
    InvalidAnswer, ambiguous_unknown, option_request, validate_bindings, proposal_decision,
)
from ai.orchestration.destination_consultation import consult
from ai.orchestration.destination_response import trip_facts
from ai.orchestration.orchestrator_contracts import PlanTripArgs, PlanTripResult, RecommendDestinationArgs
from ai.orchestration.planning_handoff import PlanningHandoff
from ai.orchestration.request_updates import InvalidBudgetCategories, apply_changes, recommendation_request
from ai.orchestration.request_schema import InvalidTripValue
from ai.orchestration.planning_answers import bind_planning_response
from ai.orchestration.turns import StaleTurn, TurnResult
from shared.contracts import AnswerHistory
from shared.errors import ApplicationError
from ai.logging import log_execution, trace_span


def accepted_price_basis(itinerary, names):
    selected = {activity.place_id for day in itinerary.days for activity in day.activities}
    facts = []
    for place_id in sorted(selected):
        snapshot = itinerary.price_snapshots.get(place_id)
        if snapshot is None or not snapshot.matches_evaluation():
            continue
        selection = snapshot.evidence.get('price_selection') or {}
        calculations = selection.get('calculation_inputs') or {}
        if calculations:
            facts.append(dict(place=names.get(place_id, place_id), party_size=snapshot.party_size,
                              service_scope=selection.get('service_scope'), calculation_inputs=calculations))
    return facts


def project_result(turn):
    """Project trusted facts, never the raw graph or the solver's unaccepted attempt."""
    run = turn.run
    if turn.consultation and not turn.error:
        return PlanTripResult(status='NEEDS_INPUT' if turn.consultation.question else 'DESTINATION_RESOLVED',
                              missing_fields=turn.request.missing_fields, facts=trip_facts(turn.request))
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
            itinerary = run.final_result
            result.facts['summary'] = itinerary.summary.model_dump_json(
                exclude={'summary_message', 'objective_value'})
            result.facts['validation'] = 'accepted'
            result.facts['hotel_nights'] = str(itinerary.hotel_nights)
            result.facts['currency'] = itinerary.currency
            if itinerary.budget_cost_categories is not None:
                result.facts['budget_categories'] = ', '.join(itinerary.budget_cost_categories)
            names = {place.place_id: place.name for place in outputs.get('place_agent', [])}
            if basis := accepted_price_basis(itinerary, names):
                result.facts['pricing_basis'] = json.dumps(basis, ensure_ascii=False, separators=(',', ':'))
            for day in itinerary.days[:7]:
                parts = []
                if day.departure_time:
                    parts.append(f'Khởi hành {day.departure_time}')
                parts.extend(f'{a.start_time}–{a.departure_time} {a.meal_type or a.kind} {names.get(a.place_id, a.place_id)}'
                             for a in day.activities)
                if day.return_time:
                    parts.append(f'Về điểm cuối {day.return_time}')
                label = str(day.date) if day.date else f'Ngày {day.day} · chưa cung cấp'
                result.facts[label] = ', '.join(parts)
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

    async def update(self, context, args: PlanTripArgs, *, available=None):
        base, question = context.update_base(), context.question
        if (question and question.kind == 'planning_interaction' and context.answer is None
                and args.planning_response is None and args.action in {'itinerary_planning', 'itinerary_modification'}):
            raise InvalidTripOutput('Use planning_response with an issued option_id or an action template for this planning interaction')
        try:
            planning_answer = bind_planning_response(context, args.planning_response) if args.planning_response else None
        except ValueError as exc:
            raise InvalidTripOutput(str(exc)) from exc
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
            request = apply_changes(base, args, current_date=context.current_date, model_patch=True)
            if args.action == 'destination_recommendation':
                request = recommendation_request(request, current_date=context.current_date)
        except ValidationError as exc:
            issues = exc.errors(include_url=False, include_context=False, include_input=False)
            detail = ' | '.join(f"{'.'.join(map(str, issue['loc']))}: {issue['msg']}" for issue in issues)
            raise InvalidTripOutput(detail) from exc
        except (InvalidBudgetCategories, InvalidTripValue) as exc:
            raise InvalidTripOutput(str(exc)) from exc
        except (ValueError, IndexError, KeyError, TypeError) as exc:
            raise InvalidTripOutput(f'Invalid trip changes: {exc}') from exc
        answer = planning_answer or _answer_for_choice(context, args, request)
        request.meta.raw_prompt = context.content
        action = args.destination_action
        if args.action == 'selection_delegation':
            if action not in {'none', 'delegate'}:
                raise InvalidTripOutput('Delegation conflicts with the requested destination action')
            action = 'delegate'
        if action == 'delegate' and (not question or question.kind != 'destination_choice'
                or not question.options or any(c.path == 'destination.city' for c in args.changes)):
            raise InvalidTripOutput('Delegation requires an active destination list and no city edit')
        if question and not answer and action == 'none':
            decided = any(request.meta.field_decisions.get(path) not in (None, 'UNASKED')
                          and request.meta.field_decisions.get(path) != base.meta.field_decisions.get(path)
                          for path in question.fields)
            if not decided and request.model_dump(exclude={'meta'}) == base.model_dump(exclude={'meta'}):
                raise InvalidAnswer('No answer to the pending question')
        if context.consultation and answer and answer.selected_option_id:
            request = option_request(request, question, answer.selected_option_id)
        if available is not None and args.action in {
                'destination_selection', 'destination_recommendation', 'selection_delegation'}:
            available = await self.graph.components.destination_agent.available_areas()
            if args.action == 'destination_recommendation' and context.consultation and context.consultation.resolved:
                action = 'suggest_again'
            if args.action == 'destination_selection' and not request.destination.city:
                raise InvalidTripOutput('Select an issued option or specify a destination city')
            return await consult(context, request, action, self.graph.components.destination_agent, available)
        if context.consultation:
            # An offer issued before planning has no graph question to close.
            return await self.run(request, current_date=context.current_date, trip_id=context.trip_id,
                from_chat=True, requested_action=args.action, destination_action=action,
                consultation=context.consultation, answer_raw=context.content,
                user_changed_fields=[c.path for c in args.changes])
        try:
            return await self.run(request, current_date=context.current_date, previous=context.previous,
                trip_id=context.trip_id, request_id=context.request_id, workflow_id=context.workflow_id,
                episode_id=question.episode_id if question else context.episode_id,
                question_id=question.question_id if question else None, answer=answer, answer_raw=context.content,
                expected_transitions=context.expected_transitions, from_chat=True, requested_action=args.action,
                destination_action=action, user_changed_fields=[c.path for c in args.changes])
        except StaleTurn as exc:
            if planning_answer is None:
                raise
            raise InvalidTripOutput(str(exc)) from exc


class DestinationFailure(Exception):
    """Roll back the tool transaction without asking the orchestrator to fix Agent A."""


class PlanTripTool:
    """A fresh binding per turn. Retain the authoritative result outside the model."""
    def __init__(self, service, context, *, available=None):
        self.service = service
        self.context = context
        self.turn = None
        self.result = None
        self.needs_item_number = False
        self.available = available

    async def recommend(self, args: RecommendDestinationArgs) -> PlanTripResult:
        context = self.context
        try:
            request = apply_changes(context.update_base(), args, current_date=context.current_date, model_patch=True)
            request = recommendation_request(request, current_date=context.current_date)
            request.meta.raw_prompt = context.content
            if any(c.path == 'destination.city' and c.decision == 'SPECIFIED' for c in args.changes):
                raise ValueError('Use destination_selection for an explicit city')
            self.turn = await consult(context, request, args.destination_action,
                self.service.graph.components.destination_agent,
                await self.service.graph.components.destination_agent.available_areas(),
                ranking=AreaRanking(ranked_areas=args.ranked_areas))
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            self.turn = TurnResult(context.request, error='INVALID_ANSWER', planning=False,
                                   consultation=context.consultation)
            self.result = PlanTripResult(status='FAILED', validation_error=str(exc), error_code=self.turn.error)
            return self.result
        except ApplicationError as exc:
            self.turn = TurnResult(context.request, error=exc.code, planning=False, consultation=context.consultation)
        self.result = project_result(self.turn)
        return self.result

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
                    turn = await self.service.update(context, args, available=self.available)
                    if (turn.run and turn.run.state.status == 'failed' and turn.run.errors
                            and turn.run.errors[-1].step == 'destination_agent'
                            and turn.run.errors[-1].code in {'llm_output_invalid', 'external_api_error'}):
                        raise DestinationFailure(turn.run.errors[-1].code)
                    if turn.error == 'INVALID_ANSWER':
                        # The graph can detect a conflict after staging a checkpoint.
                        # Keep the previous snapshot and its revision intact on rejection.
                        raise InvalidAnswer('The workflow rejected this answer')
            except DestinationFailure as exc:
                self.turn = TurnResult(context.request, run=context.previous, error=str(exc))
                self.result = PlanTripResult(status='FAILED', error_code=self.turn.error)
                return self.result
            except ApplicationError as exc:
                if self.available is None or args.action not in {
                        'destination_selection', 'destination_recommendation', 'selection_delegation'}:
                    raise
                turn = TurnResult(context.request, error=exc.code, planning=False, consultation=context.consultation)
            except InvalidAnswer as exc:
                log_execution(step='plan_trip', event_type='answer.update', phase='rejected',
                    result={'reason_code': 'INVALID_ANSWER', 'previous_snapshot_retained': True,
                            'question_id': context.question.question_id if context.question else None}, error=str(exc))
                turn = TurnResult(context.request, run=context.previous, error='INVALID_ANSWER')
                if isinstance(exc, InvalidTripOutput):
                    validation_error = str(exc)
        self.turn = turn
        self.result = project_result(turn)
        self.result.validation_error = validation_error
        return self.result
