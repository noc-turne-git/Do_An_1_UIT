"""Expose issued planning actions and bind a model answer without interpreting user text."""
from uuid import uuid4

from pydantic import TypeAdapter

from ai.orchestration.budget_interactions import _BOOLEANS, _COUNTS, _TEXT
from ai.orchestration.interaction_contracts import InteractionAction, InteractionAnswer, InteractionQuestion, PriceEvidence
from shared.contracts import AnswerHistory


def model_question(question):
    issued = InteractionQuestion.model_validate(question.interaction)
    projection = issued.model_dump(mode='json', exclude={
        'question_id', 'input_revision', 'dependency_fingerprint'}, exclude_defaults=True)
    for option in projection.get('options', []):
        # A model selects an ID; the validated snapshot already owns its action.
        option.pop('action', None)
    evidence = issued.evidence
    templates = []
    if isinstance(evidence, PriceEvidence):
        fields = set(evidence.fact_keys)
        selection = {}
        if 'service_scope' in fields and evidence.service_scopes:
            selection['service_scope'] = 'string enum: ' + '|'.join(evidence.service_scopes)
        if 'rate_index' in fields and evidence.rate_indexes:
            selection['rate_index'] = 'integer enum: ' + '|'.join(map(str, evidence.rate_indexes))
        if 'conditions_confirmed' in fields:
            selection['conditions_confirmed'] = 'boolean'
        if 'room_occupancies' in fields:
            selection['room_occupancies'] = '[positive integer]; total equals party_size'
        calculations = {key: 'positive integer' if key in _COUNTS else 'boolean' if key in _BOOLEANS
                        else 'nonempty string' for key in sorted(fields & (_COUNTS | _BOOLEANS | _TEXT))}
        if calculations:
            selection['calculation_inputs'] = calculations
        if selection:
            templates.append(dict(kind='confirm_price_facts', place_id=evidence.place_id,
                                  tariff_fingerprint=evidence.tariff_fingerprint, selection=selection))
    if 'accommodation_nights' in issued.fields:
        templates.append(dict(kind='confirm_accommodation_nights', nights='integer >= 0, less than trip days'))
    patch_fields = [field for field in issued.fields if field in {
        'budget.amount', 'budget.max_overrun_percent', 'travelers.children_ages', 'trip.room_requirement'}]
    if patch_fields:
        templates.append(dict(kind='confirm_request_patch', changes=[dict(
            field=field, previous=issued.current_values.get(field), value={
                'travelers.children_ages': '[integer 0..17]; one per child',
                'trip.room_requirement': '{room_count:positive integer|null,occupancies:[positive integer]}',
            }.get(field, 'number >= 0')) for field in patch_fields]))
    if templates:
        projection['action_templates'] = templates
    return projection


def bind_planning_response(context, response):
    question = context.question
    if not question or question.kind != 'planning_interaction' or context.previous is None:
        raise ValueError('planning_response requires the active planning_interaction question')
    if context.answer is not None:
        raise ValueError('Do not replace an already submitted typed planning answer')
    issued = InteractionQuestion.model_validate(question.interaction)
    if response.option_id is not None:
        option = next((item for item in issued.options if item.option_id == response.option_id), None)
        if option is None:
            raise ValueError('planning_response.option_id must belong to the issued interaction options')
        action = option.action.model_copy(deep=True)
    else:
        action = TypeAdapter(InteractionAction).validate_json(response.action_json, strict=True)
        if action.kind in {'confirm_identity', 'approve_scope', 'decline', 'unknown'}:
            raise ValueError('Select an issued option_id for this planning action')
    typed = InteractionAnswer(question_id=issued.question_id, expected_input_revision=issued.input_revision,
                              option_id=response.option_id, action=action)
    typed.validate_for(issued)
    return AnswerHistory(answer_id=uuid4(), question_id=question.question_id, episode_id=question.episode_id,
        round=question.round, kind=question.kind, asked_fields=question.fields, question=question.question,
        answer_raw=context.content, resolved_fields=[], declared_unknown_fields=[],
        interaction=typed.model_dump(mode='json'))
