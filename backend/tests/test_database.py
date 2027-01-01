"""Opt-in local integration tests. Never read DATABASE_URL or execute old Alembic."""
import os
from pathlib import Path
from uuid import UUID, uuid4
import asyncio
from datetime import date

import pytest
from sqlalchemy import inspect, text, select, func
from sqlalchemy.exc import DBAPIError

from app.core.config import Settings
from shared.errors import ApplicationError
from app.db.session import Database
from app.db.models import WorkflowArtifactRecord, WorkflowRequestRecord
from shared.contracts import AnswerHistory, PendingQuestion, TripRequest, WorkflowState
from app.repositories.workflows import TripRepository, RequestRepository
from app.repositories.artifacts import ArtifactRepository
from ai.workflows.planning.mock_workflow import fixture, mock_components
from ai.workflows.planning.graph_workflow import LangGraphOrchestrator
from app.services.persistence import WorkflowPersistence
from app.services.workflow_factory import get_graph_orchestrator
from ai.interface import build_orchestrator

ROOT = Path(__file__).parents[1]


def test_database_without_configuration():
    db = Database(Settings(_env_file=None, database_url=None))
    assert db.engine is None
    db.dispose()


def test_canonical_migrations_join_consultation_and_place_catalog():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    scripts = ScriptDirectory.from_config(Config(str(ROOT / 'alembic.ini')))
    head = scripts.get_revision('canonical@head')
    assert set(scripts.get_heads()) == {'0001', '20261228_experience_type'}
    assert head.revision == '20261228_experience_type'
    merged = scripts.get_revision(head.down_revision)
    assert merged.revision == '20261224_merge_tool_memory'
    assert set(merged.down_revision) == {'20261222_tool_merge', '20261223_merge_memory_solver'}
    assert set(scripts.get_revision('20261222_tool_merge').down_revision) == {
        '20261223_optional_dates', '20261221_saved_place_notes'}
    assert set(scripts.get_revision('20261223_merge_memory_solver').down_revision) == {
        '20261222_trip_pref_ledger', '20261223_optional_dates'}
    profiles = scripts.get_revision(scripts.get_revision('20261222_trip_pref_ledger').down_revision)
    assert profiles.revision == '20261222_profile_preferences'
    assert profiles.down_revision == '20261221_saved_place_notes'
    road_access = scripts.get_revision(scripts.get_revision('20261223_optional_dates').down_revision)
    assert road_access.revision == '20261222_road_access'
    meals = scripts.get_revision(road_access.down_revision)
    assert meals.revision == '20261221_meal_services'
    notes = scripts.get_revision('20261221_saved_place_notes')
    memory = scripts.get_revision(notes.down_revision)
    assert memory.revision == '20261221_chat_memory'
    assert memory.down_revision == meals.down_revision == '20261219_trip_library'
    library = scripts.get_revision(meals.down_revision)
    title = scripts.get_revision(library.down_revision)
    assert title.revision == '20261219_conversation_title'
    joined = scripts.get_revision(title.down_revision)
    assert joined.revision == '20261219_merge_workspace_planner'
    assert set(joined.down_revision) == {'20261217_chat_notifications', '20261218_chat_title'}
    workspace = scripts.get_revision('20261216_workspace')
    merge = scripts.get_revision(workspace.down_revision)
    assert merge.revision == '20261211_clarification_places'
    assert set(merge.down_revision) == {
        '20261124_destination_rounds', '20261130_profile_names_backfill'}
    for previous in merge.down_revision:
        assert list(scripts.iterate_revisions(head.revision, previous))[0] == head


@pytest.mark.postgres
@pytest.mark.parametrize(('parent', 'url_variable'), [
    ('20261222_trip_pref_ledger', 'MEMORY_MERGE_TEST_DATABASE_URL'),
    ('20261223_optional_dates', 'SOLVER_MERGE_TEST_DATABASE_URL'),
])
def test_upgrade_from_either_parent_preserves_data_and_installs_both_branches(parent, url_variable):
    from alembic import command
    from conftest import bootstrap_database

    url = os.environ.get(url_variable)
    if not url:
        pytest.skip(f'Set {url_variable} to an empty isolated PostgreSQL database')
    db, config = bootstrap_database(url)
    user, trip = uuid4(), uuid4()
    try:
        command.upgrade(config, parent)
        with db.engine.begin() as connection:
            connection.execute(text('INSERT INTO auth.users(id) VALUES (:id)'), {'id': user})
            connection.execute(text("INSERT INTO trips(trip_id, user_id, title) VALUES (:id, :user, 'kept')"),
                               {'id': trip, 'user': user})
        command.upgrade(config, 'canonical@head')
        with db.engine.begin() as connection:
            assert connection.execute(text('SELECT version_num FROM alembic_version')).scalars().all() == [
                '20261223_merge_memory_solver']
            schema = inspect(connection)
            assert 'preference_ledger' in {column['name'] for column in schema.get_columns('trips')}
            assert 'routing_label' in {column['name'] for column in schema.get_columns('places')}
            assert next(column for column in schema.get_columns('itinerary_days') if column['name'] == 'date')['nullable']
            assert connection.execute(text('SELECT title FROM trips WHERE trip_id = :id'), {'id': trip}).scalar_one() == 'kept'
            assert not connection.execute(text(
                "SELECT has_column_privilege('authenticated', 'public.trips', 'preference_ledger', 'UPDATE')"
            )).scalar_one()
    finally:
        db.dispose()


def seed(db):
    user = uuid4()
    with db.engine.begin() as c:
        c.execute(text('INSERT INTO auth.users(id) VALUES (:id)'), {'id': user})
    with db.sessions.begin() as session:
        trip = TripRepository(session, user).create(title='test')
        request = RequestRepository(session, user).create(trip.trip_id)
        return user, trip.trip_id, request.request_id


@pytest.mark.postgres
@pytest.mark.parametrize('undated', [False, True], ids=['dated', 'duration-only'])
def test_saved_itinerary_round_trips_mixed_routing(database, undated):
    import httpx
    from fastapi.testclient import TestClient

    from ai.planning.engine import CPSATPlanningEngine
    from ai.planning.mock_data import load_mock
    from ai.planning.road_routing import OSRMRoutingMatrix
    from ai.planning.routing_matrix import with_open_endpoints
    from ai.planning.validator import ItineraryValidator
    from app.api.auth import get_current_user_id
    from app.db.models import TripRecord
    from app.db.session import get_session
    from app.main import create_app
    from shared.planning_endpoints import VIRTUAL_IDS
    from test_planning_engine import problem

    user, trip_id, request_id = seed(database)
    planning = problem(load_mock(), "A B C D", target_activities_per_day=4)
    payload = planning.model_dump()
    ids = sorted(set(planning.travel_time_matrix.locations) - VIRTUAL_IDS)
    locations = {pid: (11.94, 108.44 + i / 1000) for i, pid in enumerate(ids)}
    access_id = planning.must_visit_place_ids[0]
    payload['road_access_points'] = {
        access_id: dict(latitude=locations[access_id][0], longitude=locations[access_id][1], label='Pier'),
    }
    if undated:
        for day in payload['time_constraints']['days']:
            day['date'] = None
    durations = [[0 if i == j else 120 for j in range(len(ids))] for i in range(len(ids))]
    distances = [[0 if i == j else 'unknown' if i == 0 or j == 0 else 500
                  for j in range(len(ids))] for i in range(len(ids))]
    mock = httpx.MockTransport(lambda _: httpx.Response(
        200, json={'code': 'Ok', 'durations': durations, 'distances': distances}))
    with httpx.Client(transport=mock) as client:
        matrices = OSRMRoutingMatrix(mode=planning.travel_time_matrix.mode,
                                     motorbike_base_url='https://routing-test.example', client=client).build(locations)
    ends = set(planning.travel_time_matrix.locations) & VIRTUAL_IDS
    planning = type(planning).model_validate(payload | {
        'trip_id': trip_id, 'travel_time_matrix': with_open_endpoints(matrices.time, ends),
        'travel_distance_matrix': with_open_endpoints(matrices.distance, ends),
    })
    itinerary = CPSATPlanningEngine().solve(planning).itinerary
    assert ItineraryValidator().check(itinerary, planning).validation.is_valid
    assert {leg.method for leg in itinerary.routing_estimate.legs} == {'OSRM', 'HAVERSINE'}
    assert set(itinerary.road_access_points) == {access_id}
    assert all((day.date is None) == undated for day in itinerary.days)
    with database.sessions.begin() as session:
        artifact = ArtifactRepository(session, user).add(request_id, 'itinerary', itinerary)
        session.get(TripRecord, trip_id).saved_itinerary_id = artifact.artifact_id
    app = create_app(Settings(_env_file=None, database_url=None))
    app.dependency_overrides.update({get_session: database.session, get_current_user_id: lambda: user})
    with TestClient(app) as client:
        saved = client.get(f'/api/v1/trips/{trip_id}/itinerary', params={'include_details': True})
    assert saved.status_code == 200, saved.text
    assert saved.json()['itinerary'] == itinerary.model_dump(mode='json')


@pytest.mark.postgres
def test_seeded_itinerary_is_persisted_and_readable_by_trip_owner(database):
    from fastapi.testclient import TestClient
    from app.api.auth import get_current_user_id
    from app.db.models import ItineraryActivityRecord, ItineraryDayRecord
    from app.db.session import get_session
    from app.main import create_app
    from backend.scripts.seed_sample_itinerary import TITLE, load_sample, seed_itinerary

    itinerary, places = load_sample()
    user, other_user = uuid4(), uuid4()
    with database.engine.begin() as connection:
        connection.execute(text('INSERT INTO auth.users(id) VALUES (:owner), (:other)'),
                           {'owner': user, 'other': other_user})
    with database.sessions.begin() as session:
        artifact_id = seed_itinerary(session, user, itinerary, places)
    with database.sessions.begin() as session:
        assert seed_itinerary(session, user, itinerary, places) == artifact_id
        request_ids = select(WorkflowRequestRecord.request_id).where(
            WorkflowRequestRecord.trip_id == itinerary.trip_id)
        assert len(session.scalars(request_ids).all()) == 1
        artifacts = session.scalars(select(WorkflowArtifactRecord)
            .where(WorkflowArtifactRecord.request_id.in_(request_ids))).all()
        assert [(row.artifact_id, row.artifact_type) for row in artifacts] == [(artifact_id, 'itinerary')]
        assert 'budget_cost_categories' not in artifacts[0].payload
        days = session.scalars(select(ItineraryDayRecord).where(
            ItineraryDayRecord.itinerary_id == artifact_id).order_by(ItineraryDayRecord.day)).all()
        assert [day.date for day in days] == [day.date for day in itinerary.days]
        for row, day in zip(days, itinerary.days, strict=True):
            visits = session.scalars(select(ItineraryActivityRecord).where(
                ItineraryActivityRecord.itinerary_day_id == row.id).order_by(ItineraryActivityRecord.seq)).all()
            assert [(visit.place_id, visit.start_time.isoformat(timespec='minutes')) for visit in visits] == [
                (activity.place_id, activity.start_time) for activity in day.activities]

    app = create_app(Settings(_env_file=None, database_url=None))
    app.dependency_overrides[get_session] = database.session
    path = f'/api/v1/trips/{itinerary.trip_id}'
    with TestClient(app) as client:
        assert client.get(f'{path}/itinerary').status_code == 401
        app.dependency_overrides[get_current_user_id] = lambda: user
        detail = client.get(path).json()
        assert {key: detail[key] for key in ('trip_id', 'user_id', 'title')} == {
            'trip_id': str(itinerary.trip_id), 'user_id': str(user), 'title': TITLE}
        expected = {'itinerary': itinerary.model_dump(mode='json'),
                    'place_names': {place.place_id: place.name for place in places}}
        for _ in range(2):
            response = client.get(f'{path}/itinerary')
            assert response.status_code == 200
            assert response.json() == expected
            assert 'budget_cost_categories' not in response.json()['itinerary']
        empty_trip = client.post('/api/v1/trips', json={}).json()['trip_id']
        assert client.get(f'/api/v1/trips/{empty_trip}/itinerary').status_code == 404
        app.dependency_overrides[get_current_user_id] = lambda: other_user
        assert client.get(f'{path}/itinerary').status_code == 404


@pytest.mark.postgres
@pytest.mark.parametrize("status, high_bound", [("ESTIMATED", 60_000), ("ESTIMATED_FREE", 0)])
def test_estimated_price_with_zero_lower_bound_is_persisted(database, status, high_bound):
    from backend.scripts.seed_sample_itinerary import load_sample, seed_itinerary
    from shared.contracts import Itinerary

    sample, places = load_sample()
    payload = sample.model_dump(mode='json')
    payload['trip_id'] = str(uuid4())
    first_day = payload['days'][0]
    first_activity = first_day['activities'][0]
    first_activity.update(price_status=status, estimated_total_cost={'min': 0, 'max': high_bound})
    itinerary = Itinerary.model_validate(payload)
    user = uuid4()
    with database.engine.begin() as connection:
        connection.execute(text('INSERT INTO auth.users(id) VALUES (:id)'), {'id': user})
    with database.sessions.begin() as session:
        artifact_id = seed_itinerary(session, user, itinerary, places)
    with database.engine.begin() as connection:
        activity_id, low, high, status = connection.execute(text('''
            SELECT a.id, a.cost_min, a.cost_max, a.price_status
            FROM itinerary_activities a JOIN itinerary_days d ON d.id = a.itinerary_day_id
            WHERE d.itinerary_id = :itinerary AND d.day = :day AND a.seq = 1
        '''), {'itinerary': artifact_id, 'day': first_day['day']}).one()
        assert (low, high, status) == (0, high_bound, first_activity['price_status'])

        for low, high, status in [(0, 0, 'ESTIMATED'), (-1, 60000, 'ESTIMATED'),
                                  (60001, 60000, 'ESTIMATED'), (0, 1, 'VERIFIED_FREE'),
                                  (0, 1, 'UNKNOWN'), (0, 1, 'ESTIMATED_FREE')]:
            with pytest.raises(DBAPIError) as error, connection.begin_nested():
                connection.execute(text('''
                    INSERT INTO itinerary_activities (request_id, itinerary_day_id, seq, place_id,
                        arrival_time, start_time, departure_time, cost_min, cost_max, price_status)
                    SELECT request_id, itinerary_day_id, :seq, place_id, arrival_time, start_time,
                        departure_time, :low, :high, CAST(:status AS public.price_status)
                    FROM itinerary_activities WHERE id = :id
                '''), {'seq': len(first_day['activities']) + 1, 'low': low, 'high': high,
                       'status': status, 'id': activity_id})
            assert error.value.orig.sqlstate == '23514'


@pytest.mark.postgres
def test_canonical_migration_backfills_round_defaults_and_allows_kind_pair(database):
    user, _, request = seed(database)
    with database.engine.begin() as connection:
        legacy = connection.execute(text('''SELECT destination_round, max_destination_rounds
            FROM workflow_requests WHERE request_id=:id'''),
            {'id': database.pre_upgrade_request_id}).one()
        assert legacy == (0, 2)
        assert connection.execute(text('''SELECT kind FROM clarification_rounds
            WHERE request_id=:id AND round=1'''),
            {'id': database.pre_upgrade_request_id}).scalar_one() == 'trip_request'
        row = connection.execute(text('''SELECT destination_round, max_destination_rounds
            FROM workflow_requests WHERE request_id=:id'''), {'id': request}).one()
        from app.core.config import get_settings
        assert row == (0, get_settings().max_destination_rounds)
        for kind in ('trip_request', 'destination_choice'):
            connection.execute(text('''INSERT INTO clarification_rounds
                (request_id, round, kind, asked_fields, question)
                VALUES (:request_id, 1, :kind, '[]'::jsonb, :question)'''),
                {'request_id': request, 'kind': kind, 'question': kind})
        count = connection.execute(text('''SELECT count(*) FROM clarification_rounds
            WHERE request_id=:id AND round=1'''), {'id': request}).scalar_one()
        assert count == 2


@pytest.mark.postgres
def test_persistence_round_kind_and_round_are_preserved(database):
    from ai.workflows.planning.workflow_state import WorkflowRun
    user, trip, request = seed(database)
    trip_answer = AnswerHistory(round=1, kind='trip_request', asked_fields=['trip.start_date'],
        question='Khi nào đi?', answer_raw='2026-12-01', resolved_fields=['trip.start_date'],
        declared_unknown_fields=[])
    trip_run = WorkflowRun(state=WorkflowState(request_id=request, trip_id=trip, status='clarifying',
        current_step='request_parser', completed_steps=[], artifacts={}, clarification_round=1,
        destination_round=0, pending_fields=['trip.start_date'], retry_count=0),
        pending_questions=[PendingQuestion(question='Khi nào đi?', fields=['trip.start_date'])],
        answers_history=[trip_answer])
    with database.sessions.begin() as session:
        WorkflowPersistence(session, user).sync(trip_run)
    destination_answer = AnswerHistory(round=1, kind='destination_choice', asked_fields=['destination.city'],
        question='Chọn khu vực', answer_raw='option-da-lat', resolved_fields=['destination.city'],
        declared_unknown_fields=[])
    destination_question_run = WorkflowRun(state=WorkflowState(request_id=request, trip_id=trip, status='clarifying',
        current_step='destination_agent', completed_steps=[], artifacts={}, clarification_round=1,
        destination_round=1, max_destination_rounds=2, pending_fields=['destination.city'], retry_count=0),
        pending_questions=[PendingQuestion(question='Chọn khu vực', fields=['destination.city'],
            kind='destination_choice')])
    with database.sessions.begin() as session:
        WorkflowPersistence(session, user).sync(destination_question_run)
    with database.sessions.begin() as session:
        pending_run = WorkflowPersistence(session, user).load(request)
    assert {question.kind for question in pending_run.pending_questions} == {'destination_choice'}
    destination_answer_run = WorkflowRun(state=WorkflowState(request_id=request, trip_id=trip, status='planning',
        current_step='destination_agent', completed_steps=[], artifacts={}, clarification_round=1,
        destination_round=1, max_destination_rounds=2, pending_fields=[], retry_count=0),
        answers_history=[trip_answer, destination_answer])
    with database.sessions.begin() as session:
        WorkflowPersistence(session, user).sync(destination_answer_run)
    with database.sessions.begin() as session:
        restored = WorkflowPersistence(session, user).load(request)
    assert restored.state.destination_round == 1
    assert restored.state.max_destination_rounds == 2
    assert {(answer.kind, answer.round) for answer in restored.answers_history} == {
        ('trip_request', 1), ('destination_choice', 1)}
    assert {(answer.kind, answer.answer_raw) for answer in restored.answers_history} == {
        ('trip_request', trip_answer.answer_raw),
        ('destination_choice', destination_answer.answer_raw)}


@pytest.mark.postgres
def test_conversation_to_trip_with_real_persistence(database, monkeypatch):
    from ai.workflows.turns import TurnResult
    from support import confirmed_trip_request

    async def chat_only(*args, **kwargs):
        return TurnResult(None, 'Travel ideas')

    monkeypatch.setattr('app.api.chat.run_turn', chat_only)
    from fastapi.testclient import TestClient
    from app.api.auth import get_current_user_id
    from app.db.session import get_session
    from app.main import create_app
    from app.db.models import TripRecord, MessageRecord, ConversationRecord
    user = uuid4()
    with database.engine.begin() as connection:
        connection.execute(text('INSERT INTO auth.users(id) VALUES (:id)'), {'id': user})
    app = create_app(Settings(_env_file=None))
    app.dependency_overrides[get_graph_orchestrator] = lambda: build_orchestrator(app.state.settings)
    app.dependency_overrides[get_current_user_id] = lambda: user
    app.dependency_overrides[get_session] = database.session
    with TestClient(app) as client:
        first = client.post('/api/v1/chat/messages', json={'content': 'Travel ideas'}).json()
        identifier = first['conversation_id']
        for content in ['Da Lat', 'Two adults']:
            assert client.post('/api/v1/chat/messages', json={
                'conversation_id': identifier, 'content': content}).status_code == 201
        with database.sessions() as session:
            assert session.scalar(select(func.count()).select_from(TripRecord).where(TripRecord.user_id == user)) == 0
        assert len([m for m in client.get(f'/api/v1/chat/conversations/{identifier}/messages').json() if m['role'] == 'user']) == 3
        assert client.get(f'/api/v1/chat/conversations/{identifier}').json()['trip_id'] is None
        url = f'/api/v1/chat/conversations/{identifier}/prepare-trip'
        payload = confirmed_trip_request()
        payload['travelers']['adults'] = None
        assert client.post(url, json={'trip_request': payload}).status_code == 400
        payload = confirmed_trip_request()
        response = client.post(url, json={'trip_request': payload})
        assert response.status_code == 200, response.text
        assert client.post(url, json={'trip_request': payload}).json() == response.json()
        with database.sessions() as session:
            assert session.scalar(select(func.count()).select_from(TripRecord).where(TripRecord.user_id == user)) == 1
            conversation = session.get(ConversationRecord, UUID(identifier))
            assert conversation.trip_request == TripRequest.model_validate(payload).model_dump(mode='json')
            assert session.get(WorkflowRequestRecord, conversation.request_id).trip_id == conversation.trip_id
    # A new browser session recovers the same conversation from the URL ID.
    with TestClient(app) as client:
        assert len([m for m in client.get(f'/api/v1/chat/conversations/{identifier}/messages').json() if m['role'] == 'user']) == 3
        app.dependency_overrides[get_current_user_id] = uuid4
        assert client.get(f'/api/v1/chat/conversations/{identifier}/messages').status_code == 404


@pytest.mark.postgres
def test_schema_metadata_matches_columns_and_fks(database):
    from app.db.base import Base
    inspector = inspect(database.engine)
    sql_only_tables = {'alembic_version', 'google_maps_requests', 'google_maps_trip_usage'}
    assert set(inspector.get_table_names()) - sql_only_tables == set(Base.metadata.tables)
    for table in Base.metadata.tables.values():
        actual = {c['name']: c for c in inspector.get_columns(table.name)}
        sql_only_columns = {
            'embedding', 'embedding_model', 'embedding_hash', 'embedded_at',
        } if table.name == 'places' else set()
        assert set(actual) == set(table.c.keys()) | sql_only_columns, table.name
        for column in table.c:
            assert actual[column.name]['nullable'] == column.nullable, (table.name, column.name)
            assert str(actual[column.name]['type'].compile(dialect=database.engine.dialect)).removeprefix('public.') == str(column.type.compile(dialect=database.engine.dialect)).removeprefix('public.'), (table.name, column.name)
        model_fks = {(tuple(f.column_keys), tuple(e.target_fullname for e in f.elements), f.ondelete)
                     for f in table.foreign_key_constraints}
        db_fks = {(tuple(f['constrained_columns']), tuple((('auth.' if f['referred_schema']=='auth' else '') + f['referred_table'] + '.' + col) for col in f['referred_columns']), f['options'].get('ondelete'))
                  for f in inspector.get_foreign_keys(table.name)}
        assert model_fks == db_fks, table.name
        assert {tuple(c.columns.keys()) for c in table.constraints if c.__class__.__name__ == 'UniqueConstraint'} == {
            tuple(c['column_names']) for c in inspector.get_unique_constraints(table.name)}, table.name
        indexes = {i['name']: i for i in inspector.get_indexes(table.name)}
        for index in table.indexes:
            assert index.name in indexes
            assert indexes[index.name]['column_names'] == list(index.columns.keys())
            assert indexes[index.name]['unique'] == index.unique
        for column in table.c:
            assert (actual[column.name].get('default') is not None) == (
                column.server_default is not None and column.computed is None), (table.name, column.name)
            if column.computed is not None:
                assert actual[column.name]['computed']['persisted'] is True


@pytest.mark.postgres
def test_versioning_ownership_immutability_and_rollback(database):
    user, trip, request = seed(database)
    payload = TripRequest.model_validate(fixture('trip_request'))
    with database.sessions.begin() as session:
        repo = ArtifactRepository(session, user)
        first = repo.add(request, 'trip_request', payload)
        second = repo.add(request, 'trip_request', payload)
        assert second.parent_artifact_id == first.artifact_id
        assert repo.latest(request, 'trip_request').artifact_id == second.artifact_id
        assert first.is_latest is False
        a, b = first.artifact_id, second.artifact_id
    with database.sessions.begin() as session:
        stranger = uuid4()
        for action in [lambda: TripRepository(session, stranger).get(trip),
                       lambda: RequestRepository(session, stranger).get(request),
                       lambda: ArtifactRepository(session, stranger).add(request, 'trip_request', payload)]:
            with pytest.raises(ApplicationError): action()
        assert ArtifactRepository(session, stranger).get(b) is None
    with pytest.raises(RuntimeError):
        with database.sessions.begin() as session:
            ArtifactRepository(session, user).add(request, 'trip_request', payload)
            raise RuntimeError('rollback')
    with database.sessions() as session:
        assert ArtifactRepository(session, user).latest(request, 'trip_request').artifact_id == b
    with pytest.raises(DBAPIError):
        with database.engine.begin() as c:
            c.execute(text("UPDATE workflow_artifacts SET payload='{}' WHERE artifact_id=:id"), {'id': b})
    with database.engine.begin() as c:
        c.execute(text('DELETE FROM workflow_requests WHERE request_id=:id'), {'id': request})
        assert c.execute(text('SELECT count(*) FROM workflow_artifacts WHERE artifact_id IN (:a,:b)'), {'a':a,'b':b}).scalar_one() == 0


@pytest.mark.postgres
def test_persisted_workflow_and_resume(database):
    user, trip, request = seed(database)
    with database.sessions.begin() as session:
        service = WorkflowPersistence(session, user)
        from support import confirmed_trip_request
        data = confirmed_trip_request()
        # The current graph only blocks on dates and traveler counts here.
        data['travelers']['adults'] = None
        data['meta']['field_decisions'].pop('travelers.adults', None)
        data['meta']['field_sources'].pop('travelers.adults', None)
        run = asyncio.run(LangGraphOrchestrator(mock_components(), defaults=fixture('planner_defaults'), persistence=service).run(
            TripRequest.model_validate(data), current_date=date(2026,11,4), trip_id=trip, request_id=request))
        assert run.state.status == 'clarifying'
    with database.sessions.begin() as session:
        service = WorkflowPersistence(session, user)
        previous = service.load_graph(request)
        assert previous.pending_questions and not previous.answers_history
        run = asyncio.run(LangGraphOrchestrator(mock_components(), defaults=fixture('planner_defaults'), persistence=service).run(
            TripRequest.model_validate(confirmed_trip_request()), current_date=date(2026,11,4), previous=previous, answer_raw='2'))
        assert run.state.status == 'completed', run.errors
        assert run.state.trip_id == trip and trip != request
        assert run.answers_history[0].resolved_fields == ['travelers.adults']
    with database.sessions() as session:
        saved = WorkflowPersistence(session, user).load(request)
        assert saved.state.status == 'completed' and len(saved.attempts) == 1
        assert len(saved.answers_history) == 1
        assert 'errors' not in saved.state.model_dump()
        assert session.scalar(select(func.count()).select_from(WorkflowArtifactRecord).where(
            WorkflowArtifactRecord.request_id == request, WorkflowArtifactRecord.is_latest)) == 8
    with database.engine.begin() as c:
        c.execute(text('DELETE FROM workflow_requests WHERE request_id=:id'), {'id': request})
        assert c.execute(text('SELECT count(*) FROM itineraries WHERE request_id=:id'), {'id': request}).scalar_one() == 0


@pytest.mark.postgres
def test_rls_owner_and_readonly_outputs(database):
    user, trip, request = seed(database)
    with database.engine.begin() as c:
        c.execute(text('SET LOCAL ROLE authenticated'))
        c.execute(text("SELECT set_config('request.jwt.claim.sub', :id, true)"), {'id':str(uuid4())})
        assert c.execute(text('SELECT count(*) FROM trips WHERE trip_id=:id'), {'id':trip}).scalar_one()==0
        assert c.execute(text('SELECT count(*) FROM workflow_requests WHERE request_id=:id'), {'id':request}).scalar_one()==0
        c.execute(text("SELECT set_config('request.jwt.claim.sub', :id, true)"), {'id':str(user)})
        assert c.execute(text('SELECT count(*) FROM trips WHERE trip_id=:id'), {'id':trip}).scalar_one()==1
    with pytest.raises(DBAPIError):
        with database.engine.begin() as c:
            c.execute(text('SET LOCAL ROLE authenticated'))
            c.execute(text("SELECT set_config('request.jwt.claim.sub', :id, true)"), {'id':str(user)})
            c.execute(text("INSERT INTO workflow_artifacts(request_id, artifact_type, schema_version,payload) VALUES (:id,'trip_request','1.0','{}')"), {'id':request})


@pytest.mark.postgres
def test_chat_turn_idempotency_persists_one_workflow_episode_and_response(database, monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import create_app
    from app.api.auth import get_current_user_id
    from app.db.session import get_session
    from app.db.models import (ConversationRecord, ConversationTurnRecord,
        DestinationEpisodeRecord, MessageRecord)

    user = uuid4()
    with database.engine.begin() as connection:
        connection.execute(text('INSERT INTO auth.users(id) VALUES (:id)'), {'id': user})
    from test_destination_resolution import request as destination_request
    value = TripRequest.model_validate(destination_request())

    async def deterministic_turn(settings, *, graph, previous, current_date, **kwargs):
        return await graph.run_turn(value, current_date=date(2026, 11, 4), previous=previous)

    monkeypatch.setattr('app.api.chat.run_turn', deterministic_turn)
    application = create_app(Settings(_env_file=None, database_url=None))
    application.dependency_overrides[get_graph_orchestrator] = lambda: build_orchestrator(application.state.settings)
    application.dependency_overrides[get_current_user_id] = lambda: user
    application.dependency_overrides[get_session] = database.session
    input_id = uuid4()
    body = {'input_id': str(input_id), 'content': 'Tôi muốn lên kế hoạch chuyến đi'}
    with TestClient(application) as client:
        first = client.post('/api/v1/chat/messages', json=body)
        second = client.post('/api/v1/chat/messages', json=body)
    assert first.status_code == second.status_code == 201, (first.text, second.text)
    assert first.json() == second.json()
    payload = first.json()
    assert payload['workflow_status'] == 'clarifying'
    assert payload['workflow_id'] and payload['episode_id']
    assert payload['remaining_destination_rounds'] == application.state.settings.max_destination_rounds - 1
    assert len(payload['questions']) == 1
    with database.sessions.begin() as session:
        conversation = session.scalar(select(ConversationRecord).where(ConversationRecord.user_id == user))
        assert conversation is not None
        assert session.scalar(select(func.count()).select_from(ConversationTurnRecord).where(
            ConversationTurnRecord.conversation_id == conversation.conversation_id)) == 1
        assert session.scalar(select(func.count()).select_from(WorkflowRequestRecord).where(
            WorkflowRequestRecord.request_id == conversation.request_id)) == 1
        assert session.scalar(select(func.count()).select_from(DestinationEpisodeRecord).where(
            DestinationEpisodeRecord.request_id == conversation.request_id)) == 1
        assert session.scalar(select(func.count()).select_from(MessageRecord).where(
            MessageRecord.conversation_id == conversation.conversation_id)) == 2
        assert conversation.request_id == UUID(payload['workflow_id'])
        assert conversation.active_episode_id == UUID(payload['episode_id'])


@pytest.mark.postgres
def test_resume_reads_owner_and_canonical_state_once_and_rejects_drift(database):
    from sqlalchemy import event
    from canonical_cases import start, question, answer
    from app.repositories.clarifications import ClarificationRepository

    user, _, request_id, episode = start(database, seed)
    first = question(episode, 'destination_choice', 1)
    second = question(episode, 'destination_info', 2)
    with database.sessions.begin() as session:
        repo = ClarificationRepository(session, user)
        repo.issue(request_id, first)
        repo.answer(request_id, answer(first))
        repo.issue(request_id, second)

    with database.sessions.begin() as session:
        statements = []
        def record(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement)
        connection = session.connection()
        event.listen(connection, 'before_cursor_execute', record)
        try:
            restored = WorkflowPersistence(session, user).load_graph(request_id)
        finally:
            event.remove(connection, 'before_cursor_execute', record)
        assert len(statements) == 2
        assert 'trips.user_id' in statements[0]
        assert restored.pending_questions == [second]
        assert [a.question_id for a in restored.answers_history] == [first.question_id]
        with pytest.raises(ApplicationError, match='Request not found'):
            WorkflowPersistence(session, uuid4()).load_graph(request_id)
        restored.answers_history.clear()
        with pytest.raises(ApplicationError, match='persisted canonical answers'):
            WorkflowPersistence(session, user).save_graph(restored)


@pytest.mark.postgres
@pytest.mark.parametrize('kinds', [('destination_info', 'destination_choice'), ('destination_choice', 'destination_info')])
def test_canonical_roundtrip_restart_and_shared_budget(database, kinds):
    from canonical_cases import start, question, answer
    from app.repositories.clarifications import ClarificationRepository
    from app.db.models import ClarificationQuestionRecord, ClarificationAnswerRecord
    user, trip, request, ep = start(database, seed)
    with database.sessions.begin() as session:
        persistence = WorkflowPersistence(session, user)
        persistence.configure_destination_limit(persistence.load_graph(request), 2)
    first, second = question(ep, kinds[0], 1), question(ep, kinds[1], 2)
    first_answer, second_answer = answer(first), answer(second)
    with database.sessions.begin() as session:
        repo = ClarificationRepository(session, user)
        repo.issue(request, first)
        assert repo.issue(request, first) == first
        assert repo.contract(repo.episode(request)).destination_round == 1
        repo.answer(request, first_answer)
        assert repo.answer(request, first_answer) == first_answer
        repo.issue(request, second)
    # Fresh sessions simulate process restart with question #2 still open.
    with database.sessions.begin() as session:
        persistence = WorkflowPersistence(session, user)
        relational, graph = persistence.load(request), persistence.load_graph(request)
        assert relational.state.destination_episode == graph.state.destination_episode
        assert relational.pending_questions == graph.pending_questions == [second]
        assert relational.answers_history == graph.answers_history == [first_answer]
        assert relational.state.destination_round == 2
        assert relational.state.clarification_round == 0
        persistence.sync(relational)
        persistence.save_graph(graph)
        repo = ClarificationRepository(session, user)
        assert repo.issue(request, second) == second
        # The open second question is answerable at the limit.
        repo.answer(request, second_answer)
        assert repo.answer(request, second_answer) == second_answer
        with pytest.raises(ApplicationError):
            repo.issue(request, question(ep, 'destination_info', 3))
        assert repo.contract(repo.episode(request)).destination_round == 2
    with database.sessions.begin() as session:
        persistence = WorkflowPersistence(session, user)
        assert persistence.load(request).pending_questions == []
        assert persistence.load_graph(request).answers_history == [first_answer, second_answer]
        assert session.scalar(select(func.count()).select_from(ClarificationQuestionRecord).where(
            ClarificationQuestionRecord.request_id == request)) == 2
        assert session.scalar(select(func.count()).select_from(ClarificationAnswerRecord).where(
            ClarificationAnswerRecord.request_id == request)) == 2


@pytest.mark.postgres
def test_canonical_database_slot_constraint_and_concurrent_retry(database):
    from concurrent.futures import ThreadPoolExecutor
    from canonical_cases import start, question, answer
    from app.repositories.clarifications import ClarificationRepository
    from app.db.models import ClarificationQuestionRecord
    user, _, request, ep = start(database, seed)
    q = question(ep, 'destination_info', 1)
    def issue():
        with database.sessions.begin() as session:
            return ClarificationRepository(session, user).issue(request, q).question_id
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(lambda _: issue(), range(2))) == [q.question_id, q.question_id]
    with database.sessions.begin() as session:
        repo = ClarificationRepository(session, user)
        assert repo.contract(repo.episode(request)).destination_round == 1
        repo.answer(request, answer(q))
        other_kind_same_round = question(ep, 'destination_choice', 1)
        # Direct SQL/ORM cannot bypass shared budget by changing the question kind.
        with pytest.raises(DBAPIError):
            with session.begin_nested():
                session.add(ClarificationQuestionRecord(question_id=other_kind_same_round.question_id,
                    request_id=request, episode_id=ep.episode_id, counter_group='destination', round=1,
                    kind='destination_choice', status='open', payload=other_kind_same_round.model_dump(mode='json')))
                session.flush()
        assert repo.contract(repo.episode(request)).destination_round == 1
    unique = inspect(database.engine).get_unique_constraints('clarification_questions')
    assert any(c['column_names'] == ['episode_id', 'counter_group', 'round'] for c in unique)


@pytest.mark.postgres
def test_concurrent_answers_accept_only_one_question_identity(database):
    from concurrent.futures import ThreadPoolExecutor
    from canonical_cases import start, question, answer
    from app.repositories.clarifications import ClarificationRepository
    user, _, request, ep = start(database, seed)
    q = question(ep, 'destination_info', 1)
    with database.sessions.begin() as session:
        ClarificationRepository(session, user).issue(request, q)

    answers = [answer(q), answer(q)]
    def submit(value):
        try:
            with database.sessions.begin() as session:
                ClarificationRepository(session, user).answer(request, value)
            return 'accepted'
        except (ApplicationError, DBAPIError):
            return 'stale'

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(submit, answers)) == ['accepted', 'stale']
    with database.sessions.begin() as session:
        repo = ClarificationRepository(session, user)
        assert repo.questions(request, open_only=True) == []
        assert len(repo.answers(request)) == 1


@pytest.mark.postgres
def test_canonical_automatic_selection_remains_forbidden_after_restart(database):
    from canonical_cases import start, question, answer
    from app.repositories.clarifications import ClarificationRepository
    from shared.contracts import DestinationResult
    user, _, request, ep = start(database, seed)
    operation = uuid4()
    with database.sessions.begin() as session:
        repo = ClarificationRepository(session, user)
        for round in (1, 2):
            q = question(ep, 'destination_info', round)
            repo.issue(request, q)
            if round == 2:
                with pytest.raises(ApplicationError):
                    repo.claim_final_resolve(request, ep.episode_id, operation)
            repo.answer(request, answer(q))
        with pytest.raises(ApplicationError):
            repo.claim_final_resolve(request, ep.episode_id, operation)
    with database.sessions.begin() as session:
        repo = ClarificationRepository(session, user)
        with pytest.raises(ApplicationError):
            repo.claim_final_resolve(request, ep.episode_id, operation)
        result = DestinationResult.model_validate(fixture('destination_result'))
        with pytest.raises(ApplicationError):
            repo.complete_final_resolve(request, ep.episode_id, operation, result)
        restored = WorkflowPersistence(session, user).load_graph(request)
        assert restored.state.destination_episode.final_resolve_id is None
        assert len(restored.answers_history) == 2


@pytest.mark.postgres
def test_canonical_rls_and_snapshot_immutability(database):
    from canonical_cases import start, question, answer
    from app.repositories.clarifications import ClarificationRepository
    user, _, request, ep = start(database, seed)
    with database.sessions.begin() as session:
        repo = ClarificationRepository(session, user)
        q = question(ep, 'destination_choice', 1)
        repo.issue(request, q)
        repo.answer(request, answer(q))
    for table in ['destination_episodes', 'clarification_questions', 'clarification_answers']:
        with database.engine.begin() as connection:
            connection.execute(text('SET LOCAL ROLE authenticated'))
            connection.execute(text("SELECT set_config('request.jwt.claim.sub', :id, true)"), {'id': str(user)})
            assert connection.execute(text(f'SELECT count(*) FROM {table} WHERE request_id=:id'), {'id': request}).scalar_one() == 1
            connection.execute(text("SELECT set_config('request.jwt.claim.sub', :id, true)"), {'id': str(uuid4())})
            assert connection.execute(text(f'SELECT count(*) FROM {table} WHERE request_id=:id'), {'id': request}).scalar_one() == 0
    for statement in ["UPDATE clarification_questions SET payload=jsonb_set(payload,'{question}','\"changed\"') WHERE request_id=:id",
                      "UPDATE clarification_answers SET payload=jsonb_set(payload,'{answer_raw}','\"changed\"') WHERE request_id=:id"]:
        with pytest.raises(DBAPIError):
            with database.engine.begin() as connection:
                connection.execute(text(statement), {'id': request})


@pytest.mark.postgres
def test_canonical_profile_backfill(database):
    with database.engine.connect() as connection:
        profile = connection.execute(text("""
            SELECT first_name, last_name, preferences FROM public.profiles WHERE id = :id
        """), {'id': database.pre_upgrade_user_id}).one()
    assert profile == ('Legacy', 'Saved', {'language': 'vi'})


@pytest.mark.postgres
def test_canonical_place_indexes(database):
    with database.engine.connect() as connection:
        definitions = dict(connection.execute(text("""
            SELECT indexname, indexdef FROM pg_indexes
            WHERE schemaname = 'public' AND tablename = 'places'
        """)).all())
    assert 'USING hnsw (embedding vector_cosine_ops)' in definitions['places_embedding_cosine_idx']
    assert 'USING gin (taxonomy_tags)' in definitions['places_taxonomy_tags_idx']


@pytest.mark.postgres
@pytest.mark.parametrize('sequence', [
    ('needs_more_info', 'needs_user_choice'), ('needs_user_choice', 'needs_more_info'),
    ('needs_more_info', 'needs_more_info'), ('needs_user_choice', 'needs_user_choice')])
def test_destination_graph_requires_user_choice_across_sessions(database, sequence):
    from unittest.mock import AsyncMock
    from test_destination_resolution import request as input_request, result, answer
    user, trip, request_id = seed(database)
    data = TripRequest.model_validate(input_request())
    components = mock_components()
    components.destination_agent.select = AsyncMock(side_effect=[result(s) for s in (*sequence, 'needs_user_choice')])

    def turn(resume=False):
        with database.sessions.begin() as session:
            persistence = WorkflowPersistence(session, user)
            previous = persistence.load_graph(request_id) if resume else None
            graph = LangGraphOrchestrator(components, defaults=fixture('planner_defaults'), persistence=persistence)
            return asyncio.run(graph.run_turn(data, current_date=date(2026, 11, 4),
                trip_id=trip, request_id=request_id, previous=previous,
                answer=answer(previous) if previous and previous.pending_questions else None)).run

    first, second = turn(), turn(True)
    assert first.state.destination_round == 1, first.errors
    assert second.state.destination_round == 2 and second.pending_questions[0].status == 'open', second.errors
    final = turn(True)
    assert final.state.status == 'clarifying', final.errors
    assert final.outputs['destination_agent'].selected_region is None
    assert final.pending_questions[0].kind == 'destination_choice'
    assert components.destination_agent.select.await_count == 3
    with database.sessions() as session:
        restored = WorkflowPersistence(session, user).load_graph(request_id)
        assert restored.state.destination_episode.final_resolve_id is None
        assert restored.pending_questions == final.pending_questions
        assert restored.outputs['destination_agent'] == final.outputs['destination_agent']


@pytest.mark.postgres
def test_tool_partial_answers_survive_chat_reload_and_idempotent_retry(database, monkeypatch):
    from fastapi.testclient import TestClient
    from ai.interface import run_turn
    from app.api.auth import get_current_user_id
    from app.db.session import get_session
    from app.main import create_app
    from orchestrator_support import change, MockLLMAdapter, planning_call
    from support import confirmed_trip_request

    user = uuid4()
    with database.engine.begin() as connection:
        connection.execute(text('INSERT INTO auth.users(id) VALUES (:id)'), {'id': user})
    app = create_app(Settings(_env_file=None, database_url=None))
    app.dependency_overrides[get_graph_orchestrator] = lambda: build_orchestrator(app.state.settings)
    app.dependency_overrides[get_current_user_id] = lambda: user
    app.dependency_overrides[get_session] = database.session
    seed = confirmed_trip_request()
    seed['trip'].update(start_date=None, duration_days=None)
    seed['travelers'].update(adults=None, children=None)
    llm = MockLLMAdapter([planning_call(), planning_call(
        change('travelers.children', 0), change('trip.duration_days', 2),
        bindings=[dict(item_no=2, paths=['travelers.children'], evidence='0'),
                  dict(item_no=1, paths=['trip.duration_days'], evidence='2 ngày')])])
    composer = MockLLMAdapter([])

    async def scripted(settings, **kwargs):
        kwargs['current_date'] = date(2026, 11, 4)
        if not kwargs['previous']:
            kwargs['seed'] = TripRequest.model_validate(seed)
        return await run_turn(settings, llm=llm, composer_llm=composer, **kwargs)

    monkeypatch.setattr('app.api.chat.run_turn', scripted)
    path = '/api/v1/chat/messages'
    with TestClient(app) as client:
        first = client.post(path, json={'content': 'Lập lịch'}).json()
        question = first['questions'][0]
        assert len(question['items']) == 2
        assert question['items'][1]['fields'] == ['travelers.adults', 'travelers.children']
        url = '/api/v1/chat/conversations/' + first['conversation_id']
        refs = client.get(url).json()['turn_context']
        assert refs['question_id'] == question['question_id']
        answer = dict(input_id=str(uuid4()), conversation_id=first['conversation_id'],
                      content='2. 0 trẻ em, 1. 2 ngày', **refs)
        second = client.post(path, json=answer)
        assert second.status_code == 201, second.text
        assert client.post(path, json=answer).json() == second.json()
        assert client.post(path, json=answer | dict(input_id=str(uuid4()))).status_code == 409
        assert client.get(url).json()['turn_context']['question_id'] != question['question_id']
    assert not composer.requests and len(llm.requests) == 2
    with database.sessions.begin() as session:
        run = WorkflowPersistence(session, user).load_graph(UUID(first['workflow_id']))
        assert run.state.clarification_round == 2
        assert run.state.pending_fields == ['travelers.adults']
        assert len(run.answers_history) == 1
        assert run.answers_history[0].resolved_fields == ['trip.duration_days', 'travelers.children']


@pytest.mark.postgres
@pytest.mark.parametrize('resolves_conflict', [True, False], ids=['conflict', 'already-settled'])
def test_reload_keeps_only_conflict_questions_about_settled_fields(database, resolves_conflict):
    """The next message must still match the meal question once the workflow is read back (409 stale_turn)."""
    from ai.workflows.clarification.clarification_questions import QuestionSpec, askable_fields, prepare_question
    from ai.workflows.planning.workflow_state import StateMachine
    from ai.workflows.turns import StaleTurn, check_reference
    from canonical_cases import answer, start

    user, _, request_id, _ = start(database, seed)
    request = TripRequest.model_validate(fixture('trip_request') | {'meal_requirements': [dict(
        role='dinner', first_day=1, last_day=1, minimum_count=1, is_hard=True,
        provenance={'source': 'user', 'evidence': 'user text'})]})
    fields = ('meal_requirements', 'omitted_meals', 'daily_preferences')
    request.meta.field_decisions['daily_preferences'] = 'SPECIFIED'
    assert askable_fields(request, 'trip_request', fields) != fields
    with database.sessions.begin() as session:
        persistence = WorkflowPersistence(session, user)
        run = persistence.load_graph(request_id)
        run.outputs['request_parser'] = request
        # Stored directly: the issuing gate would reject the unflagged question, older snapshots can hold it.
        issued, episode, asked = persistence.issue_question(run, prepare_question(QuestionSpec(
            'trip_request', fields, wording='Skip dinner or finish later?', resolves_conflict=resolves_conflict)), request)
        StateMachine(run).update(status='clarifying', pending_questions=[issued], pending_fields=issued.fields,
                                 destination_episode=episode, clarification_round=asked)
        persistence.finish_graph(run)
    reference = dict(workflow_id=request_id, episode_id=issued.episode_id, question_id=issued.question_id,
                     expected_transitions=run.transitions)
    with database.sessions.begin() as session:
        persistence = WorkflowPersistence(session, user)
        loaded = persistence.load_graph(request_id)
        if not resolves_conflict:
            assert loaded.state.status == 'parsing' and not loaded.pending_questions
            with pytest.raises(StaleTurn):
                check_reference(loaded, **reference)
            return
        assert loaded.state.status == 'clarifying' and loaded.pending_questions == [issued]
        assert check_reference(loaded, **reference) == issued
        persistence.answer_question(loaded, answer(issued, answer_raw='Skip dinner'))
