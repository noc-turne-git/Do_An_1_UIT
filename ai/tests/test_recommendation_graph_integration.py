"""Recommendation wiring preserves consultation, confirmation and turn edits."""
import asyncio
from datetime import date
from unittest.mock import AsyncMock, Mock

import pytest

from ai.agents.destination.agent import CatalogDestinationAgent, DestinationAgent, ExplicitDestinationAgent
from ai.agents.recommendation.agent import GoogleRecommendationAgent, RecommendationResult
from ai.config import AISettings
from ai.interface import build_orchestrator
from ai.orchestration.destination_response import DestinationWording
from ai.orchestration.graph_workflow import GraphRun
from ai.orchestration.mock_workflow import fixture, mock_components
from shared.contracts import PlaceCandidate, RecommendationReport, TripRequest
from support import confirmed_trip_request


def test_explicit_adapter_forwards_consultation_context_and_confirmation():
    fallback = mock_components().destination_agent
    fallback.select = AsyncMock(wraps=fallback.select)
    wording = DestinationWording(opening='Đã chọn điểm đến.', summary_intro='Thông tin chuyến đi:')
    fallback.confirmation = AsyncMock(return_value=wording)
    adapter = ExplicitDestinationAgent(fallback)
    data = confirmed_trip_request()
    data['destination'].update(city=None, selection_intent='USER_UNKNOWN',
        selection_authority='USER', destination_source=None, selection_provenance=None)
    request = TripRequest.model_validate(data)
    context = {'conversation': {'rejected_candidates': []}, 'can_ask_more': False}
    result = asyncio.run(adapter.select(request, context=context))
    assert result.selection_status == 'needs_user_choice'
    fallback.select.assert_awaited_once_with(request, context=context)
    assert asyncio.run(adapter.confirmation(request, result)) == wording

    explicit = TripRequest.model_validate(confirmed_trip_request())
    selected = asyncio.run(adapter.select(explicit, context=context))
    assert selected.destination_source == 'user'
    assert selected.selected_region.city == explicit.destination.city
    assert fallback.select.await_count == 1
    assert ExplicitDestinationAgent().confirmation is None


@pytest.mark.parametrize('empty', [False, True])
def test_recommendation_report_survives_snapshot_and_refreshes_on_edit(monkeypatch, empty):
    settings = AISettings(llm_provider='openai', openai_model='test-model',
        openai_api_key='test-key', place_recommendation_enabled=True)
    wording = DestinationWording(opening='Đã chọn điểm đến.', summary_intro='Thông tin chuyến đi:')
    generate = AsyncMock(return_value=wording)
    monkeypatch.setattr(DestinationAgent, '_generate', generate)
    places = [] if empty else [PlaceCandidate.model_validate(p) for p in fixture('place_candidates')]
    report = RecommendationReport(exhausted=empty, request_count=0, request_limit=0,
        pool_size=0, quotas={}, exhausted_groups=[], warnings=[])
    find = AsyncMock(side_effect=lambda *args, **kwargs: RecommendationResult(places, report))
    monkeypatch.setattr(GoogleRecommendationAgent, 'find', find)
    catalog = Mock(list_areas=AsyncMock(return_value=['da_lat']))
    graph = build_orchestrator(settings, place_catalog=catalog)
    assert isinstance(graph.components.destination_agent, CatalogDestinationAgent)
    request = TripRequest.model_validate(confirmed_trip_request())
    result = asyncio.run(graph.run(request, current_date=date(2026, 11, 4),
                                   answer_raw='L?p l?ch ?i ?? L?t.'))
    assert result.recommendation_report == report
    assert find.await_count == 1
    restored = GraphRun.model_validate_json(result.model_dump_json())
    assert restored.recommendation_report == report
    if empty:
        assert result.stop_reason == 'place_recommendation_limit'
        assert result.state.status == 'failed'
    else:
        assert result.state.status == 'completed', result.errors
        assert result.destination_confirmation
        generate.assert_awaited_once()
        edited = asyncio.run(graph.run(request, current_date=date(2026, 11, 4),
            previous=restored, answer_raw='Giữ điểm đến và lập lại lịch trình.'))
        assert edited.state.status == 'completed', edited.errors
        assert edited.recommendation_report == report
        assert find.await_count == 2
