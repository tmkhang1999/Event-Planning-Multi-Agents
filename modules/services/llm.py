"""Every chat model and embedding in the app is built here, so one set of environment variables picks the
provider: OpenAI by default, or any OpenAI-compatible server (Ollama, LM Studio, vLLM) for local runs.

  PLANZ_LLM_BASE_URL    e.g. http://localhost:11434/v1 (Ollama). Unset: OpenAI.
  PLANZ_LLM_API_KEY     key for that server; local servers ignore it, so a placeholder is used if unset.
  PLANZ_LLM_MODEL       replaces every agent's model name (a local server does not know 'gpt-4o-mini').
  PLANZ_LLM_MODEL_FAST, PLANZ_LLM_MODEL_SQL, PLANZ_LLM_MODEL_MAIN
                        a model for one role only; unset roles fall back to PLANZ_LLM_MODEL. Roles:
                        fast = short routing and extraction (classify, pick a tool, pick tables),
                        sql = writing SQL, main = Vietnamese planning and writing (the default).
  PLANZ_EMBED_MODEL     embedding model; default bge-m3 on a local server, OpenAI's default otherwise.
  PLANZ_EMBED_BASE_URL  a different server for embeddings, or 'openai' to keep OpenAI embeddings.
  PLANZ_LLM_TIMEOUT     seconds before one call gives up (default 120 on a local server, the client's
                        default on OpenAI). A thinking model under a JSON schema once ran for 4 hours.
  PLANZ_LLM_REASONING_EFFORT   sent as reasoning_effort when set; 'none' turns thinking off on Ollama
                        (qwen3.5 and other thinking models answer JSON in about a second instead of never).
  PLANZ_LLM_STRUCTURED_METHOD  how structured answers are asked for on a local server: json_schema (default;
                        the server constrains the output), function_calling or json_mode. Many local models
                        write a tool call as plain text, which function_calling reads as no answer.

Small local models break structured output more often than gpt-4o-mini; their scores test the harness,
not production quality.
"""
import logging
import os
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

# Multilingual: on the gold set a Vietnamese question picked the same few-shot examples as its English twin
# 73% of the time with bge-m3, 62% with qwen3-embedding:0.6b and 6% with nomic-embed-text.
DEFAULT_LOCAL_EMBED_MODEL = "bge-m3"
STRUCTURED_METHODS = ("json_schema", "function_calling", "json_mode")
ROLES = ("fast", "sql", "main")
DEFAULT_LOCAL_TIMEOUT = 120.0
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


def _structured_method(base_url: str | None) -> str | None:
    """None keeps what the calling code asks for (OpenAI); a local server gets one method for every call."""
    raw = (os.getenv("PLANZ_LLM_STRUCTURED_METHOD") or "").strip()
    if raw and raw not in STRUCTURED_METHODS:
        raise ValueError(f"PLANZ_LLM_STRUCTURED_METHOD={raw!r}; use one of {', '.join(STRUCTURED_METHODS)}")
    if base_url is None:
        return raw or None
    return raw or "json_schema"


_chat_class = None


def _chat_cls():
    """ChatOpenAI that can force one structured-output method and fails clearly when nothing comes back."""
    global _chat_class
    if _chat_class is not None:
        return _chat_class
    from langchain_core.runnables import RunnableLambda
    from langchain_openai import ChatOpenAI

    class PlanzChat(ChatOpenAI):
        structured_method: str | None = None

        def with_structured_output(self, schema=None, *, method="function_calling", include_raw=False, **kwargs):
            method = self.structured_method or method
            runnable = super().with_structured_output(schema, method=method, include_raw=include_raw, **kwargs)
            if include_raw:
                return runnable  # the caller reads parsing_error itself
            name = getattr(schema, "__name__", "the schema")

            def check(result):
                if result is None:
                    raise ValueError(f"{self.model_name} returned no {name} with method '{method}'; the reply was "
                                     f"probably plain text. Try another PLANZ_LLM_STRUCTURED_METHOD "
                                     f"({', '.join(STRUCTURED_METHODS)}) or another model.")
                return result
            return runnable | RunnableLambda(check)

    _chat_class = PlanzChat
    return PlanzChat


def _role_model(role: str) -> str | None:
    if role not in ROLES:
        raise ValueError(f"unknown model role {role!r}; use one of {', '.join(ROLES)}")
    return os.getenv(f"PLANZ_LLM_MODEL_{role.upper()}") or os.getenv("PLANZ_LLM_MODEL")


def _timeout(base_url: str | None) -> dict:
    raw = (os.getenv("PLANZ_LLM_TIMEOUT") or "").strip()
    if raw:
        try:
            value = float(raw)
        except ValueError:
            raise ValueError(f"PLANZ_LLM_TIMEOUT={raw!r} is not a number of seconds") from None
        return {"request_timeout": value}
    return {"request_timeout": DEFAULT_LOCAL_TIMEOUT} if base_url else {}


def chat_model(model_name: str, temperature: float = 0, role: str = "main", **kwargs):
    base_url = _base_url("PLANZ_LLM_BASE_URL")
    model = _role_model(role) or model_name
    extra = {"base_url": base_url} if base_url else {}
    extra.update(_timeout(base_url))
    effort = (os.getenv("PLANZ_LLM_REASONING_EFFORT") or "").strip()
    if effort:
        extra["extra_body"] = {"reasoning_effort": effort}
    return _chat_cls()(model=model, temperature=temperature, structured_method=_structured_method(base_url),
                       **extra, **_key(base_url), **kwargs)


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
    roles = {role: _role_model(role) or "(each agent's default)" for role in ROLES}
    if base_url is None:
        overridden = {r: m for r, m in roles.items() if os.getenv(f"PLANZ_LLM_MODEL_{r.upper()}")}
        return {"provider": "openai", **({"roles": overridden} if overridden else {})}
    return {"provider": base_url, "chat_model": os.getenv("PLANZ_LLM_MODEL") or "(each agent's default)", "roles": roles,
            "embed_model": os.getenv("PLANZ_EMBED_MODEL") or DEFAULT_LOCAL_EMBED_MODEL,
            "embed_base_url": _embed_base_url() or "openai",
            "structured_method": _structured_method(base_url)}
