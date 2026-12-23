"""Profile preference mutations, projection, and item-level optimistic concurrency."""
from copy import deepcopy
from hashlib import sha256
import json
from uuid import uuid4

from shared.travel_preferences import (GROUPS, PATHS, NextTripFields, object_value, overlay_active,
                                       project, validate_value, values_at)

METADATA = '_travel_preferences'


class PreferenceConflict(ValueError):
    pass


class LegacyReviewRequired(PreferenceConflict):
    pass


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'))


def digest(value):
    return sha256(canonical(value).encode()).hexdigest()


def item_key(path, value):
    if PATHS[path].multiple:
        return path + ':' + (value if isinstance(value, str) else 'Other')
    return path


def raw_items(preferences):
    return {item_key(path, value): (path, value) for path in PATHS
            for value in values_at(preferences, path)[0]}


def item_identity(preferences, key, value):
    metadata = object_value(preferences.get(METADATA))
    stored = object_value(object_value(metadata.get('items')).get(key))
    if stored.get('id') and stored.get('revision'):
        return stored
    fingerprint = digest([key, value])
    return {'id': fingerprint, 'revision': fingerprint}


def inventory_revision(preferences):
    return digest({key: value for key, value in preferences.items() if key in GROUPS or key in {METADATA, 'personalizationMemories'}})


def path_revision(preferences, path):
    rows, review = values_at(preferences, path)
    path_version = object_value(object_value(preferences.get(METADATA)).get('path_versions')).get(path)
    binding = [path, path_version, review, overlay_active(preferences, path),
               [(value, item_identity(preferences, item_key(path, value), value)) for value in rows]]
    confirmed = confirmed_values(preferences, path)
    if confirmed:
        binding.append(confirmed)
    return digest(binding)


def confirmed_values(preferences, path):
    """Read the choices explicitly approved while older values still need review."""
    values = object_value(object_value(preferences.get(METADATA)).get('confirmed_during_review')).get(path, [])
    return values if isinstance(values, list) else []


def inventory(preferences, *, group=None, retrieval=False):
    preferences = object_value(preferences)
    items = []
    review = []
    for path, values, needs_review in project(preferences, group=group):
        if retrieval and path in {'nextTrip', 'wrappingUp.notes'}:
            continue
        if needs_review:
            review.append(path)
            if retrieval or overlay_active(preferences, path):
                values = [value for value in values_at(preferences, path)[0] if value in confirmed_values(preferences, path)]
        for value in values:
            items.append({'path': path, 'value': value, **item_identity(preferences, item_key(path, value), value)})
    legacy = {path: values_at(preferences, path)[0] for path in review}
    overlays = object_value(preferences.get('personalizationMemories'))
    legacy_rows = {name: [row[:2000] for row in overlays[name][:20] if isinstance(row, str)]
                   for name in {PATHS[path].overlay for path in review} if isinstance(overlays.get(name), list)}
    return {'items': sorted(items, key=lambda item: (item['path'], item['id'])),
            'review_paths': review, 'legacy_values': legacy, 'legacy_rows': legacy_rows, 'revision': inventory_revision(preferences),
            'path_revisions': {path: path_revision(preferences, path) for path in PATHS if group is None or path.split('.')[0] == group}}


def reconcile(before, after, *, moved=None):
    old = raw_items(before)
    new = raw_items(after)
    if old == new and before.get('personalizationMemories') == after.get('personalizationMemories'):
        return after
    identities = {}
    for key, (path, value) in new.items():
        previous_key = moved[0] if moved and moved[1] == key else key
        previous = old.get(previous_key)
        if previous is None:
            identities[key] = {'id': str(uuid4()), 'revision': str(uuid4())}
            continue
        identity = dict(item_identity(before, previous_key, previous[1]))
        if previous != (path, value) or overlay_active(before, path) != overlay_active(after, path):
            identity['revision'] = str(uuid4())
        identities[key] = identity
    versions = dict(object_value(object_value(before.get(METADATA)).get('path_versions')))
    for path in PATHS:
        if values_at(before, path) != values_at(after, path) or overlay_active(before, path) != overlay_active(after, path):
            versions[path] = str(uuid4())
    after[METADATA] = {**object_value(before.get(METADATA)), 'items': identities, 'path_versions': versions, 'version': str(uuid4())}
    return after


def patch_profile(preferences, patch, *, expected_revision=None, replacement=False):
    """Merge HTTP profile edits under the same lock and refresh identity metadata."""
    before = object_value(preferences)
    if METADATA in patch:
        raise ValueError('Internal preference metadata cannot be edited')
    if replacement and any(before.get(group) != patch.get(group) for group in GROUPS | {'places', 'personalizationMemories'}):
        raise ValueError('Use a preferences patch for managed preference fields')
    managed_changes = {group for group in GROUPS | {'personalizationMemories'} if group in patch and before.get(group) != patch[group]}
    if managed_changes and (expected_revision is not None and expected_revision != inventory_revision(before)
                            or expected_revision is None and any(group in before for group in managed_changes)):
        raise PreferenceConflict('Profile preferences changed; reload before editing')
    if 'longTermMemory' in patch and type(patch['longTermMemory']) is not bool:
        raise ValueError('longTermMemory must be a boolean')
    after = deepcopy(patch if replacement else before)
    if replacement and METADATA in before:
        after[METADATA] = deepcopy(before[METADATA])
    for group, value in patch.items():
        if group in GROUPS and group != 'nextTrip':
            if not isinstance(value, dict):
                raise ValueError('Expected an object for ' + group)
            after[group] = {**object_value(before.get(group)), **deepcopy(value)}
        else:
            after[group] = deepcopy(value)
    for path, spec in PATHS.items():
        group, _, field = path.partition('.')
        if group not in patch or before.get(group) == after.get(group):
            continue
        if field and field not in patch[group] and (not spec.other or spec.other not in patch[group]):
            continue
        if path == 'nextTrip':
            validate_value(path, after[group])
        else:
            _, review = values_at(after, path)
            # The existing onboarding form permits an unfilled splurge Other.
            if review and not (path == 'travelStyle.splurges' and
                               after[group].get('other') == '' and
                               isinstance(after[group].get(field), list) and
                               all(isinstance(item, str) and item in spec.choices for item in after[group][field]) and
                               len(set(after[group][field])) == len(after[group][field])):
                raise ValueError('Invalid preference: ' + path)
    return reconcile(before, after)


def mutate(preferences, *, action, path, value=None, item_id=None, expected_revision=None, remove_fields=()):
    """Calculate a mutation; callers persist only after checking binding and taking a row lock."""
    before = object_value(preferences)
    rows, review = values_at(before, path)
    spec = PATHS[path]
    needs_review = review or overlay_active(before, path)
    group, _, field = path.partition('.')
    source = before.get(group, {})
    if needs_review and (not spec.multiple or not isinstance(source, dict) or not isinstance(source.get(field, []), list)):
        raise LegacyReviewRequired('Review this preference before replacing its stored value')
    confirmed = confirmed_values(before, path)
    selected = None
    previous_key = None
    if action != 'add':
        matches = [(row, item_key(path, row)) for row in rows
                   if item_identity(before, item_key(path, row), row)['id'] == item_id]
        if len(matches) != 1:
            raise PreferenceConflict('Preference no longer exists')
        selected, previous_key = matches[0]
        if item_identity(before, previous_key, selected)['revision'] != expected_revision:
            raise PreferenceConflict('Preference revision changed')
        if needs_review and selected not in confirmed:
            raise LegacyReviewRequired('Review this preference before editing its stored value')
    elif expected_revision not in {inventory_revision(before), path_revision(before, path)}:
        raise PreferenceConflict('Inventory changed')

    if path == 'nextTrip' and action == 'update':
        patch = NextTripFields.model_validate(value).model_dump(exclude_unset=True)
        value = {'hasTrip': False} if patch.get('hasTrip') is False else {**selected, **patch}
        if 'destinations' in patch and 'destination' not in patch:
            value['destination'] = ', '.join(patch['destinations'] or [])
        elif 'destination' in patch and 'destinations' not in patch:
            value.pop('destinations', None)
    if path == 'nextTrip' and action == 'delete' and remove_fields:
        removed = set(remove_fields)
        for cluster in ({'destination', 'destinations'}, {'dateMode', 'startDate', 'endDate', 'flexibleDays', 'flexibleMonths'},
                        {'adults', 'children', 'infants', 'pets'}):
            if removed & cluster:
                removed.update(cluster)
        value = {key: val for key, val in selected.items() if key not in removed}
        action = 'update'
    if action != 'delete':
        value = validate_value(path, value)
        if needs_review and isinstance(value, dict) and not isinstance(selected, dict) and value not in rows:
            if 'Other' in source.get(field, []) or source.get(spec.other):
                raise LegacyReviewRequired('Review the existing Other entry before replacing it')
    if action == 'add':
        if value in rows:
            if not needs_review or value in confirmed:
                return before, 'unchanged'
        if rows and not spec.multiple:
            raise PreferenceConflict('A value already exists')
        if value not in rows and any(item_key(path, value) == item_key(path, row) for row in rows):
            raise PreferenceConflict('An Other value already exists')
        if value not in rows:
            rows.append(value)
    elif action == 'update':
        if selected == value:
            return before, 'unchanged'
        if any(item_key(path, value) == item_key(path, row) for row in rows if row != selected):
            raise PreferenceConflict('The target value already exists')
        rows[rows.index(selected)] = value
    elif action == 'delete':
        rows.remove(selected)
    else:
        raise ValueError('Unknown action')

    after = deepcopy(before)
    if path == 'nextTrip':
        if rows:
            after[path] = rows[0]
        else:
            after.pop(path, None)
    elif needs_review:
        data = after.setdefault(group, {})
        raw_values = data.setdefault(field, [])
        # Keep legacy rows outside the current mutation, including invalid values
        # that values_at excludes from the typed list.
        if selected is not None:
            previous_value = selected if isinstance(selected, str) else 'Other'
            raw_values[:] = [entry for entry in raw_values if entry != previous_value]
        if action != 'delete':
            raw_value = value if isinstance(value, str) else 'Other'
            if raw_value not in raw_values:
                raw_values.append(raw_value)
        if isinstance(value, dict):
            data[spec.other] = value['text']
        elif isinstance(selected, dict):
            data[spec.other] = ''
    else:
        data = after.setdefault(group, {})
        if spec.multiple:
            data[field] = [row if isinstance(row, str) else 'Other' for row in rows]
            if spec.other:
                data[spec.other] = next((row['text'] for row in rows if isinstance(row, dict)), '')
        else:
            data[field] = rows[0] if rows else ''
    moved = (previous_key, item_key(path, value)) if action == 'update' else None
    after = reconcile(before, after, moved=moved)
    if needs_review:
        metadata = after.setdefault(METADATA, {})
        by_path = metadata.setdefault('confirmed_during_review', {})
        by_path[path] = [entry for entry in confirmed if entry != selected]
        if action != 'delete':
            by_path[path].append(value)
    return after, 'applied'


def execute_mutation(preferences, command, *, inventory_version=None):
    arguments = command.model_dump(exclude_unset=True, mode='json')
    if command.action == 'add':
        arguments['expected_revision'] = inventory_version
    return mutate(preferences, **arguments)


def change_legacy_note(preferences, *, group, index, value, expected_revision):
    if expected_revision != inventory_revision(preferences):
        raise PreferenceConflict('Inventory changed')
    notes = object_value(preferences.get('personalizationMemories')).get(group)
    visible = [position for position, note in enumerate(notes[:20]) if isinstance(note, str)] if isinstance(notes, list) else []
    if not 0 <= index < len(visible):
        raise PreferenceConflict('Note no longer exists')
    position = visible[index]
    previous = notes[position][:2000]
    if value is not None:
        value = value.strip()
        if not value:
            raise ValueError('Note cannot be empty')
        if value == previous:
            return preferences, 'unchanged'
    after = deepcopy(preferences)
    updated = after['personalizationMemories'][group]
    if value is None:
        updated.pop(position)
    else:
        updated[position] = value
    return reconcile(preferences, after), 'applied'


def resolve_overlay(preferences, *, group, selected, expected_revision):
    """Explicitly resolve legacy display overrides or invalid typed rows."""
    before = object_value(preferences)
    if expected_revision != inventory_revision(before):
        raise PreferenceConflict('Inventory changed')
    group_paths = [path for path, spec in PATHS.items() if (spec.overlay or 'Next trip') == group]
    overlay = object_value(before.get('personalizationMemories'))
    has_overlay = isinstance(overlay.get(group), list)
    paths = group_paths if has_overlay else [path for path in group_paths if values_at(before, path)[1]]
    if not paths or set(selected) - set(paths):
        raise ValueError('Unknown legacy group or selection')
    after = deepcopy(before)
    for path in paths:
        spec = PATHS[path]
        rows = [validate_value(path, row) for row in selected.get(path, [])]
        if len({item_key(path, row) for row in rows}) != len(rows) or (not spec.multiple and len(rows) > 1):
            raise ValueError('Conflicting choices')
        if path == 'nextTrip':
            if rows:
                after[path] = rows[0]
            else:
                after.pop(path, None)
            continue
        parent, field = path.split('.')
        data = after[parent] = object_value(after.get(parent))
        data[field] = [row if isinstance(row, str) else 'Other' for row in rows] if spec.multiple else (rows[0] if rows else '')
        if spec.other:
            data[spec.other] = next((row['text'] for row in rows if isinstance(row, dict)), '')
    if has_overlay:
        del after['personalizationMemories'][group]
    after = reconcile(before, after)
    metadata = after.setdefault(METADATA, {})
    for path in paths:
        object_value(metadata.get('confirmed_during_review')).pop(path, None)
    archive = object_value(metadata.get('resolved_overlays'))
    metadata['resolved_overlays'] = {**archive, group: {'overlay': overlay.get(group),
        'raw_groups': {path.split('.')[0]: before.get(path.split('.')[0]) for path in paths}}}
    metadata['version'] = str(uuid4())
    return after


def retrieval_items(preferences, paths):
    """Project only mapped source paths, with stable source identity and no review payload."""
    items = []
    for path in paths:
        values, review = values_at(preferences, path)
        if review or overlay_active(preferences, path):
            values = [value for value in values if value in confirmed_values(preferences, path)]
        items.extend({'path': path, 'value': value,
            **item_identity(preferences, item_key(path, value), value)} for value in values)
    return items
