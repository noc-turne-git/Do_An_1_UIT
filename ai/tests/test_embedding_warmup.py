"""Warming the local embedding model in the background. Offline."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from ai.agents.recommendation import embeddings as module
from shared.errors import ApplicationError


def settings(url='http://127.0.0.1:11434/v1', provider='openai'):
    return SimpleNamespace(llm_provider=provider, place_embedding_base_url=url)


@pytest.fixture(autouse=True)
def client(monkeypatch):
    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        def with_options(self, **_):
            return self

    monkeypatch.setattr(module, '_warmup', None)
    monkeypatch.setattr(module, 'embedding_client', lambda _: Client())


def test_returns_at_once_and_shares_one_load(monkeypatch):
    async def scenario():
        release = asyncio.Event()

        async def load(*_):
            await release.wait()

        embed = AsyncMock(side_effect=load)
        monkeypatch.setattr(module, 'embed_texts', embed)
        first = module.warm_local_embedding(settings())
        await asyncio.sleep(0)
        assert not first.done() and module.warm_local_embedding(settings()) is first
        release.set()
        await first
        assert embed.await_count == 1
        await module.warm_local_embedding(settings())  # The next message restarts the idle timer.
        assert embed.await_count == 2

    asyncio.run(scenario())


@pytest.mark.parametrize('config', [settings('https://api.example.com/v1'), settings(None), settings(provider='mock')])
def test_skips_remote_and_mock_settings(config):
    assert module.warm_local_embedding(config) is None


def test_failure_stays_in_the_background(monkeypatch):
    monkeypatch.setattr(module, 'embed_texts', AsyncMock(side_effect=ApplicationError('place_embedding_unavailable', 'x')))

    async def scenario():
        await module.warm_local_embedding(settings())

    asyncio.run(scenario())
