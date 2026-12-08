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
  PLANZ_EMBED_TIMEOUT   seconds before one embedding call gives up (default 30); it has the same retries.
  PLANZ_LLM_REASONING_EFFORT   sent as reasoning_effort when set; 'none' turns thinking off on Ollama
                        (qwen3.5 and other thinking models answer JSON in about a second instead of never).
                        OpenAI models get what they accept (see _model_params): none for gpt-5.x,
                        minimal for gpt-5-mini/nano, nothing for gpt-4o and gpt-4.1.
  PLANZ_CHAT_ACT_EFFORT  reasoning effort of the chat's action step on gpt-6 (default low; none turns it
                        off). That one call is sent as a JSON schema, the only structured form gpt-6 takes
                        with reasoning on. On dev2 it chose the right kind of action 110 times of 119
                        instead of 99 and asked back on 2% of clear messages instead of 11%, at the same cost.
  PLANZ_CHAT_ACT_TIMEOUT  seconds that reasoning call may take (default 30, no retry) before the
                        action step is asked again without reasoning.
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

  PLANZ_LLM_PRICES      USD per million tokens, input/output, per model: "gpt-6-luna=0.10/0.40,gemma4:12b=0/0"
                        (the numbers are an example; take the real ones from the provider's price page).
                        Every chat model built here reports its token counts to the trace span it runs in
                        (trace_store.traced), with the cost when its model has a price. A dated name such as
                        gpt-4o-mini-2024-07-18 uses the price of gpt-4o-mini. No price: tokens are still
                        counted and the cost stays empty. Cached-input discounts are not applied, so the
                        figure is an upper estimate.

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
DEFAULT_ACT_TIMEOUT = 30.0  # the chat's action step with reasoning; then it is asked without
DEFAULT_EMBED_TIMEOUT = 30.0  # an embedding answers in about a second; the client's default is 600 s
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


# ---------- token usage and cost ----------

_prices_cache = {"raw": None, "prices": {}}
_unpriced_logged = set()


def _prices() -> dict:
    """{model name in lower case: (USD per million input tokens, per million output tokens)}."""
    raw = (os.getenv("PLANZ_LLM_PRICES") or "").strip()
    if raw == _prices_cache["raw"]:
        return _prices_cache["prices"]
    prices = {}
    for entry in filter(None, (part.strip() for part in raw.split(","))):
        name, _, pair = entry.rpartition("=")  # a model name may hold ':' (gemma4:12b) but not '='
        try:
            price_in, price_out = (float(x) for x in pair.split("/"))
            if not name.strip() or price_in < 0 or price_out < 0:
                raise ValueError(entry)
            prices[name.strip().lower()] = (price_in, price_out)
        except ValueError:
            logger.error("PLANZ_LLM_PRICES entry %r ignored; write it as model=input/output in USD per million "
                         "tokens, e.g. gpt-6-luna=0.10/0.40", entry)
    _prices_cache.update(raw=raw, prices=prices)
    return prices


def estimate_cost(model: str | None, prompt_tokens: int, completion_tokens: int) -> float | None:
    """USD for one call, or None when the model has no price in PLANZ_LLM_PRICES."""
    prices, name = _prices(), (model or "").lower()
    price = prices.get(name)
    if price is None:  # the API answers with a dated name: gpt-4o-mini-2024-07-18
        prefixes = [known for known in prices if name.startswith(known)]
        price = prices[max(prefixes, key=len)] if prefixes else None
    if price is None:
        if prices and name not in _unpriced_logged:
            _unpriced_logged.add(name)
            logger.warning("No price for model %r in PLANZ_LLM_PRICES; its calls are traced without a cost", model)
        return None
    return (prompt_tokens * price[0] + completion_tokens * price[1]) / 1_000_000


def _read_usage(response) -> tuple:
    """(model, prompt tokens, completion tokens) from a chat result; tokens are None when the server sent none."""
    output = getattr(response, "llm_output", None) or {}
    usage = output.get("token_usage") or {}
    prompt, completion = usage.get("prompt_tokens"), usage.get("completion_tokens")
    if prompt is None and completion is None:
        # Some servers put the counts on the message only.
        for generations in getattr(response, "generations", None) or []:
            for generation in generations:
                meta = getattr(getattr(generation, "message", None), "usage_metadata", None) or {}
                if meta:
                    prompt = (prompt or 0) + (meta.get("input_tokens") or 0)
                    completion = (completion or 0) + (meta.get("output_tokens") or 0)
    return output.get("model_name"), prompt, completion


_usage_handler = None


def _usage_callback():
    """One handler shared by every chat model: after each call it adds the tokens to the current trace span."""
    global _usage_handler
    if _usage_handler is not None:
        return _usage_handler
    from langchain_core.callbacks import BaseCallbackHandler

    class UsageCallback(BaseCallbackHandler):
        def on_chat_model_start(self, *args, **kwargs):
            return None  # defined so the default does not turn the messages into text for nothing

        def on_llm_end(self, response, **kwargs):
            try:  # counting must never break the call it counts
                from modules.services.trace_store import current_span
                span = current_span()
                if span is None:
                    return
                model, prompt, completion = _read_usage(response)
                cost = None if prompt is None and completion is None else \
                    estimate_cost(model, prompt or 0, completion or 0)
                span.add_usage(prompt, completion, cost)
            except Exception as e:
                logger.error("Token usage not recorded: %s: %s", type(e).__name__, e)

    _usage_handler = UsageCallback()
    return _usage_handler


def _with_usage(kwargs: dict) -> dict:
    """The caller's keyword arguments plus the usage callback, keeping any callbacks the caller passed."""
    return {**kwargs, "callbacks": [*(kwargs.get("callbacks") or []), _usage_callback()]}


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
                       extra_body={"reasoning_effort": "none"}, **_with_usage(kwargs))


def _effort_args(effort: str) -> dict:
    """How reasoning_effort is handed to the chat class. langchain-openai 1.x has a field for it and drops the
    temperature of a gpt-5 model unless it sees "none" there; older releases have no field, so the value goes
    into the request body. The request sent is the same either way."""
    from langchain_openai import ChatOpenAI
    if "reasoning_effort" in getattr(ChatOpenAI, "model_fields", {}):
        return {"reasoning_effort": effort}
    return {"extra_body": {"reasoning_effort": effort}}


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
        extra.update(_effort_args(effort))
    return _chat_cls()(model=model, temperature=temperature, structured_method=_structured_method(base_url),
                       **extra, **_key(base_url), **_with_usage(kwargs))


def _embed_limits() -> dict:
    """Without these one embedding call can hang for 600 s, three times over."""
    raw = (os.getenv("PLANZ_EMBED_TIMEOUT") or "").strip()
    try:
        timeout = float(raw) if raw else DEFAULT_EMBED_TIMEOUT
    except ValueError:
        raise ValueError(f"PLANZ_EMBED_TIMEOUT={raw!r} is not a number of seconds") from None
    return {"request_timeout": timeout, "max_retries": _max_retries()}


def schema_reasoning_model(model_name: str, effort: str, role: str = "fast", **kwargs):
    """A chat model that thinks before a JSON-schema answer, or None when the model or server has no such
    mode (then the caller keeps its usual model). gpt-6 on chat completions refuses function tools with
    reasoning on but takes a JSON schema with it (checked December 2026). Call the result with
    with_structured_output(schema, method="json_schema"); it runs at temperature 1, as reasoning requires."""
    base_url = _base_url("PLANZ_LLM_BASE_URL")
    model = _role_model(role) or model_name
    if base_url is not None or effort in ("", "none", "off") or not re.match(r"gpt-6", model.lower().split("/")[-1]):
        return None
    # Its own short limit and no retry: the caller falls back to the call without reasoning, so one slow
    # reasoning call costs seconds, not the 120 s default plus a retry (seen once: a 136 s chat turn).
    raw = (os.getenv("PLANZ_CHAT_ACT_TIMEOUT") or "").strip()
    try:
        limit = float(raw) if raw else DEFAULT_ACT_TIMEOUT
    except ValueError:
        raise ValueError(f"PLANZ_CHAT_ACT_TIMEOUT={raw!r} is not a number of seconds") from None
    return _chat_cls()(model=model, temperature=1, structured_method=None, max_retries=0, timeout=limit,
                       extra_body={"reasoning_effort": effort}, **_with_usage(kwargs))


def _primary_embeddings():
    from langchain_openai import OpenAIEmbeddings
    base_url = _embed_base_url()
    if base_url is None:
        return OpenAIEmbeddings(model=os.getenv("PLANZ_EMBED_MODEL") or DEFAULT_OPENAI_EMBED_MODEL, **_embed_limits())
    model = os.getenv("PLANZ_EMBED_MODEL") or DEFAULT_LOCAL_EMBED_MODEL
    # Token-length checks use OpenAI's tokenizer and would send token ids a local server cannot read.
    return OpenAIEmbeddings(model=model, base_url=base_url, check_embedding_ctx_length=False, **_key(base_url),
                            **_embed_limits())


def _fallback_embeddings():
    from langchain_openai import OpenAIEmbeddings
    base_url = _base_url("PLANZ_LLM_FALLBACK_BASE_URL")
    if base_url is None:
        return None
    return OpenAIEmbeddings(model=os.getenv("PLANZ_EMBED_FALLBACK_MODEL") or DEFAULT_LOCAL_EMBED_MODEL,
                            base_url=base_url, check_embedding_ctx_length=False,
                            api_key=os.getenv("PLANZ_LLM_API_KEY") or _PLACEHOLDER_KEY, **_embed_limits())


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
