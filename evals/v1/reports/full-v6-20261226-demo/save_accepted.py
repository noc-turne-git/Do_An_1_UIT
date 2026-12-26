"""Save accepted batch itineraries through the existing demo-account API after evaluation."""
import json
from pathlib import Path
from evals.v1.run import ChatAPI, demo_access_token

BASE = Path(__file__).resolve().parent
manifest = json.loads((BASE / 'manifest.json').read_text(encoding='utf-8'))
assert manifest['status'] in {'completed', 'completed_with_errors', 'failed'}
assert manifest['auth_email'] == 'demo@example.com'
api = ChatAPI(manifest['base_url'], token=demo_access_token())
results = []
for scenario, record in manifest['scenarios'].items():
    conversation_id = record.get('conversation_id')
    if not conversation_id:
        continue
    endpoint = f'/api/v1/chat/conversations/{conversation_id}'
    checkpoint = api.request('GET', endpoint + '/checkpoint')
    assert checkpoint['status'] == 200, scenario
    body = checkpoint['body']
    itinerary_id = body.get('itinerary_id') or (body.get('latest_itinerary') or {}).get('itinerary_id')
    if not itinerary_id:
        results.append(dict(scenario_id=scenario, conversation_id=conversation_id,
                            saved=False, reason='No accepted itinerary; conversation and workflow already persisted.'))
        continue
    request = dict(itinerary_id=itinerary_id, expected_revision=body['revision'])
    response = api.request('POST', endpoint + '/save-trip', request)
    assert response['status'] == 200, (scenario, response['status'])
    assert response['body']['saved_itinerary_id'] == itinerary_id
    results.append(dict(scenario_id=scenario, conversation_id=conversation_id,
                        saved=True, trip_id=response['body']['trip_id'], itinerary_id=itinerary_id,
                        request=request, http_status=response['status']))
(BASE / 'saved_trips.json').write_text(json.dumps(results, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
print(json.dumps(dict(saved=sum(r['saved'] for r in results), scenarios=results), ensure_ascii=False))
