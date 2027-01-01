"""Chat binding for the shared planning workflow."""
from contextlib import nullcontext

from ai.logging import log_execution
from ai.workflows.clarification.clarification_answers import InvalidAnswer, ambiguous_unknown
from ai.workflows.date_normalization import InvalidCalendarDate
from ai.workflows.turns import TurnResult
from ai.schemas.trip_tools import PlanTripArgs, PlanTripResult, RecommendDestinationArgs
from ai.tools.destination.recommend_destination import recommend_destination
from ai.tools.itinerary.result import project_result
from ai.workflows.planning.service import InvalidTripOutput
from shared.errors import ApplicationError


class DestinationFailure(Exception):
    """Roll back the tool transaction without asking the orchestrator to fix Agent A."""


class PlanTripTool:
    """A fresh binding per turn. Retain the authoritative result outside the model."""
    def __init__(self, service, context, *, available=None, showcase=None):
        self.service = service
        self.context = context
        self.turn = None
        self.result = None
        self.needs_item_number = False
        self.available = available
        self.showcase = showcase
        self.previous_itinerary_id = context.previous.state.artifacts.itinerary_id if context.previous else None

    async def _enrich(self, turn, args):
        if self.showcase is not None:
            try:
                await self.showcase.enrich(turn, args)
            except Exception as exc:
                code = getattr(exc, 'code', 'DESTINATION_ADVICE_FAILED')
                log_execution(step='destination.showcase', event_type='destination.presentation', phase='failed',
                              error=code, result={'previous_snapshot_retained': True, 'type': type(exc).__name__})
                raise DestinationFailure(code) from exc

    def _destination_failure(self, error):
        self.turn = TurnResult(self.context.request, run=self.context.previous, planning=False,
                              consultation=self.context.consultation, error=str(error))
        self.result = PlanTripResult(status='FAILED', error_code=self.turn.error)
        return self.result

    async def recommend(self, args: RecommendDestinationArgs) -> PlanTripResult:
        # Both planning and destination tools retain the latest authoritative
        # turn in this per-turn binding for the response router and read_result.
        turn, result = await recommend_destination(
            self.context, self.service.graph.components.destination_agent, args, next_trip=self.service.next_trip)
        try:
            await self._enrich(turn, args)
        except DestinationFailure as exc:
            return self._destination_failure(exc)
        self.turn, self.result = turn, result
        return self.result

    async def execute(self, args: PlanTripArgs) -> PlanTripResult:
        context = self.context
        if args.action == 'destination_selection' and context.previous is None and context.consultation is None:
            return PlanTripResult(
                status='BLOCKED',
                error_code='NO_ACTIVE_DESTINATION_CONTEXT',
                validation_error='destination_selection requires an existing trip or destination consultation. '
                                 'Reconsider the request in context. Ask what the user wants if unclear.',
            )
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
                    await self._enrich(turn, args)
                turn.planning_turn = bool(turn.planning and turn.run and turn.run.itinerary_requested)
            except DestinationFailure as exc:
                return self._destination_failure(exc)
            except ApplicationError as exc:
                if self.available is None or args.action not in {
                        'destination_selection', 'destination_recommendation', 'selection_delegation'}:
                    raise
                turn = TurnResult(context.request, error=exc.code, planning=False, consultation=context.consultation)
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
        turn.itinerary_card = self.result.status == 'COMPLETED' and (
            args.action == 'read_result' or turn.run.state.artifacts.itinerary_id != self.previous_itinerary_id)
        return self.result
