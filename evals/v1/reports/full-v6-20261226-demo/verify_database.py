"""Read-only check that batch messages and receipts belong to the demo account."""
import base64
import hashlib
import json
import sys
from pathlib import Path
from uuid import UUID

BASE = Path(__file__).resolve().parent
ROOT = BASE.parents[3]
sys.path.insert(0, str(ROOT / 'backend'))
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session
from app.core.config import Settings
from app.db.models import ConversationRecord, ConversationTurnRecord, MessageRecord, TripRecord
from app.api.chat import ChatTurnView
from evals.v1.run import demo_access_token

token = demo_access_token()
payload = token.split('.')[1]
identity = json.loads(base64.urlsafe_b64decode(payload + '=' * (-len(payload) % 4)))
assert identity['email'] == 'demo@example.com'
owner = UUID(identity['sub'])
engine = create_engine(Settings().database_url.get_secret_value(), hide_parameters=True)
dataset = json.loads((BASE / 'dataset.json').read_text(encoding='utf-8'))
rows = []
saved_trip_checks = []
with Session(engine) as session:
    session.execute(text('SET TRANSACTION READ ONLY'))
    for scenario in dataset['scenarios']:
        for index, turn in enumerate(scenario['turns'], 1):
            folder = ROOT / 'evals/v1/trace' / scenario['slug'] / BASE.name / f'turn_{index:02d}'
            meta = json.loads((folder / 'turn.json').read_text(encoding='utf-8'))
            response = json.loads((folder / 'response.json').read_text(encoding='utf-8'))
            conversation = session.get(ConversationRecord, UUID(meta['conversation_id']))
            receipt = session.get(ConversationTurnRecord, UUID(meta['input_id']))
            user = session.get(MessageRecord, UUID(response['message_id']))
            assistant = session.get(MessageRecord, UUID(response['assistant']['message_id']))
            checks = dict(demo_owner=conversation.user_id == owner,
                          title_matches_batch=conversation.title.startswith(f'Eval {BASE.name} '),
                          account_not_guest=conversation.anonymous_session_id is None,
                          input_matches_database=user.content == turn['user'],
                          assistant_matches_database=assistant.content == response['assistant']['content'],
                          receipt_public_projection_matches_export=ChatTurnView.model_validate(
                              receipt.response_payload).model_dump(mode='json') == response,
                          input_id_matches_receipt=str(receipt.input_id) == meta['input_id'])
            rows.append(dict(scenario_id=scenario['id'], turn_id=turn['id'],
                             conversation_id=meta['conversation_id'], run_id=meta['run_id'],
                             input_id=meta['input_id'], checks=checks,
                             private_receipt_fields=sorted(set(receipt.response_payload)-set(response)),
                             assistant_sha256=hashlib.sha256(assistant.content.encode()).hexdigest()))
            assert all(checks.values()), (scenario['id'], turn['id'], checks)
    for saved in json.loads((BASE / 'saved_trips.json').read_text(encoding='utf-8')):
        if not saved['saved']:
            continue
        trip = session.get(TripRecord, UUID(saved['trip_id']))
        checks = dict(demo_owner=trip.user_id == owner, in_trip_library=not trip.is_chat_draft,
                      correct_saved_itinerary=str(trip.saved_itinerary_id) == saved['itinerary_id'])
        assert all(checks.values()), checks
        saved_trip_checks.append(dict(trip_id=saved['trip_id'], itinerary_id=saved['itinerary_id'], checks=checks))
    session.rollback()
engine.dispose()
result = dict(email='demo@example.com', account_id=str(owner), read_only=True,
              conversations=len({row['conversation_id'] for row in rows}),
              verified_turns=len(rows), verified_messages=2*len(rows), all_checks_passed=True,
              saved_trips=saved_trip_checks, turns=rows)
(BASE / 'database_verification.json').write_text(json.dumps(result, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
print(json.dumps({k:v for k,v in result.items() if k!='turns'}, ensure_ascii=False))
