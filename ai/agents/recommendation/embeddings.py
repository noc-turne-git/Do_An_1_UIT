"""Generate place and query vectors using the same configured provider."""
from math import isfinite

from openai import AsyncOpenAI, OpenAIError

from shared.errors import ApplicationError


def embedding_client(settings):
    key = settings.openai_api_key or settings.llm_api_key
    if not key or not key.get_secret_value().strip():
        raise ApplicationError("place_embedding_not_configured", "Set OPENAI_API_KEY or LLM_API_KEY")
    return AsyncOpenAI(api_key=key.get_secret_value(), base_url=settings.openai_base_url,
                       timeout=settings.llm_timeout_seconds)


async def embed_texts(client, settings, texts):
    try:
        response = await client.embeddings.create(
            model=settings.place_embedding_model, dimensions=settings.place_embedding_dimensions,
            input=texts, encoding_format="float",
        )
    except OpenAIError:
        raise ApplicationError("place_embedding_unavailable", "Place embedding request failed",
                               retryable=True) from None
    data = sorted(response.data, key=lambda item: item.index)
    if [item.index for item in data] != list(range(len(texts))) or any(
        len(item.embedding) != settings.place_embedding_dimensions
        or not all(isfinite(value) for value in item.embedding)
        or not any(item.embedding)
        for item in data
    ):
        raise ApplicationError("place_embedding_invalid", "Provider returned invalid place embeddings")
    return [item.embedding for item in data]
