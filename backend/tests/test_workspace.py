"""API integration tests using the disposable canonical PostgreSQL fixture."""
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.api.auth import get_current_user_id
from app.core.config import Settings
from app.db.models import PlaceRecord
from app.db.session import get_session
from app.main import create_app
from app.models.workspace import Idea
from app.repositories.workspace import workspace_view
from test_database import seed


def test_saved_trip_list_keeps_card_metadata_and_dates_from_the_saved_itinerary():
    user = uuid4()
    now = datetime.now(timezone.utc)
    trip = SimpleNamespace(trip_id=uuid4(), user_id=user, title='Saved trip', destination='Đà Lạt',
                           start_date=None, end_date=None, budget=3_000_000, currency='VND',
                           travelers=[], cover_url='https://example.org/cover.jpg', archived_at=None,
                           created_at=now, updated_at=now, workspace_revision=1)
    session = Mock()
    session.execute.side_effect = [[(trip, {'days': [{'date': '2027-01-03'}, {'date': '2027-01-04'}]})], []]
    app = create_app(Settings(_env_file=None))
    app.dependency_overrides.update({get_session: lambda: session, get_current_user_id: lambda: user})
    with TestClient(app) as client:
        response = client.get('/api/v1/trips?saved_only=true')
    assert response.status_code == 200, response.text
    item, = response.json()
    assert item['user_id'] == str(user) and item['cover_url'] == trip.cover_url
    assert item['destination'] == trip.destination and item['budget'] == trip.budget
    assert (item['start_date'], item['end_date']) == ('2027-01-03', '2027-01-04')


def test_saved_trip_list_suggests_itinerary_photos_before_destination_photos():
    user = uuid4()
    now = datetime.now(timezone.utc)
    trip = dict(user_id=user, title='Saved trip', destination='Đà Lạt', start_date=None, end_date=None,
                budget=None, currency='VND', travelers=[], cover_url=None, archived_at=None,
                created_at=now, updated_at=now, workspace_revision=0)
    session = Mock()
    session.execute.side_effect = [
        [(SimpleNamespace(**trip, trip_id=uuid4()), {'days': [{'date': None, 'activities': [{'place_id': 'stop'}]}]}),
         (SimpleNamespace(**trip, trip_id=uuid4()), {'days': [{'date': None, 'activities': [{'place_id': 'no-photo'}]}]})],
        [SimpleNamespace(place_id='area-place', area_id='da_lat', photos={'url': 'https://example.org/city.jpg'}),
         SimpleNamespace(place_id='stop', area_id='other-city', photos={'url': 'https://example.org/stop.jpg'}),
         SimpleNamespace(place_id='no-photo', area_id='da_lat', photos={'url': 'https://places.googleapis.com/photo'})],
    ]
    app = create_app(Settings(_env_file=None))
    app.dependency_overrides.update({get_session: lambda: session, get_current_user_id: lambda: user})
    with TestClient(app) as client:
        response = client.get('/api/v1/trips?saved_only=true')
    assert response.status_code == 200, response.text
    first, second = response.json()
    assert first['suggested_cover_url'] == 'https://example.org/stop.jpg'
    assert second['suggested_cover_url'] == 'https://example.org/city.jpg'
    assert first['cover_url'] is None and second['cover_url'] is None


def test_idea_photo_preserves_web_urls_and_validates_inline_uploads():
    from app.repositories.workspace import catalog_image

    png = ('data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ'
           'AAAADUlEQVQIW2P4//8/AwAI/AL+KDvKJAAAAABJRU5ErkJggg==')
    for photo in ('https://example.org/photo.jpg', png):
        idea = Idea(name='Visit', image=photo)
        assert Idea.model_validate_json(idea.model_dump_json()) == idea
        assert str(catalog_image([{'url': photo}])) == photo
    for invalid in ('data:image/svg+xml;base64,AA==', 'data:image/jpeg;base64,xxxxx',
                    'data:image/png;base64,' + 'A' * 350000):
        with pytest.raises(ValueError):
            Idea(name='Visit', image=invalid)
        assert catalog_image([{'url': invalid}, {'url': png}]) == png


def test_workspace_fills_catalog_fields_without_changing_saved_activities():
    session = Mock()
    place = PlaceRecord(place_id='p', name='Museum', primary_taxonomy='museum',
                        photos=[{'url': 'bad'}, {'url': 'https://places.googleapis.com/photo'},
                                {'url': 'https://example.org/photo.jpg'}],
                        price=dict(min=10000, max=50000, currency='VND', price_status='ESTIMATED'))
    session.execute.return_value = [place]
    trip = SimpleNamespace(trip_id=uuid4(), workspace_revision=1, workspace={'activities': [
        dict(day=1, name='Visit', place_id='p', image=None),
        dict(day=2, name='Other', place_id='p', image='https://example.org/custom.jpg',
             category='Custom', price=0),
    ]})
    view = workspace_view(session, trip)
    assert view.has_activity_overrides is True
    first, second = view.activities
    assert first.name == 'Visit' and first.category == 'museum'
    assert str(first.image) == 'https://example.org/photo.jpg'
    assert first.price is None and (first.catalog_price.min, first.catalog_price.max) == (10000, 50000)
    assert str(second.image) == 'https://example.org/custom.jpg'
    assert second.category == 'Custom' and second.price == 0 and second.catalog_price is None
    assert trip.workspace['activities'][0]['image'] is None
    session.execute.assert_called_once()
    for status in ('VERIFIED_FREE', 'ESTIMATED_FREE'):
        place.price = dict(min=0, max=0, currency='VND', price_status=status)
        assert workspace_view(session, trip).activities[0].price == 0


def test_generated_activity_uses_catalog_name_photo_and_price(monkeypatch):
    from app.repositories import workspace

    stop = SimpleNamespace(place_id='p', start_time='09:00', departure_time='10:00')
    itinerary = SimpleNamespace(days=[SimpleNamespace(day=1, activities=[stop])])
    artifact = SimpleNamespace(artifact_id=uuid4(), payload={})
    monkeypatch.setattr(workspace.ArtifactRepository, 'latest_itinerary_for_trip', lambda self, trip_id: artifact)
    monkeypatch.setattr(workspace.Itinerary, 'model_validate', lambda payload: itinerary)
    session = Mock()
    session.execute.return_value = [PlaceRecord(
        place_id='p', name='Museum', category='Culture', photos=[{'url': 'https://example.org/m.jpg'}],
        price=dict(min=60000, max=60000, currency='VND', price_status='ESTIMATED'))]
    trip = SimpleNamespace(trip_id=uuid4(), user_id=uuid4(), workspace_revision=0, workspace={}, saved_itinerary_id=None)
    view = workspace_view(session, trip)
    assert view.has_activity_overrides is False
    activity, = view.activities
    assert activity.name == 'Museum' and activity.category == 'Culture'
    assert str(activity.image) == 'https://example.org/m.jpg'
    assert activity.price == 60000 and activity.catalog_price.price_status == 'ESTIMATED'
    assert trip.workspace == {}


def test_duplicate_keeps_workspace_content_without_view_metadata(monkeypatch):
    from app.repositories import workspace

    trip = SimpleNamespace(trip_id=uuid4(), workspace_revision=3, workspace={'activities': []},
                           title='Trip', destination='Đà Lạt', start_date=None, end_date=None,
                           travelers=[], budget=None, currency='VND', cover_url=None)
    repository = workspace.WorkspaceRepository(Mock(), uuid4())
    monkeypatch.setattr(repository, 'trip', lambda trip_id: trip)
    create = Mock()
    monkeypatch.setattr(repository, 'create', create)
    repository.duplicate(trip.trip_id)
    copied = create.call_args.kwargs['workspace']
    assert copied == {'activities': [], 'ideas': [], 'preferences': [], 'notes': []}
    assert workspace.Workspace.model_validate(copied).activities == []


@pytest.fixture
def accounts(database):
    app = create_app(Settings(_env_file=None, database_url=None))
    app.dependency_overrides[get_session] = database.session
    owner, trip, _ = seed(database)
    member, _, _ = seed(database)

    def login(user):
        if user:
            app.dependency_overrides[get_current_user_id] = lambda: user
        else:
            app.dependency_overrides.pop(get_current_user_id, None)

    login(owner)
    with TestClient(app) as client:
        yield client, login, owner, member, f'/api/v1/trips/{trip}'


def test_no_ai_credentials_or_dev_api():
    app = create_app(Settings(_env_file=None, llm_provider='mock'))
    app.dependency_overrides[get_current_user_id] = uuid4
    app.dependency_overrides[get_session] = lambda: None
    with TestClient(app) as client:
        result = client.post('/api/v1/chat/messages', json={'content': 'Chào'})
        assert result.status_code == 503
        assert 'OPENAI_MODEL' in result.json()['error']['message']
        assert client.post('/api/v1/dev/workflows/mock-run', json={}).status_code == 404


@pytest.mark.postgres
def test_trip_edit_and_isolation(accounts):
    client, login, owner, other, path = accounts
    url = '/api/v1/trips'
    value = dict(title='Hội An', start_date='2027-02-15', end_date='2027-02-17',
                 budget=5000000, travelers=['An', 'Hà'], destination='Quảng Nam')
    assert client.post(url, json=value | {'user_id': str(other)}).status_code == 422
    result = client.post(url, json=value)
    assert result.status_code == 201, result.text
    trip = result.json()
    assert value.items() <= trip.items()
    path = url + '/' + trip['trip_id']
    assert client.patch(path, json={'end_date': '2027-01-01'}).status_code == 422
    assert client.patch(path, json={'archived': True, 'budget': 0}).json()['budget'] == 0
    assert client.get(url + '?archived=true').json()[0]['trip_id'] == trip['trip_id']
    assert client.patch(path, json={'archived': False}).json()['archived_at'] is None
    login(other)
    for route in ('', '/workspace', '/requests', '/export', '/members', '/links'):
        assert client.get(path + route).status_code == 404
    assert client.delete(path).status_code == 404
    assert client.patch(path, json={'title': 'Bad'}).status_code == 404
    login(owner)
    assert client.get(path).json()['title'] == value['title']
    assert client.delete(path).status_code == 204
    assert client.get(path).status_code == 404


@pytest.mark.postgres
def test_workspace_edit_share_join_revoke(accounts):
    client, login, owner, other, path = accounts
    edit = path + '/workspace'
    activity = dict(day=1, name='Chợ đêm', start_time='19:00', end_time='20:00', comments=[{'text': 'secret'}])
    data = dict(expected_revision=0, activities=[activity], ideas=[{'name': 'Bảo tàng'}],
                notes=[{'text': 'private'}], preferences=[{'text': 'Đi bộ'}])
    assert client.patch(edit, json=data | {'activities': [activity | {'end_time': '17:00'}]}).status_code == 422
    assert client.patch(edit, json=data | {'ideas': [{'name': 'X', 'place_id': 'missing'}]}).status_code == 422
    saved = client.patch(edit, json=data)
    assert saved.status_code == 200, saved.text
    assert saved.json()['revision'] == 1 and client.get(edit).json() == saved.json()
    assert client.patch(edit, json=data).status_code == 409
    clone = client.post(path + '/duplicate').json()
    duplicate = '/api/v1/trips/' + clone['trip_id']
    assert client.get(duplicate + '/workspace').json()['activities'] == saved.json()['activities']
    assert client.get(path + '/export').json()['workspace'] == saved.json()
    link = client.post(path + '/links', json={'kind': 'view'}).json()
    invitation = client.post(path + '/links', json={'kind': 'invite'}).json()
    assert 'token' not in client.get(path + '/links').text
    view, join = '/api/v1/shared-trips/view', '/api/v1/shared-trips/join'
    login(None)
    token = {'token': link['token']}
    invite = {'token': invitation['token']}
    shared = client.post(view, json=token)
    assert shared.json()['activities'][0]['name'] == activity['name']
    assert all(field not in shared.text for field in ('private', 'secret', 'budget', 'user_id'))
    assert client.post(view, json=invite).status_code == 404
    assert client.post(join, json=invite).status_code == 401
    login(other)
    assert client.post(join, json=token).status_code == 404
    assert client.post(join, json=invite).status_code == 200
    assert client.post(join, json=invite).status_code == 404
    assert len(client.get('/api/v1/trips?scope=shared').json()) == 1
    assert path.split('/')[-1] in {t['trip_id'] for t in client.get('/api/v1/trips?scope=library').json()}
    assert client.patch(edit, json={'expected_revision': 1, 'ideas': []}).json()['revision'] == 2
    assert len(client.get(path + '/members').json()) == 2
    assert client.delete(path).status_code == 404
    assert client.get(duplicate + '/workspace').status_code == 404
    login(owner)
    assert client.delete(path + '/links/' + link['link_id']).status_code == 204
    assert client.post(view, json=token).status_code == 404
    assert client.delete(path + '/members/' + str(other)).status_code == 204
    login(other)
    assert client.get(edit).status_code == 404


@pytest.mark.postgres
def test_quick_invite_adds_member_and_notifies_once(accounts, database):
    client, login, owner, other, path = accounts
    name = 'Travel partner ' + str(other)
    with database.engine.begin() as connection:
        connection.execute(text('UPDATE public.profiles SET full_name = :name WHERE id = :id'),
                           {'name': name, 'id': other})

    candidates = path + '/invite-candidates'
    members = path + '/members'
    body = {'user_id': str(other)}
    login(other)
    assert client.get(candidates).status_code == 404
    assert client.post(members, json=body).status_code == 404
    login(owner)
    assert client.get(candidates, params={'q': name.upper()}).json() == [
        {'user_id': str(other), 'full_name': name, 'avatar_url': None},
    ]
    assert client.post(members, json={'user_id': str(owner)}).status_code == 409
    assert client.post(members, json=body).status_code == 204
    assert client.post(members, json=body).status_code == 204
    assert client.get(candidates, params={'q': name}).json() == []
    login(other)
    assert client.get(candidates).status_code == 404
    assert client.get(path + '/workspace').status_code == 200
    notices = client.get('/api/v1/notifications').json()['items']
    assert len(notices) == 1 and notices[0]['can_open']


@pytest.mark.postgres
def test_catalog_saved_profile_and_rls(accounts, database):
    client, login, owner, other, _ = accounts
    pid = str(uuid4())
    with database.sessions.begin() as session:
        session.add(PlaceRecord(place_id=pid, name='Phố Hội', area_id='hoi_an', rating=4.8,
                                taxonomy_tags=['market'], latitude=15.88, longitude=108.33))
    assert client.get('/api/v1/places?q=Hội&category=market&area_id=hoi_an').json()[0]['place_id'] == pid
    assert 'embedding' not in client.get('/api/v1/places/' + pid).text
    path = '/api/v1/saved-places'
    for _ in range(2):
        assert client.put(path + '/' + pid).status_code == 204
    saved, = client.get(path).json()
    patch = {'note': 'Ghé buổi sáng', 'expected_revision': saved['revision']}
    assert client.patch(path + '/' + pid, json={**patch, 'note': 'x' * 501}).status_code == 422
    changed = client.patch(path + '/' + pid, json=patch)
    assert changed.status_code == 200
    assert changed.json()['note'] == patch['note']
    assert changed.json()['saved_at'] == saved['saved_at'] and changed.json()['revision'] != saved['revision']
    profile = client.patch('/api/v1/profile', json={'first_name': 'An', 'preferences': {'lang': 'vi'}})
    assert profile.json()['full_name'] == 'An'
    assert client.get('/api/v1/profile').json()['preferences'] == {'lang': 'vi'}
    login(other)
    assert client.get(path).json() == []
    assert client.patch(path + '/' + pid, json=patch).status_code == 404
    assert client.delete(path + '/' + pid).status_code == 204
    with database.engine.begin() as connection:
        connection.execute(text('SET LOCAL ROLE authenticated'))
        for user, count in [(other, 0), (owner, 1)]:
            connection.execute(text("SELECT set_config('request.jwt.claim.sub', :id, true)"), {'id': str(user)})
            assert connection.scalar(text('SELECT count(*) FROM saved_places WHERE place_id=:id'), {'id': pid}) == count
    login(owner)
    assert client.delete(path + '/' + pid).status_code == 204
    assert client.get(path).json() == []


@pytest.mark.postgres
def test_multiple_chats_and_cleanup(accounts):
    client, login, owner, other, path = accounts
    url = '/api/v1/chat/conversations'
    trip_id = path.split('/')[-1]
    body = {'trip_id': trip_id, 'title': 'Đặt phòng'}
    ids = [client.post(url, json=body).json()['conversation_id'] for _ in range(2)]
    assert len(client.get(url, params={'trip_id': trip_id}).json()) == 2
    first = url + '/' + ids[0]
    assert client.patch(first, json={'title': 'a' * 250}).json()['title'] == 'a' * 250
    assert client.patch(first, json={'title': 'a' * 251}).status_code == 422
    assert client.patch(first, json={'title': 'Đồ ăn'}).json()['title'] == 'Đồ ăn'
    login(other)
    assert client.post(url, json=body).status_code == 404
    assert client.get(first).status_code == 404
    assert client.delete(first).status_code == 404
    login(owner)
    assert client.delete(first).status_code == 204
    assert client.delete(path).status_code == 204
    assert client.get(url + '/' + ids[1]).status_code == 404


@pytest.mark.postgres
def test_linked_conversation_reuses_trip_and_persists_terminal_failure(accounts, monkeypatch):
    from ai.interface import build_orchestrator
    from app.services.workflow_factory import get_graph_orchestrator
    from shared.contracts import TripRequest
    from support import confirmed_trip_request

    client, _, _, _, path = accounts
    trip_id = path.rsplit('/', 1)[-1]
    url = '/api/v1/chat/conversations'
    chat = client.post(url, json={'trip_id': trip_id}).json()['conversation_id']
    data = confirmed_trip_request()
    data['destination']['city'] = 'Unknown city'

    async def fail(settings, *, graph, current_date, trip_id, request_id, **kwargs):
        return await graph.run_turn(TripRequest.model_validate(data), current_date=current_date,
                                    trip_id=trip_id, request_id=request_id)

    monkeypatch.setattr('app.api.chat.run_turn', fail)
    client.app.dependency_overrides[get_graph_orchestrator] = lambda: build_orchestrator(client.app.state.settings)
    response = client.post('/api/v1/chat/messages', json={'conversation_id': chat, 'content': 'Unknown city'})
    assert response.status_code == 201, response.text
    result = response.json()
    assert result['trip_id'] == trip_id
    assert result['workflow_status'] == 'failed'
    assert len(client.get(f'{url}/{chat}/workflows').json()) == 1
    restored = client.get('/api/v1/requests/' + result['workflow_id'] + '/run').json()
    assert restored['state']['status'] == 'failed' and restored['errors']
    assert client.delete(path).status_code == 204
    assert client.get(f'{url}/{chat}').status_code == 404


@pytest.mark.postgres
def test_notifications_and_read_isolation(accounts):
    client, login, owner, member, path = accounts
    feed = '/api/v1/notifications'
    assert client.get(feed).json() == {'items': [], 'unread_count': 0}
    token = client.post(path + '/links', json={'kind': 'invite'}).json()['token']
    notice = client.get(feed).json()['items'][0]
    read = feed + '/' + notice['notification_id'] + '/read'
    assert token not in notice['message']
    login(member)
    assert client.patch(read).status_code == 404
    assert client.get(feed).json()['items'] == []
    assert client.post('/api/v1/shared-trips/join', json={'token': token}).status_code == 200
    assert client.get(feed).json()['unread_count'] == 1
    login(owner)
    assert client.get(feed).json()['unread_count'] == 2
    for _ in range(2):
        assert client.patch(read).status_code == 204
    assert len(client.get(feed + '?unread=true').json()['items']) == 1
    assert client.get(feed).json()['unread_count'] == 1
    assert client.delete(path).status_code == 204
    assert client.get(feed).json()['items'] == []


@pytest.mark.postgres
def test_chat_form_is_per_conversation(accounts):
    client, login, owner, other, _ = accounts
    url = '/api/v1/chat/conversations'
    details = dict(destination='Da Nang', when='3 days, May')
    chat = client.post(url, json={'trip_details': details}).json()
    path = url + '/' + chat['conversation_id']
    changes = dict(travelers=3, budget='Luxury')
    assert client.post(path + '/trip-details', json=changes).status_code == 200
    assert client.get(path).json()['trip_details'] == details | changes
    assert client.post(url, json={}).json()['trip_details'] == {}
    assert client.post(path + '/trip-details', json={'travelers': 0}).status_code == 422
    login(other)
    assert client.post(path + '/trip-details', json=changes).status_code == 404
    assert client.get(path).status_code == 404


@pytest.mark.postgres
def test_cover_and_idea_without_coordinates(accounts, database):
    client, _, _, _, path = accounts
    photo = ('data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ'
             'AAAADUlEQVQIW2P4//8/AwAI/AL+KDvKJAAAAABJRU5ErkJggg==')
    assert client.patch(path, json={'cover_url': photo}).status_code == 200
    assert client.get(path).json()['cover_url'] == photo
    assert client.patch(path, json={'cover_url': 'data:image/svg+xml;base64,AA=='}).status_code == 422
    pid = str(uuid4())
    with database.sessions.begin() as session:
        session.add(PlaceRecord(place_id=pid, name='Museum', area_id='hoi_an', rating=4.2,
                                visit_duration={'typical_minutes': 55}))
    result = client.patch(path + '/workspace', json={'expected_revision': 0,
        'ideas': [{'name': 'Museum', 'place_id': pid}]})
    assert result.status_code == 200, result.text
    data = client.get(path + '/map').json()
    assert pid not in data['places']
    assert data['place_details'][pid] == {'rating': 4.2, 'minutes': 55}


def test_workspace_uses_the_pinned_itinerary_even_after_replanning(monkeypatch):
    from app.repositories import workspace

    pinned = uuid4()
    trip = SimpleNamespace(trip_id=uuid4(), user_id=uuid4(), workspace_revision=2,
                           workspace={}, saved_itinerary_id=pinned)
    artifact = SimpleNamespace(artifact_id=pinned, payload={})
    accepted = Mock(return_value=(artifact, {}))
    monkeypatch.setattr(workspace.ArtifactRepository, 'accepted_itinerary_for_trip', accepted)
    monkeypatch.setattr(workspace.ArtifactRepository, 'latest_itinerary_for_trip', Mock(side_effect=AssertionError))
    monkeypatch.setattr(workspace.Itinerary, 'model_validate', lambda payload: SimpleNamespace(days=[]))
    view = workspace_view(Mock(), trip)
    assert view.activities == [] and view.has_activity_overrides is False
    accepted.assert_called_once_with(trip.trip_id, artifact_id=pinned)
    trip.workspace = {'activities': []}
    view = workspace_view(Mock(), trip)
    assert view.activities == [] and view.has_activity_overrides is True
    assert accepted.call_count == 1
