"""Conservative mappings from confirmed onboarding values into existing trip interests."""
import json
from typing import Literal
from uuid import UUID
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, model_validator
from shared.taxonomy import Taxonomy, ServiceTag, interest_taxonomies, term_key
from ai.workflows.request_updates import Change, RequestPatch, apply_changes

MAPPING_VERSION = 1
FOOD = {'local_food', 'restaurant', 'cafe'}


class SuggestionItem(BaseModel):
    model_config = ConfigDict(extra='forbid')
    option_id: str
    label: str
    group: str
    target_scope: Literal['food', 'activity', 'lodging']
    mapping: str
    source_id: str
    source_revision: str
    status: Literal['pending', 'accepted', 'declined', 'stale'] = 'pending'


class SuggestionCard(BaseModel):
    model_config = ConfigDict(extra='forbid')
    offer_id: UUID
    revision: int
    trip_id: UUID
    workflow_id: UUID
    episode_id: UUID
    expires_at: datetime
    items: list[SuggestionItem]
    status: Literal['pending', 'applied', 'partially_applied', 'skipped', 'stale', 'expired'] = 'pending'


class SuggestionOptionView(BaseModel):
    option_id: str
    label: str
    group: str
    target_scope: Literal['food', 'activity', 'lodging']
    status: Literal['pending', 'accepted', 'declined', 'stale'] = 'pending'


class SuggestionCardView(BaseModel):
    model_config = ConfigDict(extra='forbid')
    offer_id: UUID
    revision: int
    trip_id: UUID
    workflow_id: UUID
    episode_id: UUID
    expires_at: datetime
    items: list[SuggestionOptionView]
    status: Literal['pending', 'applied', 'partially_applied', 'skipped', 'stale', 'expired']

    @classmethod
    def from_card(cls, card):
        return cls(**card.model_dump(exclude={'items'}), items=[SuggestionOptionView(**item.model_dump()) for item in card.items])


class SuggestionAnswer(BaseModel):
    model_config = ConfigDict(extra='forbid')
    offer_id: UUID
    decision: Literal['apply', 'skip']
    option_ids: list[str] = Field(max_length=5)

    @model_validator(mode='after')
    def check_selection(self):
        if len(set(self.option_ids)) != len(self.option_ids) or (self.decision == 'apply') != bool(self.option_ids):
            raise ValueError('Select unique option IDs or skip with an empty list')
        return self


def interest_scope(tag):
    return 'food' if tag in FOOD else 'lodging' if tag == 'hotel' else 'activity'


def blocked_scopes(request):
    meta, preferences = request.meta, request.preferences
    blocked = set()
    path = 'preferences.interests'
    source, decision = meta.field_sources.get(path), meta.field_decisions.get(path)
    if decision == 'DECLINED' or (preferences.interests == [] and source != 'default'):
        blocked.update(('food', 'activity'))
    elif preferences.interests and source != 'default':
        typed = {item.text: [*item.taxonomy_ids, *item.service_tags] for item in preferences.taxonomy_interests}
        for interest in preferences.interests:
            tags = typed.get(interest) or interest_taxonomies(interest)
            if not tags and term_key(interest) in {'coffee shops', 'cafe', 'coffee shop'}:
                tags = ['cafe']
            blocked.update(interest_scope(tag) for tag in tags)
            if not tags:
                blocked.update(('food', 'activity'))
    for item in preferences.taxonomy_interests:
        if item.origin == 'explicit' or item.is_hard:
            blocked.update(interest_scope(tag) for tag in (*item.taxonomy_ids, *item.service_tags))
    if request.meal_requirements:
        blocked.add('food')
    for item in request.price_limits:
        if item.taxonomy:
            blocked.add(interest_scope(item.taxonomy))
    for constraint in request.additional_constraints:
        # Unstructured requirements may constrain the scope and need clarification.
        if constraint.scope == 'meal':
            blocked.add('food')
        elif constraint.scope == 'activity':
            blocked.add('activity')
        elif constraint.scope == 'lodging':
            blocked.add('lodging')
        else:
            blocked.update(('food', 'activity', 'lodging'))
    lodging = 'trip.lodging_preferences'
    if (not (request.trip.lodging_required is True or request.trip.lodging_nights)
        or request.trip.lodging_required is False or meta.field_sources.get(lodging) in {'user', 'inferred'}
        or meta.field_decisions.get(lodging) in {'SPECIFIED', 'DECLINED'}
        or (request.trip.lodging_preferences and meta.field_sources.get(lodging) != 'default')):
        blocked.add('lodging')
    return blocked


def mapping_for(path, value):
    if path == 'foodPreferences.restaurants':
        if value == 'Local street food' or isinstance(value, dict) and term_key(value['text']) in {'street food', 'do an duong pho'}:
            return 'food', 'local_food', 'Local street food'
        if value == 'Coffee shops':
            return 'food', 'cafe', 'Coffee shops'
    if path == 'wrappingUp.activities':
        if value == 'Shopping':
            return 'activity', 'shopping_market', 'Shopping'
        if isinstance(value, dict):
            tags = interest_taxonomies(value['text'])
            if tags in [(Taxonomy.beach,), (Taxonomy.museum,)]:
                return 'activity', tags[0].value, value['text']
    if path == 'accommodation.styles' and value in ('Budget-friendly hotels', 'Resorts'):
        return 'lodging', value, value
    return None


def suggestions(request, inventory, *, supported, dispositions=()):
    blocked = blocked_scopes(request)
    selected = {}
    for source in inventory:
        mapped = mapping_for(source['path'], source['value'])
        if mapped is None:
            continue
        scope, mapping, label = mapped
        code = f'{scope}:{mapping}'
        if scope in blocked or code in dispositions or not supported(scope, mapping):
            continue
        selected.setdefault(code, SuggestionItem(option_id=code, label=label, group=source['path'].split('.')[0],
            target_scope=scope, mapping=mapping, source_id=source['id'], source_revision=source['revision']))
    return sorted(selected.values(), key=lambda item: (item.target_scope, item.mapping))[:5]


def apply_suggestions(request, items, *, current_date):
    if any(item.target_scope in blocked_scopes(request) for item in items):
        raise ValueError('Suggestion scope is no longer available')
    lodgings = [item for item in items if item.target_scope == 'lodging']
    if len(lodgings) > 1:
        raise ValueError('Choose at most one lodging preference')
    interests = list(request.preferences.interests or [])
    taxonomy = [item.model_dump(mode='json') for item in request.preferences.taxonomy_interests]
    represented = {item['text'] for item in taxonomy}
    taxonomy.extend({'text': text, 'taxonomy_ids': [], 'service_tags': []} for text in interests if text not in represented)
    for item in items:
        if item.target_scope == 'lodging':
            continue
        interests.append(item.label)
        taxonomy.append({'text': item.label, 'taxonomy_ids': [] if item.mapping == 'cafe' else [item.mapping],
            'service_tags': ['cafe'] if item.mapping == 'cafe' else [], 'query': item.label,
            'origin': 'explicit', 'is_hard': False})
    changes = []
    if len(interests) != len(request.preferences.interests or []):
        changes.extend([Change(path='preferences.interests', value_json=json.dumps(interests), decision='SPECIFIED'),
                        Change(path='preferences.taxonomy_interests', value_json=json.dumps(taxonomy), decision='SPECIFIED')])
    if lodgings:
        changes.append(Change(path='trip.lodging_preferences', value_json=json.dumps(lodgings[0].label), decision='SPECIFIED'))
    return apply_changes(request, RequestPatch(changes=changes), current_date=current_date)
