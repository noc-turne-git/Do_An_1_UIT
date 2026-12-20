"""Reject invalid cost categories before a workflow write and let its author retry."""
import json
from unittest.mock import AsyncMock

import pytest

from ai.agents.llm import MockLLMAdapter
from ai.orchestration.request_updates import InvalidBudgetCategories, RequestPatch, apply_changes
from orchestrator_support import change, chat, planning_call
from shared.contracts import TripRequest
from test_destination_resolution import request
from test_graph_workflow import workflow


@pytest.mark.parametrize('field', ['budget.includes', 'budget.excludes'])
def test_invalid_categories_preserve_entire_previous_request(field):
    seed = TripRequest.model_validate(request('EXPLICIT'))
    before = seed.model_dump_json()
    patch = RequestPatch.model_validate({'changes': [
        change('budget.amount', 1), change(field, ['food', 'ở', 'vé'])]})
    with pytest.raises(InvalidBudgetCategories) as exc:
        apply_changes(seed, patch, model_patch=True)
    assert exc.value.detail == dict(code='invalid_budget_categories', field=field,
        invalid_values=['ở', 'vé'],
        allowed_values=['food', 'accommodation', 'attraction_tickets', 'local_transport', 'all'])
    assert seed.model_dump_json() == before


@pytest.mark.parametrize('values', [[], ['food', 'accommodation', 'attraction_tickets'],
                                    ['local_transport'], ['all'], ['hotel', 'tickets']])
def test_supported_categories_accept_legacy_aliases_and_preserve_raw_patch(values):
    from shared.budget_scope import budget_category
    seed = TripRequest.model_validate(request('EXPLICIT'))
    patch = RequestPatch.model_validate({'changes': [change('budget.includes', values)]})
    updated = apply_changes(seed, patch, model_patch=True)
    assert updated.budget.includes == [budget_category(item) or item for item in values]
    assert json.loads(patch.changes[0].value_json) == values


def test_originating_orchestrator_receives_categories_and_retries_once():
    seed = TripRequest.model_validate(request('USER_UNKNOWN'))
    llm = MockLLMAdapter([
        planning_call(change('budget.includes', ['food', 'ở', 'vé']),
                      action='destination_recommendation'),
        planning_call(change('budget.includes', ['food', 'accommodation', 'attraction_tickets']),
                      call_id='repair', action='destination_recommendation')])
    turn = chat(workflow(), 'Ngân sách gồm ăn, ở và vé', seed=seed, llm=llm)
    assert len(llm.requests) == 2
    feedback = json.loads(llm.requests[1].messages[-1]['output']['validation_error'])
    assert feedback['code'] == 'invalid_budget_categories'
    assert feedback['invalid_values'] == ['ở', 'vé']
    assert turn.request.budget.includes == ['food', 'accommodation', 'attraction_tickets']
    assert llm.requests[1].messages[-2]['tool_calls'][0]['arguments']['changes'][0] == change(
        'budget.includes', ['food', 'ở', 'vé'])


def test_exhausted_retry_explains_budget_failure_without_workflow_execution():
    seed = TripRequest.model_validate(request('EXPLICIT'))
    before = seed.model_dump_json()
    graph = workflow()
    graph.run_turn = AsyncMock(wraps=graph.run_turn)
    bad = change('budget.includes', ['ở', 'vé'])
    llm = MockLLMAdapter([planning_call(bad), planning_call(bad, call_id='repair')])
    turn = chat(graph, 'Ngân sách gồm ăn, ở và vé', seed=seed, llm=llm)
    assert len(llm.requests) == 2
    assert turn.error == 'INVALID_ANSWER'
    assert 'phạm vi ngân sách' in turn.reply
    assert seed.model_dump_json() == before
    graph.run_turn.assert_not_called()
