"""One place builds every chat model and embedding, so the app can run on OpenAI or on any
OpenAI-compatible server (Ollama, LM Studio, vLLM) by setting environment variables.

Written before the code (test-first).
"""
from pathlib import Path

import pytest

from modules.services import llm

ROOT = Path(__file__).resolve().parents[1]
ENV = ("PLANZ_LLM_BASE_URL", "PLANZ_LLM_API_KEY", "PLANZ_LLM_MODEL", "PLANZ_EMBED_MODEL", "PLANZ_EMBED_BASE_URL",
       "PLANZ_LLM_STRUCTURED_METHOD", "OPENAI_API_KEY",
       "PLANZ_LLM_MODEL_FAST", "PLANZ_LLM_MODEL_SQL", "PLANZ_LLM_MODEL_MAIN", "PLANZ_LLM_TIMEOUT",
       "PLANZ_LLM_REASONING_EFFORT", "PLANZ_LLM_FALLBACK_BASE_URL", "PLANZ_LLM_FALLBACK_MODEL",
       "PLANZ_LLM_FALLBACK_MINUTES", "PLANZ_EMBED_FALLBACK_MODEL")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ENV:
        monkeypatch.delenv(name, raising=False)


def test_default_is_openai(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-used")
    m = llm.chat_model("gpt-4o-mini", temperature=0.3)
    assert m.model_name == "gpt-4o-mini" and m.temperature == 0.3 and not m.openai_api_base
    e = llm.embeddings()
    assert not e.openai_api_base and e.check_embedding_ctx_length is True
    assert llm.describe()["provider"] == "openai"


def test_local_server(monkeypatch):
    monkeypatch.setenv("PLANZ_LLM_BASE_URL", "http://localhost:11434/v1/")
    monkeypatch.setenv("PLANZ_LLM_MODEL", "qwen2.5-coder:7b")
    m = llm.chat_model("gpt-4o-mini", temperature=0.5)
    assert m.model_name == "qwen2.5-coder:7b" and m.openai_api_base == "http://localhost:11434/v1"
    assert m.openai_api_key.get_secret_value()  # local servers ignore it, the client still needs one
    e = llm.embeddings()
    assert e.model == llm.DEFAULT_LOCAL_EMBED_MODEL and e.openai_api_base == "http://localhost:11434/v1"
    assert e.check_embedding_ctx_length is False  # OpenAI's tokenizer means nothing to a local model
    d = llm.describe()
    assert d == {"provider": "http://localhost:11434/v1", "chat_model": "qwen2.5-coder:7b",
                 "embed_model": llm.DEFAULT_LOCAL_EMBED_MODEL, "embed_base_url": "http://localhost:11434/v1",
                 "structured_method": "json_schema",
                 "roles": {"fast": "qwen2.5-coder:7b", "sql": "qwen2.5-coder:7b", "main": "qwen2.5-coder:7b"}}


def test_local_chat_with_openai_embeddings(monkeypatch):
    monkeypatch.setenv("PLANZ_LLM_BASE_URL", "http://localhost:11434/v1")
    monkeypatch.setenv("PLANZ_EMBED_BASE_URL", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-used")
    e = llm.embeddings()
    assert not e.openai_api_base and e.check_embedding_ctx_length is True
    assert e.model == llm.DEFAULT_OPENAI_EMBED_MODEL and llm.describe()["embed_model"] == e.model


def test_openai_embeddings_default_to_3_large(monkeypatch):
    """langchain's default is ada-002: a Vietnamese question picked the same few-shot examples as its English
    twin 55% of the time with it, against 63% with text-embedding-3-large."""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-used")
    assert llm.embeddings().model == llm.DEFAULT_OPENAI_EMBED_MODEL == "text-embedding-3-large"
    monkeypatch.setenv("PLANZ_EMBED_MODEL", "text-embedding-3-small")
    assert llm.embeddings().model == "text-embedding-3-small"


def test_model_name_kept_when_no_override(monkeypatch):
    monkeypatch.setenv("PLANZ_LLM_BASE_URL", "http://127.0.0.1:1234/v1")
    assert llm.chat_model("llama3.1:8b").model_name == "llama3.1:8b"


@pytest.mark.parametrize("url", ["localhost:11434", "ftp://x/v1", "http://"])
def test_bad_base_url_says_why(monkeypatch, url):
    monkeypatch.setenv("PLANZ_LLM_BASE_URL", url)
    with pytest.raises(ValueError, match="PLANZ_LLM_BASE_URL"):
        llm.chat_model("x")


def test_configured():
    assert llm.configured() is False


@pytest.mark.parametrize("name,value", [("OPENAI_API_KEY", "sk-x"), ("PLANZ_LLM_BASE_URL", "http://localhost:11434/v1")])
def test_configured_by_key_or_server(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    assert llm.configured() is True


def test_command_bar_uses_a_local_server_without_an_openai_key(monkeypatch):
    from modules.services.command_bar import default_llm
    assert default_llm() is None
    monkeypatch.setenv("PLANZ_LLM_BASE_URL", "http://localhost:11434/v1")
    monkeypatch.setenv("PLANZ_LLM_MODEL", "qwen3:8b")
    assert default_llm().model_name == "qwen3:8b"


def test_no_module_builds_openai_clients_directly():
    """Otherwise a local run silently calls OpenAI for that one agent."""
    offenders = []
    for path in (ROOT / "modules").rglob("*.py"):
        if path.name == "llm.py":
            continue
        text = path.read_text(encoding="utf-8")
        if "ChatOpenAI(" in text or "OpenAIEmbeddings" in text:
            offenders.append(str(path.relative_to(ROOT)))
    assert offenders == []


# ---------- structured output on local servers ----------

from pydantic import BaseModel


class Verdict(BaseModel):
    kind: str
    sure: bool


@pytest.fixture
def server(monkeypatch):
    from fake_openai_server import FakeOpenAIServer
    srv = FakeOpenAIServer(lambda body: {"content": '{"kind": "budget_request", "sure": true}'})
    monkeypatch.setenv("PLANZ_LLM_BASE_URL", srv.url)
    monkeypatch.setenv("PLANZ_LLM_MODEL", "qwen2.5-coder:7b")
    yield srv
    srv.close()


def test_local_servers_use_json_schema_even_when_code_asks_for_function_calling(server):
    """Many local models write the tool call as text instead of a real tool call, so it parses to None."""
    result = llm.chat_model("gpt-4o-mini").with_structured_output(Verdict, method="function_calling").invoke("x")
    assert result == Verdict(kind="budget_request", sure=True)
    body = server.requests[-1][1]
    assert body["response_format"]["type"] == "json_schema" and "tools" not in body


def test_structured_method_can_be_chosen(server, monkeypatch):
    monkeypatch.setenv("PLANZ_LLM_STRUCTURED_METHOD", "function_calling")
    server.reply = lambda body: {"tool_calls": [{"id": "c1", "type": "function", "function": {
        "name": "Verdict", "arguments": '{"kind": "task_request", "sure": false}'}}]}
    result = llm.chat_model("m").with_structured_output(Verdict).invoke("x")
    assert result.kind == "task_request" and "tools" in server.requests[-1][1]


def test_bad_structured_method_says_why(monkeypatch):
    monkeypatch.setenv("PLANZ_LLM_BASE_URL", "http://localhost:11434/v1")
    monkeypatch.setenv("PLANZ_LLM_STRUCTURED_METHOD", "xml")
    with pytest.raises(ValueError, match="PLANZ_LLM_STRUCTURED_METHOD"):
        llm.chat_model("m")


def test_no_structured_answer_is_a_clear_error(server, monkeypatch):
    # The failure seen with qwen2.5-coder:7b: the tool call came back as plain text.
    monkeypatch.setenv("PLANZ_LLM_STRUCTURED_METHOD", "function_calling")
    server.reply = lambda body: {"content": '{"name": "Verdict", "arguments": {"kind": "x", "sure": true}}'}
    with pytest.raises(ValueError, match=r"qwen2.5-coder:7b returned no Verdict.*PLANZ_LLM_STRUCTURED_METHOD"):
        llm.chat_model("m").with_structured_output(Verdict).invoke("x")


def test_include_raw_is_left_alone(server):
    out = llm.chat_model("m").with_structured_output(Verdict, include_raw=True).invoke("x")
    assert set(out) == {"raw", "parsed", "parsing_error"} and out["parsed"].kind == "budget_request"


# ---------- model roles ----------

def test_roles_pick_their_own_model(monkeypatch):
    monkeypatch.setenv("PLANZ_LLM_BASE_URL", "http://localhost:11434/v1")
    monkeypatch.setenv("PLANZ_LLM_MODEL", "main-model")
    monkeypatch.setenv("PLANZ_LLM_MODEL_FAST", "fast-model")
    assert llm.chat_model("gpt-4o-mini", role="fast").model_name == "fast-model"
    assert llm.chat_model("gpt-4o-mini", role="sql").model_name == "main-model"  # no sql override: falls back
    assert llm.chat_model("gpt-4o-mini").model_name == "main-model"
    assert llm.describe()["roles"] == {"fast": "fast-model", "sql": "main-model", "main": "main-model"}


def test_role_override_works_without_a_global_model(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-used")
    monkeypatch.setenv("PLANZ_LLM_MODEL_SQL", "gpt-4.1-mini")
    assert llm.chat_model("gpt-4o-mini", role="sql").model_name == "gpt-4.1-mini"
    assert llm.chat_model("gpt-4o-mini", role="main").model_name == "gpt-4o-mini"


def test_unknown_role_says_why():
    with pytest.raises(ValueError, match="role"):
        llm.chat_model("m", role="planner")


# ---------- local servers: never wait forever, thinking can be turned off ----------

def test_local_calls_have_a_timeout(monkeypatch):
    """A thinking model under a JSON schema once generated for 4 hours; one stuck call must not hang a request."""
    monkeypatch.setenv("PLANZ_LLM_BASE_URL", "http://localhost:11434/v1")
    assert llm.chat_model("m").request_timeout == llm.DEFAULT_LOCAL_TIMEOUT
    monkeypatch.setenv("PLANZ_LLM_TIMEOUT", "30")
    assert llm.chat_model("m").request_timeout == 30.0


def test_bad_timeout_says_why(monkeypatch):
    monkeypatch.setenv("PLANZ_LLM_BASE_URL", "http://localhost:11434/v1")
    monkeypatch.setenv("PLANZ_LLM_TIMEOUT", "soon")
    with pytest.raises(ValueError, match="PLANZ_LLM_TIMEOUT"):
        llm.chat_model("m")


def test_reasoning_effort_is_sent(server, monkeypatch):
    monkeypatch.setenv("PLANZ_LLM_REASONING_EFFORT", "none")
    llm.chat_model("m").with_structured_output(Verdict).invoke("x")
    assert server.requests[-1][1]["reasoning_effort"] == "none"


def test_no_reasoning_effort_by_default(server):
    llm.chat_model("m").with_structured_output(Verdict).invoke("x")
    assert "reasoning_effort" not in server.requests[-1][1]


# ---------- OpenAI model families differ in what they accept ----------

@pytest.mark.parametrize("model,temperature,effort", [
    ("gpt-4o-mini", 0.3, None),          # no reasoning_effort at all: the API rejects it
    ("gpt-4.1-mini", 0.3, None),
    ("gpt-5-mini", 1, "minimal"),         # only temperature 1; 'none' is refused, 'minimal' is the fastest
    ("gpt-5-nano", 1, "minimal"),
    ("o4-mini", 1, "low"),
    ("gpt-5.4-mini", 0.3, "none"),        # takes both
    ("gpt-5.4-nano", 0.3, "none"),
    ("gpt-6-luna", 0.3, "none"),          # function tools need 'none' on chat completions
])
def test_parameters_follow_the_model(server, monkeypatch, model, temperature, effort):
    monkeypatch.setenv("PLANZ_LLM_MODEL", model)
    llm.chat_model("gpt-4o-mini", temperature=0.3).with_structured_output(Verdict).invoke("x")
    body = server.requests[-1][1]
    assert body["temperature"] == temperature
    assert body.get("reasoning_effort") == effort


def test_reasoning_effort_env_is_kept_when_the_model_takes_it(server, monkeypatch):
    monkeypatch.setenv("PLANZ_LLM_MODEL", "gpt-5.4-mini")
    monkeypatch.setenv("PLANZ_LLM_REASONING_EFFORT", "low")
    llm.chat_model("m").with_structured_output(Verdict).invoke("x")
    assert server.requests[-1][1]["reasoning_effort"] == "low"


def test_luna_never_gets_reasoning_with_structured_output(server, monkeypatch):
    """Any effort but 'none' makes every structured call on gpt-6-luna fail with a 400 (seen Dec 2026)."""
    monkeypatch.setenv("PLANZ_LLM_MODEL", "gpt-6-luna")
    monkeypatch.setenv("PLANZ_LLM_REASONING_EFFORT", "medium")
    llm.chat_model("m").with_structured_output(Verdict).invoke("x")
    assert server.requests[-1][1]["reasoning_effort"] == "none"


def test_reasoning_effort_env_is_dropped_for_models_without_it(server, monkeypatch):
    monkeypatch.setenv("PLANZ_LLM_MODEL", "gpt-4o-mini")
    monkeypatch.setenv("PLANZ_LLM_REASONING_EFFORT", "none")
    llm.chat_model("m").with_structured_output(Verdict).invoke("x")
    assert "reasoning_effort" not in server.requests[-1][1]


# ---------- fall back to a local model when the OpenAI key is dead ----------

QUOTA = {"status": 429, "error": {"code": "insufficient_quota", "type": "insufficient_quota",
                                  "message": "You have no credits remaining."}}
BAD_KEY = {"status": 401, "error": {"code": "invalid_api_key", "type": "invalid_request_error", "message": "bad key"}}
DOWN = {"status": 503, "error": {"code": None, "type": "server_error", "message": "overloaded"}}
BAD_REQUEST = {"status": 400, "error": {"code": "unsupported_value", "type": "invalid_request_error", "message": "no"}}


@pytest.fixture
def pair(monkeypatch):
    from fake_openai_server import FakeOpenAIServer
    primary = FakeOpenAIServer(lambda body: QUOTA)
    local = FakeOpenAIServer(lambda body: {"content": '{"kind": "from_local", "sure": true}'})
    monkeypatch.setenv("PLANZ_LLM_BASE_URL", primary.url)
    monkeypatch.setenv("PLANZ_LLM_MODEL", "gpt-5.4-mini")
    monkeypatch.setenv("PLANZ_LLM_FALLBACK_BASE_URL", local.url)
    monkeypatch.setenv("PLANZ_LLM_FALLBACK_MODEL", "gemma4:12b")
    llm.reset_fallback()
    yield primary, local
    llm.reset_fallback()
    primary.close()
    local.close()


def chats(server):
    return [b for path, b in server.requests if path.endswith("/chat/completions")]


@pytest.mark.parametrize("error", [QUOTA, BAD_KEY])
def test_a_dead_key_switches_to_the_local_model(pair, error):
    primary, local = pair
    primary.reply = lambda body: error
    first = llm.chat_model("gpt-4o-mini").with_structured_output(Verdict).invoke("x")
    assert first.kind == "from_local" and chats(local)[-1]["model"] == "gemma4:12b"
    tried = len(chats(primary))
    second = llm.chat_model("gpt-4o-mini").with_structured_output(Verdict).invoke("y")
    assert second.kind == "from_local" and len(chats(primary)) == tried  # no new call to the dead key
    assert llm.describe()["fallback"]["active"] and error["error"]["code"] in llm.describe()["fallback"]["reason"]


def test_plain_text_answers_fall_back_too(pair):
    primary, local = pair
    local.reply = lambda body: {"content": "xin chao"}
    assert llm.chat_model("m").invoke("x").content == "xin chao"


def test_an_outage_falls_back_for_that_call_only(pair):
    primary, local = pair
    primary.reply = lambda body: DOWN
    assert llm.chat_model("m").with_structured_output(Verdict).invoke("x").kind == "from_local"
    primary.reply = lambda body: {"content": '{"kind": "from_openai", "sure": true}'}
    assert llm.chat_model("m").with_structured_output(Verdict).invoke("x").kind == "from_openai"


def test_a_bad_request_is_not_hidden(pair):
    """A 400 is a bug in our request; the local model would hide it."""
    primary, local = pair
    primary.reply = lambda body: BAD_REQUEST
    with pytest.raises(Exception, match="unsupported_value|400"):
        llm.chat_model("m").with_structured_output(Verdict).invoke("x")
    assert chats(local) == []


def test_the_switch_ends_after_its_time(pair, monkeypatch):
    primary, local = pair
    llm.chat_model("m").with_structured_output(Verdict).invoke("x")
    assert llm.describe()["fallback"]["active"]
    monkeypatch.setattr(llm, "_now", lambda: 10 ** 12)
    primary.reply = lambda body: {"content": '{"kind": "from_openai", "sure": true}'}
    assert llm.chat_model("m").with_structured_output(Verdict).invoke("x").kind == "from_openai"


def test_no_fallback_configured_keeps_the_error(pair, monkeypatch):
    monkeypatch.delenv("PLANZ_LLM_FALLBACK_BASE_URL")
    with pytest.raises(Exception, match="insufficient_quota|credits"):
        llm.chat_model("m").with_structured_output(Verdict).invoke("x")


def test_embeddings_use_the_local_model_when_the_key_is_dead_at_start(pair):
    primary, local = pair
    primary.embed_status = 401
    vectors = llm.embeddings().embed_documents(["a", "b"])
    assert len(vectors) == 2 and any(p.endswith("/embeddings") for p, _ in local.requests)


def test_openai_calls_have_a_timeout_too(monkeypatch):
    """The OpenAI client waits 600 s by default and retries twice; on a flaky network a request hung 45 minutes."""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-used")
    assert llm.chat_model("gpt-4o-mini").request_timeout == llm.DEFAULT_TIMEOUT



def test_reasoning_with_a_json_schema_is_offered_for_gpt_6_on_openai_only(monkeypatch):
    monkeypatch.delenv("PLANZ_LLM_BASE_URL", raising=False)
    monkeypatch.delenv("PLANZ_LLM_MODEL", raising=False)
    monkeypatch.delenv("PLANZ_LLM_MODEL_FAST", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-used")
    model = llm.schema_reasoning_model("gpt-6-luna", "low")
    assert model.extra_body == {"reasoning_effort": "low"} and model.temperature == 1
    assert model.structured_method is None          # the caller asks for json_schema
    assert model.max_retries == 0 and model.request_timeout == 30.0   # slow: ask without reasoning instead
    assert llm.schema_reasoning_model("gpt-6-luna", "none") is None
    assert llm.schema_reasoning_model("gpt-4o-mini", "low") is None
    monkeypatch.setenv("PLANZ_LLM_BASE_URL", "http://localhost:11434/v1")
    assert llm.schema_reasoning_model("gpt-6-luna", "low") is None
