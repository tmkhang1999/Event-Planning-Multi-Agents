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
       "PLANZ_LLM_REASONING_EFFORT")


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
