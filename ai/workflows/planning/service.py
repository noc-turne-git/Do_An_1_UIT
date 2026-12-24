"""Planning service shared by chat, structured input and route continuation."""
from contextlib import nullcontext
from uuid import uuid4

from pydantic import ValidationError

from ai.agents.destination.catalog import area_key
from ai.logging import log_execution, trace_span
from ai.workflows.planning.answers import bind_planning_response
from ai.schemas.request_schema import InvalidTripValue
from ai.workflows.clarification.clarification_answers import (
    InvalidAnswer, option_request, validate_bindings, proposal_decision,
)
from ai.workflows.date_normalization import InvalidCalendarDate
from ai.workflows.destination.consultation import consult
from ai.workflows.request_updates import InvalidBudgetCategories, apply_changes, recommendation_request
from ai.workflows.turns import StaleTurn
from ai.schemas.itinerary_edits import EditInstructions
from ai.schemas.trip_tools import PlanTripArgs
from ai.workflows.planning.itinerary_edit import (
    bind_instructions, edit_patch, reference_conflicts, replacement_changes,
)
from ai.schemas.request_schema import InvalidTripValue
from ai.workflows.planning.answers import bind_planning_response
from ai.workflows.turns import StaleTurn
from shared.contracts import AnswerHistory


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
    def __init__(self, graph, *, next_trip=None):
        self.graph = graph
        self.next_trip = next_trip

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
        instructions = EditInstructions(keep=args.keep, replace=args.replace) if args.keep or args.replace else None
        editing = args.action == 'itinerary_modification' and bool(args.changes or instructions)
        if question and question.kind == 'planning_interaction' and context.answer is None and editing:
            # An explicit edit replaces the open question, as an unreferenced input does.
            question = None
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
        changed_paths = [c.path for c in args.changes]
        try:
            request = apply_changes(base, args, current_date=context.current_date, model_patch=True)
            if args.action == 'destination_recommendation':
                request = recommendation_request(request, current_date=context.current_date)
            plan = bind_instructions(context.previous, instructions) if instructions else None
            if plan is not None and plan.replacements:
                updates = replacement_changes(context.previous, request, plan)
                request = apply_changes(request, edit_patch(updates), current_date=context.current_date)
                changed_paths.extend(updates)
            if args.action == 'itinerary_modification' and (conflicts := reference_conflicts(request)):
                raise ValueError(f"required and avoided at the same time: {', '.join(conflicts)}")
        except ValidationError as exc:
            issues = exc.errors(include_url=False, include_context=False, include_input=False)
            detail = ' | '.join(f"{'.'.join(map(str, issue['loc']))}: {issue['msg']}" for issue in issues)
            raise InvalidTripOutput(detail) from exc
        except InvalidCalendarDate:
            raise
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
            if not decided and not instructions and request.model_dump(exclude={'meta'}) == base.model_dump(exclude={'meta'}):
                raise InvalidAnswer('No answer to the pending question')
        if context.consultation and answer and answer.selected_option_id:
            request = option_request(request, question, answer.selected_option_id)
        if self.next_trip is not None:
            offer = self.next_trip.prepare(context, request, action=args.action, args=args)
            if offer is not None:
                return offer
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
                destination_action=action, user_changed_fields=changed_paths,
                **({'edit_instructions': instructions} if instructions else {}))
        except StaleTurn as exc:
            if planning_answer is None:
                raise
            raise InvalidTripOutput(str(exc)) from exc
