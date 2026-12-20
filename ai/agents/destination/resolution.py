"""Canonical destination gates. Model output cannot grant decision authority."""
import re
import unicodedata

from shared.contracts import CandidateRegion, DestinationResult, TripRequest
from shared.errors import ApplicationError
from ai.agents.destination.catalog import area_key

SUGGESTION_INTENTS = frozenset({'DELEGATE_SELECTION', 'ANY_DESTINATION', 'USER_UNKNOWN'})


def reject(message):
    raise ApplicationError('planning_input_inconsistent', message)


def normalized_text(value):
    text = unicodedata.normalize('NFKD', value.casefold()).replace('đ', 'd')
    return re.sub(r'\s+', ' ', ''.join(c for c in text if not unicodedata.combining(c))).strip()


def region_key(region):
    # Conversational identity survives optional province/country enrichment.
    return area_key(region.city)


def clear_region_fields(payload, fields):
    """Remove stale geography together with its answer/provenance metadata."""
    for field in fields:
        payload['destination'][field] = None
        for table in ('field_sources', 'field_confidences', 'field_decisions'):
            payload['meta'].get(table, {}).pop(f'destination.{field}', None)


def matches_region_constraints(destination, region, *, allow_missing=False):
    return all(not getattr(destination, field)
               or (allow_missing and not getattr(region, field))
               or normalized_text(getattr(destination, field)) == normalized_text(getattr(region, field) or '')
               for field in ('province', 'country'))


def delegates_destination(raw, *, destination_context=True):
    """Check user language, never an LLM decision or selection_mode.

    Broad preferences such as 'ngân sách bao nhiêu cũng được' grant nothing.
    """
    text = normalized_text(raw or '')
    if re.search(r'\b(?:khong|dung|chua|chang)(?:\s+(?:muon|de|cho|ban|ai|tu))*\s+'
                 r'(?:chon|quyet dinh|chot)\b|\b(?:not|never|don.t)\s+(?:choose|pick|decide)\b', text):
        return False
    clause = r'(?:^|[,.!;]\s*)'
    ending = r'(?:[.!;,]|$)'
    requester = r'(?:(?:minh|toi|tui|em|anh|chi)\s+)?(?:(?:nho|de|giao|muon|cu de)\s+)?'
    courtesy = r'(?:\s+(?:di|nhe|nha|luon|giup|minh|toi|tui|em|anh|chi|ho|cho|thay|a|voi))*'
    scope = r'(?:\s+(?:diem den|dia diem|thanh pho|noi den|noi di))'
    if destination_context:
        scope += '?'
    patterns = [
        clause + requester + r'(?:ban|ai)\s+(?:tu\s+)?(?:chon|quyet dinh)'
        + scope + courtesy + ending,
        clause + r'(?:dau|noi nao|diem den nao|thanh pho nao)\s+cung duoc' + courtesy + ending,
        clause + r'(?:any destination|anywhere is fine)' + ending,
    ]
    if destination_context:
        patterns.extend([
            clause + r'(?:chon|quyet dinh)\s+(?:giup|ho)\s+(?:minh|toi|tui|em|anh|chi)' + courtesy + ending,
            clause + r'you (?:pick|choose|decide)' + ending,
        ])
    return bool(re.search('|'.join(patterns), text))


def can_select(destination, *, delegated_candidate_ids=()):
    destination.authority_is_explicit()
    return bool((destination.selection_intent == 'EXPLICIT'
                 and destination.selection_authority == 'USER'
                 and destination.city and destination.city.strip())
                or (destination.selection_intent == 'DELEGATE_SELECTION'
                    and destination.selection_authority == 'AGENT'
                    and delegated_candidate_ids))


def can_offer_choice(destination):
    return destination.selection_intent in SUGGESTION_INTENTS


def authorize_selection(request, result, *, user_choice=False, candidates=(),
                        delegated_candidate_ids=(), final=False):
    """Stamp the decision source only after validating CODE-owned evidence."""
    if final:
        reject('Question exhaustion never authorizes destination selection')
    result = DestinationResult.model_validate(result.model_dump()).require_canonical_recovery()
    destination = request.destination
    if result.selection_status != 'selected' or result.missing_fields:
        reject('Destination has not been resolved')
    region = result.selected_region
    if not region.city.strip():
        reject('Destination resolver returned an empty city')
    if destination.selection_intent == 'EXPLICIT':
        for field in ('city', 'province', 'country'):
            expected = getattr(destination, field)
            actual = getattr(region, field)
            if field == 'city' and expected and actual and area_key(expected) == area_key(actual):
                continue
            if expected and actual != expected:
                reject('Validated destination differs from the explicit user destination')
        if result.selected_candidate_id is not None and not user_choice:
            reject('Explicit verification cannot select an unissued ID')
        source, method = 'USER', 'USER_CHOICE' if user_choice else 'USER_EXPLICIT'
    elif can_select(destination, delegated_candidate_ids=delegated_candidate_ids):
        if not matches_region_constraints(destination, region):
            reject('Delegated destination violates the user geographic constraints')
        candidate = next((c for c in candidates
                          if c.candidate_id in delegated_candidate_ids and
                          all(not getattr(c, field) or getattr(c, field) == getattr(region, field)
                              for field in ('city', 'province', 'country'))), None)
        if candidate is None or result.selected_candidate_id not in {None, candidate.candidate_id}:
            reject('Delegation only authorizes a candidate from the issued list')
        result.selected_candidate_id = candidate.candidate_id
        source = method = 'AGENT_DELEGATED'
    else:
        reject('Destination selection requires a user choice or a subsequent delegation')
    if result.destination_source not in {None, 'user' if source == 'USER' else source} or (
            result.selection_method not in {None, method}):
        reject('Destination metadata conflicts with the authorized selection')
    return DestinationResult.model_validate(result.model_dump() | dict(
        destination_source=source, selection_method=method))


def validate_destination_output(request, result, conversation):
    """Check against the current issued list before recording any decision."""
    from ai.workflows.clarification.clarification_questions import specifications

    result.require_canonical_recovery()
    if result.selection_status == 'selected':
        candidate = next((c for c in conversation.candidates
            if region_key(c) == region_key(result.selected_region)
            and all(not getattr(c, field) or getattr(c, field) == getattr(result.selected_region, field)
                    for field in ('province', 'country'))), None)
        choice = request.destination.selection_intent == 'EXPLICIT' and candidate is not None
        selected = authorize_selection(request, result, user_choice=choice,
            candidates=conversation.candidates, delegated_candidate_ids=conversation.delegated_candidate_ids)
        if choice:
            if result.selected_candidate_id not in {None, candidate.candidate_id}:
                reject('Selected candidate ID conflicts with the issued destination')
            selected.selected_candidate_id = candidate.candidate_id
        return selected
    if result.selected_candidate_id or result.destination_source or result.selection_method:
        reject('Unresolved destinations cannot carry selection metadata')
    if request.destination.selection_intent == 'EXPLICIT' and result.candidate_regions:
        reject('Explicit destination verification cannot offer replacements')
    if result.selection_status == 'needs_user_choice':
        if not can_offer_choice(request.destination):
            reject('Destination candidates require a consultation intent')
        excluded = {region_key(c) for c in conversation.rejected_candidates}
        for candidate in result.candidate_regions:
            key = region_key(candidate)
            if not candidate.city.strip() or not candidate.reason.strip() or not candidate.candidate_id or not candidate.rank:
                reject('Each candidate needs a city, reason, unique ID and rank')
            if key in excluded or not matches_region_constraints(request.destination, candidate, allow_missing=True):
                reject('Candidate duplicates a city, was rejected, or conflicts with region constraints')
            excluded.add(key)
    for spec in specifications(result):
        if spec.constraint_proposal:
            from ai.workflows.clarification.clarification_answers import read_path
            data = request.model_dump(mode='json')
            for path, expected in spec.constraint_proposal.current_values.items():
                try:
                    current = read_path(data, path)
                except (KeyError, IndexError, TypeError, ValueError):
                    reject('Unknown constraint proposal field')
                if current != expected:
                    reject('Constraint proposal does not match the current request')
    return result


def apply_resolved_destination(request: TripRequest, result: DestinationResult) -> TripRequest:
    if result.selection_status != 'selected' or result.selected_region is None:
        reject('Only a selected destination can update TripRequest')
    data = request.model_dump()
    destination = data['destination']
    region = result.selected_region
    destination['city'] = region.city
    if result.selection_method != 'USER_EXPLICIT':
        destination.update(province=region.province, country=region.country)
    source = result.destination_source
    if source not in {'user', 'AGENT_DELEGATED', 'SYSTEM_DEFAULT'}:
        reject('Selected result has no authorized destination source')
    destination.update(selection_authority={'user': 'USER', 'AGENT_DELEGATED': 'AGENT', 'SYSTEM_DEFAULT': 'SYSTEM'}[source],
                       destination_source=source)
    data['meta']['field_sources']['destination.city'] = 'user' if source == 'user' else 'inferred'
    if source == 'AGENT_DELEGATED':
        data['meta']['field_confidences']['destination.city'] = 1.0
    return TripRequest.model_validate(data)


def apply_destination_action(request, conversation, action, provenance, *, new_explicit, resolved):
    """Bind delegation and rejection to the offer from this conversation only."""
    data = request.model_dump()
    if action == 'suggest_again' and not new_explicit:
        rejected = {region_key(c): c for c in conversation.rejected_candidates}
        rejected.update({region_key(c): c for c in conversation.candidates})
        if resolved:
            selected = resolved.selected_region
            rejected[region_key(selected)] = CandidateRegion(**selected.model_dump(),
                reason='Người dùng muốn một điểm đến khác.')
        conversation.rejected_candidates = list(rejected.values())
        conversation.candidates = []
        data['destination'].update(selection_intent='USER_UNKNOWN', selection_authority='USER',
            destination_source=None, selection_mode='ambiguous', city=None,
            selection_provenance=provenance)
        clear_region_fields(data, [field for field in ('province', 'country')
            if data['meta']['field_sources'].get(f'destination.{field}') != 'user'])
        data['meta']['field_decisions']['destination.city'] = 'UNKNOWN'
    elif (conversation.phase != 'resolved' and conversation.candidates
          and action == 'delegate'
          and not new_explicit):
        conversation.delegated_candidate_ids = [c.candidate_id for c in conversation.candidates]
        data['destination'].update(selection_intent='DELEGATE_SELECTION', selection_authority='AGENT',
            destination_source=None, selection_mode='implicit', city=None,
            selection_provenance=provenance)
    return TripRequest.model_validate(data)
