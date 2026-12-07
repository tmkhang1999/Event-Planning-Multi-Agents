"""Every chat model and embedding in the app is built here, so one set of environment variables picks the
provider: OpenAI by default, or any OpenAI-compatible server (Ollama, LM Studio, vLLM) for local runs.

  PLANZ_LLM_BASE_URL    e.g. http://localhost:11434/v1 (Ollama). Unset: OpenAI.
  PLANZ_LLM_API_KEY     key for that server; local servers ignore it, so a placeholder is used if unset.
  PLANZ_LLM_MODEL       replaces every agent's model name (a local server does not know 'gpt-4o-mini').
  PLANZ_LLM_MODEL_FAST, PLANZ_LLM_MODEL_SQL, PLANZ_LLM_MODEL_MAIN
                        a model for one role only; unset roles fall back to PLANZ_LLM_MODEL. Roles:
                        fast = short routing and extraction (classify, pick a tool, pick tables),
                        sql = writing SQL, main = Vietnamese planning and writing (the default).
  PLANZ_EMBED_MODEL     embedding model; default bge-m3 on a local server, text-embedding-3-large on OpenAI.
  PLANZ_EMBED_BASE_URL  a different server for embeddings, or 'openai' to keep OpenAI embeddings.
  PLANZ_LLM_TIMEOUT     seconds before one call gives up (default 120). A thinking model under a JSON
                        schema once ran for 4 hours; OpenAI's own default is 600 s with two retries.
  PLANZ_LLM_MAX_RETRIES retries after a failed call (default 1; the client's own default is 2).
  PLANZ_LLM_REASONING_EFFORT   sent as reasoning_effort when set; 'none' turns thinking off on Ollama
                        (qwen3.5 and other thinking models answer JSON in about a second instead of never).
                        OpenAI models get what they accept (see _model_params): none for gpt-5.x,
                        minimal for gpt-5-mini/nano, nothing for gpt-4o and gpt-4.1.
  PLANZ_CHAT_ACT_EFFORT  reasoning effort of the chat's action step on gpt-6 (default low; none turns it
                        off). That one call is sent as a JSON schema, the only structured form gpt-6 takes
                        with reasoning on. On dev2 it chose the right kind of action 110 times of 119
                        instead of 99 and asked back on 2% of clear messages instead of 11%, at the same cost.
  PLANZ_LLM_STRUCTURED_METHOD  how structured answers are asked for on a local server: json_schema (default;
                        the server constrains the output), function_calling or json_mode. Many local models
                        write a tool call as plain text, which function_calling reads as no answer.

  PLANZ_LLM_FALLBACK_BASE_URL, PLANZ_LLM_FALLBACK_MODEL
                        a second server and model (e.g. Ollama with gemma4:12b) used when the first one
                        cannot answer. A dead key (401/403, 429 insufficient_quota, model not found) switches
                        every call to the fallback for PLANZ_LLM_FALLBACK_MINUTES (default 30); an outage
                        (timeout, 5xx, rate limit) uses it for that call only. A 400 is our bug and is raised.
  PLANZ_EMBED_FALLBACK_MODEL   embedding model on the fallback server (default bge-m3). Embeddings pick
                        their provider on the first call and keep it, since an index cannot mix the two.

Small local models break structured output more often than gpt-4o-mini; their scores test the harness,
not production quality.
"""
import logging
import os
import re
import time
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

# Multilingual: on the gold set a Vietnamese question picked the same few-shot examples as its English twin
# 73% of the time with bge-m3, 62% with qwen3-embedding:0.6b and 6% with nomic-embed-text.
DEFAULT_LOCAL_EMBED_MODEL = "bge-m3"
# On OpenAI the same check gave text-embedding-3-large 63%, ada-002 (langchain's default) 55%, 3-small 50%.
DEFAULT_OPENAI_EMBED_MODEL = "text-embedding-3-large"
STRUCTURED_METHODS = ("json_schema", "function_calling", "json_mode")
ROLES = ("fast", "sql", "main")
DEFAULT_LOCAL_TIMEOUT = 120.0
DEFAULT_TIMEOUT = 120.0  # OpenAI's client default is 600 s with two retries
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
        fallback: object = None  # another PlanzChat (local), or None

        def with_structured_output(self, schema=None, *, method="function_calling", include_raw=False, **kwargs):
            method = self.structured_method or method
            runnable = super().with_structured_output(schema, method=method, include_raw=include_raw, **kwargs)
            if not include_raw:  # with include_raw the caller reads parsing_error itself
                name = getattr(schema, "__name__", "the schema")

                def check(result):
                    if result is None:
                        raise ValueError(f"{self.model_name} returned no {name} with method '{method}'; the reply "
                                         f"was probably plain text. Try another PLANZ_LLM_STRUCTURED_METHOD "
                                         f"({', '.join(STRUCTURED_METHODS)}) or another model.")
                    return result
                runnable = runnable | RunnableLambda(check)
            if self.fallback is None:
                return runnable
            # The fallback asks for structure its own way (json_schema on a local server).
            backup = self.fallback.with_structured_output(schema, include_raw=include_raw, **kwargs)

            def route(value, config):
                return _with_fallback(self.model_name, lambda: runnable.invoke(value, config),
                                      lambda: backup.invoke(value, config))
            return RunnableLambda(route)

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            def primary():
                return super(PlanzChat, self)._generate(messages, stop=stop, run_manager=run_manager, **kwargs)
            # Structured calls carry this server's request format; with_structured_output handles their fallback.
            if self.fallback is None or "response_format" in kwargs or "tools" in kwargs:
                return primary()
            return _with_fallback(self.model_name, primary,
                                  lambda: self.fallback._generate(messages, stop=stop, run_manager=run_manager))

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
    return {"request_timeout": DEFAULT_LOCAL_TIMEOUT if base_url else DEFAULT_TIMEOUT}


def _max_retries() -> int:
    """One retry by default: the client's own 2 retries let one call take three times the timeout."""
    raw = (os.getenv("PLANZ_LLM_MAX_RETRIES") or "1").strip()
    if not raw.isdigit():
        raise ValueError(f"PLANZ_LLM_MAX_RETRIES={raw!r} is not a whole number")
    return int(raw)


def _model_params(model: str, temperature: float) -> tuple:
    """(temperature, reasoning_effort or None) the model accepts; checked against the API in December 2026.
    gpt-4o / gpt-4.1 reject reasoning_effort; gpt-5 / gpt-5-mini / gpt-5-nano and o-series take only
    temperature 1 and no 'none' effort; gpt-5.x (5.4 ...) take both. gpt-6 (luna) on /v1/chat/completions
    refuses function tools with any effort but 'none' (400), and every structured answer here is a function
    tool, so it always gets 'none'. Unknown models (local) get what was asked."""
    name = model.lower().split("/")[-1]
    effort = (os.getenv("PLANZ_LLM_REASONING_EFFORT") or "").strip() or None
    if re.match(r"gpt-6", name):
        if effort and effort != "none":
            logger.warning("PLANZ_LLM_REASONING_EFFORT=%s ignored for %s: chat completions refuses function tools "
                           "with reasoning on this model; sending 'none'", effort, model)
        return temperature, "none"
    if re.match(r"(gpt-4|gpt-3\.5)", name):
        return temperature, None
    if re.match(r"gpt-5(-|$)", name):
        return 1, effort if effort and effort != "none" else "minimal"
    if re.match(r"o\d", name):
        return 1, effort if effort and effort != "none" else "low"
    if re.match(r"gpt-5\.\d", name):
        return temperature, effort or "none"
    return temperature, effort


# ---------- fallback to a second (local) server ----------

class FallbackFailed(RuntimeError):
    """The main model and the fallback model both failed."""

_fallback_state = {"until": 0.0, "reason": ""}


def _now() -> float:
    return time.time()


def reset_fallback() -> None:
    _fallback_state.update(until=0.0, reason="")


def _fallback_active() -> bool:
    return _now() < _fallback_state["until"]


def _fallback_minutes() -> float:
    raw = (os.getenv("PLANZ_LLM_FALLBACK_MINUTES") or "30").strip()
    try:
        return max(float(raw), 0.0)
    except ValueError:
        raise ValueError(f"PLANZ_LLM_FALLBACK_MINUTES={raw!r} is not a number") from None


def _classify(exc: Exception) -> str | None:
    """'dead' (the key or model will not work again soon), 'outage' (try again later) or None (our bug)."""
    import openai
    if isinstance(exc, (openai.AuthenticationError, openai.PermissionDeniedError, openai.NotFoundError)):
        return "dead"
    if isinstance(exc, openai.RateLimitError):
        return "dead" if "insufficient_quota" in f"{getattr(exc, 'code', '')} {getattr(exc, 'body', '')}" else "outage"
    if isinstance(exc, (openai.APIConnectionError, openai.InternalServerError)):  # includes timeouts
        return "outage"
    return None


def _with_fallback(model: str, primary, backup):
    if _fallback_active():
        return backup()
    try:
        return primary()
    except Exception as exc:
        kind = _classify(exc)
        if kind is None:
            raise
        reason = f"{type(exc).__name__} {getattr(exc, 'code', None) or ''}".strip()  # never the message: it may echo the key
        if kind == "dead":
            minutes = _fallback_minutes()
            _fallback_state.update(until=_now() + minutes * 60, reason=f"{model}: {reason}")
            logger.error("%s cannot be used (%s); every call goes to the fallback model for %.0f minutes",
                         model, reason, minutes)
        else:
            logger.warning("%s did not answer (%s); this call uses the fallback model", model, reason)
    try:
        return backup()
    except Exception as exc2:
        raise FallbackFailed(f"{model} failed ({_fallback_state['reason'] or reason}) and the fallback model "
                             f"failed too ({type(exc2).__name__})") from exc2


def model_error(exc: Exception) -> tuple | None:
    """(HTTP status, error code, message for the user) for a failed model call, or None if it is not one.
    The message never repeats the provider's text, which can quote part of the key."""
    import openai
    if isinstance(exc, FallbackFailed):
        return 503, "model_unavailable", "The AI service is unavailable right now. Please try again in a few minutes."
    if isinstance(exc, openai.APITimeoutError):
        return 504, "model_timeout", "The AI model did not answer in time. Please try again."
    if isinstance(exc, openai.APIConnectionError):
        return 503, "model_unreachable", "The AI service cannot be reached right now. Please try again."
    if isinstance(exc, openai.RateLimitError) and _classify(exc) == "outage":
        return 429, "model_busy", "The AI service is busy. Please try again in a minute."
    if isinstance(exc, openai.APIStatusError) and _classify(exc) in ("dead", "outage"):
        return 503, "model_unavailable", "The AI service is unavailable right now. Please try again in a few minutes."
    return None


def _fallback_chat(temperature: float, **kwargs):
    base_url = _base_url("PLANZ_LLM_FALLBACK_BASE_URL")
    if base_url is None:
        return None
    model = os.getenv("PLANZ_LLM_FALLBACK_MODEL")
    if not model:
        raise ValueError("PLANZ_LLM_FALLBACK_BASE_URL is set but PLANZ_LLM_FALLBACK_MODEL is not; e.g. gemma4:12b")
    # Local thinking models need thinking off under a JSON schema; non-thinking models ignore it.
    return _chat_cls()(model=model, temperature=temperature, structured_method="json_schema", base_url=base_url,
                       request_timeout=DEFAULT_LOCAL_TIMEOUT, api_key=os.getenv("PLANZ_LLM_API_KEY") or _PLACEHOLDER_KEY,
                       extra_body={"reasoning_effort": "none"}, **kwargs)


def chat_model(model_name: str, temperature: float = 0, role: str = "main", **kwargs):
    base_url = _base_url("PLANZ_LLM_BASE_URL")
    model = _role_model(role) or model_name
    extra = {"base_url": base_url} if base_url else {}
    extra.update(_timeout(base_url))
    extra["max_retries"] = _max_retries()
    fallback = _fallback_chat(temperature, **kwargs)
    if fallback is not None:
        extra["fallback"] = fallback
    temperature, effort = _model_params(model, temperature)
    if effort:
        extra["extra_body"] = {"reasoning_effort": effort}
    return _chat_cls()(model=model, temperature=temperature, structured_method=_structured_method(base_url),
                       **extra, **_key(base_url), **kwargs)


def schema_reasoning_model(model_name: str, effort: str, role: str = "fast", **kwargs):
    """A chat model that thinks before a JSON-schema answer, or None when the model or server has no such
    mode (then the caller keeps its usual model). gpt-6 on chat completions refuses function tools with
    reasoning on but takes a JSON schema with it (checked December 2026). Call the result with
    with_structured_output(schema, method="json_schema"); it runs at temperature 1, as reasoning requires."""
    base_url = _base_url("PLANZ_LLM_BASE_URL")
    model = _role_model(role) or model_name
    if base_url is not None or effort in ("", "none", "off") or not re.match(r"gpt-6", model.lower().split("/")[-1]):
        return None
    return _chat_cls()(model=model, temperature=1, structured_method=None, max_retries=_max_retries(),
                       extra_body={"reasoning_effort": effort}, **_timeout(base_url), **kwargs)


def _primary_embeddings():
    from langchain_openai import OpenAIEmbeddings
    base_url = _embed_base_url()
    if base_url is None:
        return OpenAIEmbeddings(model=os.getenv("PLANZ_EMBED_MODEL") or DEFAULT_OPENAI_EMBED_MODEL)
    model = os.getenv("PLANZ_EMBED_MODEL") or DEFAULT_LOCAL_EMBED_MODEL
    # Token-length checks use OpenAI's tokenizer and would send token ids a local server cannot read.
    return OpenAIEmbeddings(model=model, base_url=base_url, check_embedding_ctx_length=False, **_key(base_url))


def _fallback_embeddings():
    from langchain_openai import OpenAIEmbeddings
    base_url = _base_url("PLANZ_LLM_FALLBACK_BASE_URL")
    if base_url is None:
        return None
    return OpenAIEmbeddings(model=os.getenv("PLANZ_EMBED_FALLBACK_MODEL") or DEFAULT_LOCAL_EMBED_MODEL,
                            base_url=base_url, check_embedding_ctx_length=False,
                            api_key=os.getenv("PLANZ_LLM_API_KEY") or _PLACEHOLDER_KEY)


def embeddings():
    """Passed to create_example_selector, which calls it with no arguments."""
    primary, backup = _primary_embeddings(), _fallback_embeddings()
    if backup is None:
        return primary
    from langchain_core.embeddings import Embeddings

    class FirstWorkingEmbeddings(Embeddings):
        """Uses the first provider that answers and keeps it: vectors from two models cannot share an index.
        A key that dies after start-up raises here; a restart rebuilds the index on the fallback."""

        def __init__(self):
            self.chosen = None

        def _run(self, name, arg):
            if self.chosen is not None:
                return getattr(self.chosen, name)(arg)
            try:
                out = getattr(primary, name)(arg)
                self.chosen = primary
                return out
            except Exception as exc:
                if _classify(exc) is None:
                    raise
                logger.error("Embeddings: primary failed (%s); using the fallback embedding model until restart",
                             type(exc).__name__)
                self.chosen = backup
                return getattr(backup, name)(arg)

        def embed_documents(self, texts):
            return self._run("embed_documents", texts)

        def embed_query(self, text):
            return self._run("embed_query", text)

    return FirstWorkingEmbeddings()


def describe() -> dict:
    """What the app will call, for logs and the health check. Never includes keys."""
    base_url = _base_url("PLANZ_LLM_BASE_URL")
    roles = {role: _role_model(role) or "(each agent's default)" for role in ROLES}
    fallback = {}
    if _base_url("PLANZ_LLM_FALLBACK_BASE_URL"):
        fallback = {"fallback": {"model": os.getenv("PLANZ_LLM_FALLBACK_MODEL"), "active": _fallback_active(),
                                 "reason": _fallback_state["reason"] if _fallback_active() else ""}}
    if base_url is None:
        overridden = {r: m for r, m in roles.items() if os.getenv(f"PLANZ_LLM_MODEL_{r.upper()}")}
        return {"provider": "openai", **({"roles": overridden} if overridden else {}), **fallback}
    return {"provider": base_url, "chat_model": os.getenv("PLANZ_LLM_MODEL") or "(each agent's default)", "roles": roles,
            "embed_model": os.getenv("PLANZ_EMBED_MODEL") or (
                DEFAULT_LOCAL_EMBED_MODEL if _embed_base_url() else DEFAULT_OPENAI_EMBED_MODEL),
            "embed_base_url": _embed_base_url() or "openai",
            "structured_method": _structured_method(base_url), **fallback}
