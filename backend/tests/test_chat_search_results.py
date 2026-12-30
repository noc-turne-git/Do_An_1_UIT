"""Search card payloads survive a receipt and a history reload."""
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from ai.schemas.search_tools import SearchPresentation
from ai.workflows.request_updates import empty_request
from ai.workflows.turns import TurnResult
from app.db.models import ConversationRecord, ConversationTurnRecord, MessageRecord, PlaceRecord
from app.repositories.place_catalog import SEARCH_COLUMNS
from app.services.catalog_place_reader import SEARCH_FIELDS, project_details
from test_chat_api import setup_client


def presentation():
    return SearchPresentation(text='Kết quả đầy đủ', introduction='Mình tìm được 1 địa điểm.', conclusion='Nới lên 80.000đ?',
        items=[dict(place=dict(place_id='cafe-1', name='Cafe Đà Lạt',
            photos=[dict(url='https://example.org/cafe.jpg', attributions=['Catalog'])]),
            price_label='30.000–60.000đ', category_label='Quán cà phê')])


def test_search_cards_are_stored_in_the_assistant_receipt_and_replayed_in_history():
    app, session, user = setup_client()
    request = empty_request()
    conversation = ConversationRecord(conversation_id=uuid4(), user_id=user, revision=0,
        trip_request=request.model_dump(mode='json'))
    session.scalar.return_value = conversation
    cards = presentation()
    with patch('app.api.chat.run_turn', return_value=TurnResult(request, reply=cards.text, planning=False,
            search_results=cards)), TestClient(app) as client:
        response = client.post('/api/v1/chat/messages', json={
            'conversation_id': str(conversation.conversation_id), 'content': 'Tìm 3 quán cafe'})
    assert response.status_code == 201, response.text
    payload = response.json()['assistant']
    assert payload['search_results'] == cards.model_dump(mode='json')
    receipt, = [call.args[0] for call in session.add.call_args_list if isinstance(call.args[0], ConversationTurnRecord)]
    assert receipt.response_payload['assistant']['search_results'] == payload['search_results']
    session.scalars.return_value = [MessageRecord(message_id=payload['message_id'],
        conversation_id=conversation.conversation_id, role='assistant', content=cards.text,
        created_at=datetime.now(timezone.utc))]
    session.execute.return_value = [SimpleNamespace(assistant_id=payload['message_id'],
        trip_snapshot=request.model_dump(mode='json'), previous_trip_snapshot=None, planning_turn=False,
        search_results=receipt.response_payload['assistant']['search_results'], favorite_card=None,
        preference_card=None, suggestion_card=None, next_trip_offer=None, message_itinerary_id=None,
        legacy_summary_id=None, has_message_itinerary=True, itinerary_display=None, turn_baseline=None,
        tool_status='COMPLETED')]
    with TestClient(app) as client:
        history = client.get(f'/api/v1/chat/conversations/{conversation.conversation_id}/messages')
    assert history.status_code == 200, history.text
    assert history.json()[0]['search_results'] == payload['search_results']


def test_search_projection_loads_photos_including_valid_inline_images():
    from base64 import b64encode
    inline = 'data:image/png;base64,' + b64encode(b'\x89PNG\r\n\x1a\nfixture').decode()
    row = PlaceRecord(place_id='cafe-1', name='Cafe', photos=[
        dict(url=inline), dict(url='https://example.org/cafe.jpg'), dict(url='javascript:bad'),
        dict(url='data:image/svg+xml;base64,PHN2Zz4=')])
    result = project_details(row, SEARCH_FIELDS)
    assert [photo.url for photo in result.place.photos] == [inline, 'https://example.org/cafe.jpg']
    assert 'photos' in {column.key for column in SEARCH_COLUMNS}
