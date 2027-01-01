"""Sending a message starts loading the local embedding model before the turn runs."""
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient

from ai.workflows.request_updates import empty_request
from ai.workflows.turns import TurnResult
from test_chat_api import setup_client


def test_message_warms_the_model_before_the_turn():
    app, _, _ = setup_client()
    calls = MagicMock()
    calls.attach_mock(AsyncMock(return_value=TurnResult(empty_request(), 'Chào bạn', planning=False)), "turn")
    with (patch('app.api.chat.warm_local_embedding', calls.warm), patch('app.api.chat.run_turn', calls.turn),
          TestClient(app) as client):
        response = client.post('/api/v1/chat/messages', json={'content': 'Xin chào'})
    assert response.status_code == 201, response.text
    assert [call[0] for call in calls.mock_calls][:2] == ['warm', 'turn']
    calls.warm.assert_called_once_with(app.state.settings)
