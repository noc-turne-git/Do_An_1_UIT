"""The trial must never redirect a write to a real or unrelated catalog."""
import pytest

from scripts.agent_b_qwen_local import DB_NAME, DB_USER, guard_target, preparation_lock


@pytest.mark.parametrize("url", [
    "postgresql://user:password@remote.example:5432/postgres",
    f"postgresql://{DB_USER}:password@127.0.0.1:5432/{DB_NAME}",
    f"postgresql://{DB_USER}:password@127.0.0.1:55437/postgres",
    f"postgresql://postgres:password@127.0.0.1:55437/{DB_NAME}",
    f"postgresql://{DB_USER}:password@localhost:55437/{DB_NAME}",
    "sqlite:///catalog.db",
])
def test_trial_refuses_every_other_database(url):
    with pytest.raises(RuntimeError, match="Refusing to write"):
        guard_target(url)


def test_trial_accepts_only_dedicated_endpoint():
    guard_target(f"postgresql+psycopg://{DB_USER}:password@127.0.0.1:55437/{DB_NAME}")


def test_preparation_has_one_checkpoint_owner(monkeypatch, tmp_path):
    import scripts.agent_b_qwen_local as local

    monkeypatch.setattr(local, "OUTPUT", tmp_path)
    with preparation_lock():
        with pytest.raises(RuntimeError, match="already running"):
            with preparation_lock():
                pytest.fail("Second worker acquired the preparation lock")
    # Releasing a worker must permit a later resumable run.
    with preparation_lock():
        pass


@pytest.fixture
def profile_files(monkeypatch, tmp_path):
    import scripts.agent_b_qwen_local as local
    from dotenv import set_key

    for name, filename in [("PRIMARY_ENV", "primary.env"), ("REMOTE_ENV", "remote.local"),
                           ("TRIAL_ENV", "qwen.local"), ("DOCKER_ENV", "docker.local")]:
        monkeypatch.setattr(local, name, tmp_path / filename)
    remote = {"DATABASE_URL": "postgresql+psycopg://old:password@remote.example:5432/postgres",
              "PLACE_EMBEDDING_MODEL": "nvidia/nemotron-3.5-embed-1b:free",
              "PLACE_EMBEDDING_BASE_URL": "https://remote.example/v1",
              "PLACE_EMBEDDING_API_KEY": "remote-secret's-$(literal)", "PLACE_EMBEDDING_DIMENSIONS": "1024"}
    qwen = {**remote, "DATABASE_URL": f"postgresql+psycopg://{DB_USER}:local@127.0.0.1:55437/{DB_NAME}",
            "PLACE_EMBEDDING_MODEL": local.MODEL, "PLACE_EMBEDDING_BASE_URL": "http://127.0.0.1:11434/v1",
            "PLACE_EMBEDDING_API_KEY": "ollama"}
    local.PRIMARY_ENV.touch()
    local.TRIAL_ENV.touch()
    local.DOCKER_ENV.touch()
    for key, value in {**remote, "LLM_PROVIDER": "mock", "LLM_MODEL": "existing-chat-model",
                       "PLACE_RECOMMENDATION_ENABLED": "false"}.items():
        set_key(local.PRIMARY_ENV, key, value)
    for key, value in qwen.items():
        set_key(local.TRIAL_ENV, key, value)
    return local, remote, qwen


def test_fallback_port_is_runtime_only_and_stays_local(profile_files, monkeypatch):
    local, _, qwen = profile_files
    saved = local.TRIAL_ENV.read_bytes()
    monkeypatch.setattr(local, "DB_PORT", 15437)
    url = local.trial_settings().database_url.get_secret_value()
    assert url == qwen["DATABASE_URL"].replace(":55437/", ":15437/")
    assert local.TRIAL_ENV.read_bytes() == saved
    local.guard_target(url)
    for other in (qwen["DATABASE_URL"], url.replace("127.0.0.1", "remote.example")):
        with pytest.raises(RuntimeError, match="Refusing to write"):
            local.guard_target(other)


def test_promotion_preserves_remote_secrets_chat_settings_and_is_idempotent(profile_files):
    from dotenv import dotenv_values

    local, remote, qwen = profile_files
    local.configure_primary()
    assert dict(dotenv_values(local.REMOTE_ENV)) == remote
    primary = dotenv_values(local.PRIMARY_ENV)
    assert all(primary[key] == value for key, value in qwen.items())
    assert primary["LLM_MODEL"] == "existing-chat-model"
    backup_bytes = local.REMOTE_ENV.read_bytes()
    primary_bytes = local.PRIMARY_ENV.read_bytes()
    local.configure_primary()
    assert local.REMOTE_ENV.read_bytes() == backup_bytes
    assert local.PRIMARY_ENV.read_bytes() == primary_bytes


def test_remote_selects_its_own_database_even_with_qwen_in_parent_environment(profile_files, monkeypatch):
    local, remote, qwen = profile_files
    local.configure_primary()
    for key, value in qwen.items():
        monkeypatch.setenv(key, value)
    settings = local.remote_settings()
    assert settings.database_url.get_secret_value() == remote["DATABASE_URL"]
    assert settings.place_embedding_model == remote["PLACE_EMBEDDING_MODEL"]
    assert settings.place_embedding_api_key.get_secret_value() == remote["PLACE_EMBEDDING_API_KEY"]


def test_missing_remote_backup_is_never_replaced_with_qwen_catalog(profile_files):
    local, _, _ = profile_files
    local.configure_primary()
    local.REMOTE_ENV.unlink()
    before = local.PRIMARY_ENV.read_bytes()
    local.configure_primary()
    assert not local.REMOTE_ENV.exists()
    assert local.PRIMARY_ENV.read_bytes() == before


def test_incomplete_remote_profile_fails_instead_of_using_qwen_defaults(profile_files):
    local, _, _ = profile_files
    local.REMOTE_ENV.write_text("DATABASE_URL=postgresql://old:password@remote.example/postgres\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="complete remote"):
        local.remote_settings()


@pytest.mark.parametrize("rows, copies", [(5, 0), (0, 1)])
def test_startup_copies_supabase_only_into_an_empty_catalog(monkeypatch, tmp_path, rows, copies):
    import asyncio
    from unittest.mock import AsyncMock, MagicMock
    import scripts.agent_b_qwen_local as local
    import scripts.sync_catalog as sync

    engine, read, copy = MagicMock(), MagicMock(return_value={}), MagicMock()
    engine.connect().__enter__().execute().scalar_one.return_value = rows
    monkeypatch.setattr(local, "STATE", tmp_path / "state.json")
    monkeypatch.setattr(local, "target_engine", lambda: engine)
    monkeypatch.setattr(local, "migrate_empty", lambda _: None)
    monkeypatch.setattr(local, "invalidate_embeddings_needing_regeneration", lambda _: 0)
    monkeypatch.setattr(local, "generate", AsyncMock())
    monkeypatch.setattr(local, "verify", lambda _: {})
    monkeypatch.setattr(sync, "read_source", read)
    monkeypatch.setattr(sync, "copy_rows", copy)
    monkeypatch.setattr(sync, "summary", lambda _: {"source_rows": 7})
    asyncio.run(local.prepare(10))
    assert read.call_count == copy.call_count == copies
