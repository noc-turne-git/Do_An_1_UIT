"""Regenerate public wire schemas: python -m shared.export_schemas."""
import json
import re
from pathlib import Path
from shared import contracts


def export():
    from ai.orchestration.interaction_contracts import InteractionAnswer, InteractionQuestion
    from ai.orchestration.planning_handoff import PlanningHandoff

    target = Path(__file__).parent / 'schemas'
    target.mkdir(exist_ok=True)
    public = [getattr(contracts, name) for name in (
        'TripRequest', 'DestinationResult', 'PlaceCandidate', 'CostedPlaceCandidate',
        'TimeConstraints', 'PlanningInput', 'Itinerary', 'ValidationResult', 'WorkflowState',
        'PendingQuestion', 'QuestionOption', 'AnswerHistory', 'DestinationEpisode', 'DestinationConversation',
    )]
    for model in (*public, InteractionQuestion, InteractionAnswer, PlanningHandoff):
        schema = model.model_json_schema()
        schema['$schema'] = 'https://json-schema.org/draft/2020-12/schema'
        filename = re.sub(r'(?<!^)(?=[A-Z])', '_', model.__name__).lower() + '.json'
        path = target / filename
        if path.exists() and json.loads(path.read_text(encoding='utf-8')) == schema:
            continue
        path.write_text(json.dumps(schema, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')


if __name__ == '__main__':
    export()
