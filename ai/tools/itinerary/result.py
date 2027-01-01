"""Project authoritative planning and consultation results for the model."""
import json

from ai.workflows.destination.response import trip_facts
from ai.workflows.planning.planning_handoff import PlanningHandoff
from ai.schemas.trip_tools import PlanTripResult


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


def _day_label(day):
    return str(day.date) if day.date else f'Ngày {day.day} · chưa cung cấp'


def without_schedule(facts, itinerary):
    """Drop the daily rows that project_result adds and keep every other fact."""
    rows = {_day_label(day) for day in itinerary.days}
    return {key: value for key, value in facts.items() if key not in rows}


def project_result(turn):
    """Project trusted facts, never the raw graph or the solver's unaccepted attempt."""
    run = turn.run
    if turn.next_trip_offer is not None:
        return PlanTripResult(status='NEXT_TRIP_OFFER')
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
    if turn.edit_failure is not None:
        # The accepted itinerary is active again. Report why the edit was not applied.
        result.status, result.error_code = 'BLOCKED', turn.edit_failure.code
        result.blockers = [turn.edit_failure.explanation]
        result.accepted_itinerary_id = str(state.artifacts.itinerary_id)
        return result
    if run.planning_failure_code is not None:
        result.facts['planning_failure_code'] = run.planning_failure_code
    if run.preference_offer_id is not None:
        result.status = 'PREFERENCE_SUGGESTIONS'
    elif run.pending_questions:
        result.status = 'NEEDS_INPUT'
    elif turn.error:
        result.status = 'BLOCKED'
    elif state.status == 'failed':
        result.status = 'FAILED'
        result.error_code = run.errors[-1].code if run.errors else 'PLANNING_FAILED'
    elif run.planning_outcome == 'error':
        result.status = 'FAILED'
        result.error_code = run.planning_failure_code or 'PLANNING_FAILED'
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
                result.facts[_day_label(day)] = ', '.join(parts)
            # Two stops behind the same cable car carry the same note.
            result.warnings = list(dict.fromkeys(w.message[:300] for w in validation.warnings))[:10]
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
