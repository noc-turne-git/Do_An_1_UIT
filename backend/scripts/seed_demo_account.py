"""Create the requested demo account and sample data; safe to run repeatedly.

Run from the repository root: .venv/Scripts/python backend/scripts/seed_demo_account.py
Uses backend/.env. Requires the Da Lat, Da Nang and Nha Trang catalogs. Upgrades only the previous demo seed.
"""
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, uuid5

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'backend'))

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from app.core.config import Settings
from app.db.session import Database
from app.db.models import (ConversationRecord, MessageRecord, PlaceRecord, ProfileRecord,
                           RequestPlaceCandidateRecord, SavedPlaceRecord, TripRecord)
from app.models.workspace import Activity, Workspace
from app.repositories.artifacts import ArtifactRepository
from app.repositories.results import ResultRepository
from app.repositories.workflows import RequestRepository, TripRepository
from shared.contracts import Itinerary

EMAIL = 'demo@example.com'
PASSWORD = '1'

# Only the times and sequence come from the template. Resolve every visit against
# the local catalog and never upsert sample rows into the shared places table.
VISITS = {
    'sample-dalat-ho-xuan-huong': 'Hồ Xuân Hương',
    'sample-dalat-vuon-hoa': 'Vườn hoa Thành phố Đà Lạt',
    'sample-dalat-nha-ga': 'Ga Đà Lạt',
    'sample-dalat-cho-da-lat': 'Chợ Đà Lạt',
    'sample-dalat-bao-tang': 'Bảo tàng Lâm Đồng',
    'sample-dalat-quang-truong': 'Quảng trường Lâm Viên',
    'sample-dalat-ho-tuyen-lam': 'Hồ Tuyền Lâm',
    'sample-dalat-thien-vien': 'Thiền viện Trúc Lâm',
    'sample-dalat-dinh-bao-dai': 'Dinh Bảo Đại',
}
DEMO_BOOKMARKS = {'market': 'Chợ Đà Lạt', 'yersin': 'Hồ Xuân Hương'}


def identifier(label):
    return uuid5(NAMESPACE_URL, f'travel-web/demo/{label}')


def catalog(session, area='da_lat', names=None, *, require_all=True):
    names = set(VISITS.values() if names is None else names)
    rows = session.scalars(select(PlaceRecord).where(
        PlaceRecord.area_id == area, PlaceRecord.name.in_(names),
        PlaceRecord.source.is_distinct_from('mock'),
        PlaceRecord.business_status.is_distinct_from('CLOSED_PERMANENTLY')))
    places = {}
    for row in rows:
        if row.name in places:
            raise RuntimeError(f'Ambiguous catalog entry: {row.name}')
        places[row.name] = row
    missing = names - places.keys()
    if require_all and missing:
        raise RuntimeError(f'Missing {area} catalog entries: {sorted(missing)}')
    return places


def save_bookmarks(session, profile, ids, places):
    for old_id in ids:
        place = (places[DEMO_BOOKMARKS[old_id]] if old_id in DEMO_BOOKMARKS
                 else session.get(PlaceRecord, old_id))
        if place is None or place.source == 'mock':
            raise RuntimeError(f'Cannot migrate saved place: {old_id}')
        session.execute(insert(SavedPlaceRecord).values(
            user_id=profile.id, place_id=place.place_id).on_conflict_do_nothing())
    profile.preferences = {k: v for k, v in profile.preferences.items() if k != 'savedPlaceIds'}


def save_schedule(session, trip, places, template):
    for day in template.days:
        for visit in day.activities:
            place = places[VISITS[visit.place_id]]
            visit.place_id = place.place_id
            visit.types = place.types or []
    template.summary.summary_message = 'Lịch trình Đà Lạt mẫu 3 ngày.'
    request = RequestRepository(session, trip.user_id).create(
        trip.trip_id, schema_version=template.schema_version)
    for place in places.values():
        session.add(RequestPlaceCandidateRecord(
            request_id=request.request_id, place_id=place.place_id,
            schema_version=template.schema_version, source_type='agent_suggested'))
    artifact = ArtifactRepository(session, trip.user_id).add(request.request_id, 'itinerary', template)
    ResultRepository(session, trip.user_id).itinerary(request.request_id, artifact, template, attempt_no=1)


# Preserve the original UUIDs so existing links still open the corrected trips.
# These are editable demo plans, not generated solver results.
COASTAL_TRIPS = [
    ('kyoto', 'Kyoto in Spring', 'Kyoto, Japan', 'da_nang', 'Đà Nẵng', date(2027, 4, 4), [
        ('Bảo tàng Điêu khắc Chăm', 'Cầu Rồng'),
        ('Chùa Linh Ứng Sơn Trà', 'Bãi biển Mỹ Khê'),
        ('Ngũ Hành Sơn', 'Làng đá mỹ nghệ Non Nước'),
        ('Bà Nà Hills', 'Cầu Vàng'),
        ('Chợ Hàn', 'Nhà thờ Chính tòa Đà Nẵng'),
        ('Bán đảo Sơn Trà', 'Công viên Biển Đông'),
        ('Bảo tàng Đà Nẵng', 'Chợ Cồn'),
    ]),
    ('lisbon', 'Lisbon Long Weekend', 'Lisbon, Portugal', 'nha_trang', 'Nha Trang', date(2027, 6, 14), [
        ('Bãi biển Nha Trang', 'Tháp Trầm Hương'),
        ('Hòn Chồng', 'Bảo tàng Alexandre Yersin'),
        ('Viện Hải dương học', 'Quảng trường 2 Tháng 4'),
        ('Chợ Đầm', 'Suối khoáng nóng Tháp Bà'),
    ]),
]


def seed_coastal_trips(session, profile, *, new_account):
    for label, old_title, old_destination, area, city, start, days in COASTAL_TRIPS:
        trip_id = identifier(label)
        if new_account:
            trip = TripRecord(trip_id=trip_id, user_id=profile.id, travelers=['Demo'], currency='VND')
            session.add(trip)
        else:
            trip = session.get(TripRecord, trip_id, with_for_update=True)
            if not trip or trip.user_id != profile.id or trip.destination != old_destination:
                continue
            if (trip.title != old_title or trip.workspace or trip.workspace_revision or
                    trip.start_date != start or trip.end_date != start + timedelta(days=len(days)-1)
                    or ArtifactRepository(session, profile.id).latest_itinerary_for_trip(trip_id)):
                raise RuntimeError(f'The old demo trip has been edited: {label}. Preserving existing data.')
            trip.workspace_revision += 1
        places = catalog(session, area, [name for day in days for name in day])
        activities = []
        for day, names in enumerate(days, 1):
            for name, (begin, end) in zip(names, [('08:30', '10:30'), ('14:00', '16:00')], strict=True):
                place = places[name]
                activities.append(Activity(id=identifier(f'{area}-{place.place_id}'), day=day,
                    name=place.name, place_id=place.place_id, category=place.category,
                    start_time=begin, end_time=end))
        trip.title = f'{city} · {len(days)} ngày'
        trip.destination = f'{city}, Việt Nam'
        trip.start_date = start
        trip.end_date = start + timedelta(days=len(days) - 1)
        trip.workspace = Workspace(activities=activities).model_dump(mode='json', exclude_unset=True)
    places = profile.preferences.get('places', {})
    if places.get('wishlist') == ['Kyoto', 'Lisbon']:
        profile.preferences = {**profile.preferences, 'places': {**places, 'wishlist': ['Đà Nẵng', 'Nha Trang']}}


def seed(session):
    # Transaction lock keeps concurrent seed runs from creating duplicates.
    session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:email))"), {'email': EMAIL})
    user_id = session.execute(text('SELECT id FROM auth.users WHERE email=:email'), {'email': EMAIL}).scalar()
    new_account = user_id is None
    if new_account:
        user_id = identifier('account')
        # Supabase's signup API enforces a password length. This explicitly requested
        # development account uses the same bcrypt format as Supabase Auth.
        session.execute(text("""
            INSERT INTO auth.users
                (instance_id, id, aud, role, email, encrypted_password, email_confirmed_at,
                 raw_app_meta_data, raw_user_meta_data, created_at, updated_at,
                 confirmation_token, recovery_token, email_change_token_new, email_change,
                 email_change_token_current, reauthentication_token)
            VALUES ('00000000-0000-0000-0000-000000000000', :id, 'authenticated', 'authenticated',
                :email, extensions.crypt(:password, extensions.gen_salt('bf')), now(),
                '{"provider":"email","providers":["email"]}'::jsonb,
                '{"first_name":"Demo","last_name":"Traveler"}'::jsonb, now(), now(),
                '', '', '', '', '', '')
        """), {'id': user_id, 'email': EMAIL, 'password': PASSWORD})
        session.execute(text("""
            INSERT INTO auth.identities (id, provider_id, user_id, identity_data, provider, created_at, updated_at)
            VALUES (:identity_id, :provider_id, :id,
                jsonb_build_object('sub', CAST(:provider_id AS text), 'email', CAST(:email AS text), 'email_verified', true,
                    'phone_verified', false), 'email', now(), now())
        """), {'identity_id': identifier('identity'), 'provider_id': str(user_id), 'id': user_id, 'email': EMAIL})
    else:
        valid = session.execute(text("""SELECT encrypted_password = extensions.crypt(:password, encrypted_password)
            FROM auth.users WHERE id=:id"""), {'id': user_id, 'password': PASSWORD}).scalar()
        if not valid:
            raise RuntimeError('Demo account already exists with another password; no data changed.')

    profile = session.get(ProfileRecord, user_id, with_for_update=True)
    if profile is None:
        raise RuntimeError('Expected Supabase profile creation trigger')
    trip_id = identifier('dalat')
    itinerary = Itinerary.model_validate_json(
        (ROOT / 'shared/samples/itinerary.json').read_text(encoding='utf-8')
    ).model_copy(update={'trip_id': trip_id})
    if not new_account:
        seed_coastal_trips(session, profile, new_account=False)
        # Preserve user changes, including unsaves. Only supersede the exact old
        # fixture. The original artifact is immutable and remains in history.
        trip = session.get(TripRecord, trip_id, with_for_update=True)
        if trip is None or trip.user_id != user_id:
            return user_id
        latest = ArtifactRepository(session, user_id).latest_itinerary_for_trip(trip_id)
        upgrade = latest is not None and latest.payload == itinerary.model_dump(mode='json')
        ids = profile.preferences.get('savedPlaceIds')
        if not upgrade and ids is None:
            return user_id
        places = catalog(session)
        if ids is not None:
            save_bookmarks(session, profile, ids, places)
        if upgrade:
            save_schedule(session, trip, places, itinerary)
        return user_id

    places = catalog(session)
    profile.first_name, profile.last_name, profile.full_name = 'Demo', 'Traveler', 'Demo Traveler'
    profile.preferences = {
        'city': 'Ho Chi Minh City', 'personality': 'casual', 'longTermMemory': True,
        'onboardingComplete': True,
        'travelStyle': {'companions': ['Couple'], 'budget': 'Mid-range', 'splurges': ['Food'], 'other': ''},
        'accommodation': {'styles': ['Boutique hotels'], 'styleOther': '', 'loyaltyPrograms': [], 'loyaltyOther': ''},
        'foodPreferences': {'restaurants': ['Local restaurants', 'Coffee shops'], 'restaurantOther': '',
                            'dietaryRestrictions': [], 'dietaryOther': ''},
        'wrappingUp': {'activities': ['Nature', 'Photography'], 'other': '', 'notes': 'Enjoy quiet mornings.'},
        'places': {'visited': ['Đà Lạt'], 'wishlist': ['Đà Nẵng', 'Nha Trang']},
        'assistantNotes': 'I enjoy local coffee, nature and relaxed itineraries.',
    }
    save_bookmarks(session, profile, DEMO_BOOKMARKS, places)
    trip = TripRepository(session, user_id).create(title='Đà Lạt — lịch trình mẫu 3 ngày', trip_id=trip_id)
    save_schedule(session, trip, places, itinerary)
    trip.destination = 'Da Lat, Vietnam'
    trip.start_date, trip.end_date = itinerary.days[0].date, itinerary.days[-1].date
    trip.budget, trip.currency, trip.travelers = 6000000, 'VND', ['Demo', 'Companion']
    trip.workspace = {'preferences': [{'id': str(identifier('preference')), 'text': 'Local food and coffee shops', 'status': 'accepted'}],
                      'notes': [{'id': str(identifier('note')), 'text': 'Bring a light jacket for cool evenings.'}]}
    seed_coastal_trips(session, profile, new_account=True)
    conversation = ConversationRecord(conversation_id=identifier('chat'), user_id=user_id,
        trip_id=trip.trip_id, title='Da Lat trip planning')
    session.add(conversation)
    session.flush()
    now = datetime.now(timezone.utc)
    for index, (role, content) in enumerate([
        ('user', 'Plan a relaxed three-day trip to Da Lat with coffee shops and nature.'),
        ('assistant', 'Your sample three-day Da Lat itinerary is ready. Open the trip to view the schedule.'),
    ]):
        session.add(MessageRecord(message_id=identifier(f'message-{index}'), trip_id=trip.trip_id,
            conversation_id=conversation.conversation_id, role=role, content=content,
            created_at=now + timedelta(seconds=index)))
    return user_id


def seed_photos(session, user_id):
    photos = json.loads(Path(__file__).with_name('demo_photos.json').read_text(encoding='utf-8'))
    for area, urls in photos.items():
        # Photos are optional on installations with only the three itinerary catalogs.
        for name, place in catalog(session, area, urls, require_all=False).items():
            if place.photos is None or place.photos == []:
                url = urls[name]
                place.photos = [{'url': url, 'attributions': [urlsplit(url).hostname]}]

    old_cover = 'https://images.unsplash.com/photo-1500530855697-b586d89ba3ee?w=1200&q=85'
    for label, destination, url in [
        ('dalat', 'Da Lat, Vietnam', photos['da_lat']['Hồ Xuân Hương']),
        ('kyoto', 'Đà Nẵng, Việt Nam', photos['da_nang']['Cầu Rồng']),
        ('lisbon', 'Nha Trang, Việt Nam', photos['nha_trang']['Bãi biển Nha Trang']),
    ]:
        trip = session.get(TripRecord, identifier(label), with_for_update=True)
        if trip and trip.user_id == user_id and trip.destination == destination:
            if not trip.cover_url or (label == 'dalat' and trip.cover_url == old_cover):
                trip.cover_url = url


def main():
    database = Database(Settings())
    try:
        with database.sessions.begin() as session:
            user_id = seed(session)
            seed_photos(session, user_id)
    finally:
        database.dispose()
    print('Demo account ready: demo@example.com / 1')


if __name__ == '__main__':
    main()
