"""Bind validated answers to the issued question and preserve constraints."""
from copy import deepcopy
from uuid import uuid4
import re

from shared.contracts import AnswerHistory, CHILD_AGES_FIELD, TRIP_COLLECTION_FIELDS, TripRequest
from ai.logging import log_execution


class InvalidAnswer(ValueError):
    """An unaccepted response leaves the issued question open."""


def is_unknown_reply(raw):
    from ai.agents.destination.resolution import normalized_text
    return normalized_text(raw).strip(' .!?') in {
        'chua biet', 'khong biet', 'minh chua biet', 'toi chua biet',
        'minh khong biet', 'toi khong biet', 'chua ro', 'chua chac',
    }


def ambiguous_unknown(question, raw):
    """A bare refusal cannot identify a field in a numbered group."""
    return len(question.items) > 1 and is_unknown_reply(raw)


_MARKER = re.compile(r'(?:^|[,;\n]\s*|\s+)(?:câu\s+)?(\d+)(?:\.\s+|\)\s*|:(?!\d{2}\b)\s*)', re.I)
_AGE_LIST = re.compile(r'\d{1,2}(?:\s*tuổi)?(?:\s*(?:,|và)\s*\d{1,2}(?:\s*tuổi)?)*', re.I)
_COUNT_LABELS = {'travelers.adults': 'người lớn', 'travelers.children': 'trẻ em'}


def exact_trip_answer(context):
    """Bind a complete, literal reply to a referenced trip question or defer the entire turn."""
    from ai.schemas.trip_tools import PlanTripArgs
    q = context.question
    if (not q or q.kind != 'trip_request' or not q.items or context.answer is not None
            or context.question_id != q.question_id or context.episode_id != q.episode_id
            or not context.previous.itinerary_requested or context.previous.state.status != 'clarifying'
            or q.constraint_proposal or q.options):
        return None
    raw = context.content.strip()
    if ambiguous_unknown(q, raw):
        # PlanTripTool repeats the same question without consuming another round.
        return PlanTripArgs(action='itinerary_planning', changes=[])
    items = {i.no: i.fields[0] for i in q.items if len(i.fields) == 1}
    markers = list(_MARKER.finditer(raw))
    if markers:
        if markers[0].start() or len(markers) > len(items):
            return None
        parts = []
        for index, marker in enumerate(markers):
            if marker[1] not in {'1', '2', '3'}:
                return None
            end = markers[index + 1].start() if index + 1 < len(markers) else len(raw)
            parts.append((int(marker[1]), raw[marker.end():end].strip(' ,;\n')))
    elif len(q.items) == 1:
        parts = [(1, raw)]
    else:
        # An unnumbered count must identify the traveler category explicitly.
        parts = []
        for body in re.split(r'[,;\n]', raw):
            matches = [no for no, path in items.items() if path in _COUNT_LABELS
                       and body.strip().casefold().endswith(_COUNT_LABELS[path])]
            if len(matches) != 1:
                return None
            parts.append((matches[0], body.strip()))
    changes, bindings = [], []
    seen = set()
    for no, body in parts:
        path = items.get(no)
        if path not in (*TRIP_COLLECTION_FIELDS, CHILD_AGES_FIELD) or path in seen:
            return None
        seen.add(path)
        if is_unknown_reply(body):
            value, decision = 'null', 'DECLINED'
        elif path in _COUNT_LABELS:
            count = re.fullmatch(r'(0|[1-9][0-9]{0,2})(?:\s+' + _COUNT_LABELS[path] + r')?', body, re.I)
            if not count:
                return None
            value, decision = count[1], 'SPECIFIED'
        elif path == CHILD_AGES_FIELD:
            ages = [int(age) for age in re.findall(r'\d+', body)] if _AGE_LIST.fullmatch(body) else []
            if len(ages) != context.request.travelers.children or any(age > 17 for age in ages):
                return None
            value, decision = str(ages), 'SPECIFIED'
        else:
            return None
        changes.append(dict(path=path, value_json=value, decision=decision))
        bindings.append(dict(item_no=no, paths=[path], evidence=body))
    return PlanTripArgs(action='itinerary_planning', changes=changes, bindings=bindings)


def validate_bindings(question, args, raw):
    """Check model associations against issued items, not the order of a reply."""
    if question is None:
        if args.bindings or args.selected_option_id or args.proposal_response:
            raise InvalidAnswer('No active question. Omit bindings, selected_option_id and proposal_response. '
                                'Keep any explicit trip edits in changes.')
        return
    question.require_actionable()
    items = {i.no: set(i.fields) for i in question.items} or {1: set(question.fields)}
    changes = {change.path: change for change in args.changes}
    supported_paths = set(changes)
    if question.kind == 'destination_choice' and args.selected_option_id is not None:
        if not any(option.option_id == args.selected_option_id for option in question.options):
            raise InvalidAnswer('selected_option_id must belong to the active destination options')
        supported_paths.add('destination.city')
    seen = set()
    # Keep dates and decimal prices intact. Also accept "Câu 2:0" and "3)0".
    markers = list(_MARKER.finditer(raw)) if len(items) > 1 else []
    numbered = {}
    for index, match in enumerate(markers):
        no = int(match[1])
        if no not in items or no in numbered:
            raise InvalidAnswer('Unknown or repeated item number')
        end = markers[index + 1].start() if index + 1 < len(markers) else len(raw)
        numbered[no] = (raw[match.start():end].strip(' ,;\n'), raw[match.end():end].strip(' ,;\n'))
    # A trip reply can volunteer other collection facts in the same quote.
    # Reserve every issued field (including its alternatives) for its own item.
    extras = set()
    if question.kind == 'trip_request' and not question.constraint_proposal:
        extras = set(TRIP_COLLECTION_FIELDS) - set(question.fields)
        if 'preferences.interests' in changes and 'preferences.interests' not in question.fields:
            extras.add('preferences.taxonomy_interests')
        if 'trip.end_date' not in question.fields:
            extras.add('trip.duration_days')
        if 'budget.amount' not in question.fields:
            extras.add('budget.currency')
        extras.difference_update(question.fields)

    def related(paths):
        fields = set(paths)
        if 'trip.end_date' in fields:
            fields.add('trip.duration_days')
        if 'trip.duration_days' in fields:
            fields.add('trip.lodging_nights')
        if fields & {'trip.start_date', 'trip.end_date'}:
            fields.add('trip.timing_note')
        if 'destination.selection_mode' in fields:
            fields.add('destination.city')
        if 'preferences.interests' in fields:
            fields.add('preferences.taxonomy_interests')
        if 'travelers.children' in fields:
            fields.add(CHILD_AGES_FIELD)
        if question.kind == 'trip_request' and 'budget.amount' in fields:
            fields.add('budget.currency')
        return fields

    item_fields = {no: related(paths) - (set(question.fields) - paths) for no, paths in items.items()}
    reserved_fields = set().union(*item_fields.values())
    bound_paths = set()
    for binding in args.bindings:
        no = binding.item_no
        fields = item_fields.get(no, set())
        anchors = (fields - {'trip.timing_note', 'trip.lodging_nights', 'budget.currency',
                             'preferences.taxonomy_interests', CHILD_AGES_FIELD}) | items.get(no, set())
        source, body = numbered.get(no, ('', '') if numbered else (raw, raw))
        # A verbatim quote may include the item number and stop before an
        # additional preference in the same item. The number alone is not evidence.
        includes_prefix = (numbered and source.startswith(binding.evidence)
                           and len(binding.evidence.rstrip()) > len(source) - len(body))
        paths = set(binding.paths)
        allowed = fields | (extras - reserved_fields) if fields.intersection(TRIP_COLLECTION_FIELDS) else fields
        if (not paths & anchors or not paths <= allowed & supported_paths or paths & bound_paths
                or ('preferences.taxonomy_interests' in paths and 'preferences.interests' not in paths)):
            raise InvalidAnswer(
                f'Item {no} must bind an issued field from {sorted(fields)}. '
                'Use paths from changes only, once each. Bind other issued fields to their '
                'own items and keep extra facts in changes. Retry plan_trip with corrected bindings.')
        if (no in seen or not body
                or binding.evidence not in source
                or (binding.evidence not in body and body not in binding.evidence and not includes_prefix)):
            raise InvalidAnswer(f'Binding item {no} evidence must match the current user message for that item')
        if numbered and body.isdecimal():
            for path in paths & {'travelers.adults', 'travelers.children', 'trip.duration_days'}:
                if changes[path].value_json.strip() != body:
                    raise InvalidAnswer('The supplied count differs from the numbered answer')
        bound_paths.update(paths)
        seen.add(no)
    if len(items) > 1:
        if raw.strip().isdigit():
            raise InvalidAnswer('Unqualified number in a multiple question turn')
        required = set(question.fields)
        if 'trip.end_date' in required:
            required.add('trip.duration_days')
        if (changes.keys() & required) - bound_paths:
            raise InvalidAnswer('Missing evidence for a grouped answer')


def proposal_decision(question, raw, proposed, supplied):
    """Only a trusted answer envelope or an unambiguous reply may confirm a proposal."""
    from ai.agents.destination.resolution import normalized_text
    proposal = question.constraint_proposal if question else None
    if proposed and (not proposal or proposed.proposal_id != proposal.proposal_id):
        raise InvalidAnswer('Stale proposal')
    if not proposal:
        return None
    decision = supplied.constraint_confirmed if supplied else None
    if decision is None:
        text = normalized_text(raw).strip(' .!')
        if text in {'dong y', 'minh dong y', 'toi dong y', 'co', 'xac nhan', 'yes'}:
            decision = True
        elif text in {'khong', 'khong dong y', 'tu choi', 'no'}:
            decision = False
    if decision is None or (proposed and proposed.confirmed != decision):
        raise InvalidAnswer('Explicit proposal confirmation required')
    return decision


def selected_option(raw, question):
    """Exact IDs, ranks and city names need no model interpretation."""
    from ai.agents.destination.resolution import normalized_text
    if question is None or question.kind != 'destination_choice':
        return None
    raw = (raw or '').strip()
    direct = next((o.option_id for o in question.options if o.option_id == raw), None)
    if direct:
        return direct
    text = normalized_text(raw).strip(' .!')
    choice = re.sub(r'^(?:(?:minh|toi) )?(?:chon|chot) ', '', text)
    if question.items and re.fullmatch(r'[a-z][)]?', choice):
        options = sorted(question.options, key=lambda option: option.rank)
        index = ord(choice[0]) - ord('a')
        if index < len(options):
            return options[index].option_id
    rank = re.fullmatch(r'(?:so |phuong an |lua chon )?(\d+)', choice)
    matches = [o for o in question.options if (rank and o.rank == int(rank[1]))
               or choice == normalized_text(o.city)]
    return matches[0].option_id if len(matches) == 1 else None


def read_path(data, path):
    for part in path.split('.'):
        data = data[int(part)] if isinstance(data, list) else data[part]
    return data


def write_path(data, path, value):
    parts = path.split('.')
    node = data
    for part in parts[:-1]:
        node = node[int(part)] if isinstance(node, list) else node[part]
    node[int(parts[-1]) if isinstance(node, list) else parts[-1]] = deepcopy(value)


def option_request(request, question, selected, *, previous=None):
    option = next((o for o in question.options if o.option_id == selected), None)
    if option is None:
        raise InvalidAnswer('Option does not belong to the issued snapshot')
    data = request.model_dump()
    # Once chosen, the candidate becomes an exact user constraint to verify.
    data['destination'].update(city=option.city, province=option.province, country=option.country,
        selection_intent='EXPLICIT', selection_mode='explicit',
        selection_authority='USER', destination_source='USER',
        selection_provenance=dict(source='user', evidence='Selected option ' + option.option_id,
            episode_id=question.episode_id, question_id=question.question_id))
    data['meta']['field_sources'].update({'destination.city': 'user', 'destination.selection_mode': 'user'})
    data['meta']['field_decisions'].update({'destination.city': 'SPECIFIED', 'destination.selection_mode': 'SPECIFIED'})
    return TripRequest.model_validate(data)


def accept_answer(previous, parsed, question, raw, supplied=None, *, destination_action='none',
                  user_changed_fields=(), allow_asked_time_edit=False):
    question.require_actionable()
    selected = supplied.selected_option_id if supplied else (
        raw.strip() if question.kind == 'destination_choice'
        and raw.strip() in {o.option_id for o in question.options} else None)
    if selected:
        if supplied is None:
            raise InvalidAnswer('Option response requires the exact issued question identity')
        parsed = option_request(parsed, question, selected, previous=previous)
        # The resolver subsequently validates this exact option region.
    before, data = previous.model_dump(mode='json'), parsed.model_dump(mode='json')
    time_edits = []
    if allow_asked_time_edit and question.kind == "trip_request":
        daily_field = r"daily_preferences\.\d+\.(?:activity_start|activity_end|return_by|rest_minutes)"
        time_edits = [path for path in question.fields if data["meta"]["field_sources"].get(path) == "user"
                      and (path in {"trip.arrival.datetime", "trip.departure.datetime"} or re.fullmatch(daily_field, path))]
    # A direct user edit can refine a suggestion without accepting a proposal
    # invented by the agent. A specific active proposal still needs confirmation.
    changed = any(before[group] != data[group] for group in (
        'trip', 'travelers', 'budget', 'preferences', 'daily_preferences', 'must_do',
        'additional_constraints'))
    if question.kind == 'destination_choice' and destination_action == 'none' and changed:
        destination_action = 'refine'
    proposal = question.constraint_proposal
    confirmed = supplied.constraint_confirmed if supplied else None
    # Fields left out of a dumped request while they hold their default.
    empty = {"omitted_meals": None, "allow_restaurant_repeats": False}
    if proposal:
        if supplied is None or supplied.confirmed_proposal_id != proposal.proposal_id or confirmed is None:
            raise InvalidAnswer('Explicit confirmation of the specific proposal is required')
        for path in proposal.fields:
            current = before.get(path, empty[path]) if path in empty else read_path(before, path)
            if current != proposal.current_values[path]:
                raise InvalidAnswer('Constraint proposal is stale')
            if path in {'meta', 'destination'} or path.startswith((
                    'meta.', 'destination.selection_', 'destination.destination_source')):
                raise InvalidAnswer('Proposal cannot change authority or provenance')
            value = proposal.proposed_values[path] if confirmed else proposal.current_values[path]
            if value is None and path in empty:
                value = []
            write_path(data, path, value)
            if confirmed:
                data['meta']['field_sources'][path] = 'user'
                data['meta']['field_confidences'].pop(path, None)
            if path in TRIP_COLLECTION_FIELDS:
                if confirmed:
                    data['meta']['field_decisions'][path] = 'DECLINED' if value is None else 'SPECIFIED'
                else:
                    for key in ('field_decisions', 'field_sources', 'field_confidences'):
                        data['meta'][key].pop(path, None)
                        if path in before['meta'].get(key, {}):
                            data['meta'][key][path] = before['meta'][key][path]
    if supplied:
        for path in supplied.declared_unknown_fields:
            if path in TRIP_COLLECTION_FIELDS:
                write_path(data, path, None)
                data['meta']['field_decisions'][path] = 'DECLINED'
                data['meta']['field_sources'][path] = 'user'
                data['meta']['field_confidences'].pop(path, None)
            elif path == CHILD_AGES_FIELD:
                data['meta']['field_decisions'][path] = 'DECLINED'
                data['meta']['field_sources'][path] = 'user'
    protected = ['trip.start_date', 'trip.end_date', 'trip.duration_days', 'trip.arrival',
        'trip.departure', 'travelers.adults', 'travelers.children', 'destination.must_visit',
        'destination.avoid_places', 'must_do', 'additional_constraints', 'daily_preferences',
        'budget.amount', 'budget.currency', 'budget.scope', 'budget.includes', 'budget.excludes',
        'budget.flexibility', 'budget.max_overrun_percent']
    for path in protected:
        old = read_path(before, path)
        if time_edits and path in {"trip.arrival", "trip.departure", "daily_preferences"}:
            allowed = deepcopy(before)
            for field in time_edits:
                if field.startswith(path + "."):
                    write_path(allowed, field, read_path(data, field))
            old = read_path(allowed, path)
        if old is not None and old != read_path(data, path) and not (
                proposal and confirmed and path in proposal.fields) and not (
                any(changed_path == path or changed_path.startswith(path + '.')
                    for changed_path in user_changed_fields)) and not (
                question.kind in {'trip_request', 'destination_info', 'destination_choice'}
                and path in TRIP_COLLECTION_FIELDS
                and data['meta']['field_sources'].get(path) == 'user'
                and data['meta']['field_decisions'].get(path) in {'DECLINED', 'SPECIFIED'}) and not (
                path == 'trip.duration_days'
                and data['meta']['field_sources'].get(path) == 'inferred'
                and any(read_path(before, date_path) != read_path(data, date_path)
                        for date_path in ('trip.start_date', 'trip.end_date'))):
            raise InvalidAnswer('Changing an existing constraint requires the specific confirmed proposal')
    parsed = TripRequest.model_validate(data)
    resolved, unknown = [], []
    for path in question.fields:
        try:
            value = read_path(data, path)
        except (KeyError, TypeError, IndexError, ValueError):
            continue
        if path in TRIP_COLLECTION_FIELDS:
            if parsed.meta.field_decisions[path] == 'SPECIFIED' and (
                    path != 'preferences.pace' or not parsed.should_ask(path)):
                resolved.append(path)
            elif parsed.meta.field_decisions[path] == 'DECLINED':
                unknown.append(path)
        elif path == CHILD_AGES_FIELD:
            if not parsed.travelers.missing_child_ages:
                resolved.append(path)
            elif not parsed.should_ask(path):
                unknown.append(path)
        elif value is not None and value != '':
            resolved.append(path)
        elif (parsed.meta.field_decisions.get(path) in {'UNKNOWN', 'FLEXIBLE', 'AI_DECIDE', 'NO_PREFERENCE', 'DEFERRED'}
              or supplied and path in supplied.declared_unknown_fields
              or path == 'destination.city' and parsed.destination.selection_intent == 'USER_UNKNOWN'):
            unknown.append(path)
    update = None
    if question.kind == 'destination_choice' and not selected:
        d = parsed.destination
        if d != previous.destination and (
                d.selection_authority in {'USER', 'AGENT', 'SYSTEM'} or d.selection_intent == 'USER_UNKNOWN'):
            update = d
        elif 'destination.city' not in unknown and destination_action == 'none':
            raise InvalidAnswer('Response is neither an option nor a parser-confirmed destination update')
    answer = AnswerHistory(round=question.round, kind=question.kind,
        asked_fields=question.fields, question=question.question, answer_raw=raw,
        resolved_fields=resolved, declared_unknown_fields=unknown,
        answer_id=supplied.answer_id if supplied else uuid4(),
        episode_id=question.episode_id, question_id=question.question_id,
        selected_option_id=selected, destination_update=update, destination_action=destination_action,
        confirmed_proposal_id=supplied.confirmed_proposal_id if supplied else None,
        constraint_confirmed=confirmed)
    answer.validate_for(question)
    log_execution(step='answer_binding', event_type='answer.accepted', phase='validated',
        result={'question_id': question.question_id, 'episode_id': question.episode_id,
                'resolved_fields': resolved, 'declared_unknown_fields': unknown,
                'unanswered_fields': [p for p in question.fields if p not in resolved + unknown],
                'answer': answer, 'persistence_status': 'not_committed'})
    if parsed.destination.selection_authority is not None and any(
            path.startswith('destination.') and path not in {'destination.must_visit', 'destination.avoid_places'}
            for path in question.fields):
        data = parsed.model_dump()
        provenance = data['destination']['selection_provenance'] or dict(source='user', evidence=raw)
        provenance.update(episode_id=question.episode_id, question_id=question.question_id)
        data['destination']['selection_provenance'] = provenance
        parsed = TripRequest.model_validate(data)
    return parsed, answer
