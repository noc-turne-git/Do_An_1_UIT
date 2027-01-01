"""Generate place and query vectors using the same configured provider."""
import asyncio
import logging
from math import isfinite
from urllib.parse import urlsplit

from openai import APIConnectionError, APIStatusError, APITimeoutError, AsyncOpenAI, OpenAIError

from shared.errors import ApplicationError

logger = logging.getLogger(__name__)
WARMUP_TIMEOUT_SECONDS = 60  # A cold CPU load has taken up to 26 seconds.
_warmup = None


def embedding_client(settings):
    key = settings.place_embedding_api_key
    if not key or not key.get_secret_value().strip() or not settings.place_embedding_base_url:
        raise ApplicationError("place_embedding_not_configured",
                               "Set PLACE_EMBEDDING_API_KEY and PLACE_EMBEDDING_BASE_URL")
    # The SDK retries transient failures, including 429s, with backoff and honors Retry-After.
    return AsyncOpenAI(api_key=key.get_secret_value().strip(),
                       base_url=settings.place_embedding_base_url,
                       timeout=settings.execution_timeout(settings.llm_timeout_seconds), max_retries=2)


async def embed_texts(client, settings, texts):
    try:
        response = await client.embeddings.create(
            model=settings.place_embedding_model, dimensions=settings.place_embedding_dimensions,
            input=texts, encoding_format="float",
        )
    except APIStatusError as exc:
        status = exc.status_code
        body = exc.body
        error = body.get("error", body) if isinstance(body, dict) else {}
        message = error.get("message", "") if isinstance(error, dict) else ""
        degraded = (status == 400 and isinstance(message, str)
                    and "degraded function cannot be invoked" in message.casefold())
        hints = {400: "Check model support for 1024 dimensions and the input size.",
                 401: "Check the embedding API key.", 403: "Check API key permissions.",
                 404: "Check the embedding endpoint and model name.",
                 429: "Check provider rate limits and quota."}
        detail = ("The embedding function is temporarily degraded." if degraded else
                  hints.get(status, "Check the embedding provider."))
        raise ApplicationError("place_embedding_unavailable", f"Embedding provider returned HTTP {status}. {detail}",
                               retryable=degraded or status in {408, 409, 429} or status >= 500) from None
    except OpenAIError as exc:
        if isinstance(exc, APITimeoutError):
            detail = "Embedding provider timed out."
        elif isinstance(exc, APIConnectionError):
            detail = "Could not connect to the embedding endpoint. Check the URL and service status."
        else:
            detail = "Embedding provider returned an unusable response."
        raise ApplicationError("place_embedding_unavailable", detail,
                               retryable=isinstance(exc, APIConnectionError)) from None
    data = sorted(response.data, key=lambda item: item.index)
    if [item.index for item in data] != list(range(len(texts))) or any(
        len(item.embedding) != settings.place_embedding_dimensions
        or not all(isfinite(value) for value in item.embedding)
        or not any(item.embedding)
        for item in data
    ):
        raise ApplicationError("place_embedding_invalid", "Provider returned invalid place embeddings")
    return [item.embedding for item in data]


def warm_local_embedding(settings):
    """Load the local model in the background while the turn is being understood.

    Ollama unloads an idle model, and a search waits less time than a reload takes.
    Remote providers have nothing to load, so they are never called here.
    """
    global _warmup
    host = urlsplit(settings.place_embedding_base_url or '').hostname
    if settings.llm_provider == 'mock' or host not in {'127.0.0.1', 'localhost', '::1'}:
        return None
    if _warmup is None or _warmup.done():
        _warmup = asyncio.create_task(_load_model(settings))
    return _warmup


async def _load_model(settings):
    try:
        async with embedding_client(settings) as client:
            await embed_texts(client.with_options(timeout=WARMUP_TIMEOUT_SECONDS, max_retries=0), settings, ['warmup'])
    except Exception as exc:  # The search reports its own failure. Warming up must never affect a turn.
        logger.warning('Embedding warmup failed: %s', getattr(exc, 'code', type(exc).__name__))
