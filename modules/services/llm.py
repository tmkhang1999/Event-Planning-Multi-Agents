"""Every chat model and embedding in the app is built here, so one set of environment variables picks the
provider: OpenAI by default, or any OpenAI-compatible server (Ollama, LM Studio, vLLM) for local runs.

  PLANZ_LLM_BASE_URL    e.g. http://localhost:11434/v1 (Ollama). Unset: OpenAI.
  PLANZ_LLM_API_KEY     key for that server; local servers ignore it, so a placeholder is used if unset.
  PLANZ_LLM_MODEL       replaces every agent's model name (a local server does not know 'gpt-4o-mini').
  PLANZ_EMBED_MODEL     embedding model; default nomic-embed-text on a local server, OpenAI's default otherwise.
  PLANZ_EMBED_BASE_URL  a different server for embeddings, or 'openai' to keep OpenAI embeddings.

Small local models break structured output more often than gpt-4o-mini; their scores test the harness,
not production quality.
"""
import logging
import os
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

DEFAULT_LOCAL_EMBED_MODEL = "nomic-embed-text"
_PLACEHOLDER_KEY = "not-needed-for-local-server"


def _base_url(name: str) -> str | None:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return None
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"{name}={raw!r} is not an http(s) URL; example: http://localhost:11434/v1")
    return raw.rstrip("/")


def _embed_base_url() -> str | None:
    raw = (os.getenv("PLANZ_EMBED_BASE_URL") or "").strip()
    if raw.lower() == "openai":
        return None
    return _base_url("PLANZ_EMBED_BASE_URL") if raw else _base_url("PLANZ_LLM_BASE_URL")


def _key(base_url: str | None) -> dict:
    if base_url is None:
        return {}  # the OpenAI client reads OPENAI_API_KEY itself and says so if it is missing
    return {"api_key": os.getenv("PLANZ_LLM_API_KEY") or _PLACEHOLDER_KEY}


def configured() -> bool:
    """True when some model can be called: an OpenAI key or a local server."""
    return bool(os.getenv("OPENAI_API_KEY") or (os.getenv("PLANZ_LLM_BASE_URL") or "").strip())


def chat_model(model_name: str, temperature: float = 0, **kwargs):
    from langchain_openai import ChatOpenAI
    base_url = _base_url("PLANZ_LLM_BASE_URL")
    model = os.getenv("PLANZ_LLM_MODEL") or model_name
    extra = {"base_url": base_url} if base_url else {}
    return ChatOpenAI(model=model, temperature=temperature, **extra, **_key(base_url), **kwargs)


def embeddings():
    """Passed to create_example_selector, which calls it with no arguments."""
    from langchain_openai import OpenAIEmbeddings
    base_url = _embed_base_url()
    if base_url is None:
        model = os.getenv("PLANZ_EMBED_MODEL")
        return OpenAIEmbeddings(**({"model": model} if model else {}))
    model = os.getenv("PLANZ_EMBED_MODEL") or DEFAULT_LOCAL_EMBED_MODEL
    # Token-length checks use OpenAI's tokenizer and would send token ids a local server cannot read.
    return OpenAIEmbeddings(model=model, base_url=base_url, check_embedding_ctx_length=False, **_key(base_url))


def describe() -> dict:
    """What the app will call, for logs and the health check. Never includes keys."""
    base_url = _base_url("PLANZ_LLM_BASE_URL")
    if base_url is None:
        return {"provider": "openai"}
    return {"provider": base_url, "chat_model": os.getenv("PLANZ_LLM_MODEL") or "(each agent's default)",
            "embed_model": os.getenv("PLANZ_EMBED_MODEL") or DEFAULT_LOCAL_EMBED_MODEL,
            "embed_base_url": _embed_base_url() or "openai"}
