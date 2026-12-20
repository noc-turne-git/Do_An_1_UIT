"""Strict destination transport and lossless business-contract conversion."""
import asyncio
import pytest
from pydantic import TypeAdapter, ValidationError

from ai.agents.destination.output import DestinationAgentOutput
from ai.agents.destination.agent import DestinationAgent
from ai.agents.llm.openai import strict_schema
from ai.workflows.request_updates import RequestPatch, empty_request
from shared.contracts import DestinationResult


def test_destination_output_schema_is_strict_compatible():
    schema = TypeAdapter(DestinationAgentOutput).json_schema()
    strict_schema(schema)
    assert DestinationAgentOutput.model_fields.keys() == DestinationResult.model_fields.keys()
    assert TypeAdapter(DestinationResult).json_schema()['$defs']['ConstraintProposal']['properties']['proposed_values']['additionalProperties']
    strict_schema(TypeAdapter(RequestPatch).json_schema())


def test_conversion_rejects_duplicate_or_invalid_values():
    base = {'request_type': 'IMPLICIT', 'selected_region': None,
            'selection_status': 'no_valid_candidate', 'selection_reason': '',
            'candidate_regions': [], 'missing_fields': [],
            'recovery': {'reason': 'No match', 'fields': ['budget.amount'],
                'constraint_proposal': {'proposal_id': 'p', 'fields': ['budget.amount'],
                    'current_values': None, 'proposed_values': [{'path': 'budget.amount', 'value_json': '1'}],
                    'reason': 'More budget'}}}
    assert DestinationAgentOutput.model_validate(base).to_destination_result().recovery.constraint_proposal.current_values is None
    base['recovery']['constraint_proposal']['proposed_values'].append({'path': 'budget.amount', 'value_json': '2'})
    with pytest.raises(ValueError, match='duplicate proposed_values path'):
        DestinationAgentOutput.model_validate(base).to_destination_result()
    base['recovery']['constraint_proposal']['proposed_values'] = [{'path': 'budget.amount', 'value_json': '1'}]
    base['recovery']['constraint_proposal']['fields'] = ['trip.start_date']
    with pytest.raises(ValidationError, match='proposal values must match unique fields'):
        DestinationAgentOutput.model_validate(base).to_destination_result()
    base['recovery']['constraint_proposal']['fields'] = ['budget.amount']
    base['recovery']['constraint_proposal']['proposed_values'][0]['value_json'] = '{invalid'
    with pytest.raises(ValueError):
        DestinationAgentOutput.model_validate(base).to_destination_result()


def test_destination_agent_uses_transport_model_and_returns_business_contract(monkeypatch):
    async def generate(self, name, prompt, schema, data):
        assert name == 'destination_agent'
        assert schema is DestinationAgentOutput
        return schema.model_validate({'request_type': 'IMPLICIT', 'selected_region': None,
            'selection_status': 'no_valid_candidate', 'selection_reason': 'No match',
            'candidate_regions': [], 'missing_fields': []})

    monkeypatch.setattr(DestinationAgent, '_generate', generate)
    result = asyncio.run(DestinationAgent(None).select(empty_request()))
    assert isinstance(result, DestinationResult)


@pytest.mark.parametrize('recover', [True, False])
def test_destination_validation_feedback_stays_with_agent_a(monkeypatch, recover):
    from ai.agents.llm import MockLLMAdapter
    from ai.agents.runtime.harness import AgentHarness
    from ai.config import AISettings
    from orchestrator_support import chat, planning_call
    from test_destination_resolution import result
    from test_graph_workflow import workflow
    from test_intent_action_pr2 import partial_destination
    from ai.workflows.planning.mock_workflow import mock_components

    invalid = result('selected').model_dump(mode='json')
    offer = result().model_dump(mode='json')
    invalid_list = result().model_dump(mode='json')
    invalid_list['candidate_regions'][0]['candidate_id'] = None
    agent = MockLLMAdapter([dict(kind='final', output=invalid),
                            dict(kind='final', output=offer if recover else invalid_list)])
    monkeypatch.setattr('ai.agents.destination.agent.create_agent_harness', lambda *_: AgentHarness(agent))
    components = mock_components()
    components.destination_agent = DestinationAgent(AISettings(_env_file=None))
    outer = MockLLMAdapter([planning_call(action='destination_recommendation')])
    composer = MockLLMAdapter([])
    turn = chat(workflow(components), 'Gợi ý giúp mình', llm=outer, composer=composer, seed=partial_destination())
    assert len(agent.requests) == 2 and len(outer.requests) == 1 and not composer.requests
    feedback = agent.requests[1].messages[-1]['content']
    assert feedback['validation_error'] == 'INVALID_AGENT_OUTPUT'
    assert feedback['previous_output'] == invalid and feedback['issues']
    if recover:
        assert turn.tool_status == 'NEEDS_INPUT'
        assert turn.run.outputs['destination_agent'].model_dump(mode='json') == offer
        assert turn.run.state.destination_round == 1
    else:
        assert turn.error == 'llm_output_invalid'
        assert turn.run is None


def test_destination_provider_error_retains_the_issued_question():
    from orchestrator_support import MockLLMAdapter, chat, planning_call
    from shared.errors import ApplicationError
    from test_intent_action_pr2 import partial_destination
    from test_turn_processing import setup_turn

    graph, _, components = setup_turn()
    first = chat(graph, 'Gợi ý', planning_call(action='destination_recommendation'),
                 seed=partial_destination()).run
    before = first.model_dump(mode='json')
    components.destination_agent.select.side_effect = ApplicationError('external_api_error', 'Offline')
    outer = MockLLMAdapter([planning_call(action='selection_delegation')])
    composer = MockLLMAdapter([])
    failed = chat(graph, 'Bạn chọn giúp mình', previous=first, llm=outer, composer=composer)
    assert failed.error == 'external_api_error' and failed.tool_status == 'FAILED'
    assert failed.run.model_dump(mode='json') == before
    assert len(outer.requests) == 1 and not composer.requests
