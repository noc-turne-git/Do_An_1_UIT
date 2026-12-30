"""Select and retain database/encoder pairs without starting dev services."""
from unittest.mock import Mock

import pytest
from dotenv import dotenv_values

from scripts import agent_b_qwen_local as profiles


def write_profile(path, database, *, model=profiles.MODEL):
    values = {
        'DATABASE_URL': database,
        'PLACE_EMBEDDING_MODEL': model,
        'PLACE_EMBEDDING_BASE_URL': 'https://embedding.example.invalid/v1',
        'PLACE_EMBEDDING_API_KEY': 'test-profile-key',
        'PLACE_EMBEDDING_DIMENSIONS': '1024',
    }
    path.write_text(''.join(f'{key}={value}\n' for key, value in values.items()), encoding='utf-8')
    return values


@pytest.fixture
def profile_files(tmp_path, monkeypatch):
    for key, filename in [('PRIMARY_ENV', '.env'), ('TRIAL_ENV', '.env.agent-b-qwen.local'),
                          ('REMOTE_ENV', '.env.embedding-remote.local')]:
        monkeypatch.setattr(profiles, key, tmp_path / filename)
    monkeypatch.setattr(profiles, 'init_config', Mock())


def test_remote_qwen_uses_its_selected_database_and_endpoint(profile_files):
    write_profile(profiles.PRIMARY_ENV, 'postgresql://local.invalid/local', model='local-encoder')
    remote = write_profile(profiles.REMOTE_ENV, 'postgresql://remote.invalid/catalog')
    settings = profiles.remote_settings()
    assert settings.database_url.get_secret_value() == remote['DATABASE_URL']
    assert settings.place_embedding_model == profiles.MODEL
    assert settings.place_embedding_base_url == remote['PLACE_EMBEDDING_BASE_URL']
    assert settings.place_embedding_api_key.get_secret_value() == remote['PLACE_EMBEDDING_API_KEY']


def test_remote_falls_back_to_primary_when_no_separate_profile_exists(profile_files):
    remote = write_profile(profiles.PRIMARY_ENV, 'postgresql://remote.invalid/catalog')
    assert profiles.remote_settings().database_url.get_secret_value() == remote['DATABASE_URL']
    assert not profiles.REMOTE_ENV.exists()


def test_incomplete_explicit_profile_reports_file_and_fields_without_falling_back(profile_files):
    write_profile(profiles.PRIMARY_ENV, 'postgresql://remote.invalid/other')
    profiles.REMOTE_ENV.write_text('PLACE_EMBEDDING_API_KEY=private-test-value\n', encoding='utf-8')
    before = profiles.REMOTE_ENV.read_bytes()
    with pytest.raises(RuntimeError) as caught:
        profiles.remote_settings()
    message = str(caught.value)
    assert profiles.REMOTE_ENV.name in message and 'DATABASE_URL' in message
    assert 'private-test-value' not in message
    assert profiles.REMOTE_ENV.read_bytes() == before


@pytest.mark.parametrize('hostname', ['127.0.0.1', 'localhost', '[::1]'])
def test_remote_does_not_silently_use_the_local_docker_catalog(profile_files, hostname):
    write_profile(profiles.PRIMARY_ENV, f'postgresql://{hostname}:55437/{profiles.DB_NAME}')
    with pytest.raises(RuntimeError, match='local Docker catalog'):
        profiles.remote_settings()


def test_local_configuration_retains_remote_database_even_with_the_same_encoder(profile_files):
    remote = write_profile(profiles.PRIMARY_ENV, 'postgresql://remote.invalid/catalog')
    with profiles.PRIMARY_ENV.open('a', encoding='utf-8') as stream:
        stream.write('APP_NAME=RetainedApp\n')
    local = write_profile(profiles.TRIAL_ENV, 'postgresql://127.0.0.1:55437/local')
    profiles.configure_primary()
    assert dict(dotenv_values(profiles.REMOTE_ENV)) == remote
    primary = dotenv_values(profiles.PRIMARY_ENV)
    assert all(primary[key] == value for key, value in local.items())
    assert primary['APP_NAME'] == 'RetainedApp'
    assert profiles.remote_settings().database_url.get_secret_value() == remote['DATABASE_URL']


def test_repeated_local_configuration_keeps_existing_remote_profile(profile_files):
    remote = write_profile(profiles.REMOTE_ENV, 'postgresql://remote.invalid/catalog')
    write_profile(profiles.PRIMARY_ENV, 'postgresql://127.0.0.1:55437/local')
    write_profile(profiles.TRIAL_ENV, 'postgresql://127.0.0.1:55437/local')
    profiles.configure_primary()
    profiles.configure_primary()
    assert dict(dotenv_values(profiles.REMOTE_ENV)) == remote


def test_local_configuration_does_not_save_the_local_pair_as_remote(profile_files):
    write_profile(profiles.PRIMARY_ENV, 'postgresql://127.0.0.1:55437/local')
    write_profile(profiles.TRIAL_ENV, 'postgresql://127.0.0.1:55437/local')
    profiles.configure_primary()
    assert not profiles.REMOTE_ENV.exists()


def test_remote_serve_passes_the_pair_to_backend_without_changing_profile_files(profile_files, monkeypatch):
    write_profile(profiles.PRIMARY_ENV, 'postgresql://local.invalid/local')
    remote = write_profile(profiles.REMOTE_ENV, 'postgresql://remote.invalid/catalog')
    before = {path: path.read_bytes() for path in [profiles.PRIMARY_ENV, profiles.REMOTE_ENV]}
    launch = Mock(return_value=0)
    compatible = Mock()
    monkeypatch.setattr(profiles, 'require_compatible', compatible)
    monkeypatch.setattr(profiles.subprocess, 'call', launch)
    monkeypatch.setattr(profiles.sys, 'argv', ['helper', 'serve', '--profile', 'remote', '--port', '8001'])
    monkeypatch.setenv('DATABASE_URL', 'postgresql://stale.invalid/stale')
    with pytest.raises(SystemExit) as caught:
        profiles.main()
    assert caught.value.code == 0
    compatible.assert_called_once()
    assert compatible.call_args.args[0].database_url.get_secret_value() == remote['DATABASE_URL']
    launch.assert_called_once()
    assert all(launch.call_args.kwargs['env'][key] == value for key, value in remote.items())
    command = launch.call_args.args[0]
    assert 'uvicorn' in command and command[-1] == '8001'
    assert all(path.read_bytes() == content for path, content in before.items())
