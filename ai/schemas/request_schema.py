"""Model-facing request vocabulary; validate new values without rewriting them.

Stored TripRequest artifacts retain their historical, permissive contract. Only new
model changes use this stricter view, which also generates the compact field guide.
"""
import json
from functools import lru_cache
from types import UnionType
from typing import Annotated, Literal, Union, get_args, get_origin

from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from shared.budget_scope import ALIASES, BudgetScope
from shared.contracts import (AdditionalConstraint, Budget, Clock, CONSTRAINT_SCOPES, DailyPreference,
                              Minutes, Money, NonEmpty, PlanningBudget, PositiveInt, Preferences,
                              SCHEDULING_PACES, SUPPORTED_SCHEDULING_PACES, ServiceScope, TripRequest)
from shared.transport import TransportMode


Pace = Literal[SUPPORTED_SCHEDULING_PACES]
DayPace = Literal[SCHEDULING_PACES]
BudgetCategory = Literal[(*ALIASES, 'all')]


class RequestBudget(Budget):
    scope: BudgetScope | None
    includes: list[BudgetCategory]
    excludes: list[BudgetCategory]
    flexibility: PlanningBudget.model_fields['flexibility'].annotation


class RequestPreferences(Preferences):
    pace: Pace | None
    transport_modes: Annotated[list[TransportMode], Field(min_length=1, max_length=1)] | None


class RequestDay(DailyPreference):
    pace_override: DayPace | None


class RequestConstraint(AdditionalConstraint):
    type: Literal[tuple(CONSTRAINT_SCOPES)]


class ModelRequest(TripRequest):
    budget: RequestBudget
    preferences: RequestPreferences
    daily_preferences: list[RequestDay]
    additional_constraints: list[RequestConstraint]
    # Free text cannot be scheduled. Old values stay stored; a new edit can only clear them.
    must_do: Annotated[list[str], Field(max_length=0)]


class InvalidTripValue(ValueError):
    def __init__(self, path, issues):
        self.detail = dict(code='invalid_trip_value', field=path, issues=issues)
        super().__init__(json.dumps(self.detail, ensure_ascii=False))


def _unwrap(annotation):
    while get_origin(annotation) in (Annotated, Union, UnionType):
        annotation = next(a for a in get_args(annotation) if a is not type(None))
    return annotation


@lru_cache(maxsize=256)
def _value_adapter(path):
    annotation = ModelRequest
    for part in path.split('.'):
        parent = _unwrap(annotation)
        if isinstance(parent, type) and issubclass(parent, BaseModel):
            annotation = parent.model_fields[part].rebuild_annotation()
        elif get_origin(parent) in (list, tuple) and part.isdecimal():
            annotation = get_args(parent)[0]
        elif get_origin(parent) is dict:
            annotation = get_args(parent)[1]
        else:
            raise ValueError('Unknown request path')
    return TypeAdapter(annotation)


def validate_model_value(path, value):
    """Check schema, bounds and field consistency. Discard the validated copy."""
    try:
        _value_adapter(path).validate_json(json.dumps(value, ensure_ascii=False), strict=True)
    except ValidationError as exc:
        issues = exc.errors(include_url=False, include_context=False, include_input=False)
        if path == 'preferences.pace':
            issues[0]['msg'] = f"{path} must use a scheduling profile: {issues[0]['msg']}"
        raise InvalidTripValue(path, issues) from exc


@lru_cache(maxsize=1)
def request_guide():
    schema = ModelRequest.model_json_schema()
    definitions = schema['$defs']
    for key in ('selection_intent', 'selection_authority', 'destination_source', 'selection_provenance'):
        definitions['Destination']['properties'].pop(key, None)
    shared = {}
    validation_keys = ('type', 'format', 'minimum', 'exclusiveMinimum', 'maximum', 'exclusiveMaximum',
                       'minLength', 'maxLength', 'pattern')

    def signature(node):
        return json.dumps({k: node[k] for k in validation_keys if k in node}, sort_keys=True)

    scalar_types = {signature(TypeAdapter(annotation).json_schema()): name for name, annotation in (
        ('Clock', Clock), ('Money', Money), ('Minutes', Minutes), ('PositiveInt', PositiveInt),
        ('NonEmpty', NonEmpty), ('ServiceScope', ServiceScope))}

    def shape(node, *, expanded=False):
        if '$ref' in node:
            name = node['$ref'].rsplit('/', 1)[-1]
            target = definitions[name]
            if name in {'Taxonomy', 'Unit', 'RequirementProvenance'}:
                if name not in shared:
                    shared[name] = shape(target)
                return '@' + name
            return shape(target)
        if 'anyOf' in node:
            return '|'.join(shape(v) for v in node['anyOf'])
        if 'enum' in node:
            return '|'.join(str(v) for v in node['enum'])
        if 'const' in node:
            return json.dumps(node['const'], ensure_ascii=False)
        if not expanded and signature(node) in scalar_types:
            name = scalar_types[signature(node)]
            if name not in shared:
                shared[name] = shape(node, expanded=True)
            return '@' + name
        if 'properties' in node:
            required = set(node.get('required', ()))
            return '{' + ','.join(k + ('' if k in required else '?') + ':' + shape(v)
                                  for k, v in node['properties'].items()) + '}'
        if 'items' in node:
            text = '[' + shape(node['items']) + ']'
        elif isinstance(node.get('additionalProperties'), dict):
            text = '{string:' + shape(node['additionalProperties']) + '}'
        else:
            text = node.get('format') or node['type']
        limits = [f'{symbol}{node[key]}' for key, symbol in (
            ('minimum', '>='), ('exclusiveMinimum', '>'), ('maximum', '<='), ('exclusiveMaximum', '<'),
            ('minItems', 'len>='), ('maxItems', 'len<='), ('minLength', 'len>='), ('maxLength', 'len<='),
            ('pattern', 'pattern=')) if key in node]
        return text + ('(' + ','.join(limits) + ')' if limits else '')

    fields = {k: shape(v) for k, v in schema['properties'].items()
              if k not in {'schema_version', 'meta', 'missing_fields'}}
    return fields, shared
