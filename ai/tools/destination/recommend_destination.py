"""Validate a ranked destination recommendation against the catalog."""
from ai.agents.destination.agent import AreaRanking
from ai.workflows.destination.consultation import consult
from ai.workflows.request_updates import apply_changes, recommendation_request
from ai.workflows.turns import TurnResult
from ai.schemas.trip_tools import PlanTripResult, RecommendDestinationArgs
from ai.tools.itinerary.result import project_result
from shared.errors import ApplicationError


async def recommend_destination(context, catalog, args: RecommendDestinationArgs, *, next_trip=None) -> tuple[TurnResult, PlanTripResult]:
    try:
        request = apply_changes(context.update_base(), args, current_date=context.current_date, model_patch=True)
        request = recommendation_request(request, current_date=context.current_date)
        request.meta.raw_prompt = context.content
        if any(c.path == 'destination.city' and c.decision == 'SPECIFIED' for c in args.changes):
            raise ValueError('Use destination_selection for an explicit city')
        if next_trip is not None:
            offer = next_trip.prepare(context, request, action='destination_recommendation', args=args)
            if offer is not None:
                return offer, project_result(offer)
        turn = await consult(context, request, args.destination_action,
            catalog, await catalog.available_areas(),
            ranking=AreaRanking(ranked_areas=args.ranked_areas))
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        turn = TurnResult(context.request, error='INVALID_ANSWER', planning=False,
                          consultation=context.consultation)
        result = PlanTripResult(status='FAILED', validation_error=str(exc), error_code=turn.error)
        return turn, result
    except ApplicationError as exc:
        turn = TurnResult(context.request, error=exc.code, planning=False, consultation=context.consultation)
    result = project_result(turn)
    return turn, result

