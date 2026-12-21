"""Validate and merge structured user changes; lifecycle and issuance belong to Graph."""
import json
from copy import deepcopy
from pydantic import ValidationError
from shared.contracts import (DestinationFieldDecision, LEGACY_DECLINED_DECISIONS, Model,
                              TRIP_COLLECTION_FIELDS, TripFieldState, TripRequest)
from ai.orchestration.date_normalization import DATE_PATHS, normalize_trip_dates
from ai.orchestration.destination_resolution import clear_region_fields
from ai.agents.destination.catalog import area_key
from ai.orchestration.destination_timezone import timezone_or_none
from ai.orchestration.request_schema import validate_model_value
from shared.budget_scope import ALIASES, budget_category


class InvalidBudgetCategories(ValueError):
    def __init__(self, path, invalid):
        self.detail = dict(code='invalid_budget_categories', field=path, invalid_values=invalid,
                           allowed_values=[*ALIASES, 'all'])
        super().__init__(json.dumps(self.detail, ensure_ascii=False))

DECISIONS = TripFieldState | DestinationFieldDecision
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


class RequestPatch(Model):
    changes: list[Change]


def apply_changes(previous: TripRequest, output: RequestPatch, *, current_date=None, model_patch=False):
    payload = deepcopy(previous.model_dump(mode='json'))
    payload['meta'].setdefault('field_decisions', {})
    date_updates = {}
    destination_changes = {}
    seen = set()
    for change in output.changes:
        if any(change.path == p or change.path.startswith(p + '.') or p.startswith(change.path + '.')
               for p in seen):
            raise ValueError('Overlapping updates must be resolved before merging')
        seen.add(change.path)
        parts = change.path.split('.')
        if parts[0] in {'meta', 'missing_fields', 'schema_version'}:
            raise ValueError('Protected request path')
        if change.path.startswith(('destination.selection_intent', 'destination.selection_authority',
                                   'destination.destination_source', 'destination.selection_provenance')):
            raise ValueError('Selection policy is owned by CODE, not the model')
        if len(parts) == 1 and parts[0] in {'destination', 'trip', 'travelers', 'budget', 'preferences'}:
            raise ValueError('Update individual fields to preserve previous answers')
        node, schema_value = payload, previous
        for part in parts[:-1]:
            if isinstance(node, list) and part.isdecimal():
                node = node[int(part)]
                schema_value = schema_value[int(part)]
            else:
                node = node[part]
                schema_value = getattr(schema_value, part, None)
        declared_field = isinstance(schema_value, Model) and parts[-1] in type(schema_value).model_fields
        if parts[-1] not in node and not declared_field:
            raise ValueError('Unknown request path')
        value = json.loads(change.value_json)
        decision = change.decision
        if decision == 'UNASKED':
            # A failed extraction or omitted answer is not a new user decision.
            if value is not None:
                raise ValueError('UNASKED cannot supply a value')
            continue
        if (model_patch and change.path == 'trip.duration_days'
                and decision not in {'SPECIFIED', 'DECLINED'}):
            raise ValueError('trip.duration_days requires SPECIFIED or DECLINED; do not rewrite its decision')
        if change.path in TRIP_COLLECTION_FIELDS and decision in LEGACY_DECLINED_DECISIONS:
            decision = 'DECLINED'
        if change.path.startswith('destination.') and decision == 'DECLINED':
            raise ValueError('Destination retains its own decision vocabulary')
        if decision != 'SPECIFIED' and value is not None:
            raise ValueError('Undecided fields cannot contain invented values')
        if decision == 'SPECIFIED' and change.path in TRIP_COLLECTION_FIELDS and (
                value is None or isinstance(value, str) and not value.strip()):
            raise ValueError('SPECIFIED requires a valid value')
        if change.path == 'trip.timezone' and value is not None and not timezone_or_none(value):
            raise ValueError('trip.timezone must be an IANA time zone')
        if change.path in {'budget.includes', 'budget.excludes'} and value is not None:
            if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
                raise ValueError(f'{change.path} requires a list of budget category strings')
            invalid = [item for item in value if item != 'all' and (
                item not in ALIASES if model_patch else budget_category(item) is None)]
            if invalid:
                raise InvalidBudgetCategories(change.path, invalid)
        if model_patch and value is not None and change.path not in DATE_PATHS:
            validate_model_value(change.path, value)
        # Deferring a destination-selection answer is intentionally a no-op for
        # the current selection state.  In particular, do not erase an existing
        # selection_mode merely because the user wants to settle it later.
        preserve_destination_selection = (
            change.path in DESTINATION_SELECTION_PATHS and decision == 'DEFERRED'
        )
        if change.path in DATE_PATHS:
            date_updates[change.path] = value
        # Some collection-valued schema fields (for example preferred_areas)
        # are not nullable, so retain their current list while recording a
        # non-specific decision in metadata.
        elif not preserve_destination_selection and not (
                change.path in NON_NULL_COLLECTION_FIELDS and decision != 'SPECIFIED' and value is None):
            node[parts[-1]] = value
        if change.path in DESTINATION_SELECTION_PATHS:
            destination_changes[change.path] = (decision, value)
        payload['meta']['field_decisions'][change.path] = decision
        if parts[:2] == ['preferences', 'taxonomy_interests']:
            # Each entry has its own origin. A mixed list has no single user source or confidence.
            payload['meta']['field_sources'].pop(change.path, None)
        else:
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
    if any(path == 'preferences.taxonomy_interests' or path.startswith('preferences.taxonomy_interests.')
           for path in seen):
        interests = payload['preferences']['interests'] or []
        tags = payload['preferences'].get('taxonomy_interests')
        if isinstance(tags, list) and any(isinstance(item, dict) and item.get('text') not in interests
                                          for item in tags):
            raise ValueError('preferences.taxonomy_interests must refer to active preferences.interests')
        if isinstance(tags, list) and any(isinstance(t, dict) and t.get('origin') for t in tags):
            if any(not any(isinstance(t, dict) and t.get("text") == i for t in tags) for i in interests):
                raise ValueError('Include a taxonomy_interests entry for every active interest')
    normalized = normalize_trip_dates(previous, date_updates, current_date=current_date)
    # An unresolved date expression cannot erase an established answer/refusal.
    ambiguous = {path for issue in normalized.issues if issue.reason == 'ambiguous'
                 for path in issue.fields}
    preserved = {path for path in ambiguous if not previous.should_ask(path)}
    if preserved:
        for path in preserved:
            date_updates.pop(path, None)
            for key in ('field_decisions', 'field_sources', 'field_confidences'):
                payload['meta'][key].pop(path, None)
                if path in getattr(previous.meta, key):
                    payload['meta'][key][path] = getattr(previous.meta, key)[path]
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
                payload['meta']['field_decisions'][path] = 'UNASKED'
                payload['meta']['field_sources'].pop(path, None)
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
                selection_authority='USER', destination_source='USER', selection_mode='explicit',
                selection_provenance=dict(source='user', evidence='destination.city=' + city[1]))
            payload['meta']['field_sources']['destination.selection_mode'] = 'user'
            payload['meta']['field_decisions']['destination.selection_mode'] = 'SPECIFIED'
            if city[1] != previous.destination.city:
                changed_paths = {change.path for change in output.changes}
                clear_region_fields(payload, [field for field in ('province', 'country')
                    if f'destination.{field}' not in changed_paths
                    and previous.meta.field_sources.get(f'destination.{field}') != 'user'])
        elif decision in {'UNKNOWN', 'FLEXIBLE', 'NO_PREFERENCE', 'AI_DECIDE'}:
            intent = {'UNKNOWN': 'USER_UNKNOWN', 'FLEXIBLE': 'ANY_DESTINATION',
                      'NO_PREFERENCE': 'ANY_DESTINATION', 'AI_DECIDE': 'DELEGATE_SELECTION'}[decision]
            authority = {'UNKNOWN': 'USER', 'FLEXIBLE': 'USER',
                         'NO_PREFERENCE': 'USER', 'AI_DECIDE': 'USER'}[decision]
            payload['destination'].update(selection_intent=intent,
                selection_authority=authority, destination_source=None,
                selection_mode='implicit' if decision != 'UNKNOWN' else 'ambiguous',
                selection_provenance=dict(source='user', evidence='destination:' + decision),
                city=None)
            changed_paths = {change.path for change in output.changes}
            clear_region_fields(payload, [field for field in ('province', 'country')
                if f'destination.{field}' not in changed_paths
                and previous.destination.destination_source is not None
                and previous.meta.field_sources.get(f'destination.{field}') != 'user'])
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
            # A model's choice of resolve mode is not evidence of delegation.
            payload['destination'].update(selection_intent='UNSPECIFIED',
                selection_authority=None, destination_source=None, selection_provenance=None)
    payload['meta']['parser_status'] = 'clarifying'
    request = TripRequest.model_validate(payload)
    if model_patch:
        # Preserve old artifacts when resuming. Check only newly supplied tool data.
        if any(p.split('.')[0] == 'additional_constraints' for p in seen):
            if any(c.scope is None and c not in previous.additional_constraints
                   for c in request.additional_constraints):
                raise ValueError("New additional_constraints require a type and scope from constraint_scopes")
        if 'preferences.interests' in seen or 'preferences.taxonomy_interests' in seen:
            mapped = {i.text for i in request.preferences.taxonomy_interests if i.query and i.origin}
            if set(request.preferences.interests or ()) - mapped:
                raise ValueError("Provide preferences.taxonomy_interests with text, query and origin for each interest")
    request.meta.parser_status = 'clarifying' if request.missing_fields else 'ready'
    return request


def recommendation_request(request, *, current_date=None):
    """A request for suggestions leaves the user in charge of choosing."""
    if request.destination.selection_intent != 'UNSPECIFIED':
        return request
    return apply_changes(request, RequestPatch(
        changes=[Change(path='destination.city', value_json='null', decision='UNKNOWN')]),
        current_date=current_date)
