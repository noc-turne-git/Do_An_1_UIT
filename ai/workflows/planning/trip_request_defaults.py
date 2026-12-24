"""Apply configured defaults after refusal or exhaustion without changing decisions."""
from copy import deepcopy

from shared.contracts import TRIP_NEVER_DEFAULT, TripRequest
from shared.errors import ApplicationError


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
            # A price envelope requires a confirmed amount.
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
    if data['meta']['field_sources'].get('budget.amount') == 'default':
        for field in ('amount', 'scope'):
            path = 'budget.' + field
            if data['meta']['field_sources'].get(path) == 'default':
                data['budget'][field] = None
                data['meta']['field_sources'].pop(path, None)
                data['meta']['field_confidences'].pop(path, None)
    return TripRequest.model_validate(data)
