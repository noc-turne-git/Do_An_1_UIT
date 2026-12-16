"""Extract and merge user requirements; lifecycle and issuance belong to Graph."""
import json
from copy import deepcopy
from datetime import datetime
from typing import Literal

from pydantic import Field, ValidationError
from shared.contracts import Model, TripRequest
from ai.agents.contracts import AgentContext, AgentDefinition, AgentStatus, ExecutionLimits
from ai.agents.runtime.factory import create_agent_harness
from ai.orchestration.date_normalization import DATE_PATHS, normalize_trip_dates
from ai.agents.destination.catalog import area_key
from ai.orchestration.destination_timezone import VIETNAM_TIMEZONE, timezone_or_none
from ai.logging import log_execution

DECISIONS = Literal['UNKNOWN', 'FLEXIBLE', 'AI_DECIDE', 'NO_PREFERENCE', 'DEFERRED', 'SPECIFIED']
LABELS = {
    'destination.selection_mode': 'Bạn muốn đi đâu, hay muốn AI chọn điểm đến?',
    'destination.city': 'Bạn muốn đến thành phố nào?',
    'trip.start_date': 'Bạn dự định khởi hành ngày nào?',
    'trip.end_date': 'Bạn đi đến ngày nào hoặc trong bao nhiêu ngày?',
    'travelers.adults': 'Có bao nhiêu người lớn? Mình cần số người thực tế để tính chuyến đi.',
    'travelers.children': 'Có bao nhiêu trẻ em (nếu không có, bạn cho mình biết nhé)?',
    'budget.amount': 'Ngân sách dự kiến là bao nhiêu, hay bạn muốn AI đề xuất?',
    'budget.scope': 'Ngân sách dành cho cả nhóm hay mỗi người, tính theo ngày hay cả chuyến, gồm những khoản nào?',
    'preferences.interests': 'Bạn thích hoạt động gì, hay không có ưu tiên?',
    'preferences.pace': 'Bạn thích đi thư thả hay dày hoạt động?',
    'preferences.transport_modes': 'Bạn muốn di chuyển bằng gì, hay để AI chọn?',
}
DELEGABLE = {'destination.selection_mode', 'destination.city', 'trip.start_date', 'trip.end_date',
             'budget.amount', 'budget.scope', 'preferences.interests', 'preferences.pace',
             'preferences.transport_modes'}
DESTINATION_SELECTION_PATHS = frozenset({'destination.selection_mode', 'destination.city'})
NON_NULL_COLLECTION_FIELDS = frozenset({
    'destination.candidate_cities', 'destination.preferred_areas', 'destination.must_visit',
    'destination.avoid_places', 'travelers.children_ages', 'budget.includes', 'budget.excludes',
    'daily_preferences', 'must_do', 'additional_constraints',
})


def empty_request():
    return TripRequest.model_validate(dict(
        destination=dict(selection_mode=None, city=None, province=None, country=None,
                         candidate_cities=[], preferred_areas=[], must_visit=[], avoid_places=[]),
        trip=dict(start_date=None, end_date=None, duration_days=None, timezone=None,
                  arrival=dict(datetime=None, location=None), departure=dict(datetime=None, location=None)),
        travelers=dict(adults=None, children=None, children_ages=[]),
        budget=dict(amount=None, currency='VND', scope=None, includes=[], excludes=[],
                    flexibility='unspecified', max_overrun_percent=0),
        preferences=dict(interests=None, pace=None, transport_modes=None),
        daily_preferences=[], must_do=[], additional_constraints=[],
        meta=dict(raw_prompt='', field_sources={'budget.currency': 'default'}, field_confidences={}),
        missing_fields=[]))


class Change(Model):
    path: str
    value_json: str  # JSON scalar/list/object; validated against TripRequest after merge.
    decision: DECISIONS


class FollowUp(Model):
    fields: list[str] = Field(min_length=1)
    question: str = Field(min_length=1, max_length=1000)


class ParserOutput(Model):
    intent: Literal['conversation', 'travel_advice', 'trip_planning'] = 'trip_planning'
    summary: str = Field(min_length=1, max_length=4000)
    changes: list[Change]
    questions: list[FollowUp] = Field(default_factory=list)
    conflicting_input: bool = False


from ai.prompts.request_parser import PROMPT



def apply_changes(previous, output, *, current_date=None):
    payload = deepcopy(previous.model_dump(mode='json'))
    payload['meta'].setdefault('field_decisions', {})
    date_updates = {}
    destination_changes = {}
    for change in output.changes:
        parts = change.path.split('.')
        if parts[0] in {'meta', 'missing_fields', 'schema_version'}:
            raise ValueError('Protected parser path')
        if len(parts) == 1 and parts[0] in {'destination', 'trip', 'travelers', 'budget', 'preferences'}:
            raise ValueError('Update individual fields to preserve previous answers')
        node = payload
        for part in parts[:-1]:
            node = node[int(part)] if isinstance(node, list) and part.isdecimal() else node[part]
        if parts[-1] not in node:
            raise ValueError('Unknown parser path')
        value = json.loads(change.value_json)
        if change.decision != 'SPECIFIED' and value is not None:
            raise ValueError('Undecided fields cannot contain invented values')
        if change.path == 'trip.timezone' and value is not None and not timezone_or_none(value):
            # Invalid model/user text cannot erase a valid saved timezone.
            continue
        # Deferring a destination-selection answer is intentionally a no-op for
        # the current selection state.  In particular, do not erase an existing
        # selection_mode merely because the user wants to settle it later.
        preserve_destination_selection = (
            change.path in DESTINATION_SELECTION_PATHS and change.decision == 'DEFERRED'
        )
        if change.path in DATE_PATHS:
            date_updates[change.path] = value
        # Some collection-valued schema fields (for example preferred_areas)
        # are not nullable, so retain their current list while recording a
        # non-specific decision in metadata.
        elif not preserve_destination_selection and not (
                change.path in NON_NULL_COLLECTION_FIELDS and change.decision != 'SPECIFIED' and value is None):
            node[parts[-1]] = value
        if change.path in DESTINATION_SELECTION_PATHS:
            destination_changes[change.path] = (change.decision, value)
        payload['meta']['field_decisions'][change.path] = change.decision
        payload['meta']['field_sources'][change.path] = 'user'
        payload['meta']['field_confidences'].pop(change.path, None)
        if change.path == 'daily_preferences' and isinstance(value, list):
            # Planner reads leaf provenance to distinguish hard windows from defaults.
            previous_by_day = {day.day: (index, day.model_dump(mode='json'))
                               for index, day in enumerate(previous.daily_preferences)}
            for key in ('field_sources', 'field_decisions', 'field_confidences'):
                metadata = payload['meta'][key]
                old = {path: metadata.pop(path) for path in list(metadata)
                       if path.startswith('daily_preferences.')}
                for index, day in enumerate(value):
                    if not isinstance(day, dict) or type(day.get('day')) is not int:
                        continue  # TripRequest validates malformed values below.
                    old_index, old_day = previous_by_day.get(day['day'], (None, {}))
                    for field, current in day.items():
                        if field == 'day' or current is None:
                            continue
                        prior = f'daily_preferences.{old_index}.{field}'
                        path = f'daily_preferences.{index}.{field}'
                        if old_day.get(field) == current and prior in old:
                            metadata[path] = old[prior]
                        elif key == 'field_sources':
                            metadata[path] = 'user'
    normalized = normalize_trip_dates(previous, date_updates, current_date=current_date)
    if normalized.conflicting:
        raise ValidationError.from_exception_data('TripRequest', [{
            'type': 'value_error', 'loc': ('trip',), 'input': payload['trip'],
            'ctx': {'error': ValueError('; '.join(issue.detail for issue in normalized.issues
                                                  if issue.reason == 'conflicting'))}}])
    payload['trip'].update(normalized.trip_fields())
    if not timezone_or_none(payload['trip']['timezone']):
        payload['trip']['timezone'] = None
    for issue in normalized.issues:
        if issue.reason == 'ambiguous':
            for path in issue.fields:
                payload['meta']['field_decisions'][path] = 'UNKNOWN'
    for path in normalized.derived_fields:
        payload['meta']['field_sources'][path] = 'inferred'
        payload['meta']['field_confidences'][path] = 1.0
        payload['meta']['field_decisions'][path] = 'SPECIFIED'
    if destination_changes:
        city = destination_changes.get('destination.city')
        mode = destination_changes.get('destination.selection_mode')
        decisions = {entry[0] for entry in destination_changes.values()}
        decision = ('AI_DECIDE' if 'AI_DECIDE' in decisions else
                    'FLEXIBLE' if 'FLEXIBLE' in decisions else
                    'NO_PREFERENCE' if 'NO_PREFERENCE' in decisions else
                    'UNKNOWN' if 'UNKNOWN' in decisions else None)
        if city and city[0] == 'SPECIFIED' and isinstance(city[1], str) and city[1].strip():
            if area_key(city[1]) != area_key(previous.destination.city or ''):
                for field, default in (('province', None), ('country', None), ('candidate_cities', [])):
                    path = 'destination.' + field
                    if not any(change.path == path for change in output.changes):
                        payload['destination'][field] = default
                        for key in ('field_sources', 'field_decisions', 'field_confidences'):
                            payload['meta'][key].pop(path, None)
            payload['destination'].update(selection_intent='EXPLICIT',
                selection_authority='USER', destination_source='user', selection_mode='explicit',
                selection_provenance=dict(source='user', evidence='destination.city=' + city[1]))
            payload['meta']['field_sources']['destination.selection_mode'] = 'user'
            payload['meta']['field_decisions']['destination.selection_mode'] = 'SPECIFIED'
        elif decision in {'UNKNOWN', 'FLEXIBLE', 'NO_PREFERENCE', 'AI_DECIDE'}:
            intent = {'UNKNOWN': 'USER_UNKNOWN', 'FLEXIBLE': 'ANY_DESTINATION',
                      'NO_PREFERENCE': 'ANY_DESTINATION', 'AI_DECIDE': 'DELEGATE_SELECTION'}[decision]
            authority = {'UNKNOWN': 'USER', 'FLEXIBLE': 'USER',
                         'NO_PREFERENCE': 'USER', 'AI_DECIDE': 'AGENT'}[decision]
            payload['destination'].update(selection_intent=intent,
                selection_authority=authority, destination_source=None,
                selection_mode='implicit' if decision != 'UNKNOWN' else 'ambiguous',
                selection_provenance=dict(source='user', evidence='destination:' + decision), city=None)
            if previous.destination.city:
                for field in ('province', 'country'):
                    path = 'destination.' + field
                    if not any(change.path == path for change in output.changes):
                        payload['destination'][field] = None
                        for key in ('field_sources', 'field_decisions', 'field_confidences'):
                            payload['meta'][key].pop(path, None)
            payload['meta']['field_sources']['destination.selection_mode'] = 'user'
            payload['meta']['field_decisions']['destination.selection_mode'] = decision
        elif 'DEFERRED' in decisions:
            # The metadata records that clarification was deferred, while the
            # policy remains exactly as it was before this turn.
            pass
        elif city and city[1] is None:
            payload['destination'].update(selection_intent='UNSPECIFIED',
                selection_authority=None, destination_source=None, selection_provenance=None)
        elif mode and mode[1] == 'implicit':
            # A parser's choice of resolve mode is not evidence of delegation.
            payload['destination'].update(selection_intent='UNSPECIFIED',
                selection_authority=None, destination_source=None, selection_provenance=None)
    payload['meta']['parser_status'] = 'clarifying'
    request = TripRequest.model_validate(payload)
    request.meta.parser_status = 'clarifying' if request.missing_fields else 'ready'
    return request


def applicable_followups(request, followups):
    """Keep at most three LLM questions relevant to still-missing fields.

    A model can include a compatible companion field (for example
    ``trip.duration_days`` alongside start/end dates).  The workflow narrows
    the field snapshot later; rejecting that wording here would discard a
    perfectly usable question.
    """
    questions, covered = [], set()
    for followup in followups:
        relevant_fields = set(followup.fields).intersection(request.missing_fields)
        if (relevant_fields and not covered.intersection(relevant_fields)
                and not all(request.meta.field_decisions.get(path) == 'DEFERRED'
                            and path in DELEGABLE for path in relevant_fields)):
            questions.append(followup)
            covered.update(relevant_fields)
            if len(questions) == 3:
                break
    return questions


async def parse_turn(settings, *, previous, content, history, request_id, conversation_id,
                     extraction_only=False, pending_question=None, workflow_context=None):
    from ai.orchestration.turns import ParsedTurn
    def result_value(value, reply, error, planning=True):
        return ParsedTurn(value, reply, error, planning) if extraction_only else (value, reply, error)
    timezone = timezone_or_none(previous.trip.timezone) or timezone_or_none(VIETNAM_TIMEZONE)
    timezone_name = timezone.key
    user_date = datetime.now(timezone).date()
    definition = AgentDefinition(name='chat_request_parser', description='Travelio conversation, travel advice and trip requirements',
        system_prompt=PROMPT, output_schema=ParserOutput,
        limits=ExecutionLimits(max_steps=1, max_tool_calls=0, max_retries=1,
            timeout=settings.llm_timeout_seconds * 2 + 2, llm_timeout=settings.llm_timeout_seconds))
    harness = create_agent_harness(definition, settings)
    try:
        log_execution(run_id=request_id, conversation_id=conversation_id, step='parser.extract',
            event_type='parser.input', phase='received', input={
                'content': content, 'conversation_history': history,
                'previous_request': previous, 'pending_question': pending_question,
                'workflow_context': workflow_context, 'current_date': user_date,
                'timezone': timezone_name, 'system_prompt': PROMPT})
        result = await harness.run(definition, AgentContext(request_id=request_id,
            conversation_id=conversation_id, input_data=dict(content=content, history=history,
                previous_request=previous.model_dump(mode='json'),
                pending_question=pending_question, workflow_context=workflow_context,
                trip_request_schema=TripRequest.model_json_schema(),
                current_date=user_date.isoformat(),
                timezone=timezone_name)))
        log_execution(run_id=request_id, conversation_id=conversation_id, step='parser.extract',
            event_type='parser.agent_output', phase='received',
            input={'content': content, 'previous_request': previous}, output=result)
        if result.status != AgentStatus.SUCCESS:
            return result_value(None, None, result.error.code if result.error else 'INVALID_PARSER_OUTPUT')
        if result.output.intent != 'trip_planning':
            # Casual conversation and advice must never alter the collected
            # requirements or trigger missing-field questions.
            return result_value(previous.model_copy(deep=True), result.output.summary, None, False)
        if result.output.conflicting_input:
            return result_value(None, None, 'CONFLICTING_INPUT')
        try:
            request = apply_changes(previous, result.output, current_date=user_date)
            log_execution(run_id=request_id, conversation_id=conversation_id, step='parser.apply_changes',
                event_type='parser.transformation', phase='completed',
                input={'previous_request': previous, 'parser_output': result.output,
                       'current_date': user_date}, output={'trip_request': request})
        except json.JSONDecodeError:
            return result_value(None, None, 'INVALID_PARSER_JSON')
        except ValidationError:
            return result_value(None, None, 'INVALID_TRIP_REQUEST')
        except (ValueError, KeyError, IndexError, TypeError):
            return result_value(None, None, 'INVALID_PARSER_CHANGE')
        if extraction_only:
            request.meta.raw_prompt = content
            return ParsedTurn(request, result.output.summary,
                              question_drafts=[question.model_dump() for question in
                                               applicable_followups(request, result.output.questions)])
        # Ask one actionable question per turn.  Remaining LLM questions are
        # alternatives, not text to concatenate into the reply.
        followups = applicable_followups(request, result.output.questions)
        questions = [followups[0].question] if followups else []
        covered = set(followups[0].fields) if followups else set()
        for path in request.missing_fields:
            if questions:
                break
            if path in covered:
                continue
            decision = request.meta.field_decisions.get(path)
            prefix = 'Nếu chưa biết, bạn có muốn AI đề xuất không? ' if decision == 'UNKNOWN' and path in DELEGABLE else ''
            if decision == 'DEFERRED' and path in DELEGABLE:
                continue
            questions.append(prefix + LABELS[path])
        if request.missing_fields and not questions:
            questions.append('Các thông tin để sau vẫn chưa chốt. Khi sẵn sàng, bạn có thể bổ sung hoặc cho phép AI quyết định nhé.')
        # Only ask for missing requirements; the API sends a separate full
        # trip summary once the collected request is ready.
        reply = questions[0] if request.missing_fields else result.output.summary
        return request, reply, None
    finally:
        close = getattr(harness.llm, 'aclose', None)
        if close:
            await close()
