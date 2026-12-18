"""Opt-in local integration tests. Never read DATABASE_URL or execute old Alembic."""
import os
from pathlib import Path
from uuid import UUID, uuid4
import asyncio
from datetime import date

import pytest
from sqlalchemy import inspect, text, select, func
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from app.core.config import Settings
from shared.errors import ApplicationError
from app.db.session import Database
from app.db.models import WorkflowArtifactRecord, WorkflowRequestRecord
from shared.contracts import AnswerHistory, PendingQuestion, TripRequest, WorkflowState
from app.repositories.workflows import TripRepository, RequestRepository
from app.repositories.artifacts import ArtifactRepository
from ai.orchestration.mock_workflow import fixture, mock_components
from ai.orchestration.graph_workflow import LangGraphOrchestrator
from app.services.persistence import WorkflowPersistence
from support import confirmed_trip_request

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
    merge = scripts.get_revision('20261217_merge_workflow_heads')
    assert merge in list(scripts.walk_revisions(base='base', head=head.revision))
    assert set(merge.down_revision) == {
        '20261211_clarification_places', '20261217_planning_questions'}
    for previous in merge.down_revision:
        assert list(scripts.iterate_revisions(merge.revision, previous))[0] == merge


@pytest.fixture(scope='module')
def database():
    url = os.getenv('TEST_DATABASE_URL')
    if not url:
        pytest.skip('Set TEST_DATABASE_URL to a dedicated empty LOCAL disposable database')
    db, config = bootstrap_database(url)
    from alembic import command
    command.upgrade(config, '20261105_canonical_baseline')
    legacy_user, legacy_trip, legacy_request = uuid4(), uuid4(), uuid4()
    with db.engine.begin() as connection:
        connection.execute(text('INSERT INTO auth.users(id) VALUES (:id)'), {'id': legacy_user})
        connection.execute(text('INSERT INTO trips(trip_id, user_id, title) VALUES (:trip, :user, :title)'),
                           {'trip': legacy_trip, 'user': legacy_user, 'title': 'pre-upgrade'})
        connection.execute(text('''INSERT INTO workflow_requests
            (request_id, trip_id, schema_version, status, current_step)
            VALUES (:request, :trip, '1.0', 'clarifying', 'request_parser')'''),
                           {'request': legacy_request, 'trip': legacy_trip})
        connection.execute(text('''INSERT INTO clarification_rounds
            (request_id, round, asked_fields, question)
            VALUES (:request, 1, '[]'::jsonb, 'pre-upgrade')'''), {'request': legacy_request})
        connection.execute(text("""
            UPDATE public.profiles
            SET last_name = 'Saved', preferences = jsonb_build_object(
                'firstName', 'Legacy', 'lastName', 'Ignored',
                'email', 'legacy@example.test', 'language', 'vi')
            WHERE id = :id
        """), {'id': legacy_user})
    command.upgrade(config, 'canonical@head')
    db.pre_upgrade_user_id = legacy_user
    db.pre_upgrade_request_id = legacy_request
    yield db
    db.dispose()
    # Intentionally no destructive teardown. Recreate disposable DB before next run.


def bootstrap_database(url):
    parsed = make_url(url)
    assert parsed.host in {'localhost', '127.0.0.1', '::1'}, 'Refusing non-local test database'
    assert parsed.database and 'test' in parsed.database.lower(), 'Database name must contain test'
    db = Database(Settings(_env_file=None, database_url=url))
    with db.engine.begin() as connection:
        assert not inspect(connection).get_table_names(schema='public'), 'Refusing nonempty database'
        assert not inspect(connection).has_schema('auth'), 'Refusing database with existing auth schema'
        # Minimal Supabase platform scaffold, only in an empty local disposable DB.
        connection.execute(text("""DO $$ BEGIN
          IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='anon') THEN CREATE ROLE anon NOLOGIN; END IF;
          IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='authenticated') THEN CREATE ROLE authenticated NOLOGIN; END IF;
          IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='service_role') THEN CREATE ROLE service_role NOLOGIN BYPASSRLS; END IF;
        END $$"""))
        connection.execute(text('CREATE SCHEMA auth'))
        connection.execute(text("CREATE TABLE auth.users(id uuid PRIMARY KEY, raw_user_meta_data jsonb NOT NULL DEFAULT '{}')"))
        connection.execute(text("""CREATE FUNCTION auth.uid() RETURNS uuid LANGUAGE sql STABLE AS $$
          SELECT nullif(current_setting('request.jwt.claim.sub', true), '')::uuid $$"""))
        connection.execute(text('GRANT USAGE ON SCHEMA auth, public TO anon, authenticated, service_role'))
    # The canonical Alembic branch executes the immutable Supabase baseline and
    # then its sequential structural migrations; no create_all.
    from alembic.config import Config
    config = Config(str(ROOT / 'alembic.ini'))
    config.attributes['database_url'] = parsed.render_as_string(hide_password=False)
    return db, config


def seed(db):
    user = uuid4()
    with db.engine.begin() as c:
        c.execute(text('INSERT INTO auth.users(id) VALUES (:id)'), {'id': user})
    with db.sessions.begin() as session:
        trip = TripRepository(session, user).create(title='test')
        request = RequestRepository(session, user).create(trip.trip_id)
        return user, trip.trip_id, request.request_id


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
        assert client.get(path).json() == {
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
    from ai.orchestration.workflow_state import WorkflowRun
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
def test_conversation_to_trip_with_real_persistence(database):
    from fastapi.testclient import TestClient
    from app.api.auth import get_current_user_id
    from app.db.session import get_session
    from app.main import create_app
    from app.db.models import TripRecord, MessageRecord, ConversationRecord
    user = uuid4()
    with database.engine.begin() as connection:
        connection.execute(text('INSERT INTO auth.users(id) VALUES (:id)'), {'id': user})
    app = create_app(Settings(_env_file=None))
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
            'description', 'embedding', 'embedding_model', 'embedding_hash',
            'embedded_at', 'taxonomy_tags', 'primary_taxonomy', 'area_id',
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
        data = confirmed_trip_request()
        data['travelers']['adults'] = None
        run = asyncio.run(LangGraphOrchestrator(mock_components(), defaults=fixture('planner_defaults'), persistence=service).run(
            TripRequest.model_validate(data), current_date=date(2026,11,4), trip_id=trip, request_id=request))
        assert run.state.status == 'clarifying'
    with database.sessions.begin() as session:
        service = WorkflowPersistence(session, user)
        previous = service.load_graph(request)
        assert previous.pending_questions and not previous.answers_history
        run = asyncio.run(LangGraphOrchestrator(mock_components(), defaults=fixture('planner_defaults'), persistence=service).run(
            TripRequest.model_validate(confirmed_trip_request()), current_date=date(2026,11,4),
            previous=previous, answer_raw='2'))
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
    from test_destination_resolution import request as unresolved_request
    value = TripRequest.model_validate(unresolved_request())

    async def deterministic_turn(settings, *, graph, previous, current_date, **kwargs):
        return await graph.run_turn(value, current_date=date(2026, 11, 4), previous=previous)

    monkeypatch.setattr('app.api.chat.run_turn', deterministic_turn)
    application = create_app(Settings(_env_file=None, database_url=None, max_destination_rounds=2))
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
    assert payload['remaining_destination_rounds'] == 1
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
@pytest.mark.parametrize('kinds', [('destination_info', 'destination_choice'), ('destination_choice', 'destination_info')])
def test_canonical_roundtrip_restart_and_shared_budget(database, kinds):
    from canonical_cases import start, question, answer
    from app.repositories.clarifications import ClarificationRepository
    from app.db.models import ClarificationQuestionRecord, ClarificationAnswerRecord
    user, trip, request, ep = start(database, seed)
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
def test_canonical_exhaustion_cannot_claim_automatic_selection_after_restart(database):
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
        with pytest.raises(ApplicationError, match='no longer authorizes'):
            repo.claim_final_resolve(request, ep.episode_id, operation)
    with database.sessions.begin() as session:
        repo = ClarificationRepository(session, user)
        with pytest.raises(ApplicationError, match='no longer authorizes'):
            repo.claim_final_resolve(request, ep.episode_id, operation)
        result = DestinationResult.model_validate(fixture('destination_result'))
        with pytest.raises(ApplicationError, match='no longer authorized'):
            repo.complete_final_resolve(request, ep.episode_id, operation, result)
        graph = WorkflowPersistence(session, user).load_graph(request)
        assert graph.state.destination_episode.final_resolve_status == 'not_started'
        assert graph.state.destination_round == 2
        assert len(graph.answers_history) == 2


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
def test_destination_graph_preserves_user_choice_across_exhaustion_and_restart(database, sequence):
    from unittest.mock import AsyncMock
    from test_destination_resolution import request as input_request, result, answer
    from ai.orchestration.clarification_policy import ClarificationPolicy
    from ai.agents.runtime.context import execution_identity
    user, trip, request_id = seed(database)
    data = TripRequest.model_validate(input_request())
    components = mock_components()
    results = iter([*(result(status) for status in sequence), result(), result('selected')])
    seen_operations = []

    async def resolve(current):
        operation = (execution_identity.get() or {}).get('metadata', {}).get('final_resolve_id')
        if operation:
            seen_operations.append(operation)
        return next(results)
    components.destination_agent.select = AsyncMock(side_effect=resolve)

    def turn(resume=False, *, choose=False):
        with database.sessions() as session:
            persistence = WorkflowPersistence(session, user)
            previous = persistence.load_graph(request_id) if resume else None
            graph = LangGraphOrchestrator(components, defaults=fixture('planner_defaults'),
                persistence=persistence, clarification_policy=ClarificationPolicy(max_destination_rounds=2))
            submitted = None
            if previous and previous.pending_questions:
                if choose:
                    option = min(previous.pending_questions[0].options, key=lambda item: item.rank)
                    submitted = answer(previous, selected_option_id=option.option_id,
                                       declared_unknown_fields=[], answer_raw=option.city)
                else:
                    submitted = answer(previous)
            run = asyncio.run(graph.run(data, current_date=date(2026, 11, 4),
                trip_id=trip, request_id=request_id, previous=previous, answer=submitted))
            session.commit()
            return run
    first, second = turn(), turn(True)
    assert first.state.destination_round == 1
    assert second.state.destination_round == 2 and second.pending_questions[0].status == 'open'
    assert not seen_operations
    awaiting_choice = turn(True)
    assert awaiting_choice.state.status == 'clarifying'
    assert awaiting_choice.pending_questions[0].kind == 'destination_choice'
    assert awaiting_choice.state.destination_round == 3
    final = turn(True, choose=True)
    assert final.state.status == 'completed', final.errors
    assert final.outputs['destination_agent'].selected_candidate_id == 'dalat'
    assert final.outputs['destination_agent'].selection_method == 'USER_CHOICE'
    assert not seen_operations and components.destination_agent.select.await_count == 4
    with database.sessions() as session:
        restored = WorkflowPersistence(session, user).load_graph(request_id)
        assert restored.state.destination_episode.final_resolve_status == 'not_started'
        assert restored.outputs['destination_agent'] == final.outputs['destination_agent']
