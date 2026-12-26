"""Input token estimates for a model, with a local bound when its tokenizer is unavailable."""
import threading
from math import ceil

from ai.logging import log_execution

# Input tokens the provider bills beyond the request text (gateway instructions, framing).
# Recorded usage of 60 calls showed 2349-2452; the reserve keeps the estimate above them.
PROVIDER_RESERVE_TOKENS = 2560
_encoders = {}
_lock = threading.Lock()


def encoding_name(model):
    if not model:
        return None
    try:
        from tiktoken.model import encoding_name_for_model
        # Gateways route by prefix, e.g. "cx/gpt-5.6-sol".
        return encoding_name_for_model(model.rsplit('/', 1)[-1])
    except (ImportError, KeyError):
        return None


def load_encoder(name):
    """Load one vocabulary. The first use on a machine downloads and caches it."""
    try:
        import tiktoken
        _encoders[name] = tiktoken.get_encoding(name)
    except Exception as exc:
        log_execution(step='llm.tokenizer', event_type='llm.tokenizer', phase='failed',
                      result={'encoding': name, 'estimator': 'fallback'}, error=type(exc).__name__)


def prepare_encoder(model):
    """Start loading in the background so a slow download never blocks a chat turn."""
    name = encoding_name(model)
    if name is None:
        return
    with _lock:
        if name in _encoders:
            return
        _encoders[name] = None
    threading.Thread(target=load_encoder, args=(name,), daemon=True).start()


def estimator_name(model):
    name = encoding_name(model)
    return name if _encoders.get(name) is not None else 'fallback'


def count_tokens(text, model=None):
    encoder = _encoders.get(encoding_name(model))
    if encoder is not None:
        return len(encoder.encode_ordinary(text))
    # Known vocabularies average well above two ASCII characters per token.
    # Every other UTF-8 byte counts as one token.
    ascii_chars = sum(char.isascii() for char in text)
    return ceil(ascii_chars / 2) + len(text.encode('utf-8')) - ascii_chars
