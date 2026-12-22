"""Shared disposable PostgreSQL migrations for backend integration tests."""
import os
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.engine import make_url

from app.core.config import Settings
from app.db.session import Database

ROOT = Path(__file__).parents[1]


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
    from alembic import command
    from alembic.config import Config
    config = Config(str(ROOT / 'alembic.ini'))
    config.attributes['database_url'] = parsed.render_as_string(hide_password=False)
    return db, config


@pytest.fixture(scope='session')
def database():
    url = os.getenv('TEST_DATABASE_URL')
    if not url:
        pytest.skip('Set TEST_DATABASE_URL to a dedicated empty LOCAL disposable database')
    from alembic import command

    db, config = bootstrap_database(url)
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
    command.upgrade(config, '20261219_trip_library')
    legacy_chat = uuid4()
    legacy_place = uuid4().hex
    with db.engine.begin() as connection:
        connection.execute(text("INSERT INTO places (place_id, name, source) VALUES (:id, 'Legacy favorite', 'mock')"),
                           {'id': legacy_place})
        connection.execute(text("""INSERT INTO saved_places(user_id, place_id, saved_at)
                                  VALUES (:user, :place, '2026-01-01T00:00:00Z')"""),
                           {'user': legacy_user, 'place': legacy_place})
        connection.execute(text('INSERT INTO conversations(conversation_id, user_id) VALUES (:chat, :user)'),
                           {'chat': legacy_chat, 'user': legacy_user})
        connection.execute(text("""
            INSERT INTO messages(conversation_id, role, content, created_at)
            VALUES (:chat, 'assistant', 'legacy-reply', '2026-01-02'),
                   (:chat, 'user', 'legacy-user', '2026-01-01')
        """), {'chat': legacy_chat})
    command.upgrade(config, 'canonical@head')
    db.pre_memory_chat_id = legacy_chat
    db.pre_favorites_place_id = legacy_place
    db.pre_upgrade_user_id = legacy_user
    db.pre_upgrade_request_id = legacy_request
    yield db
    db.dispose()
    # Intentionally no destructive teardown. Recreate disposable DB before next run.
