"""Seed the checked-in itinerary into a development Supabase project."""
import json
import os
from pathlib import Path
from uuid import UUID

import httpx
from sqlalchemy import select

from app.core.config import Settings
from app.db.models import ProfileRecord, TripRecord
from app.db.session import Database
from app.repositories.artifacts import ArtifactRepository
from app.repositories.places import PlaceRepository
from app.repositories.results import ResultRepository
from app.repositories.workflows import RequestRepository, TripRepository
from shared.contracts import Itinerary, PlaceCandidate

SAMPLES = Path(__file__).resolve().parents[2] / 'shared' / 'samples'
EMAIL = 'itinerary-test@example.com'
TITLE = 'Đà Lạt — lịch trình mẫu 3 ngày'


def load_sample():
    itinerary = Itinerary.model_validate_json((SAMPLES / 'itinerary.json').read_text(encoding='utf-8'))
    facts = json.loads((SAMPLES / 'itinerary_places.json').read_text(encoding='utf-8'))
    types_by_place = {
        activity.place_id: activity.types for day in itinerary.days for activity in day.activities
    }
    places = []
    for place_id, types in types_by_place.items():
        place = facts[place_id]
        places.append(PlaceCandidate(
            place_id=place_id, name=place['name'], category='sightseeing', types=types,
            google_place_id=None, google_maps_url=None, rating=None, user_rating_count=None,
            business_status=None, photos=[], cluster_id=None,
            location={'latitude': place['latitude'], 'longitude': place['longitude'], 'address': None},
            opening_hours={'timezone': 'Asia/Ho_Chi_Minh', 'weekly_schedule': [], 'special_hours': []},
            visit_duration={'min_minutes': 15, 'typical_minutes': 60, 'max_minutes': 120, 'source': 'mock'},
            suitability={'score_places': 100, 'matched_interests': [], 'reason': 'Sample itinerary'},
            constraints={'reservation_required': False, 'accessibility_notes': []},
            data_quality={'source': 'mock', 'opening_hours_verified': False, 'last_verified_at': None},
            source={'type': 'agent_suggested'},
        ))
    return itinerary, places


def ensure_account(settings: Settings, password: str) -> UUID:
    auth_url = settings.supabase_url.rstrip('/') + '/auth/v1'
    public_key = settings.supabase_publishable_key.get_secret_value()
    credentials = {'email': EMAIL, 'password': password}
    with httpx.Client(base_url=auth_url, timeout=10) as client:
        response = client.post('token', params={'grant_type': 'password'},
                               headers={'apikey': public_key}, json=credentials)
        if response.is_success:
            return UUID(response.json()['user']['id'])
        if response.status_code != 400 or response.json().get('error_code') != 'invalid_credentials':
            raise RuntimeError(f'Supabase Auth sign-in failed (HTTP {response.status_code})')
        service_key = os.environ.get('SUPABASE_SERVICE_ROLE_KEY')
        if not service_key:
            raise RuntimeError('Set SUPABASE_SERVICE_ROLE_KEY to create the test account')
        response = client.post('admin/users',
                               headers={'apikey': service_key, 'Authorization': f'Bearer {service_key}'},
                               json={**credentials, 'email_confirm': True,
                                     'user_metadata': {'first_name': 'Itinerary', 'last_name': 'Test'}})
        if response.is_success:
            return UUID(response.json()['id'])
        if response.json().get('error_code') in {'email_exists', 'user_already_exists'}:
            # Another seed may have created it after the first sign-in attempt.
            response = client.post('token', params={'grant_type': 'password'},
                                   headers={'apikey': public_key}, json=credentials)
            if response.is_success:
                return UUID(response.json()['user']['id'])
            raise RuntimeError('The test email already exists. Use its original test password.')
        raise RuntimeError(f'Supabase Auth account creation failed (HTTP {response.status_code})')


def seed_itinerary(session, user_id, itinerary, places):
    # Serialize repeat runs for the same account using the existing profile row.
    session.execute(select(ProfileRecord.id).where(ProfileRecord.id == user_id)
                    .with_for_update()).scalar_one()
    artifacts = ArtifactRepository(session, user_id)
    if session.get(TripRecord, itinerary.trip_id) is not None:
        saved = artifacts.latest_itinerary_for_trip(itinerary.trip_id)
        if saved is None or saved.payload != itinerary.model_dump(mode='json'):
            raise RuntimeError('The sample trip ID already exists with different data')
        return saved.artifact_id

    trip = TripRepository(session, user_id).create(title=TITLE, trip_id=itinerary.trip_id)
    request = RequestRepository(session, user_id).create(trip.trip_id, schema_version=itinerary.schema_version)
    PlaceRepository(session, user_id).save_candidates(request.request_id, places)
    artifact = artifacts.add(request.request_id, 'itinerary', itinerary)
    ResultRepository(session, user_id).itinerary(request.request_id, artifact, itinerary, attempt_no=1)
    return artifact.artifact_id


def main():
    settings = Settings()
    password = os.environ.get('SAMPLE_ITINERARY_PASSWORD')
    if not password or not (settings.database_url and settings.supabase_url and settings.supabase_publishable_key):
        raise SystemExit('Set SAMPLE_ITINERARY_PASSWORD, DATABASE_URL, SUPABASE_URL and SUPABASE_PUBLISHABLE_KEY')
    itinerary, places = load_sample()
    database = Database(settings)
    try:
        user_id = ensure_account(settings, password)
        with database.sessions.begin() as session:
            artifact_id = seed_itinerary(session, user_id, itinerary, places)
    finally:
        database.dispose()
    print(f'Test account: {EMAIL}')
    print(f'Itinerary artifact: {artifact_id}')
    print(f'Open /trips/{itinerary.trip_id}')


if __name__ == '__main__':
    main()
