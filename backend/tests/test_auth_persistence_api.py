from uuid import uuid4
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api.auth import get_current_user_id
from app.core.config import Settings
from app.db.session import get_session
from app.main import create_app


def app():
    return create_app(Settings(_env_file=None, database_url=None,
        supabase_url='https://example.supabase.co', supabase_publishable_key='test-key'))


@pytest.mark.smoke
def test_missing_token_rejected_before_database_access():
    application = app()
    with TestClient(application) as client:
        assert client.post('/api/v1/trips', json={'title': 'Trip'}).status_code == 401


@pytest.mark.parametrize('status,expected', [(401, 401), (403, 401), (500, 503)])
def test_invalid_token_or_provider_error(monkeypatch, status, expected):
    monkeypatch.setattr(httpx, 'get', lambda *args, **kwargs: httpx.Response(status))
    with TestClient(app()) as client:
        assert client.post('/api/v1/trips', json={}, headers={'Authorization': 'Bearer bad'}).status_code == expected


def test_other_owner_returns_404():
    application, session = app(), MagicMock()
    session.scalar.return_value = None
    application.dependency_overrides[get_current_user_id] = uuid4
    application.dependency_overrides[get_session] = lambda: session
    with TestClient(application) as client:
        assert client.get(f'/api/v1/trips/{uuid4()}').status_code == 404
        assert client.get(f'/api/v1/requests/{uuid4()}').status_code == 404
        assert client.post(f'/api/v1/trips/{uuid4()}/requests').status_code == 404


@pytest.mark.parametrize('host, writes', [('127.0.0.1', 1), ('db.example.supabase.co', 0)])
def test_verified_account_gets_a_profile_only_on_a_local_database(monkeypatch, host, writes):
    from types import SimpleNamespace
    from fastapi.security import HTTPAuthorizationCredentials

    account = {'id': str(uuid4()), 'email': 'private@example.com', 'user_metadata': {'first_name': 'Mai', 'other': 'x'}}
    monkeypatch.setattr(httpx, 'get', lambda *args, **kwargs: httpx.Response(200, json=account))
    application = create_app(Settings(_env_file=None, database_url=f'postgresql://user:password@{host}:5432/db',
        supabase_url='https://example.supabase.co', supabase_publishable_key='test-key'))
    engine = MagicMock()
    application.state.database = SimpleNamespace(engine=engine)
    token = HTTPAuthorizationCredentials(scheme='Bearer', credentials='token')
    for _ in range(2):  # the second request reuses the known account
        assert str(get_current_user_id(SimpleNamespace(app=application), token)) == account['id']
    assert engine.begin.call_count == writes
    if writes:
        values = engine.begin().__enter__().execute.call_args.args[1]
        assert values == {'id': account['id'], 'names': '{"first_name": "Mai"}'}
