"""Receipt persistence and catalog projection for sourced destination cards."""
import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

from fastapi.testclient import TestClient
from ai.schemas.destination_showcase import DestinationShowcase
from ai.workflows.request_updates import empty_request
from ai.workflows.turns import TurnResult
from app.db.models import ConversationRecord, ConversationTurnRecord
from app.services.catalog_place_reader import CatalogPlaceReader
from app.services.chat_context import load_destination_showcase, showcase_references
from test_chat_api import setup_client


def presentation():
    return DestinationShowcase.model_validate(dict(question_id=str(uuid4()), episode_id=str(uuid4()),
        generated_at=datetime.now(timezone.utc), window_start='2026-12-28', window_end='2027-01-26',
        window_kind='reference', cities={'da_nang': 'Đà Nẵng'}, content=dict(introduction='Gợi ý cho bạn.',
            destinations=[dict(area_id='da_nang', headline='Biển xanh', description='Nghỉ ngơi bên biển.',
                why_it_fits='Thích hợp chụp ảnh.', highlights=[dict(place_id='beach', experience='Tản bộ.')],
                events=[], considerations='Giá cần được xác minh.')], comparison=[],
            recommendation='Bạn có thể cân nhắc.', follow_up_question='Bạn thích nơi nào?'),
        places=[dict(place_id='beach', name='Mỹ Khê', area_id='da_nang', photos=[{'url': 'https://example.org/beach.jpg'}])],
        sources=[], warnings=[]))


def test_assistant_receipt_keeps_the_exact_showcase_for_replay():
    app, session, user = setup_client()
    request = empty_request()
    conversation = ConversationRecord(conversation_id=uuid4(), user_id=user, revision=0,
                                      trip_request=request.model_dump(mode='json'))
    session.scalar.return_value = conversation
    showcase = presentation()
    turn = TurnResult(request, reply='Gợi ý cho bạn.', planning=False, destination_showcase=showcase)
    with patch('app.api.chat.run_turn', return_value=turn), TestClient(app) as client:
        response = client.post('/api/v1/chat/messages', json={
            'conversation_id': str(conversation.conversation_id), 'content': 'Gợi ý Đà Nẵng'})
    assert response.status_code == 201, response.text
    payload = response.json()
    assert payload['assistant']['destination_showcase'] == showcase.model_dump(mode='json')
    receipts = [c.args[0] for c in session.add.call_args_list if isinstance(c.args[0], ConversationTurnRecord)]
    assert len(receipts) == 1
    assert receipts[0].response_payload['assistant']['destination_showcase'] == payload['assistant']['destination_showcase']


def test_latest_presentation_restores_place_references_without_images_in_model_context():
    session = MagicMock()
    data = presentation()
    session.scalar.return_value = data.model_dump(mode='json')
    restored = load_destination_showcase(session, SimpleNamespace(conversation_id=uuid4()))
    assert restored == data
    reference, = showcase_references(restored)
    assert reference.place_id == 'beach' and reference.area_id == 'da_nang'
    assert 'photos' not in str(restored.reference_context())
    assert 'https://example.org/beach.jpg' not in str(restored.reference_context())
    session.scalar.return_value = {'old': 'invalid'}
    assert load_destination_showcase(session, SimpleNamespace(conversation_id=uuid4())) is None


def test_catalog_reader_preserves_inline_photo_and_explicit_unknown_price():
    reader = CatalogPlaceReader(None)
    rows = [dict(place_id='p', name='Mỹ Khê', area_id='da_nang', description='Biển đẹp',
                 primary_taxonomy='beach', address='Đà Nẵng', rating=4.5, price={'price_status': 'UNKNOWN'},
                 photos=[dict(url='data:image/jpeg;base64,AAAA', attributions=['Nguồn catalog'])])]
    session = MagicMock()
    session.execute.return_value.mappings.return_value.all.return_value = rows
    async def read(query, *args, **kwargs):
        return query(session, *args, **kwargs)
    reader._read = read
    result, = asyncio.run(reader.read_destination_candidates(['da_nang'], empty_request()))
    assert result.photos == rows[0]['photos'] and result.price == {'price_status': 'UNKNOWN'}
    assert result.model_facts()['has_photo']
    assert 'photos' not in result.model_facts()
    statement, params = session.execute.call_args.args
    assert 'PARTITION BY area_id' in str(statement) and 'area_rank <= 15' in str(statement)
    assert params['areas'] == ['da_nang']
