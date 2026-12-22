"""Apply configured defaults after refusal or exhaustion without changing decisions."""
from copy import deepcopy

from shared.contracts import TRIP_NEVER_DEFAULT, TripRequest
from shared.errors import ApplicationError
from shared.budget_scope import canonical_budget_scope


def _apply_budget_default(data, policy, *, exhausted):
    budget, trip, travelers, meta = (data[key] for key in ('budget', 'trip', 'travelers', 'meta'))
    decisions, sources = meta['field_decisions'], meta['field_sources']
    defaulted = sources.get('budget.amount') == 'default'
    if defaulted:
        budget['amount'] = None
    if (budget['amount'] is not None and not defaulted
            or budget['currency'] != 'VND'
            or not (defaulted or exhausted or decisions.get('budget.amount') == 'DECLINED')):
        return
    days = trip['duration_days']
    if trip['start_date'] and trip['end_date']:
        days = (trip['end_date'] - trip['start_date']).days + 1
    adults, children = travelers['adults'], travelers['children']
    if not days or adults is None or children is None or adults + children < 1:
        return
    scope = canonical_budget_scope(budget['scope'])
    if scope is None:
        if budget['scope'] is not None:
            return
        budget['scope'] = scope = 'whole_trip'
        sources['budget.scope'] = 'default'
        meta['field_confidences'].pop('budget.scope', None)
    amount = policy.default_budget_vnd_per_person_per_day
    if scope in {'whole_trip', 'group_per_day'}:
        amount *= adults + children
    if scope in {'whole_trip', 'per_person'}:
        amount *= days
    budget['amount'] = amount
    sources['budget.amount'] = 'default'
    meta['field_confidences'].pop('budget.amount', None)


class MissingTripData(ApplicationError):
    def __init__(self, fields):
        self.fields = tuple(fields)
        super().__init__('planning_input_inconsistent',
            'Required trip information has no authorized value/default: ' + ', '.join(fields))


def apply_trip_defaults(request, requirements, *, policy, exhausted, question_open):
    if question_open:
        return request
    fields = {field for spec in requirements if spec.kind == 'trip_request'
              for field in spec.fields if not field.startswith('destination.')}
    data = request.model_dump()
    unresolved = []
    for path in sorted(fields):
        declined = request.meta.field_decisions.get(path) == 'DECLINED'
        defaults = policy.default_table
        if path == 'preferences.pace' and declined:
            defaults.setdefault(path, policy.declined_pace)
        if not exhausted and not (declined and path in defaults):
            continue
        parts = path.split('.')
        if len(parts) != 2 or parts[0] not in data or parts[1] not in data[parts[0]]:
            unresolved.append(path)
            continue
        value = data[parts[0]][parts[1]]
        if value is not None and value != '':
            continue  # User values, including zero and empty lists, are constraints.
        if path in {'trip.start_date', 'trip.end_date'} and data['trip']['duration_days'] is not None:
            continue  # Relative-day planning needs no calendar default.
        if path == 'trip.duration_days' and data['trip']['start_date'] and data['trip']['end_date']:
            continue  # The date range already supplies the duration.
        if path in TRIP_NEVER_DEFAULT:
            unresolved.append(path)
        elif path in {'budget.amount', 'budget.scope'}:
            # Missing dates, party or a non-VND budget cannot use the VND default.
            continue
        elif path in defaults:
            data[parts[0]][parts[1]] = deepcopy(defaults[path])
            data['meta']['field_sources'][path] = 'default'
            data['meta']['field_confidences'].pop(path, None)
        elif path == 'preferences.interests' and declined:
            # No activity preference is needed when the user declined this field.
            continue
        else:
            unresolved.append(path)
    if unresolved:
        raise MissingTripData(unresolved)
    if 'budget.amount' in fields:
        _apply_budget_default(data, policy, exhausted=exhausted)
    return TripRequest.model_validate(data)
